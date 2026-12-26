# Bramblebun Farm — Spring 6, Year 1

**Played on December 26, 2026** with `play-day 6`, in one run. The Spring 7
autosave shows normal sleep, 0 stamina at bedtime, 170 Tesserae, both letters
read, the tulips fully grown, and all 16 targets gone.

## Starting state

- **The day opens at 10:00am with 75 stamina and 75 health**, because Rowan
  fainted on Spring 5. The save itself still says 6:00am and 100.
- Dry today, so the tulips need water. A storm is forecast for Spring 7.
- 50 Tesserae, 2 unread letters, and 1 turnip in the bag.
- Tools by hotkey: 1 sword, 3 hoe, 4 watering can, 5 axe, 7 pickaxe.
- Field: 2 ripe turnips, and 3 tulips that ripen tomorrow if watered today.

## The day

| Order | Step | Check before moving on | Stamina left |
| --- | --- | --- | ---: |
| 1 | Close the "I overslept" line and leave the house. Beside the bed, E means **Sleep**, so press it only while the line is showing. | Porch in view, clock just after 10:00 | 75 |
| 2 | Harvest the 2 turnips. | Both tiles empty, 3 turnips in the bag | 75 |
| 3 | Water the 3 tulips. | All 3 tiles wet | 72 |
| 4 | Open the mailbox and read both letters. | No unread letters | 72 |
| 5 | Put all 3 turnips in the shipping box. | No turnips in the bag | 72 |
| 6 | Clear the 16 targets below. | Each target gone, wood and stone picked up | 0 |
| 7 | Go in and sleep. Press **Next Day** once. | Autosave shows Spring 7 | |

Reading the letters starts **The State of the Mines** and the Friday Inn quest.
Neither has to be done today.

## What to clear

One loop from the shipping box to the porch. Positions are the save's object
coordinates (x, y). Two units are one tile, and the front door is at about
(99, 40).

| Order | Target | Tool | Stamina | Left |
| --- | --- | --- | ---: | ---: |
| 1 | Tree and its stump (78, 50) | Axe | 11 | 61 |
| 2 | Rocks (82, 54), (84, 56) | Pickaxe | 6 | 55 |
| 3 | Branches (92, 52), (88, 54) | Axe | 6 | 49 |
| 4 | Rocks (90, 56), (100, 56), (96, 58), (106, 58) | Pickaxe | 12 | 37 |
| 5 | Branches (100, 62), (104, 62) | Axe | 6 | 31 |
| 6 | Tree and its stump (112, 62) | Axe | 11 | 20 |
| 7 | Tree and its stump (112, 50) | Axe | 11 | 9 |
| 8 | Branch (104, 48) | Axe | 3 | 6 |
| 9 | Rocks (96, 50), (96, 48) | Pickaxe | 6 | 0 |

- A rock or branch takes 3 hits. A grown tree takes 5, and its stump 6.
- That is 3 trees, 8 rocks, and 5 branches: about 20 wood and 8 stone.
- Walk around green weeds, which block the way. Grass doesn't.
- Leave large stumps and boulders. Worn tools can't break them.
- A swing that hits nothing costs nothing, so follow the stamina bar rather
  than counting swings. If a few points remain, till spare soil at 1 each.

## How it was run

The calibrated profile and its marks are in `~/.config/fields_of_mistria/`. The
day was rehearsed in a separate session on a copy of the save until one full run
passed, then played once:

```sh
python -m fields_of_mistria.play run ~/.config/fields_of_mistria/chores.json load-save --timeout 30
python -m fields_of_mistria.play play-day 6 --timeout 15 --dry-run
python -m fields_of_mistria.play play-day 6 --timeout 15
```

The end-of-day page takes about 6 seconds to appear, so the default 5-second
timeout is too short. The run took under 4 minutes.

## For Spring 7

- The day opens at 6:00am with 100 stamina. A storm is forecast.
- The 3 tulips are ready to harvest.
- One new letter arrived overnight: a sliced turnip recipe.
- The mines quest and the Inn quest have both started.

See [mechanics and stamina rates](MECHANICS.md) and the [play guide](PLAY.md).
