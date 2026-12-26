# Fields of Mistria gameplay

Changing the code? Read the [code map](CODEMAP.md) first, and keep it in step.

When asked to play a day on the active save, use `python -m
fields_of_mistria.play play-day DAY --dry-run` to preview, then the same command
without `--dry-run` to run the calibrated plan. **Commands that move Rowan send
input by default**, so never leave out `--dry-run` when you only want to look.
The command reuses `watch-run`,
`ChorePlayer`, `FarmPlayer`, and the guarded `Player` for travel, chores and
cutscenes.

- Never fall back to raw WASD, clicks, E presses, ad-hoc controller scripts,
  or manual process signals to finish the day. Don't retry a failed input or
  restart a partly played day as though it were a fresh morning.
- If the plan, waypoints, cutscene guards, return route, or morning view is
  absent or fails verification, leave the live game paused and report the
  blocker. Add and test calibration against archived screenshots or an
  isolated save/session before using it live. Don't restore over the live save.
- Use the script for both directions of travel, dialogue choices, and bedtime.
  A successful whole day requires the next morning's autosave and normal sleep.

For a requested manual save, use `python -m fields_of_mistria.play manual-save
--dry-run` to preview, and leave out `--dry-run` to open the farmhouse
Journal and confirm once in **the existing session**. Find the book and farmer in the screenshot, use the
guarded walk to approach from below, and require the north-facing interaction
view before opening the Journal. Use existing calibration or archived frames;
do not launch a separate test game for this task. If the Journal view or a
calibrated approach doesn't match, report the blocker and leave the live game
paused. Verify a separate same-day manual save and keep the autosave unchanged.
