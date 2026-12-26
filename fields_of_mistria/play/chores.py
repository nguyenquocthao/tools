# SPDX-License-Identifier: AGPL-3.0-only
"""Run a whole chore by chaining calibrated routes between recognized locations."""

from collections import deque
from dataclasses import dataclass

from ..checks import RouteError
from ..saves.days import day_number, require_autosave, wait_for_next_date
from ..vision.frames import shows
from .player import Player, ScreenPlayer
from .routes import TOOL_KEYS, checked_popup
from .watering import GridWaterer, WaterScan

CHORES = {
    "go-inside-house": "enter the farmhouse from a calibrated starting location",
    "harvest-crops": "harvest individually verified ripe crops",
    "water-all": "go to the plot and water dry tiles",
    "go-to-farm": "return to the farm from a calibrated starting location",
    "go-to-sleep": "go to bed and verify the next morning's autosave",
    "open-mail": "go to the farm mailbox and open mail with screenshot checks",
}


@dataclass(frozen=True)
class Leg:
    destination: str
    route: object


def presses(action, keys):
    return action.kind == "key" and action.words[1] in keys


class ChoreProfile:
    """One chore from a profile: its locations, travel paths, destination, and task."""

    def __init__(self, profile, command, *, plot=None):
        self.profile = profile
        self.size = profile.size
        self.command = command
        self.autosave = profile.autosave
        self.routes = {}
        self.locations = self.load_locations()
        self.paths = self.load_paths()
        chore = self.choose(plot)
        self.scan = None
        if command == "water-all" and "scan" in chore:
            if "route" in chore:
                raise RouteError("Choose either a scan or a fixed watering route, not both")
            self.scan = WaterScan(chore["scan"], self.size, profile.marks)
        self.targets = self.destinations(chore, command)
        self.house_targets = frozenset()
        self.task = self.route(chore["route"]) if "route" in chore else None
        self.overnight_popup = None
        self.empty_stamina = False
        self.tile_count = None
        self.check_task(chore)

    def route(self, name):
        if name not in self.routes:
            self.routes[name] = self.profile.route(name)
        return self.routes[name]

    def load_locations(self):
        locations = {}
        for name, marks in self.profile.raw["locations"].items():
            if not isinstance(marks, list) or not marks:
                raise RouteError(f"Location {name!r} needs at least one mark")
            locations[name] = tuple(self.profile.marks[mark] for mark in marks)
        if not 1 <= len(locations) <= 40:
            raise RouteError("Set up between 1 and 40 calibrated locations")
        return locations

    def load_paths(self):
        paths = self.profile.raw.get("paths", [])
        if not isinstance(paths, list) or len(paths) > 80:
            raise RouteError("Set up at most 80 travel paths")
        result = {name: [] for name in self.locations}
        for path in paths:
            source, destination = path["from"], path["to"]
            if source not in self.locations or destination not in self.locations or source == destination:
                raise RouteError("Travel paths require distinct, calibrated locations")
            if any(leg.destination == destination for leg in result[source]):
                raise RouteError(f"Duplicate travel path: {source} → {destination}")
            route = self.route(path["route"])
            if any(action.kind != "walk" and not presses(action, ("e",)) for action in route.actions):
                raise RouteError("Travel paths may only walk or interact with E; keep chores in their task routes")
            result[source].append(Leg(destination, route))
        return result

    def choose(self, plot):
        chore = self.profile.raw["chores"].get(self.command)
        if chore is None:
            raise RouteError(f"No {self.command} chore configured in {self.profile.path}")
        if self.command == "water-all" and "plots" in chore:
            plots = chore["plots"]
            name = plot or chore.get("default")
            if name not in plots:
                raise RouteError(f"Choose a plot with --plot: {', '.join(sorted(plots))}")
            return plots[name]
        if plot is not None:
            raise RouteError("--plot requires named plots in the water-all profile")
        return chore

    def destinations(self, chore, command):
        destinations = chore.get("at")
        if isinstance(destinations, str):
            destinations = [destinations]
        if not isinstance(destinations, list) or not destinations or any(name not in self.locations for name in destinations):
            raise RouteError(f"{command} needs a calibrated destination")
        return frozenset(destinations)

    def check_task(self, chore):
        """Allow each chore only the kinds of input it needs."""
        command, task = self.command, self.task
        single = len(self.targets) == 1
        steps = task.actions if task is not None else []
        if command in ("go-inside-house", "go-to-farm"):
            if task is not None:
                raise RouteError(f"{command} only travels to its destination; remove the task route")
        elif command == "harvest-crops":
            if not steps or not single:
                raise RouteError("harvest-crops needs one plot waypoint and a harvest route")
            self.tile_count = sum(step.kind == "harvest" for step in steps)
            if not self.tile_count or any(step.kind not in ("walk", "harvest") for step in steps):
                raise RouteError("harvest-crops needs guarded walks and harvest steps")
        elif command == "open-mail":
            if not steps or not single:
                raise RouteError("open-mail needs a mailbox waypoint and task route")
            first, *rest = steps
            if not presses(first, ("e",)) or len(rest) > 1 or any(step.kind != "choice" for step in rest):
                raise RouteError("open-mail must open the mailbox with E, optionally followed by one guarded letter click")
        elif (not steps and self.scan is None) or not single:
            raise RouteError(f"{command} needs a task route or soil scan and exactly one destination")
        elif command == "go-to-sleep":
            self.check_sleep(chore)
        elif self.scan is None:
            self.tile_count = sum(step.kind == "water" for step in steps)
            if not self.tile_count or any(step.kind not in ("walk", "water") and not presses(step, TOOL_KEYS)
                                          for step in steps):
                raise RouteError("water-all must only select a tool, walk within the plot, or water configured tiles")

    def check_sleep(self, chore):
        self.empty_stamina = chore.get("require_empty_stamina", False)
        if type(self.empty_stamina) is not bool:
            raise RouteError("require_empty_stamina must be true or false")
        if "overnight_popup" in chore:
            self.overnight_popup = checked_popup(chore["overnight_popup"], self.profile.marks, self.size)
        entry = self.profile.raw["chores"].get("go-inside-house")
        if entry is not None:
            self.house_targets = self.destinations(entry, "go-inside-house")
        if not presses(self.task.actions[-1], ("e", "enter", "space")):
            raise RouteError("The sleep route must end with a guarded Next Day key press")

    def path_from(self, source):
        if self.house_targets and source not in (self.targets | self.house_targets):
            entry = self._path_to(source, self.house_targets)
            return entry + self._path_to(entry[-1].destination, self.targets)
        return self._path_to(source, self.targets)

    def _path_to(self, source, targets):
        queue = deque([(source, ())])
        visited = {source}
        while queue:
            current, legs = queue.popleft()
            if current in targets:
                return legs
            for leg in self.paths[current]:
                if leg.destination not in visited:
                    visited.add(leg.destination)
                    queue.append((leg.destination, legs + (leg,)))
        raise RouteError(f"No calibrated route from {source} to {', '.join(sorted(targets))}; no input sent")


class ChorePlayer(ScreenPlayer):
    def __init__(self, game, profile, timeout, **timing):
        super().__init__(game, profile.size, timeout, **timing)
        self.profile = profile

    def locate(self, *, expected=None, previous=None):
        for frame in self.frames(previous):
            matches = [name for name, guards in self.profile.locations.items() if shows(frame, guards)]
            if len(matches) > 1:
                raise RouteError(f"Ambiguous location: {', '.join(matches)}; stopped")
            if matches and (expected is None or matches[0] == expected):
                return matches[0]
        if expected is None:
            raise RouteError("No calibrated starting location matched; no input sent")
        raise RouteError(f"Could not verify arrival at {expected}; stopped before the next leg")

    def run_route(self, route, *, verify_final=None):
        player = Player(self.game, route, self.timeout, clock=self.clock, sleep=self.sleep)
        with self.following(player):
            return player.play(execute=True, previous=self.last_frame, quiet=True, verify_final=verify_final)

    def water(self, *, execute, overlay):
        scanner = GridWaterer(self.game, self.capture, self.profile.scan, sleep=self.sleep)
        return scanner.run(self.last_frame, execute=execute, overlay=overlay)

    def sleep_until_saved(self, baseline, date, timeout):
        """Press Next Day once, then wait for the next morning's autosave."""
        popup = self.profile.overnight_popup

        def check_popup():
            nonlocal popup
            if popup is not None and popup.matches(self.capture()):
                self.game.action(popup.words)
                popup = None  # Close it once; never retry an unverified click.

        def verify_save():
            return wait_for_next_date(baseline, date, timeout, clock=self.clock, sleep=self.sleep, normal_sleep=True,
                                      empty_stamina=self.profile.empty_stamina,
                                      on_wait=check_popup if popup is not None else None)

        return self.run_route(self.profile.task, verify_final=verify_save)

    def play(self, *, execute, save=None, save_timeout=25, overlay=None, previous=None):
        profile = self.profile
        command, task, scan = profile.command, profile.task, profile.scan
        source = self.locate(previous=previous)
        legs = profile.path_from(source)
        routes = [leg.route for leg in legs] + ([task] if task is not None else [])
        if sum(step.limit for route in routes for step in route.actions) > 180:
            raise RouteError("Chore would exceed 180 inputs; split it into shorter chores")
        if overlay is not None and scan is None:
            raise RouteError("--scan-overlay requires a screenshot scan profile")
        if not execute:
            if scan is not None and not legs:
                return f"{command}: {source}: {self.water(execute=False, overlay=overlay)}"
            plan = [source, *(leg.destination for leg in legs)]
            plan += ["scan"] if scan is not None else ["task"] if task is not None else []
            return f"{command}: {' → '.join(plan)} (dry run; no input)"

        if command == "go-to-sleep":
            baseline, date = require_autosave(save, profile.autosave)
        for leg in legs:
            self.run_route(leg.route)
            self.locate(expected=leg.destination, previous=self.last_frame)
        if command == "go-to-sleep":
            latest = self.sleep_until_saved(baseline, date, save_timeout)
            return f"go-to-sleep: next morning saved (day {day_number(latest)}, {baseline.path.name})"
        if scan is not None:
            return f"{command}: {self.water(execute=True, overlay=overlay)}"
        if task is not None:
            self.run_route(task)
        if command == "open-mail":
            return f"open-mail: {'letter' if len(task.actions) == 2 else 'inbox'} opened and verified"
        if command == "harvest-crops":
            return f"harvest-crops: verified {profile.tile_count} harvests"
        if command == "water-all":
            return f"water-all: verified {profile.tile_count} configured watering steps (wet tiles skipped)"
        place = legs[-1].destination if legs else source
        return f"{command}: {'arrived at' if legs else 'already at'} {place}"
