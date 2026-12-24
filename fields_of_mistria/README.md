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

See the [play automation guide](PLAY.md) for [one-command chores](PLAY.md#one-command-per-chore),
[walk-to-point navigation](PLAY.md#walk-to-a-point-on-the-screen), and
calibrated routes for dialogue, walking, and watering.

## Purchased-flour bakery

See the [bakery scripts and setup](BAKERY.md) for expected profit, saved wallet
and perk status, and a screenshot-guarded game automation runner for Linux.
For a visible private game window, follow the [Linux setup guide](LINUX_SETUP.md).

## Attribution and maintenance

The Python save reader and checklist mappings were adapted from `js/save_file.js`
and `js/tracker.js` by [HozBlic and contributors](https://github.com/HozBlic/hozblic.github.io/tree/dd277bd23d9c68b01db93cfcb301e813e9069ab9).
The Python files in this directory are licensed under the [GNU AGPL v3](LICENSE).
`catalog.json` is a reduced snapshot from that same revision (catalog game version
1.0.9): it retains checklist IDs, grouping, and names but drops HTML tooltips,
images, and other presentation data. Catalog sources are HozBlic, [NPC Studio](https://www.fieldsofmistria.com/),
and contributors to the [Fields of Mistria Wiki](https://fieldsofmistria.wiki.gg/).
Wiki-derived content is licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
No NPC Studio art, fonts, or other game assets are bundled.

Run `python3 -m unittest fields_of_mistria.test_tracker` to test the reader,
checklist mappings, and watcher with synthetic saves. To rebuild the catalog
from an extracted upstream checkout, run:

```sh
python3 -m fields_of_mistria.build_catalog /path/to/upstream UPSTREAM_COMMIT
```
