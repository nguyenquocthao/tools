# SPDX-License-Identifier: AGPL-3.0-only
"""Talk to the private game session: screenshots, input, pausing, and the clock limit."""

import argparse
from contextlib import contextmanager
from importlib.util import find_spec
import os
from pathlib import Path
import re
import signal

from ..checks import RouteError, SessionError
from ..vision.clock import clock_label
from ..vision.frames import image_rgb

ENVIRONMENT = Path.home() / ".local/share/window-control/venv/bin/python"
PACKAGES = ("jeepney", "PIL", "numpy")
SWITCHED = "MISTRIA_PYTHON_SWITCHED"


def add_dry_run(cmd, help_text):
    """Give a command that sends input -d, and still accept -e, which is now the default."""
    mode = cmd.add_mutually_exclusive_group()
    mode.add_argument("-d", "--dry-run", dest="execute", action="store_false", help=help_text)
    mode.add_argument("-e", "--execute", action="store_true", default=True, help="send input (the default)")


def use_game_python(module, argv):
    """Rerun a command with the window-control environment if this Python lacks its packages."""
    missing = [name for name in PACKAGES if find_spec(name) is None]
    if not missing:
        return
    python = Path(os.environ.get("MISTRIA_PYTHON") or ENVIRONMENT)
    if os.environ.get(SWITCHED) or not python.is_file():
        raise SessionError(f"Python packages missing: {', '.join(missing)}. "
                           "Set MISTRIA_PYTHON to the Python that runs window_control.py")
    os.environ[SWITCHED] = "1"
    os.execv(python, [str(python), "-m", module, *argv])


class WorkCutoff(RouteError):
    """The farm clock reached the time to go home. Work stops; the return may run."""


class PrivateGame:
    """Every screenshot and input goes through here, to one named private session."""

    def __init__(self, session, scratch):
        self.session = session
        self.screenshot = scratch / "frame.png"

    def action(self, words):
        from window_control import private_request

        try:
            private_request(self.session, words, timeout=15)
        except TimeoutError as exc:
            raise SessionError("Private game session did not respond") from exc
        except (RuntimeError, argparse.ArgumentTypeError) as exc:
            if words[0] == "start-hold" and str(exc).startswith("Expected: "):
                raise SessionError("This game window was started before go-to could check while walking. "
                                   "Restart it: fields_of_mistria.control quit, then start") from exc
            raise SessionError(str(exc)) from exc

    def frame(self):
        self.screenshot.unlink(missing_ok=True)
        self.action(("screenshot", str(self.screenshot)))
        return image_rgb(self.screenshot)


class ClockGuard:
    """Wrap a private game, checking a fresh game clock before optional work."""

    def __init__(self, game, reader, cutoff, *, now):
        self.game, self.reader, self.cutoff, self.now = game, reader, cutoff, now
        self.session = game.session
        self.minute = self.seen_at = None
        self.last_frame = None
        self.active = True

    def observe(self, frame):
        self.last_frame = frame
        if self.active and (value := self.reader.read(frame)) is not None:
            self.minute, self.seen_at = value, self.now()
        return frame

    def frame(self):
        return self.observe(self.game.frame())

    def action(self, words):
        if self.active:
            if self.seen_at is None or self.now() - self.seen_at > 15:
                raise RouteError("HUD clock unavailable; stopped before another work input")
            # Leave one HUD tick of slack for a movement or dialogue input.
            if self.minute + 10 >= self.cutoff:
                raise WorkCutoff(f"HUD clock {clock_label(self.minute)}: return-to-bed cutoff {clock_label(self.cutoff)}")
        return self.game.action(words)


def game_pid(session):
    from window_control import private_request

    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        raise RouteError("Managed pausing requires Linux pidfd support")
    try:
        status = private_request(session, ("status",), timeout=5)
    except RuntimeError as exc:
        raise RouteError(str(exc)) from exc
    match = re.fullmatch(r"Running on :\d+(?:\.\d+)? \(\d+x\d+\), app PID ([1-9]\d*)", status)
    if match is None:
        raise RouteError("Could not verify the private session's process")
    return int(match[1])


@contextmanager
def game_process(session):
    """Yield a handle to the private game process, after checking that it is the game."""
    pid = game_pid(session)
    # The handle pins the original process even if its numeric PID is reused.
    fd = os.pidfd_open(pid)
    try:
        if Path(f"/proc/{pid}/exe").readlink().name != "FieldsOfMistria":
            raise RouteError("Private session is not running FieldsOfMistria; no signals sent")
        yield fd
    finally:
        os.close(fd)


def pause_game(session):
    with game_process(session) as fd:
        signal.pidfd_send_signal(fd, signal.SIGSTOP)


def unpause_game(session):
    with game_process(session) as fd:
        signal.pidfd_send_signal(fd, signal.SIGCONT)


def game_paused(session):
    stat = Path(f"/proc/{game_pid(session)}/stat").read_text(encoding="utf-8")
    return stat.rpartition(")")[2].split()[0] == "T"


def open_files(pid):
    return Path(f"/proc/{pid}/fd")


def game_log(session):
    """The log file that this session's game has open, so it can't be an older game's."""
    for entry in open_files(game_pid(session)).iterdir():
        try:
            path = entry.readlink()
        except FileNotFoundError:
            continue  # The game closed this file meanwhile.
        if path.parts[-2:] == ("FieldsOfMistria", "log.txt"):
            return path
    raise RouteError("The private game has no log.txt open")


@contextmanager
def managed_pause(session):
    """Resume only the private game process, then pause it when the run stops."""
    with game_process(session) as fd:
        signal.pidfd_send_signal(fd, signal.SIGCONT)
        try:
            yield
        finally:
            try:
                signal.pidfd_send_signal(fd, signal.SIGSTOP)
            except ProcessLookupError:
                pass  # The game already exited.
            else:
                print("Private game paused.", flush=True)
