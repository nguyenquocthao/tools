# SPDX-License-Identifier: AGPL-3.0-only
# Adapted from HozBlic and contributors, ported to Python on 2026-12-23.
"""Port of the checklist mappings in HozBlic's save_file.js and tracker.js."""

import json
from pathlib import Path


class Catalog:
    def __init__(self):
        data = json.loads(Path(__file__).with_name("catalog.json").read_text(encoding="utf-8"))
        self.version = data["version"]
        self.date_photos = data["date_photos"]
        self.labels = {}
        self.entries = {}
        for key, category in data["categories"].items():
            self.labels[key] = category["name"]
            entries = self.entries[key] = {}
            for group, prefix, ids in category["groups"]:
                for item in ids:
                    entries.setdefault(prefix + item, (data["names"][item], group))


def mapping(value):
    return value if isinstance(value, dict) else {}


def strings(value):
    """A present but empty list is different from an unavailable field."""
    if isinstance(value, list):
        return {item for item in value if isinstance(item, str)}
    return None


def objects(root):
    """Yield save objects in the upstream fallback search's depth-first order."""
    stack = [root]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            yield value
            stack.extend(reversed(list(value.values())))
        elif isinstance(value, list):
            stack.extend(reversed(value))


def find_record(records, key, matches):
    if isinstance(records.get(key), dict):
        return records[key]
    return next((obj for obj in objects(records) if matches(obj)), {})


def gifts_given(npcs):
    if npcs is None:
        return None
    result = set()
    for npc, info in npcs.items():
        given = mapping(info).get("gifts_given")
        if isinstance(given, dict):
            given = list(given.values())
        result.update(f"{npc}_{item}" for item in strings(given) or ())
    return result


def animals_unlocked(player, items):
    variants = player.get("animal_variant_unlocks")
    cosmetics = player.get("animal_cosmetic_unlocks")
    pet_sets = strings(player.get("pet_cosmetic_sets_unlocked"))
    if items is None and pet_sets is None and not any(isinstance(v, dict) for v in (variants, cosmetics)):
        return None
    items = items or set()
    animals = {item for item in items if item.startswith("pet_skin_")}
    animals.update(f"pets_{item}" for item in pet_sets or ())
    for animal, values in mapping(cosmetics).items():
        animals.update(f"{animal}_{item}" for item in strings(values) or ())
    for house, species in (("coop", ("capybara", "duck", "chicken", "rabbit")),
                           ("barn", ("alpaca", "cow", "horse", "sheep"))):
        if any(item.startswith(tuple(f"{size}_{house}" for size in ("small", "medium", "large"))) for item in items):
            for animal in species:
                animals.update(f"{animal}_{item}" for item in strings(mapping(variants).get(animal)) or ())
    return animals


def photos_taken(history, record, photo_ids):
    photos = record if isinstance(record, list) else mapping(record).get("photos")
    lists = [entries for entries in (history, photos) if isinstance(entries, list)]
    if not lists:
        return None
    result = set()
    for entries in lists:
        for entry in entries:
            npc, date = mapping(entry).get("npc"), mapping(entry).get("date")
            if isinstance(npc, str) and isinstance(date, str) and date in photo_ids:
                result.add(f"{npc}_{photo_ids[date]}")
    return result


def progress(records, catalog, selected=None, show_missing=False):
    player = find_record(records, "player", lambda obj: isinstance(obj.get("skill_xp"), dict))
    npcs = find_record(records, "npcs", lambda obj: "gifts_given" in mapping(obj.get("adeline")))
    museum = strings(mapping(records.get("gamedata")).get("museum_progress"))
    if museum is None:
        museum = next((strings(obj["museum_progress"]) for obj in objects(records)
                       if isinstance(obj.get("museum_progress"), list)), None)
    items = strings(player.get("items_acquired"))
    records_by_category = {
        "gifts": gifts_given(npcs if npcs or isinstance(records.get("npcs"), dict) else None),
        "museum": museum,
        "almanac": items,
        "animals": animals_unlocked(player, items),
        "scrolls": strings(player.get("morning_recipe_unlocks")),
        "customization": strings(player.get("cosmetic_unlocks")),
        "perks": strings(player.get("perks")),
        "dates": photos_taken(player.get("date_history"), records.get("date_photos"), catalog.date_photos),
    }
    categories = {}
    for key, entries in catalog.entries.items():
        if selected and key != selected:
            continue
        obtained = records_by_category[key]
        done = obtained & entries.keys() if obtained is not None else None
        row = categories[key] = {
            "name": catalog.labels[key], "completed": len(done) if done is not None else None, "total": len(entries),
        }
        if show_missing and done is not None:
            row["missing"] = [{"id": item, "name": name, "group": group}
                              for item, (name, group) in entries.items() if item not in done]
        if key == "perks" and done is not None:
            active = mapping(mapping(player.get("stats")).get("perks_active"))
            row["disabled"] = sorted(item for item in done if active.get(item) is False)
    return categories
