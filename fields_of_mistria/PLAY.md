# Screenshot-driven play

`python -m fields_of_mistria.play` runs short routes on a detached
[`window_control.py` private Linux session](LINUX_SETUP.md). Pillow compares
cropped screenshots locally; no screenshots are sent to a model by the runner.
It prints one line per verified step and can save a small crop if a check
fails. It reuses the previous verified screenshot when it also matches the
next step, and talks directly to the private controller without launching
a helper process for each frame or input. Use the same Python environment
as `window_control.py`.

| Step | What the runner checks and does |
| --- | --- |
| `dialogue` | Presses E while the calibrated **ready to advance** marker is visible. Checks again after each press; stops at the configured end marker, an unrecognized screen, or the press limit. A known reply menu can be the end marker; use a separate `choice` step to click it. |
| `choice` | Requires a cropped mark covering the intended reply, including the reply text. Clicks it once and checks for the expected follow-up. An unfamiliar menu is not answered. |
| `walk` | Checks the starting waypoint, holds one of WASD or the arrow keys for a calibrated duration, then checks that it reached the next waypoint. Use a few short legs around obstacles rather than one long input. It doesn't pathfind. |
| `key` | Checks a starting and resulting screen around a tool hotkey or interaction key. Useful for selecting the watering can, using a door, or advancing a known menu. |
| `water` | Requires a shared mark for the selected watering can and separate dry/wet marks that cover the click point. Uses a held click, then verifies the wet tile. Set `"hold": 0.46` if a short click is missed. Skips a tile if the wet state already matches. It never retries a click when it can't verify the result. |

## One command per chore

After a one-time calibration, ask for the whole chore instead of passing
individual actions or coordinates:

```sh
python -m fields_of_mistria.play go-out --execute
python -m fields_of_mistria.play water-all --execute
python -m fields_of_mistria.play go-to-farm --execute
python -m fields_of_mistria.play go-to-sleep --execute
```

Omit `--execute` to see the plan without sending input. The runner recognizes a
calibrated starting view, finds a chain of saved travel paths, and verifies
each arrival. `go-out` and `go-to-farm` do nothing if you're already at a
matching destination. `water-all` goes to the plot, selects the watering can
if needed, and skips configured tiles that are already wet. It does **not**
discover newly planted crops. `go-to-sleep` goes to bed, follows the
configured overnight prompts, and verifies that the private autosave
advanced exactly one day. Unrecognized locations or menus stop the command.
Use `--stop-frame stopped.png` to save a local screenshot if it stops.

### Set up the chore profile once

1. Copy [`chores.example.json`](chores.example.json) to
   `~/.config/fields_of_mistria/chores.json` (under `$XDG_CONFIG_HOME` if set),
   or pass `--profile /path/to/chores.json` on each command. The example's
   coordinates and times are illustrative; its PNGs are not bundled.
2. Capture your views and crop marks next to the profile using [the steps
   below](#calibrate-a-short-route). Use distinct views for the bedside,
   porch, plot, and farm entrance on both the town and farm sides. The
   `locations` names list marks for recognizable views; they aren't whole
   maps. Choose marks that don't change with the selected tool, the clock,
   or the crop being watered.
3. Define each directed travel leg in `paths`, then name its action sequence
   in `routes`. Add reverse legs separately. Make the final screen match
   the destination's location marks. For `water-all`, include a guarded
   watering step for each tile in reach; add short checked walks between
   groups when needed. For sleep, put the private `.sav` path in `autosave`
   (or pass `--save PATH`). If a story cutscene interrupts the night, include
   its dialogue and reply steps or finish it separately.
4. Dry-run from each supported spot, then test the routes on a separate
   save. A command can only start from a view you've calibrated. If it stops
   midway through a route, return to a known view before retrying.

## Walk to a point on the screen

For a one-off walk, no route file or saved reference crops are needed. This
command uses Pillow and NumPy (`python -m pip install Pillow numpy` in the
private controller's Python environment). Capture the current game view,
open the PNG at actual size, and pick the pixel where you want Rowan's feet
to end up. Use open ground and keep the game view unchanged between capture
and launch.

```sh
python -m fields_of_mistria.play capture current.png
python -m fields_of_mistria.play walk-to 820 460                       # preview, no input
python -m fields_of_mistria.play walk-to 820 460 --execute --stop-frame stopped.png
```

Replace `820 460` with your destination's native screenshot coordinates,
measured from the top-left. The walker finds a distinctive crop around that
point, then presses one movement key at a time and measures how the crop
shifts. It slows down as it gets closer and prints one result. If it picks a
poor reference, add `--landmark 850 409` (e.g. a distinctive rock next to
the destination). It will track that rock without trying to walk onto it.
Add `--player X Y` if Rowan's feet are not at the center of the viewport;
use it only if those feet stay at that on-screen position while walking.
`--patch` controls crop size, and `--tolerance` controls how close is close
enough along each axis.

This is camera-relative steering, not map-wide pathfinding: it works in an
open, scrolling area. It stops if the landmark disappears, movement isn't
verified, or the camera stops scrolling (for instance at a map edge). To go
around a fence or take a doorway, use a clear intermediate point or a
calibrated route. Don't provide other input while it's walking.

## Calibrate a short route

[`play.example.json`](play.example.json) illustrates the format; its coordinates
are placeholders and the referenced PNGs aren't bundled. A reasonable first
route is one approach to the starter plot and one watering action. Test on a
separate save before using a route unattended. A private display alone does not
isolate saves; the Linux launch guide sets `XDG_DATA_HOME` for that purpose.

1. Keep resolution, zoom, UI scale and keybinds fixed. Launch a **new** private
   session with the updated `window_control.py` if your current session was
   launched before `mousehold` was added. Save the game before closing an old
   session. Do not give input yourself while a route is running.
2. Copy the example into a separate directory. Set `size` to the native
   screenshot dimensions printed by `capture`:

   ```sh
   mkdir -p captures/mistria
   cp -n fields_of_mistria/play.example.json captures/mistria/route.json
   python -m fields_of_mistria.play capture captures/mistria/dry.png
   python -m fields_of_mistria.play crop captures/mistria/dry.png \
     captures/mistria/dry-turnip.png 651 425 20 20
   ```

   Replace the sample rectangle with the real tile's coordinates. Paste the
   printed `[x, y, "file.png"]` into the corresponding `marks` entry. Capture
   the wet tile **at the same camera position** after watering it, and crop it
   at the same coordinates. Include the tile interior, not the temporary mouse
   outline or splash. Crop the selected tool slot (including its highlight),
   and for walking crop landmarks like a fence corner or porch at the exact
   screen position of each waypoint. Avoid moving sprites, the clock, and
   shadows. For dialogue, crop a stable advance prompt, not the changing text;
   use a separate, distinctive mark for the end screen.
3. Keep only the routes and marks you've captured. Every step lists `before`
   and `after` marks; **all** marks in a set must match, and the two sets must
   be distinguishable. Dry-run the first screen and then try the route:

   ```sh
   python -m fields_of_mistria.play run captures/mistria/route.json water-starters
   python -m fields_of_mistria.play run captures/mistria/route.json water-starters \
     --execute --stop-frame captures/mistria/stopped.png
   ```

   Add `--session NAME` for a private session other than `mistria`. `--timeout`
   controls how long each check waits for the expected screen. If a route stops,
   inspect the screenshot and move to the expected starting point before
   trying again. Avoid restarting an entire route after it has already moved
   the character; use a shorter route starting where you are instead.

## Ending a day

Make the overnight **Next Day** button the last input in your route. With
`--next-day-save /path/to/game-autosave.sav`, the runner reads that exact save
before the route and waits for its date to advance one day after the final
screen check. It sends no extra input while waiting. Specify the autosave
for the private session, not a different character's file. For a smaller
failure artifact, combine `--stop-frame stopped.png --stop-crop X Y W H`
using native screenshot coordinates (for example, crop only the dialogue
area when testing a cutscene). Omit both flags for text-only output.

## What Days 1 and 2 taught us

- A short key tap or click sometimes didn't register. Held E (`0.24 s`) worked
  for dialogue. Hover before watering, and use a longer hold if the shorter
  one is missed; `0.46 s` worked reliably in the Day 2 session.
- The dialogue helper recognized the blue box at the same screen coordinates
  and paused between presses. A black transition, different UI, or a choice
  needs its own mark. Caldarus’s dream had multiple reply menus with
  different positions; give each menu its own `choice` step and crop.
- Movement shifted the camera, so old crop coordinates could point at entirely
  different tiles. Walking and watering use independent before/after marks at
  each camera position. An unexpected camera shift stops the route.

For flour buying, baking, and shipping, see the separate [bakery runner](BAKERY.md).
