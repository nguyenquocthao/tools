# Fields of Mistria save tracker

A read-only Python CLI based on [HozBlic's Fields of Mistria Progress Tracker](https://mistria.app/).
It reads progress directly from a local game save, so there is nothing to upload or mark by hand.
Requires Python 3.10+ and no third-party packages. It works offline and never writes to saves.

From the repository root:

```sh
python3 -m fields_of_mistria                      # auto-detect and watch
python3 -m fields_of_mistria /path/to/saves       # watch the newest .sav in this folder
python3 -m fields_of_mistria /path/to/auto.sav     # follow one save slot
python3 -m fields_of_mistria --once --category museum --missing
```

Use `py -3` instead of `python3` on Windows. Automatic discovery checks
`%LOCALAPPDATA%\FieldsOfMistria\saves` on Windows and the default Steam/Proton
locations (including Steam Deck and Flatpak) for Steam app `2142790`. If your
Steam library is on a different drive, pass the full saves directory or a `.sav`
file explicitly. Under Proton, the directory is inside
`steamapps/compatdata/2142790/pfx/drive_c/users/steamuser/AppData/Local/FieldsOfMistria/saves`.

The watcher checks every two seconds (`--interval` to change it), and prints
another report only when the selected file changes. When watching a directory,
it follows whichever `.sav` was modified most recently (including nested folders).
To avoid switching farms, pass the autosave file for the farm you want. Progress
updates when the game **saves**, not while you are between saves. If a file is
still being written, the watcher keeps the previous report and retries. Use
Ctrl+C to stop it.

The checklists cover liked/loved gifts, museum donations, almanac entries, animal
unlocks, recipe scrolls, character customization, perks, and date photos. Counts
use distinct checklist IDs and include late-game content. `--missing` can show
spoilers; pair it with `--category` for a shorter list. `--json` emits one JSON
object per update. An unavailable field appears as `not recorded` (JSON `null`),
not as zero. The port does not include the farm planner, manual overrides, or
Wrapped charts.

## Screenshot-driven play

See the [play automation guide](docs/PLAY.md) for [one-command chores](docs/PLAY.md#one-command-per-chore),
[walk-to-point navigation](docs/PLAY.md#walk-to-a-point-on-the-screen), and
calibrated routes for dialogue, walking, and watering.

## Look up installed game data

`game_data` searches the local `assets.zip` in place, without extracting assets,
starting the game, or writing to saves. Run these from the repository root:

```sh
python3 -m fields_of_mistria.game_data files weather
python3 -m fields_of_mistria.game_data search generate_forecast --in 'gml/*'
python3 -m fields_of_mistria.game_data show Weather.gml --lines 819:864
python3 -m fields_of_mistria.game_data toml weather.toml seasonal_counts spring inclement
python3 -m fields_of_mistria.game_data save /path/to/auto.sav gamedata weather forecast
```

Steam and Flatpak default install locations are detected automatically. For a
custom library, add `--archive '/path/to/Fields of Mistria'` before the subcommand
(or pass the path to `assets.zip`). Searches are case-insensitive and literal
unless you pass `--regex`. By default, searches cover scripts, tuning data,
and localization; use a quoted path glob such as `--in 't2/*'` to include
dialogue. Output defaults to 30 matches; narrow `--in` or raise `--limit` as
needed. `show` accepts a unique filename or the full member path from `files`.

`toml` (Python 3.11+) and `save` print JSON for the selected value. Give each
nested key or zero-based array index as a separate argument. `save` requires an
explicit `.sav` path and doesn't need an installed copy of the game.

## Weather, Essence, and stamina

See the [game mechanics notes](docs/MECHANICS.md) for seasonal rain generation,
Rowan's saved Spring forecast, and Essence yields by activity and stamina cost.

## Control the game window

After the [Linux setup](docs/LINUX_SETUP.md), run these from the repository root:

```sh
python -m fields_of_mistria.control start         # open the game; add --wait to wait for the main menu
python -m fields_of_mistria.control continue-day  # click Continue on the title screen
python -m fields_of_mistria.control main-menu     # go back to the main menu; this does not save
python -m fields_of_mistria.control pause         # freeze the game
python -m fields_of_mistria.control unpause
python -m fields_of_mistria.control quit          # close it; this does not save
```

If your Python lacks the needed packages, the command switches to
`~/.local/share/window-control/venv`, or to the Python in `MISTRIA_PYTHON`.
`continue-day` fails if the title screen is not showing yet, so use `start --wait`
before it in a script. Both need the
`title-continue` mark in your chores profile. `main-menu` also needs `hud-book`,
`menu-settings`, `menu-exit`, and `menu-return`.

`python -m fields_of_mistria.play where` prints Rowan's location, the day and time,
health, stamina, tesserae, and essence. It sends no input.

To move Rowan, use `play`, which switches Python in the same way. Add `--dry-run`
(or `-d`) to only show the plan:

```sh
python -m fields_of_mistria.play water-all        # water every dry crop
python -m fields_of_mistria.play go-to town       # walk to farm, player_home, or town
python -m fields_of_mistria.play go-to town -d    # only show the way
```

See [going to a location](docs/PLAY.md#go-to-a-location) and
[watering by map position](docs/PLAY.md#water-by-map-position).

## Purchased-flour bakery

See the [bakery scripts and setup](docs/BAKERY.md) for expected profit, saved wallet
and perk status, and a screenshot-guarded game automation runner for Linux.
For a visible private game window, follow the [Linux setup guide](docs/LINUX_SETUP.md).

## Attribution and maintenance

The Python save reader and checklist mappings were adapted from `js/save_file.js`
and `js/tracker.js` by [HozBlic and contributors](https://github.com/HozBlic/hozblic.github.io/tree/dd277bd23d9c68b01db93cfcb301e813e9069ab9).
The Python files in this directory are licensed under the [GNU AGPL v3](LICENSE).
`saves/catalog.json` is a reduced snapshot from that same revision (catalog game version
1.0.9): it retains checklist IDs, grouping, and names but drops HTML tooltips,
images, and other presentation data. Catalog sources are HozBlic, [NPC Studio](https://www.fieldsofmistria.com/),
and contributors to the [Fields of Mistria Wiki](https://fieldsofmistria.wiki.gg/).
Wiki-derived content is licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
No NPC Studio art, fonts, or other game assets are bundled.

Every `python -m fields_of_mistria…` command adds its time and command line to
`fields_of_mistria/commands.log`, which Git ignores. You can delete it at any time.

To change the code, start with the [code map](CODEMAP.md). Run
`python3 -m unittest fields_of_mistria.tests.test_tracker` to test the reader,
checklist mappings, and watcher with synthetic saves. To rebuild the catalog
from an extracted upstream checkout, run:

```sh
python3 -m fields_of_mistria.build_catalog /path/to/upstream UPSTREAM_COMMIT
```
