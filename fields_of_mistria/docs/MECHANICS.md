# Fields of Mistria: weather, Essence, and stamina

Verified against the installed game data and Bramblebun Farm’s Spring 5,
Year 1 autosave in **v1.0.9**. The forecast below is specific to that save;
the activity rates are base values before perks, gear bonuses, or food.

## Weather

- The game generates and saves a 28-day forecast at the start of each season.
  Weather is randomized on that schedule, not rolled anew each morning.
- The generator targets **4–6 wet days per season**, counting wet days already
  fixed in the calendar. These are rain or storms in Spring, Summer, and Fall;
  snow or blizzards in Winter.
- The first week of Year 1 is scripted. Festivals have preset weather, and
  randomly assigned wet days avoid Fridays, Saturdays, and adjacent wet days
  within the same season.
- Both `inclement` and `heavy_inclement` water the farm automatically. This
  saves the stamina from manual watering but gives no watering Essence.

**Bramblebun Farm, Spring, Year 1:** Spring 4 was scripted rain. Spring 5 is
dry. The remaining wet days in Rowan’s saved forecast are **7 (storm),
9 (storm), 11 (rain), and 14 (storm)**.

## Essence per activity

Essence collection unlocks after the second **The Unusual Tree** cutscene.
The game accumulates hidden points: **10 points yield 1 spendable Essence**
in a pickup. The fractions below are contributions toward pickups, not
fractional Essence shown in the HUD. Ordinary tool actions award points at a
fixed rate when the action succeeds.

| Activity | Base stamina cost | Spendable Essence equivalent |
| --- | ---: | ---: |
| Till a tile or water dry soil with worn tools | 1 per successful tile | 0.1 |
| Chop wood | 1 per successful axe hit | 0.1 per hit, plus 0.5 when a tree falls |
| Mine rock or excavate a dig spot | 1 per successful hit or dig | 0.1 worn, 0.2 copper, 0.3 iron; +0.1 per tier above iron |
| Pet livestock | 1 per successful pet | 0.3 at the default rate |
| Catch a fish | 12 per successful catch | 0.3 small, 0.6 medium, 0.9 large, 1.2 giant |
| Defeat a mine monster | 0 for sword swings | 0.5 for a Rockclod or Stalagmite; 1.5 for an Essence Bat |

Upgrading a watering can scales its Essence the same way as a pickaxe or
shovel. Upgrading a hoe or axe does not increase its points per tile or hit.
Planting seeds and catching bugs use stamina but don’t directly award Essence.

### Early-game planning

- The Spring 5 save has **100/100 stamina and 0 Essence earned so far**, with
  collection unlocked. Rowan has a worn hoe, watering can, axe, and sword, but
  no pickaxe, shovel, or fishing rod in inventory yet.
- Watering all six starter tiles on a dry day costs **6 stamina** and adds
  **0.6 Essence** toward pickups. Let rain water the crops on wet days and use
  that stamina elsewhere.
- Spending a full 100-stamina bar on successful 1-point worn-tool actions
  yields **10 Essence**, before tree-fall bonuses. This is a planning estimate,
  not a daily average: the actual yield depends on activity mix and time.
- **Chop trees now** to earn Essence and gather wood for the bridge. Once the
  mines open, combine mining with combat for Essence without spending stamina
  on sword swings. Combat can still cost health.

## Verification sources

The installed `assets.zip` contains `fiddle/weather.toml`, `fiddle/misc.toml`,
and `gml/scripts/GameplaySystems/Weather.gml` for the forecast; `Ari.gml`,
`Morsel.gml`, `AriFsm.gml`, and `fiddle/requirements.toml` for the unlock,
tool awards, and point conversion; and `fiddle/fishing.toml`,
`fiddle/ranching/animals/default.toml`, and `fiddle/monsters/*.toml` for the
activity rates. The forecast and balances were read from the autosave without
modifying it.
