# Code map

Read-only save tracking, plus guarded automation for a private game window.
Imports only point down this list, and `tests/test_code_map.py` enforces that:

```
__main__  bakery  control                      commands
game_data  build_catalog
play/                                          the only code that sends input
saves/            vision/                      read saves / read screenshots
steam                                          find the install, open assets.zip
checks                                         errors, value checks, polling
command_log                                    record each command that is run
```

The tracker, `saves/`, and `game_data` use only the standard library. Pillow and
NumPy are imported inside the functions that need them, so keep it that way.

## Commands

Run each with `python3 -m`.

| Command | Starts in | Then |
|---|---|---|
| `fields_of_mistria` | `__main__.py` | `saves/files.py` → `saves/tracker.py` |
| `fields_of_mistria.game_data` | `game_data.py` | `steam.py`; `saves/files.py` for `save` |
| `fields_of_mistria.bakery` | `bakery.py` | `play/session.py`, `vision/frames.py` |
| `fields_of_mistria.control …` | `control.py` | `start.sh` for `start`; `play/session.py` |
| `fields_of_mistria.build_catalog` | `build_catalog.py` | writes `saves/catalog.json` |
| `fields_of_mistria.play …` | `play/cli.py` | one handler per command, below |

`start.sh` holds the launch settings, and also runs directly.

| `play` command | Handler runs | Sends input? |
|---|---|---|
| `check-mail` | `saves/mail.py` `check_mail` | no, and doesn't connect |
| `where` | `play/where.py` `where`, then `status` | no, reads the game's log and one screenshot |
| `go-to` | `play/travel.py` `go_to` | yes, unless `--dry-run` |
| `capture`, `crop` | `vision/frames.py` | no |
| `scan-water`, `scan-targets` | `vision/soil.py`, `vision/debris.py` `report` | no |
| `plan-day5` | `play/day5.py` `morning`, then `report` | no |
| `run` | `play/player.py` `Player` | yes, unless `--dry-run` |
| `walk-to` | `play/walker.py` `Walker` | yes, unless `--dry-run` |
| `manual-save` | `play/manual_save.py` `ManualSave` | yes, unless `--dry-run` |
| `water-all` and other chores | `play/chores.py` `ChorePlayer`; `play/errands.py` for `water-all` if the profile has a `farm` section but not that chore | yes, unless `--dry-run` |
| `watch-run`, `play-day` | `play/watch.py` `WatchRun` | yes, unless `--dry-run` |

## Modules

| Module | Holds |
|---|---|
| `checks.py` | `MistriaError` and its subclasses; `natural`, `sequence`, `seconds`; `polls`, the one timeout loop |
| `command_log.py` | `log_command`: adds the command line to `commands.log`; every `__main__` block calls it first |
| `steam.py` | `steam_roots`, `archive_path`; `open_assets` (one shared handle), `read_sprite` |
| **`saves/`** | |
| `saves/decode.py` | `decode_save`: the save container format, with size limits |
| `saves/files.py` | `SaveFile` (a path plus its signature), `newest_save`, `existing_save` for an explicit path |
| `saves/days.py` | `save_date`, `day_number`, `saved_weather`, `require_autosave`, `wait_for_next_date` |
| `saves/tracker.py` | `Catalog`, `progress`: checklist mappings over `saves/catalog.json` |
| `saves/crops.py` | `crop_centers`: map positions of the saved crops |
| `saves/mail.py` | `check_mail` |
| **`vision/`** | |
| `vision/frames.py` | `Guard` (a crop that must match), `shows`, `check_size`, `load_mark`, `crop_frame`, `write_png` |
| `vision/clock.py` | `FarmClock` reads the HUD time; `parse_cutoff`, `clock_label` |
| `vision/camera.py` | `camera_shift`: how far the farm scrolled between two frames, in game pixels; `place_shift`: the same from a place's saved view, also in storm light |
| `vision/hud.py` | `prompt_shown`, `tool_selected`, `new_item_card` |
| `vision/status.py` | `StatusReader` reads the HUD's calendar, tesserae, and essence; `vitals` reads the health and stamina bars |
| `vision/landmark.py` | `Landmark` tracks a patch between frames; `SearchArea` is shared by same-size patches |
| `vision/rooms.py` | `Room`: draws an outdoor room or the farmhouse from the game's layout files, finds a frame on it, lists its exits and walls |
| `vision/soil.py` | Finds tilled soil anywhere in a frame; `Tile`, `write_overlay`; `daylight` and `soil_state` read one known tile |
| `vision/debris.py` | Matches installed sprites: `load_templates`, `matches`, `detect_targets` |
| **`play/`** | |
| `play/cli.py` | Arguments, one handler per command, stop frames |
| `play/session.py` | `PrivateGame` (all input and screenshots), `add_dry_run`, `use_game_python`, `game_log`, `pause_game`, `unpause_game`, `managed_pause`, `ClockGuard`, `WorkCutoff` |
| `play/routes.py` | `RouteProfile`, `Route`, `parse_step`, `Action`, `Popup`; default profile paths |
| `play/player.py` | `ScreenPlayer` (checked frames, last frame), `Player` (one route) |
| `play/walker.py` | `Walker` steers to a point by measured movement; `Motion` |
| `play/watering.py` | `WaterScan` (calibrated grid), `GridWaterer` |
| `play/chores.py` | `CHORES`, `ChoreProfile` (locations, paths, task rules), `ChorePlayer` |
| `play/farming.py` | `Farm`, `FarmRoute` (profile entries), `FarmPlayer`: walks and works by map position |
| `play/errands.py` | `water_all` by map position, from the house or near it; `crops_to_water` |
| `play/paths.py` | `blocked_tiles` from the layout and the save; `find_path` through the open ones |
| `play/travel.py` | `go_to` and `Traveler`: walks from one location to another, room by room, checking the position while walking; `Rooms` draws the next room in another process |
| `play/where.py` | `where`: the last location in the game's log; `status`: that and the HUD, as text |
| `play/day_plan.py` | `DayPlan`: one entry of a profile's `day_plans` |
| `play/watch.py` | `WatchRun`: chained chores, day and rain checks, clock limit, return to bed |
| `play/journal.py` | `JournalVision`: finds the book and Rowan, and approaches from below |
| `play/manual_save.py` | `ManualSave`: one confirmed Journal save, then checks the new file |
| `play/day5.py` | Spring 5 cleanup ranking |

## How one input is sent

1. `WatchRun` picks a step, and `ChorePlayer` picks the travel routes to it.
2. `Player.wait` polls `ScreenPlayer.frames` until the action's `before` marks match.
3. `PrivateGame.action` sends it once. During timed work, `ClockGuard` checks the HUD time first.
4. `Player.wait` requires the `after` marks. A miss raises `RouteError`, and nothing is retried.

`Walker` and `GridWaterer` follow the same pattern with landmarks and soil colors.

`FarmPlayer` runs `farm:NAME` steps. A saved view of a place gives Rowan's map
position, and `camera_shift` updates it after every input, so its routes need no
marks along the way. One player lasts the whole day. `WatchRun` uses its trail
to walk back at the cutoff.

## Safety rules, and where they live

| Rule | Code |
|---|---|
| With `--dry-run`, nothing is sent | each player's `play`; `Walker.walk`; `GridWaterer.run` |
| Every input is checked before and after, and never retried | `Player.wait`, `Walker.steer`, `GridWaterer.run`, `FarmPlayer` |
| Only a farm tool swing repeats, a set number of times, because a miss costs nothing | `FarmPlayer.clear`, `FarmPlayer.water` |
| E and the first step through a door are one input, because the door swings shut | `FarmPlayer.cross` |
| A route step needs distinguishing marks, and clicks need one on the target | `routes.parse_step` |
| Each chore may send only the kinds of input it needs | `ChoreProfile.check_task` |
| Work stops before the cutoff, and only the return to bed runs | `ClockGuard.action`, `WatchRun.run_steps`, `FarmPlayer.retrace` |
| A day must be the expected one, with a route to bed from every location | `WatchRun.check_day`, `check_return` |
| Only the verified game process is paused or resumed | `session.game_process` |
| A managed run pauses the game again on any exit | `session.managed_pause` |
| Continue is clicked once, and only on the title screen | `control.load_day` |
| Leaving a day sends each menu input at most once, on its own screen | `control.leave_day` |
| Sleep counts only when the next day's autosave says so | `days.wait_for_next_date` |
| Saves are never written, and screenshots never overwrite a file | `saves/`, `frames.write_png` |

`WorkCutoff` is a `RouteError`, while a lost landmark is a `WalkError`. Keep them
separate: walking code catches `WalkError` to recheck a frame, and must not
swallow a cutoff.

## Where to change things

| To change | Edit |
|---|---|
| A route step kind or its limits | `play/routes.py` `parse_step` |
| A location for `go-to` | its layout file in `LAYOUTS`, `vision/rooms.py`, if it is outdoors and joined by walk-through exits |
| A farm step kind | `FIELDS`, `FarmRoute.parse`, and `FarmPlayer.play` in `play/farming.py` |
| A chore | `CHORES` and `ChoreProfile.check_task` in `play/chores.py` |
| A `play` command or option | a handler plus `build_parser` in `play/cli.py` |
| Screenshot match tolerance | `Guard.matches` in `vision/frames.py` |
| Debris kinds or seasons | `SPRITES` in `vision/debris.py` |
| Soil colors for `scan-water` | `SOIL` in `vision/soil.py` |
| Saved fields the tracker reads | `progress` in `saves/tracker.py` |

## Files outside the code

- `~/.config/fields_of_mistria/chores.json` and `journal.json`: calibrated
  profiles, each with its PNG marks beside it. Formats: `examples/`.
- `docs/`: [play guide](docs/PLAY.md), [bakery](docs/BAKERY.md),
  [private Linux session](docs/LINUX_SETUP.md), [mechanics](docs/MECHANICS.md),
  and notes for [day 4](docs/DAY4.md), [day 5](docs/DAY5.md), and
  [day 6](docs/DAY6.md).
- `commands.log`: every command run, with its time. Git ignores it through `*.log`.
- `window_control.py` in the repository root provides `private_request`.

## Tests

From the repository root:

```sh
python -m unittest discover -s fields_of_mistria/tests -t .
```

Tests use synthetic frames and saves, and never connect to a game. Without
Pillow and NumPy, the screenshot tests are skipped. Use the environment that runs
`window_control.py` for full coverage. Most test files are named after their
module; `test_chores.py` also covers `watch.py` and `day_plan.py`, and `test_errands.py` covers
`saves/crops.py`.
