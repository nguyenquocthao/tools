# Window Control

A Linux command-line tool to take a screenshot or record a selected window, record one application's audio, or send a keyboard or mouse action. You can also launch a new X11 app on a separate display and control it without moving your desktop pointer.

## Capture a window on GNOME

Run these commands from your GNOME desktop session. On Ubuntu/Debian, install the screenshot dependencies:

```sh
sudo apt install xdg-desktop-portal-gnome python3-jeepney gstreamer1.0-tools gstreamer1.0-pipewire
/usr/bin/python3 window_control.py screenshot window.png
```

Choose the window in GNOME's sharing dialog. Use `--monitor` to capture a monitor or `--reset` to pick again. The script doesn't overwrite existing capture files. A minimized window may be blank or stale. Pillow (`python3-pil`) is optional for trimming transparent screenshot margins.

For video and audio, also install:

```sh
sudo apt install python3-gi gir1.2-gstreamer-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good pipewire-bin
```

```sh
/usr/bin/python3 window_control.py video window.webm --seconds 10
/usr/bin/python3 window_control.py list-audio
/usr/bin/python3 window_control.py audio app.wav --audio-stream 42 --seconds 10
/usr/bin/python3 window_control.py video-audio window-with-audio.webm --audio-stream 42 --seconds 10
```

Replace `42` with the current playback stream ID from `list-audio`. Start playback first. In an interactive terminal you can also omit `--audio-stream` and pick a stream when prompted. Audio selection is separate from window selection: verify the stream label before recording. The tool records one playback stream, not your microphone or the full desktop mix. Press Ctrl+C to stop recording early and save the file. Capture and input support depend on the desktop portal version.

### Send input on GNOME

```sh
/usr/bin/python3 window_control.py input --once key Return
/usr/bin/python3 window_control.py input --once click left
```

For repeated input, omit `--once` and allow remote interaction and remembering the selection in GNOME's dialog. `input --reset` requests a new selection. Keyboard input uses `libxkbcommon0`.

**GNOME does not restrict input to the selected window.** Keys go to the focused window; clicks and scrolls go to the pointer location. Each command gives you five seconds to set focus or position the pointer; change this with `input --delay N`. Only share and control windows you intend to use.

## Launch a new app on a separate X11 display

Install the packages and create a Python environment:

```sh
sudo apt install python3-venv python3-jeepney python3-pil xauth x11-utils xserver-xephyr
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install PyAutoGUI
```

Use `--show` for a visible Xephyr window (requires X11 or XWayland). For example, `xmessage` is included in `x11-utils`:

```sh
.venv/bin/python window_control.py private --show -- xmessage -geometry 320x160 'Hello from private X11'
```

At the prompt, enter `screenshot FILE`, `click X Y`, `move X Y`, `key KEY`, `wait N`, or `quit`. Take a fresh screenshot before choosing click coordinates. Omit `--show` and install `xvfb` for off-screen use. Off-screen mode defaults to 1280×800; `--size WIDTHxHEIGHT` sets a fixed size in either mode. A batch can use repeated `--action 'COMMAND'` flags before `--`.

To keep the app running across commands:

```sh
.venv/bin/python window_control.py private --show --detach --session demo -- xmessage -geometry 320x160 'Hello'
.venv/bin/python window_control.py attach --session demo status
.venv/bin/python window_control.py attach --session demo screenshot private.png
.venv/bin/python window_control.py attach --session demo quit
```

This mode launches a new X11 app; it does not attach to an existing Wayland window. It isolates the display, not the app's files, network, or sound. Private display mode does not record audio or video.

Run `python3 window_control.py --help` or add `--help` after a subcommand for more options. Review screenshots, recordings, and logs before sharing them; they can contain private information.

## License

[MIT](LICENSE)
