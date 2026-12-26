# SPDX-License-Identifier: AGPL-3.0-only
"""Load the named, calibrated plan for one saved farming day."""

from dataclasses import dataclass

from ..checks import RouteError
from ..vision.clock import parse_cutoff

FIELDS = {"start", "steps", "plot", "skip_rain_water", "work_until", "opens", "wake"}


@dataclass(frozen=True)
class DayPlan:
    start: str
    steps: tuple[str, ...]
    plot: str | None
    skip_rain_water: bool
    work_until: str
    opens: int
    wake: str | None

    @classmethod
    def load(cls, profile, day):
        plans = profile.raw.get("day_plans", {})
        if not isinstance(plans, dict):
            raise RouteError("day_plans must map saved day numbers to calibrated plans")
        if str(day) not in plans:
            raise RouteError(f"No calibrated day plan for day {day}; no game input sent")
        plan = plans[str(day)]
        if not isinstance(plan, dict) or plan.keys() - FIELDS:
            raise RouteError(f"Invalid day plan for day {day}")
        start, steps = plan.get("start"), plan.get("steps")
        if not isinstance(start, str) or start not in profile.raw.get("locations", {}):
            raise RouteError(f"Day {day} needs a calibrated morning start location")
        if not isinstance(steps, list) or not steps or any(not isinstance(name, str) for name in steps):
            raise RouteError(f"Day {day} needs an ordered list of chores, route:NAME, or farm:NAME steps")
        if steps[-1] != "go-to-sleep":
            raise RouteError(f"Day {day} must end with go-to-sleep")
        plot, skip = plan.get("plot"), plan.get("skip_rain_water", False)
        if (plot is not None and not isinstance(plot, str)) or type(skip) is not bool:
            raise RouteError(f"Invalid watering settings for day {day}")
        cutoff = plan.get("work_until", "20:00")
        if not isinstance(cutoff, str) or not 390 <= parse_cutoff(cutoff) <= 1200:
            raise RouteError(f"Day {day} work_until must be between 06:30 and 20:00")
        # Rowan wakes late after passing out, with a message to close first.
        opens, wake = plan.get("opens", "06:00"), plan.get("wake")
        if not isinstance(opens, str) or not 360 <= parse_cutoff(opens) < parse_cutoff(cutoff):
            raise RouteError(f"Day {day} opens must be a time from 06:00 until work_until")
        if wake is not None and wake not in profile.raw.get("routes", {}):
            raise RouteError(f"Day {day} wake must name a calibrated route")
        return cls(start, tuple(steps), plot, skip, cutoff, parse_cutoff(opens), wake)
