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
| `water` | Requires a shared mark for the selected watering can and separate dry/wet marks that cover the click point. Uses a held click, then verifies the wet tile. Defaults to a `0.46 s` hold; a profile can override `"hold"`. Skips a tile if the wet state already matches. It never retries a click when it can't verify the result. |

## One command per chore

After a one-time calibration, ask for the whole chore instead of passing
individual actions or coordinates:

```sh
python -m fields_of_mistria.play go-inside-house
python -m fields_of_mistria.play water-all
python -m fields_of_mistria.play go-to-farm
python -m fields_of_mistria.play go-to-sleep
```

These send input right away. Add `--dry-run` (or `-d`) to see the plan without
sending any. The older `--execute` (`-e`) still works, but isn't needed.

The runner recognizes a calibrated starting view, finds a chain of saved travel paths, and verifies
each arrival. `go-inside-house` and `go-to-farm` do nothing if
you're already at a matching destination. `go-inside-house` stops at the
first configured indoor destination, normally just inside the door; it
doesn't walk to bed. `water-all` goes to the plot, checks the watering can,
and skips wet tiles. It can use either a [screenshot scan](#scan-a-plot-for-dry-tiles)
or a fixed per-tile route. If Rowan starts outside, `go-to-sleep` first
follows the `go-inside-house` route when that chore is configured, then
continues to bed. It skips entry at a recognized indoor destination and
checks the autosave before sending any input. It follows the configured
overnight prompts and verifies that the private autosave
advanced exactly one day. The final guarded Next Day input is verified by
that save, not by the appearance of the morning screen. Unrecognized
locations or menus stop the command.
Use `--stop-frame stopped.png` to save a local screenshot if it stops.

### Find out where and how Rowan is

```sh
python -m fields_of_mistria.play where
```

```
location: farm
day:      Spring 7, Sunday
time:     12:20
health:   full
stamina:  100/100
tesserae: 170
essence:  10
```

It sends no input. The location is the last one in the running game's `log.txt`, under
the game's own name: `player_home`, `farm`, `town`, `inn`, `haydens_farm`, and so on.
During a cutscene, it gives the place being shown. On the main menu, the command stops
with an error.

The rest is read from one screenshot of the 1280×800 English HUD:

- Health and stamina come from the bars, which move one step per two points, so an odd
  number shows as the even one below it.
- Health is `full` when the game hides its bar, which it does at full health outside
  the mines.
- A value is `not shown` while a menu, dialogue, cutscene, or fade hides it.

### Go to a location

```sh
python -m fields_of_mistria.play go-to town
```

The location is `farm`, `player_home`, or `town`. Rowan can start anywhere in
one of those three, and stops just inside the new one: `go-to farm` from town
ends at the farm's north entrance, and from the house on the porch. The command
first prints the plan, such as `go-to town: player_home -> farm -> town`, then a
line for each location reached. With `--dry-run`, it only finds Rowan and
prints the plan.

Add `--verbose` (or `-v`) to also print the save the map comes from, the points
to walk through, each stretch and check, and anything that blocks the way. Those lines
start with the seconds so far and Rowan's position in game pixels. The last one
tells for how long no key was held, which is how long Rowan stood still.

Rowan walks without stopping, also from one location into the next, except while
a room opens behind the house door. At the front door the command presses E once
when the prompt shows. Each check takes one screenshot while they walk,
and allows for the camera, which trails them by up to 18 game pixels. This uses
`start-hold` in `window_control.py`, so restart a game window that was launched
before that action was added. A key is released after a second at most unless a
check extends it, so Rowan stops soon after the command does.

The way comes from the game's own maps plus the trees, rocks, fences, debris,
and farmhouse furniture in the newest save. Rowan tries another way when
something else is in it. The game's log confirms each new location. The command
needs the profile's `farm` section, and stops if a menu or dialogue covers the
view. It can't walk out of an upgraded farmhouse yet.

### Water by map position

If the profile has a `farm` section and no `water-all` chore of its own, that
command works by map position instead of calibrated marks. It starts in the
house, except behind the bed, or on the farm near the porch. It uses the `leave`
and `plot` farm routes, and `can_slot`, the watering can's hotkey (default 4).

`water-all` takes crop positions from the farm's newest save, so save at the
Journal after planting. It sends no input on a rainy day. `--plot` and
`--scan-overlay` need a calibrated `water-all` chore, and so does `water-all` as
a `watch-run` step.

### Make a manual save through the farmhouse Journal

Start indoors with the farmhouse Journal visible and nearby. The preview
(`--dry-run`) reports the Journal and Rowan positions from the current screenshot.
Run the same command without it once both positions are recognized:

```sh
python -m fields_of_mistria.play manual-save --dry-run
python -m fields_of_mistria.play manual-save
```

The command uses the existing `mistria` window (`--session` to select another
already-running window). It never launches a game or a test session. A real run
resumes once, finds the book, walks below it, and approaches facing up. The
Journal opens only when the north-facing pose and **Interact** prompt are both
verified. It clicks **Yes** only on the matching **Save Game** dialog, then pauses.
It checks for a new manual save for the same
farm and day, without changing the autosave. Pick that manual entry under
**Load Game** when you want to return to the checkpoint. A manual save records
where and when you opened the Journal; it does not rewind the day to dawn.

The default profile is `~/.config/fields_of_mistria/journal.json` (honors
`XDG_CONFIG_HOME`); use `--profile` to select another. Set `autosave` to the
existing `game-<id>-autosave.sav` path, or pass it with `--save`. In the
[route format](../examples/play.example.json), define `manual-save` as two actions: a
`key` action with `key: "e"` from the Journal/interaction marks to the Save
Game dialog marks, and a `choice` action with those same dialog marks before
and the Journal view after. Include separate marks for the dialog text and
its **Yes** button, with the click point inside the button mark. Use `--route`
only when explicitly selecting a fixed route instead of the screenshot approach.

For screenshot detection, add `journal_vision` to that profile. Its `prompt`
names an **Interact** mark, and `players` maps square head-crop marks (16–40 native
pixels) to `"north"` or `"other"`. Include a north-facing crop and crops for the
other visible directions of your farmer. The Journal itself is matched from
the installed sprite archive. This short indoor approach uses the native
1280×800 English HUD and doesn't pathfind around relocated furniture. If the
book or farmer isn't uniquely visible, an obstacle stops movement, or the
prompt doesn't match, the command stops without sending a save interaction.
Reuse archived screenshots for calibration; don't launch a test session for a
manual save.

### Run a scheduled day with the existing scripts

For a whole day, use `play-day` rather than direct window-control inputs.
Add a `day_plans` entry to your calibrated profile, keyed by the absolute
saved day (Spring 1 = 1). Each entry names the morning `start` location,
gives ordered `steps` ending in `go-to-sleep`, and may set `plot`,
`skip_rain_water` (outdoor crops only), or `work_until` (default `20:00`).
The [example profile](../examples/chores.example.json) shows the format, not a calibrated
route. Include `route:NAME` for each calibrated cutscene, including its
choices and the view where it leaves Rowan. Include the return travel and
house/bed routes in the same profile.

After passing out, Rowan wakes late behind a message. For such a day, set
`opens` to the time on the HUD (`"10:00"`) and `wake` to a one-step route
that closes the message. The next morning must still open at 06:00.

```sh
python -m fields_of_mistria.play play-day 6 --profile chores.json --save "$SAVE" --dry-run
python -m fields_of_mistria.play play-day 6 --profile chores.json --save "$SAVE" \
  --stop-frame stopped.png
```

The command reuses `watch-run`. It checks the day, all configured steps,
return paths, the configured starting location, and the native English
12-hour HUD at **06:00** (or `opens`) before resuming. It pauses only on failure or
completion, never between successful steps. At the end it verifies the
next-day autosave and waits for a recognizable dawn view before pausing.
A preflight preview does not prove the entire route will work. If a guard
fails or calibration is missing, stop and fix the profile on an isolated
save instead of switching to manual controls. The private Bramblebun
profile has one complete day, [Spring 6](DAY6.md). Use `--timeout 15`, because
the end-of-day page takes about 6 seconds to appear.

### Watch several chores without pausing between them

Once the routes are calibrated, run them in one process instead of freezing
and inspecting each movement batch separately:

```sh
python -m fields_of_mistria.play watch-run go-to-farm water-all go-to-sleep --profile chores.json --dry-run
python -m fields_of_mistria.play watch-run go-to-farm water-all go-to-sleep --profile chores.json \
  --manage-pause --stop-frame stopped.png
```

The preview validates the configured steps and checks the first starting
view only; it doesn't send input or resume a paused game. A live run reuses
the last verified frame between steps when it matches. It stops on the
first failed screen check and never automatically retries an input. With
`--manage-pause`, the runner resumes the private Fields of Mistria process
once and pauses it on completion or failure, not between steps. Without
that flag, the game should already be running and stays running afterward.
For a day-ending sequence, keep `go-to-sleep` last; the runner waits for the
next-day autosave before reporting success or pausing a successful run.
Use `--save` to override the profile's autosave or `--plot` to pick a plot.
For a morning run, `--expect-day N` verifies the autosave date before any
capture or input (Spring 1 is day 1). Pair it with `--skip-rain-water` to
omit `water-all` on a confirmed rainy forecast for that saved day. Use this
only for outdoor plots starting from that morning's private autosave; a
missing or unrecognized forecast leaves the watering chore in the plan.

Use `route:NAME` for a calibrated standalone route in the same profile. For
example, insert `open-mail route:close-mail` before sleeping only once both
routes are calibrated. An input mismatch still needs inspection before you
resume; don't restart the whole sequence from a partially completed state.

### Work around the farm by map position

Use `farm:NAME` steps for work spread over the farm, such as clearing trees
and rocks. They need the native 1280×800 display and a `farm` section in the
profile:

```json
"farm": {
  "places": {"porch": {"view": "porch.png", "at": [808, 311]},
             "house": {"view": "house.png", "at": [1000, 1000]}},
  "prompts": {"Use Door": "prompt-door"},
  "close_key": "close-key",
  "routes": {
    "clear": {"from": "porch", "steps": [
      {"walk": [796, 404]}, {"tool": 7}, {"clear": [776, 408], "hits": 3},
      {"walk": [808, 311]}]},
    "home": {"from": "porch", "steps": [
      {"cross": "w", "to": "house", "press": "Use Door"}, {"walk": [982, 892]}]}
  }
}
```

Positions are game pixels on the map. For a saved object, that is its save
coordinate times 8, plus 8 for the middle of a one-tile object or 24 for a tree
trunk. A place is a full screenshot plus Rowan's position in it. Indoors, any
numbers work as long as one house uses the same ones throughout.

| Step | What it does |
| --- | --- |
| `{"walk": [x, y]}` | Walks to within 9 pixels, the longer direction first |
| `{"face": "w"}` | Takes one short step, or turns if something is in the way |
| `{"tool": 7}` | Selects a toolbar slot and checks its border |
| `{"clear": [x, y], "hits": 3}` | Swings until the target is gone, with 3 spare swings |
| `{"water": [x, y]}` | Waters until the soil darkens, with 3 spare swings |
| `{"press": "Harvest"}` | Presses E once, if that prompt is on screen |
| `{"route": "read-mail"}` | Runs a marked route, for menus |
| `{"cross": "w", "to": "house"}` | Walks through a doorway; add `press` if it has a door |

- Stand on the tile beside or above a target, at least 16 pixels from its
  middle. Rowan's body hides anything closer or directly behind.
- A rock or branch takes 3 hits. A grown tree takes 5, then its stump 6. Give
  the tree its own step with `"watch": [x, y - 28]`, because from the side the
  trunk looks like the stump.
- Rowan walks over grass and crops, but green weeds, rocks, and trees block the way.
- `prompts` name marks cropped to the prompt's words. Only the white letters
  are compared, so the farm behind them doesn't matter.
- `close_key` is the ESC key drawn on the "New!" card, which is closed whenever
  it appears.
- In a `play-day` plan, each farm route starts at the place where the last one
  ended, and the last farm route goes home just before `go-to-sleep`. At the
  cutoff, Rowan walks back the way they came and that route still runs.

### Set up the chore profile once

1. Copy [`chores.example.json`](../examples/chores.example.json) to
   `~/.config/fields_of_mistria/chores.json` (under `$XDG_CONFIG_HOME` if set),
   or pass `--profile /path/to/chores.json` on each command. The example's
   coordinates and times are illustrative; its PNGs are not bundled.
2. Capture your views and crop marks next to the profile using [the steps
   below](#calibrate-a-short-route). Use distinct views for the bedside,
   inside of the door, porch, plot, and farm entrance on both the town and farm sides. The
   `locations` names list marks for recognizable views; they aren't whole
   maps. Choose marks that don't change with the selected tool, the clock,
   or the crop being watered.
3. Define each directed travel leg in `paths`, then name its action sequence
   in `routes`. Add reverse legs separately. Make the final screen match
   the destination's location marks. For a fixed `water-all` route, include
   a guarded watering step for each tile in reach; add short checked walks
   between groups when needed. For sleep from outside, configure a route
   to a `go-inside-house` destination and a route from there to the sleep
   waypoint. Put the private `.sav` path in `autosave` (or pass `--save PATH`). If a story cutscene interrupts the night, include
   its dialogue and reply steps or finish it separately.
4. Dry-run from each supported spot, then test the routes on a separate
   save. A command can only start from a view you've calibrated. If it stops
   midway through a route, return to a known view before retrying.

## Check and open mail

```sh
python -m fields_of_mistria.play check-mail --save /path/to/game-autosave.sav
python -m fields_of_mistria.play open-mail --dry-run  # preview
python -m fields_of_mistria.play open-mail            # go to the mailbox and open it
```

`check-mail` reports unread and total letters and lists the unread letter
IDs. If you omit `--save`, it uses `autosave` from the chores profile. It
reads the last saved state, not the live game, and never sends input.

`open-mail` uses a calibrated route to the farm mailbox. The example
profile presses E only when the configured mailbox interaction cue matches
and verifies the inbox screen. To open a specific letter too, append one
`choice` step to the `mail` route. Its `before` marks should include a
crop covering that letter's row and unread icon at the click point. Its
`after` marks should identify the opened letter. The command stops if
any configured screen doesn't match; it doesn't guess a row or claim
attachments. A mailbox waypoint and inbox screenshot crops aren't bundled.

## Guarded harvest, cutoffs, and overnight popups

For `harvest-crops`, configure one plot waypoint and a task route with walk
and `harvest` steps. Each harvest uses `at: [x,y]` for the tile (not a click),
distinct before/after crops covering that tile, and an independent **Harvest**
prompt in the before marks. The runner presses E once and verifies the tile
changed. A first-item card may need an optional `popup` on that step:
`{"before":["turnip-card","turnip-close"],"at":[640,545]}`. Calibrate the actual
coordinates and button; both marks must match before one click is allowed.
For a known watering set, use `cells: [[x,y], ...]` in place of `origin` and
`tiles`, plus `require_all: true` to refuse an unknown or non-crop cell.

Add `--work-until 20:00` to a managed `watch-run` with `--expect-day` and
`go-to-sleep` last. It requires the native 1280×800 English 12-hour HUD and a
calibrated route to bed from every configured waypoint. It stops work a HUD
tick early and switches to the guarded bed route. If the current location
can't be verified, it pauses without guessing. If no readable clock has
been seen for 15 wall-clock seconds, it stops instead of sending more work
input. This does not apply to external/raw controller commands.

`go-to-sleep` verifies normal sleep in the next autosave, not just the date.
For a Renown modal that appears after Next Day, set `overnight_popup` on the
chore with the same shape as the harvest popup. The runner dismisses it at
most once and never presses Next Day again. Use `require_empty_stamina: true`
if zero stamina at normal bedtime is part of the goal.

## Scan the whole screenshot for watering spots

```sh
python -m fields_of_mistria.play scan-water --overlay spots.png
python -m fields_of_mistria.play scan-water screenshot.png
```

`scan-water` captures the current game view or scans a saved screenshot. It
prints one `x,y` line for **every dry spot it recognizes**, in screenshot
pixels from the top-left. The optional overlay marks dry soil in orange and
wet soil in blue. No plot grid, waypoint, or chore profile is needed; it
never sends game input.

Use a native-resolution PNG and the same Pillow/NumPy environment as
`walk-to`. The default is 48 pixels per tile; use `--tile-size N` if one
ground tile is a different width in your screenshot. Recognition uses known
daylight soil colors and texture. Covered, clipped, or differently lit
soil can be missed. Check the overlay if a spot looks uncertain. For moving
and watering automatically, use the guarded plot route below instead.

## List visible farm cleanup targets

```sh
python -m fields_of_mistria.play scan-targets screenshot.png --overlay targets.png
python -m fields_of_mistria.play scan-targets --tool sword --json
```

`scan-targets` lists candidate **screen pixel** positions near the base of
small rocks (pickaxe), ordinary standing trees, branches and small stumps
(axe), and grass and weeds (sword). It uses the screenshot, not the save or
camera coordinates. Omit the screenshot to capture the current game view
without input. The overlay marks pickaxe targets blue, axe orange, and sword
yellow. Preview only: no tool swings or movement are sent.

Use an unresized **Spring daylight** frame, Python 3.11+, Pillow, and NumPy.
The installed game archive supplies the comparison sprites; use `--archive`
if the game isn't auto-detected. The default `--scale 3` corresponds to a
48-pixel farm tile. Change it if the capture has a different integer pixel
scale. Rain, shadows, partial cover, young saplings, and clipped sprites can
be missed. An empty list does not prove the area is clear, and a match does
not establish that the target is reachable. Check the overlay before using
any coordinates and rescan after moving the camera.

For Bramblebun’s Spring 5, [`plan-day5`](DAY5.md#plan-a-cleanup-pass-from-the-current-view)
turns the scan into an ordered cleanup preview with a live stamina budget.

## Scan a plot for dry tiles

Configure the grid **once per plot** instead of adding an action for every
plant. `water-all` can then travel to that plot from a recognized location,
scan the screenshot for dry tilled soil, and verify each watering from a
fresh frame. It can take short `walk-to` steps to get within range as long
as the landmark stays visible and it can verify movement. It reuses the
first and last verified walking frames rather than capturing them again. Wet and unclassified
cells aren't clicked. A cell hidden by Rowan may be picked up on a later
scan after moving. This recognizes soil appearance, not crop species.

```sh
python -m fields_of_mistria.play water-all --plot starter --scan-overlay preview.png --dry-run
python -m fields_of_mistria.play water-all --plot starter
```

A preview never moves Rowan. Stand at the plot waypoint to preview the
actual scan; from elsewhere the preview only prints the travel plan. The
optional overlay marks dry cells in orange, wet cells in blue, and
unclassified cells in yellow. The command reports how many remain
unclassified, which can include rocks, weeds, or obscured soil.

In your chores profile, replace the `water-all` entry with a named plot like
this. Keep the same `locations`, travel `paths` and screenshot `marks`.
The numbers below are examples: measure them on a screenshot from **that
plot waypoint**, in native pixels, at your game zoom and resolution.

```json
"water-all": {
  "default": "starter",
  "plots": {
    "starter": {
      "at": "plot",
      "scan": {
        "origin": [543, 294], "tiles": [5, 4], "spacing": [48, 48],
        "player": [640, 395], "landmark": [540, 252], "reach": 62,
        "sample": [-10, 5, 21, 8], "color_tolerance": 3,
        "colors": {
          "dry": [[187, 129, 81], [165, 114, 74], [137, 90, 62]],
          "wet": [[120, 78, 46], [88, 55, 36], [161, 111, 70]],
          "other": [[231, 186, 131]]
        },
        "key": 4, "can_mark": "selected-can", "other_tool_mark": "other-tool"
      }
    }
  }
}
```

`origin` is the center of the top-left cell. `tiles` is columns then rows.
`sample` is `[left_offset, top_offset, width, height]` relative to each
cell center; pick a patch of soil just below the plant. Use a color picker
on dry, wet and bare ground screenshots at the same zoom and lighting.
Add separate RGB samples for shadows if needed, but don't overlap classes.
If `other_tool_mark` is omitted, select the watering can before executing.
Use a stationary landmark away from the crops. For a plot near a camera
edge, add `"player_marker": [x, y]` on a stable detail of Rowan in that
starting frame and optionally `"player_patch": 24`, as with `walk-to`.
This tracks reach even when Rowan moves but the camera stays still. Without
it, reach assumes Rowan stays at the calibrated screen position. The grid
must be visible at the waypoint, and the scan does not find paths around
fences or guess at new lighting. Check the overlay before letting it click.

## Walk to a point on the screen

For a one-off walk, no route file or saved reference crops are needed. This
command uses Pillow and NumPy (`python -m pip install Pillow numpy` in the
private controller's Python environment). Capture the current game view,
open the PNG at actual size, and pick the pixel where you want Rowan's feet
to end up. Use open ground and keep the game view unchanged between capture
and launch.

```sh
python -m fields_of_mistria.play capture current.png
python -m fields_of_mistria.play walk-to 820 460 --dry-run  # preview, no input
python -m fields_of_mistria.play walk-to 820 460 --stop-frame stopped.png
```

Replace `820 460` with your destination's native screenshot coordinates,
measured from the top-left. The walker keeps the original frame in memory
and calculates the required `dx` and `dy` from Rowan's starting feet to the
selected point. `--start-frame start.png` also saves that exact reference
image to disk. After each short movement it matches scenery from the original
frame and uses the measured displacement to update how far is left. The
completion message gives the measured and remaining `dx` and `dy`.

By default it assumes the camera follows Rowan's feet at a fixed on-screen
position. Set the starting feet with `--player X Y` if they aren't at the
center. To also track Rowan on screen, select a distinctive detail **on
Rowan** in the same frame with `--player-marker X Y` (for example, a patch
of hair that remains visible). The walker then subtracts the background's
shift from the sprite's shift, so it can measure walking when the camera
stays still or pans only part of the way. If the patch changes with facing
or animation and it can no longer find it, the command stops instead of
guessing. `--player-patch` adjusts the size of the sprite crop.

Use `--landmark X Y` if the automatically selected scenery reference isn't
distinctive. For instance, track a rock beside your destination without
walking onto the rock. `--patch` controls the scenery crop size;
`--tolerance` controls how close is close enough along each axis.

This doesn't find paths around walls. It stops on missing or ambiguous
matches or when movement can't be verified. Use a clear intermediate point
or a calibrated route to go around a fence or through a doorway. Don't give
other input while it's walking.

## Calibrate a short route

[`play.example.json`](../examples/play.example.json) illustrates the format; its coordinates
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
   cp -n fields_of_mistria/examples/play.example.json captures/mistria/route.json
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
   python -m fields_of_mistria.play run captures/mistria/route.json water-starters --dry-run
   python -m fields_of_mistria.play run captures/mistria/route.json water-starters \
     --stop-frame captures/mistria/stopped.png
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

## What Days 1–3 taught us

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

- In the archived Day 3 frames, several watering attempts showed no
  dry-to-wet change. Check fresh soil and reach before approaching or clicking;
  after one click, wait for a verified wet tile rather than clicking again.
- The Day 3 overnight transition also showed why a morning screenshot is not
  enough: verify the date in the autosave after the final Next Day input.

For flour buying, baking, and shipping, see the separate [bakery runner](BAKERY.md).
