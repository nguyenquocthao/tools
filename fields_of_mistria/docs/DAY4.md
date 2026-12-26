# Bramblebun Farm — Spring 4, Year 1

**Completed.** The live game is paused at Spring 5. Rowan has 50 Tesserae,
both letters read, both associated quests started, and one new Friday Inn
invitation. No purchases or cooking. The Spring 4 and Spring 5 saves show
all three turnips and all three tulips advanced overnight in the rain.

The original run went to the plot before checking mail, froze the game
between batches, and needed several waits to finish the overnight animation.
The shorter rainy-day route is:

**Bedside → porch → mailbox → read both letters → porch → bed → verify the next-day save.**

No trip to the starter plot, store, or Inn, and no pause between successful
checks. Rowan only needs the farm, mail, and sleep routes for this branch.

## Run only on a separate Spring 4 test save

The commands below assume a calibrated private profile and the autosave for
that running test session. **Don't point an execution run at the archived
backup or restore it over Rowan's current save.** On the current Spring 5
save, `--expect-day 4` stops before capture, resume, or input.

```bash
PY="$HOME/.local/share/window-control/venv/bin/python"
# Set PROFILE and SAVE to the calibrated profile and active test autosave.
"$PY" -m fields_of_mistria.play check-mail --save "$SAVE"
"$PY" -m fields_of_mistria.play watch-run go-to-farm water-all open-mail \
  route:read-day4-mail route:close-mail go-to-sleep \
  --profile "$PROFILE" --save "$SAVE" --expect-day 4 --skip-rain-water --dry-run
```

The Day 4 preflight should show `inclement`, omit `water-all`, and print
`go-to-farm → open-mail → route:read-day4-mail → route:close-mail → go-to-sleep`.
It should also show `museum_donation_wanted` and `repair_the_bridge` unread.
**The preview only verifies the first starting view.** Calibrate and test
all remaining routes before removing `--dry-run`. When the routes have been
verified on a separate save, replace it with:

```text
--manage-pause --timeout 15 --save-timeout 45 --stop-frame stopped.png
```

The longer screen allowance polls through door and bedtime fades without
sending extra keys. If a check fails, inspect the stop frame before deciding
where to resume; don't restart from the bedside or repeat Next Day blindly.
Success means the same test autosave advanced to Spring 5. Only then compare
the unread counts. It should contain the new Friday Inn invitation, not the
two letters just read.

## What to calibrate from the live reference captures

- `go-to-farm`: hold checked movements to the indoor exit; verify the porch
  after the fade. Don't walk down to the crops once rain is confirmed.
- `open-mail`: use the shortest verified path to the mailbox, with the
  `Read Mail` cue before E and the `Your Mail` header afterward.
- `read-day4-mail`: two guarded `choice` steps, one for **Let's Repair the
  Bridge!**, one for **Visit the Museum**. Verify each opened letter.
  Do not claim attachments. Then `close-mail` with Escape; verify the
  mailbox waypoint before starting the return route.
- `go-to-sleep`: return via the farmhouse entrance, check the `Sleep` cue
  and the confirmation, then wait for `Next Day`. Confirm once. The save
  can lag behind the Spring 5 calendar splash; let it finish without input.

See [route calibration](PLAY.md#calibrate-a-short-route). The recorded Day 4
screens are useful for replaying mail and bedtime guards, but they do not
prove the new direct walk to the mailbox. That shortcut still needs a live
calibration on a separate save.
