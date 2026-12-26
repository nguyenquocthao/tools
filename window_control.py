#!/usr/bin/env python3
"""Capture or control a window through GNOME, or launch an app on private X11."""

import argparse
from contextlib import ExitStack, contextmanager
import ctypes
import ctypes.util
from datetime import datetime
import fcntl
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
from threading import Event, Lock, Timer
import time

from jeepney import DBusAddress, MatchRule, Properties, new_method_call
from jeepney.bus_messages import message_bus
from jeepney.io.blocking import open_dbus_connection
from jeepney.low_level import HeaderFields, MessageType


PORTAL = "org.freedesktop.portal.Desktop"
DESKTOP_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
REMOTE_DESKTOP = "org.freedesktop.portal.RemoteDesktop"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"
SOURCE_MONITOR, SOURCE_WINDOW = 1, 2
CURSOR_HIDDEN, CURSOR_EMBEDDED = 1, 2
DEVICE_KEYBOARD, DEVICE_POINTER = 1, 2
BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
PERSIST_UNTIL_REVOKED = 2
# Preserve the old capture grants. Remote control uses a separate token.
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "portal_screenshot"
CONTROL_TOKEN = STATE_DIR / "restore_token_input"


def checked_reply(reply):
    if reply.header.message_type == MessageType.error:
        name = reply.header.fields.get(HeaderFields.error_name, "D-Bus error")
        raise RuntimeError(f"{name}: {reply.body}")
    return reply


def new_token():
    return "window_control_" + secrets.token_hex(8)


class Portal:
    def __init__(self):
        self.conn = open_dbus_connection(enable_fds=True)
        self.sender = self.conn.unique_name.lstrip(":").replace(".", "_")

    def call(self, interface, method, signature, args):
        address = DBusAddress(DESKTOP_PATH, PORTAL, interface)
        return self.call_message(new_method_call(address, method, signature, args))

    def property(self, interface, name):
        address = DBusAddress(DESKTOP_PATH, PORTAL, interface)
        return self.call_message(Properties(address).get(name)).body[0][1]

    def call_message(self, message):
        return checked_reply(self.conn.send_and_get_reply(message, timeout=25))

    def request(self, interface, method, signature, args, options, timeout):
        """Call a method whose result arrives later in a Request.Response signal."""
        token = new_token()
        path = f"{DESKTOP_PATH}/request/{self.sender}/{token}"
        rule = MatchRule(type="signal", interface=REQUEST, member="Response", path=path)
        checked_reply(self.conn.send_and_get_reply(message_bus.AddMatch(rule), timeout=25))
        try:
            with self.conn.filter(rule) as responses:
                reply = self.call(interface, method, signature,
                                  (*args, {**options, "handle_token": ("s", token)}))
                if reply.body[0] != path:
                    raise RuntimeError(f"Unexpected portal request path: {reply.body[0]}")
                try:
                    response = self.conn.recv_until_filtered(responses, timeout=timeout)
                except (TimeoutError, KeyboardInterrupt):
                    self.conn.send(new_method_call(DBusAddress(path, PORTAL, REQUEST), "Close"))
                    raise
        finally:
            self.conn.send(message_bus.RemoveMatch(rule))
        status, results = response.body
        if status == 1:
            raise RuntimeError("Cancelled in the sharing dialog")
        if status != 0:
            raise RuntimeError(f"{method} failed (portal response {status})")
        return {key: value for key, (_sig, value) in results.items()}

    def close_session(self, session):
        self.conn.send(new_method_call(DBusAddress(session, PORTAL, SESSION), "Close"))


@contextmanager
def open_session(portal, source_type, timeout, *, token_file=None, cursor=CURSOR_HIDDEN, devices=0):
    """Select one source and always close the session at the end of the action."""
    interface = REMOTE_DESKTOP if devices else SCREENCAST
    if not portal.property(SCREENCAST, "AvailableSourceTypes") & source_type:
        raise RuntimeError("The desktop portal does not offer this capture source")
    if devices and (portal.property(REMOTE_DESKTOP, "AvailableDeviceTypes") & devices) != devices:
        raise RuntimeError("The desktop portal does not offer the requested input device")
    created = portal.request(interface, "CreateSession", "a{sv}", (),
                             {"session_handle_token": ("s", new_token())}, 25)
    session = created["session_handle"]
    try:
        options = {"types": ("u", source_type), "multiple": ("b", False)}
        restore_token = None
        device_options = {"types": ("u", devices)}
        if token_file is not None and portal.property(interface, "version") >= (2 if devices else 4):
            persist_options = device_options if devices else options
            persist_options["persist_mode"] = ("u", PERSIST_UNTIL_REVOKED)
            if token_file.exists():
                restore_token = token_file.read_text().strip() or None
                if restore_token:
                    persist_options["restore_token"] = ("s", restore_token)
        if portal.property(SCREENCAST, "AvailableCursorModes") & cursor:
            options["cursor_mode"] = ("u", cursor)
        if devices:
            portal.request(interface, "SelectDevices", "oa{sv}", (session,), device_options, 25)
        portal.request(SCREENCAST, "SelectSources", "oa{sv}", (session,), options, 25)
        target = "monitor" if source_type == SOURCE_MONITOR else "window"
        if restore_token and devices:
            print("Reusing the saved control grant if still valid; otherwise the picker will open…", flush=True)
        elif not restore_token:
            print(f"Choose the {target} in the sharing dialog…", flush=True)
            if devices:
                print("Enable ‘Allow Remote Interaction’ in GNOME.", flush=True)
                if token_file is not None:
                    print("Leave ‘Remember This Selection’ checked to reuse the grant.", flush=True)
        started = portal.request(interface, "Start", "osa{sv}", (session, ""), {}, timeout)
        if devices and (started.get("devices", 0) & devices) != devices:
            if restore_token:
                token_file.unlink(missing_ok=True)
            raise RuntimeError("Input was not granted; enable ‘Allow Remote Interaction’ in GNOME")
        streams = started.get("streams") or []
        if len(streams) != 1:
            raise RuntimeError("The portal did not start exactly one stream")
        if token_file is not None:
            token = started.get("restore_token")
            if token:  # restore tokens are single-use; save the replacement now
                token_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="w", dir=token_file.parent, delete=False) as tmp:
                    replacement = Path(tmp.name)
                    try:
                        tmp.write(token + "\n")
                        tmp.flush()
                        replacement.replace(token_file)
                    finally:
                        replacement.unlink(missing_ok=True)
            else:
                if restore_token:
                    token_file.unlink(missing_ok=True)
                if devices:
                    print("The portal did not save control permission; the next run will ask again.",
                          file=sys.stderr, flush=True)
        yield session, streams[0][0]
    finally:
        portal.close_session(session)


@contextmanager
def open_video_fd(portal, session):
    fd = portal.call(SCREENCAST, "OpenPipeWireRemote", "oa{sv}", (session, {})).body[0].to_raw_fd()
    try:
        yield fd
    finally:
        os.close(fd)


def grab_png(fd, node_id):
    pipeline = ["gst-launch-1.0", "-q", "pipewiresrc", f"fd={fd}", f"path={node_id}",
                "always-copy=true", "num-buffers=1", "!", "videoconvert", "!", "pngenc",
                "!", "fdsink", "fd=1"]
    result = subprocess.run(pipeline, pass_fds=(fd,), capture_output=True, timeout=15)
    if result.returncode != 0 or not result.stdout.startswith(b"\x89PNG"):
        detail = result.stderr.decode(errors="replace").strip()[-500:]
        raise RuntimeError(f"No PNG received from GStreamer (exit {result.returncode}): {detail}")
    return result.stdout


def trim_transparent_margin(png):
    """Crop the transparent padding GNOME can add around a window."""
    try:
        from PIL import Image
    except ImportError:
        return png
    with Image.open(io.BytesIO(png)) as image:
        box = image.getchannel("A").getbbox() if "A" in image.getbands() else None
        if not box or box == (0, 0, *image.size):
            return png
        out = io.BytesIO()
        image.crop(box).save(out, "PNG")
        return out.getvalue()


@contextmanager
def staged_output(output):
    """Publish only completed media, without overwriting an existing file."""
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=f".{output.name}.", delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        yield staged
        if not staged.stat().st_size:
            raise RuntimeError("No media was recorded")
        os.link(staged, output)
    finally:
        staged.unlink(missing_ok=True)


def playback_streams():
    raw = subprocess.check_output(["pw-dump"], timeout=5)
    streams = {}
    for obj in json.loads(raw):
        props = obj.get("info", {}).get("props", {})
        if (obj.get("type") != "PipeWire:Interface:Node"
                or props.get("media.class") != "Stream/Output/Audio"
                or "object.serial" not in props):
            continue
        name = props.get("application.name") or props.get("node.description") or props.get("node.name")
        media = props.get("media.name")
        label = f"{name} — {media}" if media and media != name else str(name or "Unnamed stream")
        streams[int(props["object.serial"])] = " ".join(label.split())
    return dict(sorted(streams.items()))


def print_streams(streams, file=sys.stdout):
    if not streams:
        print("No playback streams found. Start audio in the program and try again.", file=file)
    for serial, label in streams.items():
        print(f"{serial}\t{label}", file=file)


def choose_audio(serial):
    streams = playback_streams()
    if not streams:
        raise RuntimeError("No playback streams found. Start audio in the program and try again.")
    if serial is None:
        print_streams(streams, file=sys.stderr)
        if not sys.stdin.isatty():
            raise RuntimeError("Specify --audio-stream ID from the list")
        try:
            serial = int(input("Playback stream ID for the selected program: "))
        except (ValueError, EOFError) as exc:
            raise RuntimeError("No valid playback stream ID entered") from exc
    if serial not in streams:
        raise RuntimeError(f"Playback stream {serial} is not available; run list-audio again")
    return serial


def video_source(fd, node_id):
    return (f"pipewiresrc fd={fd} path={node_id} always-copy=true keepalive-time=100"
            " ! videoconvert ! videorate ! video/x-raw,format=I420,framerate=15/1")


def audio_source(serial):
    return (f"pipewiresrc target-object={serial} "
            'stream-properties="props,node.dont-fallback=(boolean)true,node.dont-reconnect=(boolean)true"'
            " ! audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2")


def recording_description(video, audio):
    if video is None:
        return f"{audio} ! identity name=audio_ready ! audio/x-raw,format=S16LE ! wavenc ! filesink name=output"
    video_branch = (f"{video} ! identity name=video_ready ! vp8enc deadline=1 cpu-used=8 threads=2"
                    " ! queue ! mux.video_0")
    audio_branch = f"{audio} ! identity name=audio_ready ! opusenc ! queue ! mux.audio_0" if audio else ""
    return f"webmmux name=mux ! filesink name=output {video_branch} {audio_branch}"


def record(output, description, seconds):
    try:
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import GLib, Gst
    except (ImportError, ValueError) as exc:
        raise RuntimeError("Recording needs python3-gi and gir1.2-gstreamer-1.0") from exc
    Gst.init(None)
    try:
        pipeline = Gst.parse_launch(description)
    except GLib.Error as exc:
        raise RuntimeError(f"Cannot build the GStreamer recording pipeline: {exc.message}") from exc
    pipeline.get_by_name("output").set_property("location", str(output))
    ready = []

    def first_buffer(_pad, _info, event):
        event.set()
        return Gst.PadProbeReturn.REMOVE

    for kind in ("video", "audio"):
        element = pipeline.get_by_name(f"{kind}_ready")
        if element:
            started = Event()
            element.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, first_buffer, started)
            ready.append(started)
    bus = pipeline.get_bus()
    message_types = Gst.MessageType.EOS | Gst.MessageType.ERROR

    def receive(interval):
        message = bus.timed_pop_filtered(int(interval * Gst.SECOND), message_types)
        if message and message.type == Gst.MessageType.ERROR:
            error, _debug = message.parse_error()
            raise RuntimeError(f"GStreamer: {error.message}")
        return message is not None  # end of stream

    try:
        pipeline.set_state(Gst.State.PLAYING)
        startup_end = time.monotonic() + 15
        while not all(event.is_set() for event in ready):
            if receive(0.1) or time.monotonic() >= startup_end:
                raise RuntimeError("No frames or audio from a selected source; check the window and playback stream")
        print(f"Recording for {seconds:g} seconds (Ctrl+C to stop early)…", flush=True)
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                if receive(max(0, min(0.1, end - time.monotonic()))):
                    print("A source ended; saving the recording so far.", file=sys.stderr)
                    return
        except KeyboardInterrupt:
            pass  # Send EOS to finish the output container before returning.
        if not pipeline.send_event(Gst.Event.new_eos()) or not receive(10):
            raise RuntimeError("Recording could not be finalized")
    finally:
        pipeline.set_state(Gst.State.NULL)


def parse_chord(chord):
    library = ctypes.util.find_library("xkbcommon")
    if not library:
        raise RuntimeError("Keyboard input needs libxkbcommon0")
    lookup = ctypes.CDLL(library).xkb_keysym_from_name
    lookup.argtypes = (ctypes.c_char_p, ctypes.c_int)
    lookup.restype = ctypes.c_uint32
    modifiers = {"ctrl": "Control_L", "alt": "Alt_L", "shift": "Shift_L", "super": "Super_L"}
    parts = chord.split("+")
    if any(part.lower() not in modifiers for part in parts[:-1]):
        raise RuntimeError("Only Ctrl, Alt, Shift, or Super can precede the key name")
    names = [modifiers.get(part.lower(), part) for part in parts]
    result = [lookup(name.encode(), 0) or lookup(name.encode(), 1) for name in names]
    if not all(result) or len(set(result)) != len(result):
        raise RuntimeError(f"Invalid key chord: {chord}. Try Return or Ctrl+a.")
    return result


def send_input(portal, session, args, chord):
    def notify(method, signature, *values):
        portal.call(REMOTE_DESKTOP, method, f"oa{{sv}}{signature}", (session, {}, *values))

    if args.action == "key":
        hint = "Focus the selected window"
    elif args.action in ("click", "scroll"):
        hint = "Put the pointer over the selected window and keep it there"
    else:
        hint = "Put the pointer at the starting position in the selected window"
    print(f"{hint} now. Sending {args.action} in {args.delay:g} seconds (Ctrl+C to cancel)…", flush=True)
    time.sleep(args.delay)

    @contextmanager
    def pressed(method, code):
        notify(method, "iu", code, 1)
        try:
            yield
        finally:
            notify(method, "iu", code, 0)

    if args.action == "key":
        with ExitStack() as held:
            for keysym in chord:
                held.enter_context(pressed("NotifyKeyboardKeysym", keysym))
    elif args.action == "move":
        notify("NotifyPointerMotion", "dd", args.dx, args.dy)
    elif args.action == "click":
        with pressed("NotifyPointerButton", BUTTONS[args.button]):
            pass
    elif args.action == "scroll":
        notify("NotifyPointerAxisDiscrete", "ui", int(args.horizontal), args.steps)


def finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise argparse.ArgumentTypeError("must be a finite number")
    return number


@contextmanager
def managed_child(argv, **kwargs):
    """Stop the private display or launched app, including its child processes."""
    child = subprocess.Popen(argv, start_new_session=True, **kwargs)
    try:
        yield child
    finally:
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()


def private_size(value):
    try:
        width, height = map(int, value.lower().split("x"))
        if 1 <= width <= 4096 and 1 <= height <= 4096:
            return width, height
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("use WIDTHxHEIGHT, each between 1 and 4096")


def private_action(line, size):
    try:
        name, *parts = shlex.split(line)
        if (name in ("click", "move") and len(parts) == 2) or (name == "mousehold" and len(parts) == 3):
            x, y = map(int, parts[:2])
            if not (0 <= x < size[0] and 0 <= y < size[1]):
                raise RuntimeError(f"{name}: coordinates are outside the private display")
            if name == "mousehold":
                seconds = float(parts[2])
                if not 0.05 <= seconds <= 2:
                    raise RuntimeError("mousehold: duration must be 0.05 to 2 seconds")
                return name, (x, y, seconds)
            return name, (x, y)
        if name == "key" and len(parts) == 1:
            return name, tuple(parts[0].lower().split("+"))
        if name == "hold" and len(parts) == 2:
            seconds = float(parts[1])
            if 0.05 <= seconds <= 5:
                return name, (parts[0].lower(), seconds)
        if name == "start-hold" and len(parts) == 2:
            seconds = float(parts[1])
            if 0.02 <= seconds <= 5:
                return name, (parts[0].lower(), seconds)
        if name == "text" and len(parts) == 1 and re.fullmatch(r"[A-Za-z0-9 ]{1,64}", parts[0]):
            return name, (parts[0],)
        if name == "screenshot" and len(parts) == 1:
            return name, (Path(parts[0]).expanduser(),)
        if name == "wait" and len(parts) == 1:
            seconds = float(parts[0])
            if 0 <= seconds <= 60:
                return name, (seconds,)
        if name == "quit" and not parts:
            return name, ()
    except ValueError:
        pass
    raise RuntimeError("Expected: screenshot FILE, click X Y, mousehold X Y SECONDS, move X Y, key KEY, hold KEY SECONDS, start-hold KEY SECONDS, text TEXT, wait SECONDS, or quit")


def request_host_maximize(window_id):
    """Use the system X11 client, which understands XWayland's Xauthority entries."""
    library = ctypes.util.find_library("X11")
    if not library:
        return False
    x11 = ctypes.CDLL(library)
    display_type, xid = ctypes.c_void_p, ctypes.c_ulong
    x11.XOpenDisplay.argtypes, x11.XOpenDisplay.restype = (ctypes.c_char_p,), display_type
    x11.XDefaultRootWindow.argtypes, x11.XDefaultRootWindow.restype = (display_type,), xid
    x11.XInternAtom.argtypes = (display_type, ctypes.c_char_p, ctypes.c_int)
    x11.XInternAtom.restype = xid
    x11.XSendEvent.argtypes = (display_type, xid, ctypes.c_int, ctypes.c_long, ctypes.c_void_p)
    x11.XSendEvent.restype = ctypes.c_int
    x11.XCloseDisplay.argtypes, x11.XCloseDisplay.restype = (display_type,), ctypes.c_int

    class Message(ctypes.Structure):
        _fields_ = [("type", ctypes.c_int), ("serial", xid), ("send_event", ctypes.c_int),
                    ("display", display_type), ("window", xid), ("message_type", xid),
                    ("format", ctypes.c_int), ("data", ctypes.c_long * 5)]

    host = x11.XOpenDisplay(None)
    if not host:
        return False
    try:
        # XEvent is a union with a 24-long padding member. Use EWMH's ADD
        # action for horizontal and vertical maximize (not fullscreen).
        event = (ctypes.c_long * 24)()
        message = Message.from_buffer(event)
        message.type, message.display, message.window, message.format = 33, host, window_id, 32
        message.message_type = x11.XInternAtom(host, b"_NET_WM_STATE", 0)
        horizontal = x11.XInternAtom(host, b"_NET_WM_STATE_MAXIMIZED_HORZ", 0)
        vertical = x11.XInternAtom(host, b"_NET_WM_STATE_MAXIMIZED_VERT", 0)
        message.data[:] = (1, horizontal, vertical, 1, 0)
        mask = (1 << 19) | (1 << 20)  # SubstructureNotifyMask | SubstructureRedirectMask
        return bool(x11.XSendEvent(host, x11.XDefaultRootWindow(host), 0, mask, ctypes.byref(event)))
    finally:
        x11.XCloseDisplay(host)


def maximize_private_viewer(title):
    """Find this Xephyr window, maximize it, and return the host client size."""
    if not shutil.which("xwininfo") or not shutil.which("xprop"):
        return None
    def inspect(*argv):
        return subprocess.run(argv, text=True, capture_output=True, timeout=2,
                              env={**os.environ, "LC_ALL": "C"}).stdout

    end = time.monotonic() + 3
    while time.monotonic() < end:
        match = re.search(r"Window id: (0x[0-9a-fA-F]+)", inspect("xwininfo", "-name", title))
        if match:
            window = match.group(1)
            break
        time.sleep(0.05)
    else:
        return None
    if not request_host_maximize(int(window, 16)):
        return None
    end = time.monotonic() + 3
    while time.monotonic() < end:
        state = inspect("xprop", "-id", window, "_NET_WM_STATE")
        if all(f"_NET_WM_STATE_MAXIMIZED_{axis}" in state for axis in ("HORZ", "VERT")):
            bounds = inspect("xwininfo", "-id", window)
            width = re.search(r"^\s*Width: (\d+)", bounds, re.M)
            height = re.search(r"^\s*Height: (\d+)", bounds, re.M)
            if width and height:
                return int(width.group(1)), int(height.group(1))
        time.sleep(0.05)
    return None


@contextmanager
def private_display(root, size, timeout, *, show=False, maximize=False):
    server_name = "Xephyr" if show else "Xvfb"
    server_path, xauth = shutil.which(server_name), shutil.which("xauth")
    if not server_path or not xauth:
        raise RuntimeError(f"Private mode requires {server_name} and xauth")
    if show and not os.environ.get("DISPLAY"):
        raise RuntimeError("--show requires a graphical session with X11 or XWayland")
    auth = root / "Xauthority"
    auth.touch(mode=0o600)
    cookie = secrets.token_hex(16)

    def add_cookie(display):
        subprocess.run([xauth, "-q", "-f", str(auth)], input=f"add {display} . {cookie}\n",
                       text=True, check=True, timeout=5)

    # The server loads the cookie from this private file. Register it for the actual
    # display number too once -displayfd reports which number Xvfb reserved.
    add_cookie(":0")
    with ExitStack() as cleanup:
        read_fd, write_fd = os.pipe()
        result = cleanup.enter_context(os.fdopen(read_fd, "rb"))
        try:
            width, height = size
            title = f"Window Control (private X11) [{secrets.token_hex(4)}]"
            if show:
                screen = ["-screen", f"{width}x{height}x24", "-no-host-grab", "-title", title]
                if maximize:
                    screen.append("-resizeable")
            else:
                screen = ["-screen", "0", f"{width}x{height}x24"]
            server = cleanup.enter_context(managed_child(
                [server_path, "-displayfd", str(write_fd), "-auth", str(auth),
                 "-nolisten", "tcp", "-noreset", *screen], pass_fds=(write_fd,)))
        finally:
            os.close(write_fd)
        if not select.select([result], [], [], timeout)[0]:
            raise RuntimeError(f"{server_name} did not report a private display in time")
        number = result.readline(32).strip()
        if not number.isdigit():
            raise RuntimeError(f"{server_name} did not start a private display (exit {server.poll()})")
        display = f":{number.decode()}"
        add_cookie(display)
        expected_size = maximize_private_viewer(title) if maximize else None
        if maximize and expected_size is None:
            print("The desktop did not maximize the private viewer; leaving it windowed.", file=sys.stderr)
        # PyAutoGUI connects at import time. Never import it with the desktop's
        # DISPLAY, and never fall back to desktop input if private startup fails.
        old = {key: os.environ.get(key) for key in ("DISPLAY", "XAUTHORITY")}
        os.environ.update(DISPLAY=display, XAUTHORITY=str(auth))
        try:
            yield display, server, expected_size
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def fit_private_window(window, size):
    """Fit a top-level window on the private root, which has no window manager."""
    geometry = window.get_geometry()
    screen_width, screen_height = size
    border = 2 * geometry.border_width
    scale = min(1, (screen_width - border) / geometry.width, (screen_height - border) / geometry.height)
    width, height = max(1, int(geometry.width * scale)), max(1, int(geometry.height * scale))
    right = max(0, screen_width - width - border)
    bottom = max(0, screen_height - height - border)
    if scale < 1:
        x, y = right // 2, bottom // 2
    else:
        x, y = min(max(0, geometry.x), right), min(max(0, geometry.y), bottom)
    if (x, y, width, height) != (geometry.x, geometry.y, geometry.width, geometry.height):
        window.configure(x=x, y=y, width=width, height=height)


def session_name(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}", value):
        raise argparse.ArgumentTypeError("use 1–32 letters, digits, hyphens, or underscores, starting with a letter or digit")
    return value


def session_directory():
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    directory = runtime / "window-control"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f"Session directory must be private to this user: {directory}")
    return directory


@contextmanager
def session_listener(name):
    directory = session_directory()
    address = directory / f"{name}.sock"
    fd = os.open(directory / f"{name}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"Private session {name!r} is already running or starting; use attach") from exc
        address.unlink(missing_ok=True)  # A previous worker may have been killed.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(address))
            try:
                address.chmod(0o600)
                listener.listen()
                listener.settimeout(0.25)
                yield listener
            finally:
                address.unlink(missing_ok=True)
    finally:
        os.close(fd)


def launch_detached(args, argv):
    log_path = session_directory() / f"{args.session}.log"
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as ready:
        try:
            options = ["private", "--session", args.session, "--worker-fd", str(write_fd),
                       "--timeout", str(args.timeout)]
            if args.size is not None:
                options.extend(("--size", f"{args.size[0]}x{args.size[1]}"))
            if args.cwd is not None:
                options.extend(("--cwd", str(args.cwd)))
            if args.show:
                options.append("--show")
            for action in args.action:
                options.extend(("--action", action))
            fd = os.open(log_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "ab") as log:
                child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *options, "--", *argv],
                                         stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                         start_new_session=True, pass_fds=(write_fd,))
        finally:
            os.close(write_fd)
        try:
            if not select.select([ready], [], [], 2 * args.timeout + 15)[0]:
                raise RuntimeError(f"Private session {args.session!r} did not start; see {log_path}")
            if ready.readline(16) != b"ready\n":
                raise RuntimeError(f"Private session {args.session!r} could not start; see {log_path}")
        except (KeyboardInterrupt, RuntimeError):
            if child.poll() is None:
                child.terminate()
            raise
    print(f"Private session {args.session!r} ready. Use attach --session {args.session} status or quit.")


def socket_message(stream):
    line = stream.readline(16385)
    if not line or len(line) > 16384 or not line.endswith(b"\n"):
        raise RuntimeError("Missing or oversized private session message")
    return json.loads(line)


class HeldKey:
    """One key held in the background, and released on time even if nobody asks again."""

    def __init__(self, keyboard):
        self.keyboard, self.lock = keyboard, Lock()
        self.key = self.timer = None

    def start(self, key, seconds):
        """Hold a key from now on. The same key stays down; another one takes its place."""
        with self.lock:
            if key != self.key:
                self.let_go()
                self.keyboard.keyDown(key, _pause=False)
                self.key = key
            elif self.timer:
                self.timer.cancel()
            timer = self.timer = Timer(seconds, lambda: self.release(timer))
            timer.daemon = True
            timer.start()

    def release(self, timer=None):
        """Release the key, unless this timer was replaced while it waited for the lock."""
        with self.lock:
            if timer is None or timer is self.timer:
                self.let_go()

    def let_go(self):
        if self.timer:
            self.timer.cancel()
        key, self.key, self.timer = self.key, None, None
        if key is not None:
            self.keyboard.keyUp(key, _pause=False)


def serve_private(listener, child, server, display, screen_size, perform):
    while child.poll() is None and server.poll() is None:
        try:
            client, _ = listener.accept()
        except TimeoutError:
            continue
        stop = False
        with client:
            client.settimeout(3)
            try:
                with client.makefile("rb") as stream:
                    request = socket_message(stream)
                if not isinstance(request, str):
                    raise RuntimeError("Expected a private action")
                size = screen_size()
                if request == "status":
                    message = f"Running on {display} ({size[0]}x{size[1]}), app PID {child.pid}"
                else:
                    name, values = private_action(request, size)
                    stop = not perform(name, values)
                    message = (f"Saved {values[0]}" if name == "screenshot" else
                               "Closing private session" if stop else f"Done: {name}")
                payload = {"ok": True, "message": message}
            except Exception as exc:
                # An invalid action or a closed client must not stop the game.
                payload = {"ok": False, "message": str(exc)}
            try:
                client.sendall(json.dumps(payload).encode() + b"\n")
            except OSError:
                pass
        if stop:
            return


def private_request(session, words, *, timeout=70):
    session_name(session)
    if not words:
        raise RuntimeError("Specify a private action; see attach --help")
    if words[0] == "screenshot" and len(words) == 2:
        words = [words[0], str(Path(words[1]).expanduser().absolute())]
    address = session_directory() / f"{session}.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        try:
            client.connect(str(address))
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            raise RuntimeError(f"No running private session {session!r}") from exc
        client.sendall(json.dumps(shlex.join(words)).encode() + b"\n")
        with client.makefile("rb") as stream:
            result = socket_message(stream)
    if not result["ok"]:
        raise RuntimeError(result["message"])
    return result["message"]


def attach_private(args):
    print(private_request(args.session, args.action))


def run_private(args):
    argv = args.program[1:] if args.program[:1] == ["--"] else args.program
    if not argv:
        raise RuntimeError("Specify a program after --, for example: private -- ./game.sh")
    requested_size = args.size or (1280, 800)
    maximize = args.show and args.size is None
    if not maximize:
        for line in args.action:
            private_action(line, requested_size)
    if args.detach:
        launch_detached(args, argv)
        return
    with ExitStack() as cleanup:
        listener = None
        if args.worker_fd is not None:
            ready = cleanup.enter_context(os.fdopen(args.worker_fd, "wb"))
            os.set_inheritable(args.worker_fd, False)
            listener = cleanup.enter_context(session_listener(args.session))
        home = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="window-control-x11-")))
        try:
            from PIL import ImageGrab, features
            from Xlib import X, display as xdisplay, error as xerror
        except ImportError as exc:
            raise RuntimeError("Private mode needs PyAutoGUI and Pillow in this Python environment") from exc
        if not features.check_feature("xcb"):
            raise RuntimeError("Pillow needs XCB support to capture the private display")
        display, server, expected_size = cleanup.enter_context(private_display(
            home, requested_size, args.timeout, show=args.show, maximize=maximize))
        connection = xdisplay.Display(display)
        cleanup.callback(connection.close)
        root = connection.screen().root

        def screen_size():
            geometry = root.get_geometry()
            return geometry.width, geometry.height

        if expected_size is not None:
            # The host can acknowledge maximization before Xephyr processes the resize.
            end = time.monotonic() + 2
            while screen_size() != expected_size and time.monotonic() < end:
                time.sleep(0.05)
        try:
            import pyautogui
        except ImportError as exc:
            raise RuntimeError("Private mode needs PyAutoGUI in this Python environment") from exc
        env = os.environ.copy()
        for key in ("WAYLAND_DISPLAY", "WAYLAND_SOCKET", "EGL_PLATFORM"):
            env.pop(key, None)
        env.update(XDG_SESSION_TYPE="x11", SDL_VIDEODRIVER="x11", SDL_VIDEO_DRIVER="x11")
        child = cleanup.enter_context(managed_child(argv, cwd=args.cwd, env=env, stdin=subprocess.DEVNULL))

        def check_child():
            if child.poll() is not None:
                raise RuntimeError(f"Program exited with status {child.returncode}")

        end = time.monotonic() + args.timeout
        while True:
            check_child()
            candidates = []
            for window in root.query_tree().children:
                try:
                    if window.get_attributes().map_state != X.IsViewable:
                        continue
                    bounds = window.get_geometry()
                    if bounds.width >= 64 and bounds.height >= 64:
                        candidates.append((bounds.width * bounds.height, window))
                except xerror.BadWindow:
                    continue  # A startup window can disappear between requests.
            if candidates:
                window = max(candidates, key=lambda item: item[0])[1]
                if args.show:
                    fit_private_window(window, screen_size())
                window.set_input_focus(X.RevertToParent, X.CurrentTime)
                connection.sync()
                break
            if time.monotonic() >= end:
                raise RuntimeError("Program did not open an X11 window in time")
            time.sleep(0.1)
        size = screen_size()
        print(f"Program ready on private display {display} ({size[0]}x{size[1]}).", flush=True)

        held = HeldKey(pyautogui)
        cleanup.callback(held.release)

        def perform(name, values):
            if name == "quit":
                return False
            check_child()
            if name not in ("screenshot", "start-hold", "wait"):
                held.release()  # Only one input at a time.
            if name == "screenshot":
                (output,) = values
                with staged_output(output) as staged, ImageGrab.grab(xdisplay=display) as image:
                    image.save(staged, "PNG")
                print(f"Saved {output}", flush=True)
            elif name == "click":
                pyautogui.click(*values)
            elif name == "mousehold":
                x, y, seconds = values
                pyautogui.moveTo(x, y)
                time.sleep(0.14)  # Let the game recognize the target before pressing.
                try:
                    pyautogui.mouseDown()
                    time.sleep(seconds)
                finally:
                    pyautogui.mouseUp()
            elif name == "move":
                pyautogui.moveTo(*values)
            elif name == "key":
                if any(key not in pyautogui.KEYBOARD_KEYS or not pyautogui.isValidKey(key) for key in values):
                    raise RuntimeError("Unknown key; try escape, enter, right, or ctrl+a")
                pyautogui.hotkey(*values)
            elif name == "hold":
                key, seconds = values
                if key not in pyautogui.KEYBOARD_KEYS or not pyautogui.isValidKey(key):
                    raise RuntimeError("Unknown key to hold")
                try:
                    pyautogui.keyDown(key)
                    time.sleep(seconds)
                finally:
                    pyautogui.keyUp(key)
            elif name == "start-hold":
                key, seconds = values
                if key not in pyautogui.KEYBOARD_KEYS or not pyautogui.isValidKey(key):
                    raise RuntimeError("Unknown key to hold")
                held.start(key, seconds)
            elif name == "text":
                for char in values[0]:
                    if "A" <= char <= "Z":
                        pyautogui.hotkey("shift", char.lower())
                    else:
                        pyautogui.press(char)
            elif name == "wait":
                time.sleep(*values)
            return True

        if listener is not None:
            for line in args.action:
                if not perform(*private_action(line, screen_size())):
                    raise RuntimeError("Startup actions cannot quit a detached session")
            ready.write(b"ready\n")
            ready.close()
            serve_private(listener, child, server, display, screen_size, perform)
        elif args.action:
            for line in args.action:
                if not perform(*private_action(line, screen_size())):
                    break
        else:
            print("Commands: screenshot FILE, click X Y, mousehold X Y SECONDS, move X Y, key KEY, hold KEY SECONDS, start-hold KEY SECONDS, text TEXT, wait SECONDS, quit", flush=True)
            while True:
                try:
                    if args.show and sys.stdin.isatty():
                        print("private> ", end="", flush=True)
                        while not select.select([sys.stdin], [], [], 0.25)[0]:
                            if server.poll() is not None or child.poll() is not None:
                                print("\nPrivate game or display closed.", flush=True)
                                return
                        line = input()
                    else:
                        line = input("private> " if sys.stdin.isatty() else "")
                except EOFError:
                    break
                if line.strip() and not perform(*private_action(line, screen_size())):
                    break


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text, extension in (
        ("screenshot", "take a PNG screenshot", "png"),
        ("audio", "record one program playback stream to WAV", "wav"),
        ("video", "record a silent WebM", "webm"),
        ("video-audio", "record WebM with one program playback stream", "webm"),
    ):
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("output", nargs="?", type=Path,
                         default=Path(f"{name}-{datetime.now():%Y%m%d-%H%M%S}.{extension}"))
        cmd.add_argument("--monitor", action="store_true", help="select a monitor instead of a window")
        cmd.add_argument("--reset", action="store_true", help="forget the saved capture choice and pick again")
        cmd.add_argument("--timeout", type=int, default=120, help="seconds to wait for the picker (default: 120)")
        if name != "screenshot":
            cmd.add_argument("--seconds", type=finite_float, default=10, help="recording duration (default: 10)")
        if name in ("audio", "video-audio"):
            cmd.add_argument("--audio-stream", type=int, metavar="ID", help="use a specific ID from list-audio")
        if name.startswith("video"):
            cmd.add_argument("--cursor", action="store_true", help="show the pointer if supported by the portal")
    commands.add_parser("list-audio", help="show current program playback stream IDs")
    private = commands.add_parser("private", help="launch and control a program on a private X11 display")
    private.add_argument("--size", type=private_size,
                         help="fixed display size (default: maximize with --show; 1280x800 otherwise)")
    private.add_argument("--timeout", type=int, default=30, help="seconds to wait for the program window (default: 30)")
    private.add_argument("--cwd", type=Path, help="working directory for the program")
    private.add_argument("--show", action="store_true", help="show the private display in a desktop window (Xephyr)")
    private.add_argument("--detach", action="store_true", help="leave the program running and use attach for later actions")
    private.add_argument("--session", type=session_name, default="default", help="name of the detached session")
    private.add_argument("--worker-fd", type=int, help=argparse.SUPPRESS)
    private.add_argument("--action", action="append", default=[], metavar="COMMAND",
                         help="repeat for an ordered batch; omit to read commands from stdin")
    private.add_argument("program", nargs=argparse.REMAINDER, help="-- PROGRAM [ARGS …]")
    attach = commands.add_parser("attach", help="send one action to a running detached private session")
    attach.add_argument("--session", type=session_name, default="default", help="session name (default: default)")
    attach.add_argument("action", nargs=argparse.REMAINDER, help="status, screenshot FILE, click X Y, mousehold X Y SECONDS, key KEY, hold KEY SECONDS, start-hold KEY SECONDS, text TEXT, or quit")
    cmd = commands.add_parser("input", help="request control permission and send one input action",
                              description="Input follows desktop focus and pointer position, not the capture window.")
    cmd.add_argument("--timeout", type=int, default=120, help="seconds to wait for the picker (default: 120)")
    cmd.add_argument("--delay", type=finite_float, default=5, help="seconds to position focus or pointer (default: 5)")
    permission = cmd.add_mutually_exclusive_group()
    permission.add_argument("--reset", action="store_true", help="forget the saved control choice and pick again")
    permission.add_argument("--once", action="store_true", help="ask for just this action; do not save or reuse consent")
    actions = cmd.add_subparsers(dest="action", required=True)
    actions.add_parser("key", help="press a key or chord like Return or Ctrl+a").add_argument("chord")
    click = actions.add_parser("click", help="click at the current pointer position")
    click.add_argument("button", nargs="?", choices=BUTTONS, default="left")
    move = actions.add_parser("move", help="move relative to the current pointer position")
    move.add_argument("dx", type=finite_float)
    move.add_argument("dy", type=finite_float)
    scroll = actions.add_parser("scroll", help="scroll at the pointer (negative: up or left)")
    scroll.add_argument("steps", type=int)
    scroll.add_argument("--horizontal", action="store_true")
    return parser


@contextmanager
def control_lock():
    """Do not let two input commands try to use the single-use token at once."""
    CONTROL_TOKEN.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(CONTROL_TOKEN.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another remembered input action is running; run actions in sequence") from exc
        yield
    finally:
        os.close(fd)


def run_input(args):
    chord = parse_chord(args.chord) if args.action == "key" else None
    print("Input follows desktop focus and pointer location; it is not confined to the shared window.", flush=True)
    with ExitStack() as cleanup:
        token_file = None
        portal = Portal()
        cleanup.callback(portal.conn.close)
        devices = DEVICE_KEYBOARD if chord else DEVICE_POINTER
        # Ask for both devices together so alternating mouse and key commands
        # can use the same grant. --once asks only for the current action.
        all_devices = DEVICE_KEYBOARD | DEVICE_POINTER
        if not args.once and portal.property(REMOTE_DESKTOP, "version") >= 2:
            cleanup.enter_context(control_lock())
            token_file = CONTROL_TOKEN
            if args.reset:
                token_file.unlink(missing_ok=True)
            devices = all_devices
        elif not args.once:
            print("This portal cannot remember input permission; using a one-time grant.", file=sys.stderr)
        session, _node_id = cleanup.enter_context(open_session(
            portal, SOURCE_WINDOW, args.timeout, token_file=token_file, devices=devices))
        send_input(portal, session, args, chord)
        print(f"Sent {args.action}")


def run(args):
    if args.command == "list-audio":
        print_streams(playback_streams())
        return
    if args.command == "input":
        run_input(args)
        return
    if args.command == "private":
        run_private(args)
        return
    if args.command == "attach":
        attach_private(args)
        return
    source_type = SOURCE_MONITOR if args.monitor else SOURCE_WINDOW
    cursor = CURSOR_EMBEDDED if getattr(args, "cursor", False) else CURSOR_HIDDEN
    output = args.output.expanduser()
    if output.exists() or output.is_symlink():
        raise RuntimeError(f"{output} already exists")
    if not output.parent.is_dir():
        raise RuntimeError(f"Output directory does not exist: {output.parent}")
    token_file = STATE_DIR / ("restore_token_monitor" if args.monitor else "restore_token_window")
    if args.reset:
        token_file.unlink(missing_ok=True)

    portal = Portal()
    try:
        with open_session(portal, source_type, args.timeout, token_file=token_file,
                          cursor=cursor) as (session, node_id):
            audio = None
            if args.command in ("audio", "video-audio"):
                audio = audio_source(choose_audio(args.audio_stream))
            with staged_output(output) as staged:
                if args.command == "audio":
                    record(staged, recording_description(None, audio), args.seconds)
                else:
                    with open_video_fd(portal, session) as fd:
                        if args.command == "screenshot":
                            staged.write_bytes(trim_transparent_margin(grab_png(fd, node_id)))
                        else:
                            description = recording_description(video_source(fd, node_id), audio)
                            record(staged, description, args.seconds)
        print(f"Saved {output}")
    finally:
        portal.conn.close()


def main():
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "timeout", 1) <= 0 or getattr(args, "seconds", 1) <= 0:
        parser.error("--timeout and --seconds must be positive")
    if args.command == "input":
        if args.delay < 0:
            parser.error("--delay cannot be negative")
        if args.action == "scroll" and not -(2**31) <= args.steps < 2**31:
            parser.error("scroll steps must fit in a signed 32-bit integer")
    if args.command == "private" and args.worker_fd is not None:
        def stop_worker(_signum, _frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, stop_worker)
    try:
        run(args)
    except KeyboardInterrupt:
        print("Cancelled", file=sys.stderr)
        return 130
    except (OSError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
