# SPDX-License-Identifier: AGPL-3.0-only
"""Plan a supervised Spring 5 cleanup pass from one outdoor screenshot."""

from dataclasses import dataclass
from math import hypot

from ..checks import MistriaError
from ..saves.days import DAY_SECONDS, RAIN
from ..saves.files import existing_save
from ..vision.clock import FarmClock, clock_label
from ..vision.debris import detect_targets, write_overlay

WORN_PICKAXE = "pick_axe_worn"
WATERABLE = {"turnip", "tulip"}


@dataclass(frozen=True)
class DayStart:
    stamina: int
    water: int
    harvest: int
    pickaxe: bool
    observed: bool


def morning(save_path, *, stamina=None, pickaxe_ready=False):
    data = existing_save(save_path).read()
    if data["gamedata"]["date"] != 4 * DAY_SECONDS:
        raise MistriaError("plan-day5 requires the Spring 5, Year 1 autosave")
    weather = data["gamedata"]["weather"]["forecast"][4]
    crops = [obj for obj in data["farm"]["object_list"] if obj.get("object_id") in WATERABLE]
    harvest = sum(obj["stage"] >= 4 for obj in crops)
    water = 0 if weather in RAIN else len(crops) - harvest
    player = data["player"]
    saved_stamina = player["stats"]["stamina_current"]
    if stamina is not None and not 0 <= stamina <= saved_stamina:
        raise MistriaError(f"--stamina must be between 0 and the starting {saved_stamina:g}")
    if stamina is None:
        if saved_stamina != int(saved_stamina) or saved_stamina < 0:
            raise MistriaError("morning stamina is not a nonnegative whole number; pass the verified live value")
        budget = max(0, int(saved_stamina) - water)
    else:
        budget = stamina
    pickaxe = pickaxe_ready or any((entry.get("item") or {}).get("item_id") == WORN_PICKAXE
                                  for entry in player["inventory"] if entry)
    return DayStart(budget, water, harvest, pickaxe, stamina is not None)


def point(target):
    return target.x, target.y


def route(candidates, start, limit):
    remaining = list(candidates)
    ordered = []
    while remaining and len(ordered) < limit:
        target = min(remaining, key=lambda p: (hypot(p.x - start[0], p.y - start[1]), p.y, p.x, p.kind))
        ordered.append(target)
        remaining.remove(target)
        start = point(target)
    return ordered


def corridor_distance(target, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    x, y = target.x - start[0], target.y - start[1]
    length_squared = dx * dx + dy * dy
    position = max(0.0, min(1.0, (x * dx + y * dy) / length_squared)) if length_squared else 0.0
    return hypot(x - position * dx, y - position * dy)


@dataclass
class Pass:
    sword: list
    axe: list
    stone: list
    wood_budget: int
    rock_slots: int
    finish_budget: int

    @property
    def targets(self):
        return self.sword + self.axe + self.stone


def cleanup_pass(targets, start, *, stamina, radius=320, scale=3, rocks_left=15):
    if not 0 <= rocks_left <= 15:
        raise MistriaError("--rocks-left must be between 0 and 15")
    if radius <= 0:
        raise MistriaError("--radius must be positive")
    finish = min(11, stamina)
    rock_slots = min(rocks_left, (stamina - finish) // 3)
    wood = stamina - finish - 3 * rock_slots
    local = [p for p in targets if hypot(p.x - start[0], p.y - start[1]) <= radius]
    axes = [p for p in local if p.tool == "axe"] if wood else []
    rocks = [p for p in local if p.tool == "pickaxe"] if rock_slots else []
    first_paid = route(axes or rocks, start, 1)
    end = point(first_paid[0]) if first_paid else start
    sword = route([p for p in local if p.tool == "sword"
                   and corridor_distance(p, start, end) <= scale * 16], start, 6)
    cursor = point(sword[-1]) if sword else start
    axe = route(axes, cursor, 8)
    cursor = point(axe[-1]) if axe else cursor
    stone = route(rocks, cursor, rock_slots)
    return Pass(sword, axe, stone, wood, rock_slots, finish)


def report(frame, day, *, archive=None, scale=3, player=None, radius=320, rocks_left=15, overlay=None):
    minute = FarmClock(archive).read(frame)
    if minute is None:
        return "Spring 5: HUD clock unverified. No work recommended; inspect the current gameplay view."
    if minute >= 20 * 60:
        return f"Spring 5 at {clock_label(minute)}: stop cleanup and take the verified route home now."
    start = tuple(player) if player is not None else (frame.width // 2, frame.height // 2)
    if not (0 <= start[0] < frame.width and 0 <= start[1] < frame.height):
        raise MistriaError("--player must be inside the screenshot")
    plan = cleanup_pass(detect_targets(frame, archive=archive, scale=scale), start,
                        stamina=day.stamina, radius=radius, scale=scale, rocks_left=rocks_left)
    if overlay is not None:
        write_overlay(frame, plan.targets, overlay, numbered=True)
    lines = [f"Spring 5 cleanup preview at {clock_label(minute)} — no input; one frame, not a verified path."]
    if day.observed:
        lines.append(f"Cleanup stamina: {day.stamina} (supplied after watering).")
    else:
        lines.append(f"Morning: verify and harvest {day.harvest} ripe crops, water {day.water}; "
                     f"then expect {day.stamina} stamina for cleanup.")
    lines.append(f"Ranked from {start} within {radius}px. "
                 + ("Coordinates assume Rowan at screen center." if player is None else ""))
    if plan.rock_slots and not day.pickaxe:
        if minute >= 14 * 60:
            lines.append("Pickaxe blocked: defer the town errand; replan with --rocks-left 0 for farm-only work.")
        else:
            lines.append("Pickaxe blocked: accept Do a Bro a Favor, talk to Olric, then confirm the worn pickaxe.")
    lines.append(f"Stamina allocation: {plan.wood_budget} axe / {3 * plan.rock_slots} rock reserve / "
                 f"{plan.finish_budget} finish. Sword swings are free.")
    index = 0
    for name, batch in (("Sword corridor", plan.sword), ("Axe pass", plan.axe), ("Small rocks", plan.stone)):
        lines.append(f"{name}: {len(batch)} visible candidates")
        for target in batch:
            index += 1
            lines.append(f"  {index:2d}. {target.kind:6s} {target.x},{target.y}")
    if len(plan.stone) < plan.rock_slots:
        lines.append(f"Rescan nearby for {plan.rock_slots - len(plan.stone)} more small rocks; keep the reserve.")
    if plan.wood_budget and not plan.axe:
        lines.append("No axe targets nearby; rescan before spending the wood budget.")
    if not plan.targets:
        lines.append("No usable matches in this view does not mean the farm is clear.")
    lines.append("Recheck each target and rescan after camera movement. Use the HUD for stamina; "
                 "finish at 0 before bedtime.")
    return "\n".join(line.rstrip() for line in lines)
