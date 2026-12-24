# SPDX-License-Identifier: AGPL-3.0-only
"""Run a whole chore by chaining calibrated routes between recognized locations."""

from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path
import time

from .__main__ import SaveFile
from .play import DAY_SECONDS, POLL_INTERVAL, Player, RouteError, save_date, wait_for_next_date

CHORES = {
    "go-out": "leave the farmhouse",
    "water-all": "go to the calibrated plot and water all configured tiles",
    "go-to-farm": "return to the farm from a calibrated starting location",
    "go-to-sleep": "go to bed and verify the next morning's autosave",
}


def default_profile():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "fields_of_mistria/chores.json"


@dataclass(frozen=True)
class Leg:
    destination: str
    route: object


class ChoreProfile:
    def __init__(self, profile, command):
        self.size = profile.size
        self.command = command
        self.autosave = None
        if value := profile.raw.get("autosave"):
            self.autosave = profile.path.parent / Path(value).expanduser()
        self.locations = {}
        for name, marks in profile.raw["locations"].items():
            if not isinstance(marks, list) or not marks:
                raise RouteError(f"Location {name!r} needs at least one mark")
            self.locations[name] = tuple(profile.marks[mark] for mark in marks)
        if not 1 <= len(self.locations) <= 40:
            raise RouteError("Set up between 1 and 40 calibrated locations")
        paths = profile.raw.get("paths", [])
        if not isinstance(paths, list) or len(paths) > 80:
            raise RouteError("Set up at most 80 travel paths")
        self.paths = {name: [] for name in self.locations}
        routes = {}

        def get_route(name):
            if name not in routes:
                routes[name] = profile.route(name)
            return routes[name]

        for path in paths:
            source, destination = path["from"], path["to"]
            if source not in self.locations or destination not in self.locations or source == destination:
                raise RouteError("Travel paths require distinct, calibrated locations")
            if any(leg.destination == destination for leg in self.paths[source]):
                raise RouteError(f"Duplicate travel path: {source} → {destination}")
            route = get_route(path["route"])
            if any(action.kind not in ("walk", "key") or (action.kind == "key" and action.words[1] != "e")
                   for action in route.actions):
                raise RouteError("Travel paths may only walk or interact with E; keep chores in their task routes")
            self.paths[source].append(Leg(destination, route))
        chore = profile.raw["chores"].get(command)
        if chore is None:
            raise RouteError(f"No {command} chore configured in {profile.path}")
        destinations = chore["at"]
        if isinstance(destinations, str):
            destinations = [destinations]
        if not isinstance(destinations, list) or not destinations or any(name not in self.locations for name in destinations):
            raise RouteError(f"{command} needs a calibrated destination")
        self.targets = frozenset(destinations)
        self.task = get_route(chore["route"]) if "route" in chore else None
        if command in ("water-all", "go-to-sleep") and (self.task is None or len(self.targets) != 1):
            raise RouteError(f"{command} needs a task route and exactly one destination")
        if command in ("go-out", "go-to-farm") and self.task is not None:
            raise RouteError(f"{command} only travels to its destination; remove the task route")
        if command == "water-all":
            steps = self.task.actions
            tiles = [step for step in steps if step.kind == "water"]
            if not tiles or any(step.kind not in ("walk", "water", "key") or
                                (step.kind == "key" and step.words[1] not in "0123456789") for step in steps):
                raise RouteError("water-all must only select a tool, walk within the plot, or water configured tiles")
            self.tile_count = len(tiles)

    def path_from(self, source):
        queue = deque([(source, ())])
        visited = {source}
        while queue:
            current, legs = queue.popleft()
            if current in self.targets:
                return legs
            for leg in self.paths[current]:
                if leg.destination not in visited:
                    visited.add(leg.destination)
                    queue.append((leg.destination, legs + (leg,)))
        raise RouteError(f"No calibrated route from {source} to {', '.join(sorted(self.targets))}; no input sent")


class ChorePlayer:
    def __init__(self, game, profile, timeout, *, clock=time.monotonic, sleep=time.sleep):
        self.game, self.profile, self.timeout = game, profile, timeout
        self.clock, self.sleep = clock, sleep
        self.last_frame = None

    def locate(self, *, expected=None, previous=None):
        deadline = self.clock() + self.timeout
        while True:
            self.last_frame = frame = previous if previous is not None else self.game.frame()
            if frame.size != self.profile.size:
                raise RouteError(f"Display is {frame.size}, not the calibrated {self.profile.size}")
            matches = [name for name, guards in self.profile.locations.items() if all(g.matches(frame) for g in guards)]
            if len(matches) > 1:
                raise RouteError(f"Ambiguous location: {', '.join(matches)}; stopped")
            if matches and (expected is None or matches[0] == expected):
                return matches[0]
            if previous is not None:
                previous = None
                continue
            if self.clock() >= deadline:
                if expected is None:
                    raise RouteError("No calibrated starting location matched; no input sent")
                raise RouteError(f"Could not verify arrival at {expected}; stopped before the next leg")
            self.sleep(POLL_INTERVAL)

    def run_route(self, route):
        player = Player(self.game, route, self.timeout, clock=self.clock, sleep=self.sleep)
        try:
            player.play(execute=True, previous=self.last_frame, quiet=True)
        finally:
            if player.last_frame is not None:
                self.last_frame = player.last_frame

    def play(self, *, execute, save=None, save_timeout=25):
        command = self.profile.command
        source = self.locate()
        legs = self.profile.path_from(source)
        task = self.profile.task
        routes = [leg.route for leg in legs] + ([task] if task is not None else [])
        if sum(step.limit for route in routes for step in route.actions) > 180:
            raise RouteError("Chore would exceed 180 inputs; split it into shorter chores")
        plan = " → ".join([source, *(leg.destination for leg in legs)])
        if not execute:
            return f"{command}: {plan}{' → task' if task is not None else ''} (dry run; no input)"

        baseline = None
        if command == "go-to-sleep":
            path = save.expanduser() if save is not None else self.profile.autosave
            if path is None or path.suffix.lower() != ".sav":
                raise RouteError("go-to-sleep needs an existing .sav file from this session (set autosave or use --save)")
            baseline = SaveFile.scan(path)
            if baseline is None:
                raise RouteError(f"No autosave at {path}; no input sent")
            date = save_date(baseline)

        for leg in legs:
            self.run_route(leg.route)
            self.locate(expected=leg.destination, previous=self.last_frame)
        if task is not None:
            self.run_route(task)
        if baseline is not None:
            latest = wait_for_next_date(baseline, date, save_timeout, clock=self.clock, sleep=self.sleep)
            return f"go-to-sleep: next morning saved (day {latest // DAY_SECONDS + 1}, {baseline.path.name})"
        if command == "water-all":
            return f"water-all: verified {self.profile.tile_count} configured watering steps (wet tiles skipped)"
        place = legs[-1].destination if legs else source
        return f"{command}: {'arrived at' if legs else 'already at'} {place}"
