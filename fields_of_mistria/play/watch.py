# SPDX-License-Identifier: AGPL-3.0-only
"""Run calibrated chores back-to-back for an uninterrupted watch-along."""

from contextlib import nullcontext
import time

from ..checks import RouteError, polls
from ..saves.days import RAIN, day_number, require_autosave, saved_weather
from ..vision.clock import FarmClock, SIZE, clock_label, parse_cutoff
from .chores import CHORES, ChorePlayer, ChoreProfile
from .farming import Farm, FarmPlayer
from .player import Player, ScreenPlayer
from .session import ClockGuard, WorkCutoff, managed_pause

DAWN = 6 * 60
FARM = "farm:"


class WatchRun(ScreenPlayer):
    def __init__(self, game, profile, names, *, timeout, plot=None):
        super().__init__(game, profile.size, timeout, clock=time.monotonic, sleep=time.sleep)
        if not 1 <= len(names) <= 12:
            raise RouteError("Use between 1 and 12 watch-run steps")
        if "go-to-sleep" in names[:-1]:
            raise RouteError("go-to-sleep must be the final step")
        if plot is not None and "water-all" not in names:
            raise RouteError("--plot requires a water-all step")
        self.profile, self.names, self.plot = profile, tuple(names), plot
        self.ends_with_sleep = self.names[-1] == "go-to-sleep"
        self.farm = None  # Knows where Rowan is, so one player serves every farm step.
        if any(name.startswith(FARM) for name in names):
            self.farm = self.player(FarmPlayer, Farm(profile))

    def configured_steps(self, names):
        for name in names:
            if name in CHORES:
                yield name, ChoreProfile(self.profile, name, plot=self.plot if name == "water-all" else None)
            elif name.startswith("route:") and (route := name.partition(":")[2]):
                if route not in self.profile.raw.get("routes", {}):
                    raise RouteError(f"No configured route named {route}")
                yield name, self.profile.route(route)
            elif name.startswith(FARM):
                yield name, self.farm.farm.route(name.removeprefix(FARM))
            else:
                raise RouteError(f"Unknown watch-run step {name}; use a chore, route:NAME, or farm:NAME")

    def player(self, kind, config):
        return kind(self.game, config, self.timeout, clock=self.clock, sleep=self.sleep)

    def step(self, name, config, *, execute, save, save_timeout):
        if name in CHORES:
            with self.following(self.player(ChorePlayer, config)) as player:
                print(player.play(execute=execute, save=save, save_timeout=save_timeout,
                                  previous=self.last_frame), flush=True)
        elif name.startswith(FARM):
            self.farm.game = self.game
            with self.following(self.farm) as player:
                player.play(config, execute=execute, previous=self.last_frame)
        else:
            with self.following(self.player(Player, config)) as player:
                player.play(execute=execute, previous=self.last_frame)

    def check_options(self, *, save, expect_day, skip_rain_water, work_until, morning_start):
        if save is not None and not self.ends_with_sleep:
            raise RouteError("--save requires go-to-sleep as the final step")
        if expect_day is not None and not self.ends_with_sleep:
            raise RouteError("--expect-day requires go-to-sleep as the final step")
        if morning_start is not None and (expect_day is None or work_until is None):
            raise RouteError("A guarded day requires an expected day and work cutoff")
        if skip_rain_water and (expect_day is None or "water-all" not in self.names):
            raise RouteError("--skip-rain-water requires --expect-day and a water-all step")

    def check_day(self, save, expect_day):
        """Require the expected saved day before capturing a screen or resuming the game."""
        baseline, date = require_autosave(save, ChoreProfile(self.profile, "go-to-sleep").autosave)
        if (day := day_number(date)) != expect_day:
            raise RouteError(f"Expected save day {expect_day}, found day {day}; no input sent")
        return baseline, date

    def rainy(self, baseline, date):
        weather = saved_weather(baseline, date)
        rain = weather in RAIN
        print(f"Day {day_number(date)}: saved forecast is {weather or 'unknown'}; "
              f"{'skipping outdoor' if rain else 'keeping'} watering.", flush=True)
        return rain

    def check_return(self, bedtime):
        """Before any work, require a calibrated way to bed from every known location."""
        if bedtime.size != SIZE:
            raise RouteError("--work-until needs the native 1280x800 English 12-hour HUD")
        for start in bedtime.locations:
            bedtime.path_from(start)

    def check_way_home(self, steps):
        """Farm steps must follow on from each other and end where the way home starts."""
        farm = [config for name, config in steps if name.startswith(FARM)]
        if not farm:
            return
        if len(farm) < 2 or not steps[-2][0].startswith(FARM):
            raise RouteError("A day with farm steps needs a farm route home just before go-to-sleep")
        for before, after in zip(farm, farm[1:]):
            if before.end != after.start:
                raise RouteError(f"Farm route {before.name} ends at {before.end}, but {after.name} starts at {after.start}")

    def check_morning(self, bedtime, start, reader, *, saved=False, minute=DAWN, woken=False):
        locator = self.player(ChorePlayer, bedtime)
        for _ in polls(self.timeout if saved or woken else 0, clock=self.clock, sleep=self.sleep):
            try:
                with self.following(locator):
                    locator.locate(expected=start)
            except RouteError as exc:
                if saved:
                    raise RouteError(f"Next day saved, but the new morning view did not settle: {exc}") from exc
                raise
            if reader.read(self.last_frame) == minute:
                return
        prefix = "Next day saved, but the morning HUD" if saved else "Morning HUD"
        raise RouteError(f"{prefix} is not verified at {clock_label(minute)}; no further input sent")

    def run_steps(self, steps, guard, saving):
        # The last farm step is the way home, and it must run even after the cutoff.
        final = 2 if self.farm is not None and self.ends_with_sleep else 1
        for index, (name, config) in enumerate(steps, 1):
            if guard is not None and index > len(steps) - final and self.ends_with_sleep:
                guard.active = False
            print(f"[{index}/{len(steps)}] {name}", flush=True)
            try:
                self.step(name, config, execute=True, **saving)
            except WorkCutoff as exc:
                print(f"{exc}; skipping remaining work and checking the calibrated return.", flush=True)
                guard.active = False
                if final == 2:
                    self.farm.retrace()
                for step in steps[-final:]:
                    self.step(*step, execute=True, **saving)
                return

    def play(self, *, execute, save=None, save_timeout=25, manage_pause=False,
             expect_day=None, skip_rain_water=False, work_until=None, morning_start=None,
             opens=DAWN, wake=None):
        self.check_options(save=save, expect_day=expect_day, skip_rain_water=skip_rain_water,
                           work_until=work_until, morning_start=morning_start)
        skipped = ()
        if expect_day is not None:
            baseline, date = self.check_day(save, expect_day)
            save = baseline.path
            if skip_rain_water and self.rainy(baseline, date):
                skipped = ("water-all",)
        names = tuple(name for name in self.names if name not in skipped)
        # Validate even a planned step that rain would skip. An uncalibrated
        # day must not become runnable just because today's forecast is wet.
        steps = tuple(self.configured_steps(self.names if morning_start is not None else names))
        steps = tuple(step for step in steps if step[0] not in skipped)
        guard = reader = None
        bedtime = steps[-1][1]
        saving = {"save": save, "save_timeout": save_timeout}
        if work_until is not None:
            cutoff = parse_cutoff(work_until)
            if not self.ends_with_sleep or expect_day is None or (execute and not manage_pause):
                raise RouteError("--work-until needs --expect-day, final go-to-sleep, and managed pause for execution")
            self.check_return(bedtime)
            self.check_way_home(steps)
            if execute or morning_start is not None:
                reader = FarmClock()
                guard = ClockGuard(self.game, reader, cutoff, now=self.clock) if execute else None
            if morning_start is not None:
                if morning_start not in bedtime.locations:
                    raise RouteError(f"Unknown morning location {morning_start}")
                if wake is not None:
                    # A message covers the morning view until the wake route closes it.
                    wake = self.profile.route(wake)
                    self.step("route:wake", wake, execute=False, **saving)
                else:
                    self.check_morning(bedtime, morning_start, reader, minute=opens)
                    self.step(*steps[0], execute=False, **saving)
        if not execute:
            print("Plan: " + " → ".join(names), flush=True)
            if morning_start is None:
                self.step(*steps[0], execute=False, **saving)
            print("Only the first step's starting view was checked; no input sent.", flush=True)
            return
        if self.ends_with_sleep and expect_day is None:
            # Don't send any input or resume the clock if the final step can't save.
            saving["save"] = require_autosave(save, bedtime.autosave)[0].path
        original = self.game
        with managed_pause(original.session) if manage_pause else nullcontext():
            if guard is not None:
                self.game = guard
                if wake is not None:
                    guard.active = False
                    self.step("route:wake", wake, execute=True, **saving)
                    self.check_morning(bedtime, morning_start, reader, minute=opens, woken=True)
                    guard.active = True
                if self.last_frame is not None:
                    guard.observe(self.last_frame)
            try:
                self.run_steps(steps, guard, saving)
                if morning_start is not None:
                    self.check_morning(bedtime, morning_start, reader, saved=True)
            finally:
                self.game = original
