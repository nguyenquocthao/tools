# Bramblebun Farm — Spring 5, Year 1 plan

**Played; partial success.** The live save is at Spring 6 and the game is
paused. Do not rerun this plan against that save. The Spring 5 start had
100 stamina, 50 Tesserae, 0 Essence, a dry forecast, and no pickaxe.

The before/after saves confirm **one** of two ripe turnips was harvested, all
four growing crops advanced, and **Do a Bro a Favor** awarded a Worn Pickaxe
and 20 Renown. No trees were recorded as felled, and no stone was collected.
The uncalibrated town and return trip took too long. Rowan fainted at 2 AM;
the saved zero stamina was from fainting, not from spending the whole bar.
After the first Next Day input, a Renown modal blocked the autosave until it
was closed. The corrected plan below is for an isolated copy or replay.

## Route and stamina budget

| Order | Action | Stamina | Target remaining |
| --- | --- | ---: | ---: |
| 1 | Verify each ripe turnip separately with `harvest-crops`. Water only the four configured growing cells; verify all four wet. | 4 | 96 |
| 2 | Take **Do a Bro a Favor** from the town request board, then talk to **Olric** (check the Blacksmith or find him on the map). Verify the **Worn Pickaxe** in inventory before returning to the farm. | 0 | 96 |
| 3 | Clear tall grass with the worn sword along the porch-to-plot path and around the field. Leave the crops and fences alone. | 0 | 96 |
| 4 | Chop nearby ordinary trees and clear branches or small stumps in the way. Finish trees where possible and collect the wood and Essence pickups. | 40 | 56 |
| 5 | Break small rocks in the same area. A starter farm rock takes three successful hits with the Worn Pickaxe, so aim for about **15 rocks**. Collect the stone; skip boulders and oversized stumps. | 45 | 11 |
| 6 | Spend the exact remainder on small debris or tilling tiles that are wanted for the next planting. Use one successful hit or tile at a time near zero; confirm **0 stamina**, then stop using tools. | 11 | 0 |

The morning save shows two turnips at their final growth stage and four plants
still growing. Verify that in the field, and adjust the final cleanup budget
if the watering count differs. The checkpoints are stamina spent, not button
presses: misses and swings at obstacles the tool cannot break don't count.
Use the HUD as the source of truth and keep the last few actions close to home.
If you hit 0 with grass left, the sword still doesn't spend stamina, but don't
let extra cleanup delay bedtime.

## Plan a cleanup pass from the current view

From the repository root, run with the active Spring 5 autosave and a current
outdoor screenshot. Use the same Python environment as `scan-targets`.

```sh
python -m fields_of_mistria.play plan-day5 farm.png --save "$SAVE" \
  --player X Y --overlay farm-pass.png
```

`X Y` are Rowan's feet in the screenshot; omit `--player` to rank from the
screen center, or omit `farm.png` to capture the current private game view.
The planner checks the save date first. It estimates the post-watering
budget, calls out whether the pickaxe is missing, and uses
[`scan-targets`](PLAY.md#list-visible-farm-cleanup-targets) to order nearby
sword targets along the approach, then an axe pass, then small rocks. The
numbered overlay marks these candidates; it is not a reachability map.

After watering and talking to Olric, replan with the **live HUD stamina**,
not the overnight value. For example, if 61 stamina and 11 rocks remain:

```sh
python -m fields_of_mistria.play plan-day5 --save "$SAVE" \
  --player X Y --stamina 61 --rocks-left 11 --pickaxe-ready
```

Only pass `--pickaxe-ready` once the Worn Pickaxe is actually in inventory.
If the current view shows fewer small rocks than the goal, keep the rock
reserve and rescan after moving. Use `--rocks-left 0` after completing the
rock goal, or to redirect that reserve to wood if Olric is unavailable.
Confirm targets manually and stop by the actual stamina HUD. The planner
never moves Rowan or sends a tool swing.

## Priorities and fallback

- The pickaxe request is on the board, but the first visit triggers Adeline's
  tutorial. It must be included in a calibrated trip. Know the return route
  before leaving the farm. If the trip hasn't started by **14:00**, or the
  route or Olric cannot be verified, defer rocks and use the farm-only plan.
  Don't buy a tool or take an extra lap through town. The Friday inn and the
  Blacksmith reward cutscene were separate time-consuming legs in the live run.
- Clear the routes and area Rowan actually uses first; this isn't a whole-farm
  clear. Keep the harvested turnips and save **wood and stone** for the bridge
  (the quest needs **60 of each** later). Leave the vegetable soup unused.
- The Friday Inn invitation is optional. Don't trade the cleanup or a safe
  return to bed for a second trip to town.
- At **20:00** stop optional work and use the verified return route. A
  calibrated `watch-run` can enforce this with `--expect-day 5 --work-until
  20:00 --manage-pause` and `go-to-sleep` last. If the current position cannot
  be verified, stop and leave the private game paused instead of guessing.
- Calibrate the Renown modal as `overnight_popup` on the sleep chore. Confirm
  **Next Day** once, dismiss only that known modal, and wait for the same
  autosave to advance. Set `require_empty_stamina` on this chore to require
  both normal sleep and recorded zero bedtime stamina. Safety takes priority
  over the stamina goal if the cutoff comes first.

See [mechanics and stamina rates](MECHANICS.md) and the [play guide](PLAY.md).
The town trip, chopping, and mining are manual or live-supervised steps;
there is no verified end-to-end Spring 5 automation route.
