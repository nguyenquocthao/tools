# Run Fields of Mistria in a private Linux window

**Working fix:** Launch the native Linux executable in Xephyr through
`window_control.py`, with `SDL_VIDEO_FORCE_EGL=1` and
`LIBGL_ALWAYS_SOFTWARE=1`. This was verified with **Fields of Mistria v1.0.9**
installed through **Flatpak Steam on Ubuntu 26.04.1 LTS**. The visible private
window rendered the title screen and accepted clicks and keys without a GNOME
remote-interaction prompt. This guide is for the **native Linux build**, not
for running the Windows executable under Proton.

## Set up and launch

1. Install the game's native Linux build through Steam. If you use another
   Steam library, open **Properties → Installed Files → Browse** in Steam
   to locate the game folder. Look for `FieldsOfMistria` (no `.exe`) and
   `libSDL3.so`.
2. Follow the [private X11 prerequisites](../../README.md#launch-a-new-app-on-a-separate-x11-display)
   for Xephyr, X11 tools, and the Python environment. Use a graphical session
   with X11 or XWayland for `--show`. Run the commands below from the repository
   root; substitute your Python environment if it isn't `.venv`.
3. Launch the game. Adjust `game_dir` if your installation is elsewhere:

   ```sh
   game_dir="$HOME/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/common/Fields of Mistria"
   data_dir="$HOME/.local/share/mistria-private"
   mkdir -p "$data_dir"
   .venv/bin/python window_control.py private --show --detach --size 1280x800 \
     --timeout 30 --session mistria --cwd "$game_dir" -- \
     env SDL_VIDEO_FORCE_EGL=1 LIBGL_ALWAYS_SOFTWARE=1 LD_LIBRARY_PATH="$game_dir" \
     XDG_DATA_HOME="$data_dir" SteamAppId=2142790 SteamGameId=2142790 \
     "$game_dir/FieldsOfMistria"
   ```

   `--cwd` starts the game in its install folder so it can find its assets;
   `LD_LIBRARY_PATH` points it at the bundled libraries. [SDL's EGL hint][sdl-egl]
   changes how it creates the OpenGL context; `LIBGL_ALWAYS_SOFTWARE=1`
   selects Mesa software rendering. Both were set in the working test:
   software rendering alone did not fix the crash. These settings apply
   only to this launch, not to your desktop or Steam configuration.

## Verify it and find your saves

```sh
.venv/bin/python window_control.py attach --session mistria status
.venv/bin/python window_control.py attach --session mistria screenshot mistria-title.png
```

`status` means the session is running, not that the game has reached the menu.
The window can be black while loading; wait for the logos and title screen.
For a harmless input test, take a fresh screenshot, click **Settings** using
`attach --session mistria click X Y` with coordinates from that screenshot,
then use `attach --session mistria key Escape` to return. The setup was tested
through that menu only; it did not create a save or test gameplay.

The game writes its private saves under
`$HOME/.local/share/mistria-private/FieldsOfMistria/saves`. Reuse the same
`data_dir` on later launches. To watch this location with the tracker once the
game creates a save, pass the directory explicitly:

```sh
python3 -m fields_of_mistria "$HOME/.local/share/mistria-private/FieldsOfMistria/saves"
```

This direct launch did not initialize Steam integration in the test. Do not
rely on Steam Cloud to sync these saves. Use the game's normal save flow
before exiting; `attach --session mistria quit` ends the private session,
not an in-game save command.

## What we tried and what happened

| Attempt | Result |
| --- | --- |
| Steam launch on the normal GNOME desktop | The game launched there, but controlling that window requires GNOME approval. An existing Steam client can open the game on its own desktop instead of the private display. |
| Simple X11 test window in Xephyr | The test window appeared and could be controlled. This ruled out a general problem opening or controlling a private window. |
| Native game in Xephyr with SDL's default OpenGL backend (GLX) | The game exited before the title screen with `That operation is not supported`. A debugger trace showed the error at `SDL_GL_CreateContext`, after SDL's window creation call. `glxinfo -B` could report OpenGL 4.6 with Mesa llvmpipe, but that did not mean SDL could create the specific context the game requested (OpenGL 4.1 core). |
| Off-screen Xvfb with `LIBGL_ALWAYS_SOFTWARE=1` | Same SDL error. A different X server plus software rendering was not enough. |
| Gamescope | Reported missing graphics support on the test machine; it did not get the game to the title screen. |
| Nested Weston/Wayland, then Weston with Xwayland | The tested native launch still used X11; the Xwayland route also hit the SDL context error. |
| **Visible Xephyr with EGL and Mesa software rendering** | **Worked.** The log showed Mesa llvmpipe, the title screen rendered, and a scripted click opened Settings. Escape returned to the title screen. |

## If it still doesn't start

- **No private window even for a simple app:** Run the `xmessage` test in the
  [private X11 prerequisites](../../README.md#launch-a-new-app-on-a-separate-x11-display)
  before debugging the game. Check that Xephyr is installed and that the
  host session provides X11 or XWayland.
- **The game window starts black:** Check `status` and wait for the title
  screen. An immediate process exit is different from a black window that
  is still loading.
- **The session exits:** Read the detached launch log, normally at
  `"${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/window-control/mistria.log"`.
  If it shows `That operation is not supported`, check that
  `SDL_VIDEO_FORCE_EGL=1` is being passed to the **game process**. If it
  reports missing libraries or assets, check `game_dir`, `--cwd`, and
  `LD_LIBRARY_PATH`. The Steam API initialization warning and the missing
  `assets_modded.zip` message were also present in the successful launch;
  those messages alone did not prevent the title screen from loading.

Once the title screen works, calibrate the [play runner](PLAY.md) for dialogue,
walking, and watering, or the [bakery runner](BAKERY.md#calibrate-the-controls)
for the flour-to-bread route.

[sdl-egl]: https://wiki.libsdl.org/SDL3/SDL_HINT_VIDEO_FORCE_EGL
