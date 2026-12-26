# SPDX-License-Identifier: AGPL-3.0-only
"""Water the farm's crops, starting in the house or near it."""

from ..checks import RouteError
from ..saves.crops import crop_centers
from ..saves.days import RAIN, save_date, saved_weather
from ..saves.files import existing_save
from .farming import REACH, Step

ABOVE = 17  # stand this far above a crop, so that Rowan does not hide its soil
NEARBY = 90  # close enough to a crop to walk straight to it


def latest_save(autosave):
    """The newest save of the autosave's farm, so that a manual save counts too."""
    if autosave is None:
        raise RouteError("Set autosave in the chores profile")
    farm = autosave.name.rpartition("-")[0]
    saves = [existing_save(path) for path in autosave.parent.glob(f"{farm}-*.sav")]
    return max(saves, key=lambda save: save.signature[0]) if saves else existing_save(autosave)


def crops_to_water(autosave):
    """Return the crops in the newest save, and the reason if none need a visit today."""
    save = latest_save(autosave)
    if saved_weather(save, save_date(save)) in RAIN:
        return (), "It rains today, which waters the whole farm. No input sent."
    crops = crop_centers(save.read())
    return crops, None if crops else "No crops in the newest save. No input sent."


def find_place(player):
    for name in ("porch", "bed"):
        try:
            player.arrive(name, 1)
            return name
        except RouteError:
            pass  # Not this view; try the next one.
    raise RouteError("Could not find Rowan in the house or on the farm near it; no input sent")


def leave_house(player):
    if find_place(player) != "porch":
        player.play(player.farm.route("leave"), execute=True)


def gap(player, target):
    return max(abs(target[0] - player.at[0]), abs(target[1] - player.at[1]))


def water_all(player, crops):
    """Water each crop whose soil is dry. Wet soil is left alone."""
    leave_house(player)
    if min(gap(player, crop) for crop in crops) > NEARBY:
        player.play(player.farm.route("plot"), execute=True)
    todo, watered, unclear = list(crops), 0, []
    while todo:
        target = min(todo, key=lambda crop: gap(player, crop))
        todo.remove(target)
        state = player.soil(target)
        if state is None or (state == "dry" and gap(player, target) > REACH):
            player.walk((target[0], target[1] - ABOVE))
            state = player.soil(target)
        if state is None:
            unclear.append(target)
        elif state == "dry":
            player.select(Step("tool", "select the watering can", slot=player.farm.can_slot))
            player.water(Step("water", f"water {target}", at=target))
            watered += 1
    message = f"{watered} watered, {len(crops) - watered - len(unclear)} already wet"
    if unclear:
        raise RouteError(f"{message}; could not tell whether these are wet: {', '.join(map(str, unclear))}")
    return f"All {len(crops)} crops are wet: {message}."


def run(player, crops, *, execute):
    if execute:
        return water_all(player, crops)
    return (f"water-all: Rowan is near the {find_place(player)}. "
            f"Plan: water the dry ones of {len(crops)} crops (dry run; no input)")
