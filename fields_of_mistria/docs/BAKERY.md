# Bramblebun Farm: purchased-flour bakery

No wheat farming, save edits, or cheats. Buy flour for 200t and ship Bread for
190t. Reuse flour returned by **Waste Not Want Not** and ship the extra loaves
from **Dinner For Two**. Both perks together yield an expected 19.5t per cooking
attempt (~51,300 attempts for 1 million in profit). **Time To Eat I** makes
Bread take zero in-game minutes. The automated stop uses the wallet balance
recorded by the game in the selected save, not an estimate of bread-only profit.

## Plan and check your save (no game input)

From the repo root:

```sh
python3 -m fields_of_mistria.bakery plan --bags 100 --perks both
python3 -m fields_of_mistria.bakery status /path/to/auto.sav
```

`--perks refund` models the early bakery without Dinner For Two. In a new
save, start with Rowan / Bramblebun Farm (they/them, Fall 14), water the starter
crops, and use the Inn kitchen to level Cooking with forage. On Spring 3, unlock
Essence at Caldarus. Buy Waste Not Want Not (15 Essence) and Time To Eat I
(10 Essence). Bread becomes available at Cooking 6. Use small batches to level
to 30, then buy Dinner For Two (80 Essence) and enable all three perks.

## Watch the game while the script runs (Linux)

The input script attaches only to a game already running in a detached private
X11 session from [`window_control.py`](../../README.md#launch-a-new-app-on-a-separate-x11-display).
Use its documented Python dependencies (including Pillow) and `--show --detach
--size 1280x800 --session mistria` so you can watch in Xephyr. This requires a
working game launcher **inside the private display**; starting a game through
an already-running Steam client may instead open it on that client's desktop.
The script does not attach to that normal desktop. The calculations and save
status commands work without the input dependencies or a running game.

### Native Linux launch: SDL OpenGL error

See the [private Linux setup guide](LINUX_SETUP.md) for the verified launch
command, the EGL fix, and what to check if the game still fails to start.

### Calibrate the controls

**A calibration pass is required.** The repository has no live game captures.
[`bakery.example.json`](../examples/bakery.example.json) shows the format, not a playable
profile. Its placeholder coordinates, crops and steps must be replaced with
real ones for your game version, UI scale, keybindings and save. A stage only
runs the steps in the profile; it does not navigate on its own or solve menus
it hasn't seen. For Day 1 or the shrine, record the needed navigation, item
selections and confirmations too; the example only demonstrates how a few
such steps are represented.

1. Copy the example into a local directory (e.g. `captures/mistria/profile.json`).
   Use `capture` to grab frames and create tightly cropped PNG references next to
   the profile. For example:
   ```sh
   python3 -m fields_of_mistria.bakery capture captures/mistria/current.png
   python3 -m fields_of_mistria.bakery capture captures/mistria/bread_recipe.png --crop 340 340 150 40
   ```
   Use a different filename if the capture already exists. Choose distinctive,
   stable text or icons, not plain background, in-game clock or animated pixels.
2. Put the location of each crop into a `see` entry as `[x, y, "name.png"]`. An
   action runs only when **all** its crops match. Actions are `click X Y`,
   `key KEY`, `hold KEY SECONDS` (up to 5 seconds), or `text 'WORDS'`. Choose
   a guard for every action, including movement, so a detour stops the script.
3. For repeated rounds, build these stages end to end:
   - `buy`: Start in the same post-sleep position each round and get to the
     General Store. Set `lot_bags` to the calibrated lot, and check **Flour,
     quantity, and total cost** right before confirming. Don't buy any other item.
   - `bake`: Go to a kitchen and bake as much Bread as there is flour. Leave the
     Bread recipe open. Don't assume a particular batch menu; verify it in-game.
   - `rebake`: From the same recipe screen, bake the remaining flour. The first
     guard must specifically identify the enabled cook control. `refund_empty`
     must clearly identify that same recipe with no flour, and must **not** match
     the enabled control. The runner repeats until the empty marker matches.
   - `ship`: Leave the kitchen, return to the farm, and ship only Bread (include
     any separate stacks). Verify that the bin and correct item are open.
   - `sleep`: Get to bed, confirm sleep, and return to the start state for `buy`.
4. Dry-check the first step before executing a stage. Run each stage on its own
   in a test save once before trusting a full cycle:
   ```sh
   python3 -m fields_of_mistria.bakery stage day1 --profile captures/mistria/profile.json --dry-run
   python3 -m fields_of_mistria.bakery stage day1 --profile captures/mistria/profile.json
   ```

After all bakery stages are calibrated, start from a freshly slept save with
all three perks enabled. Keep the viewer hands-off while the script runs. Try
one round first:

```sh
python3 -m fields_of_mistria.bakery cycle --profile captures/mistria/profile.json \
    --save /path/to/auto.sav --rounds 1 --reserve 1000
```

This plays the game and spends money right away. Add `--dry-run` to only check the
first screen. Each round checks that the saved balance can afford the lot above the reserve,
then buys, bakes, reuses refunds, ships, and sleeps. It won't start another
round until that specific save shows a newer overnight balance. It stops at
1,000,000t, at the round limit, or on a mismatch or ambiguous screen. `--goal`
lets you test a lower target. Ctrl+C stops new actions; check the screen and
inventory before restarting a partially completed round. The balance is from
an overnight save, not a live wallet reading, so don't spend outside the script
after that save when using the automated budget check.

Tests: `python3 -m unittest fields_of_mistria.tests.test_bakery` (screen checks use
synthetic frames and Pillow; no keyboard, mouse, or personal saves are needed).
