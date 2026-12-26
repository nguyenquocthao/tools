# SPDX-License-Identifier: AGPL-3.0-only
"""Plan the flour bakery and run calibrated stages on a private game display."""

import argparse
from dataclasses import dataclass
from fractions import Fraction
import math
from pathlib import Path
import re
import shlex
import sys
import tempfile
import time

from .checks import MistriaError, SaveError, natural, polls
from .command_log import log_command
from .play.routes import read_profile
from .play.session import PrivateGame, add_dry_run
from .saves.days import save_integer
from .saves.files import existing_save, newest_save
from .saves.tracker import find_record, mapping
from .vision.frames import Guard, check_size, crop_frame, load_mark, profile_size, shows, write_png

FLOUR = 200
BREAD = 190
GOAL = 1_000_000
PERKS = {"waste_not_want_not": "Waste Not Want Not", "time_to_eat": "Time To Eat I", "dinner_for_two": "Dinner For Two"}
STAGES = ("day1", "perks", "buy", "bake", "rebake", "ship", "sleep")


class BakeryError(MistriaError):
    """A bakery stage, wallet check, or calibrated action was not safe to continue."""


def estimate(bags, mode):
    refund = Fraction(0 if mode == "none" else 1, 10)
    bonus = Fraction(mode == "both", 20)
    attempts = bags / (1 - refund)
    loaves = attempts * (1 + bonus)
    return attempts, loaves, loaves * BREAD - bags * FLOUR


@dataclass(frozen=True)
class Snapshot:
    day: int | None
    balance: int | None
    perks: frozenset[str]
    cooking_xp: int | None

    @classmethod
    def from_records(cls, records):
        stats = find_record(records, "game_stats", lambda obj: isinstance(obj.get("end_of_day_balance"), list))
        history = stats.get("end_of_day_balance")
        balances = []
        if isinstance(history, list):
            for row in history:
                values = mapping(row)
                day, balance = (save_integer(values.get(key)) for key in ("day", "balance"))
                if day is not None and balance is not None and day >= 0 and balance >= 0:
                    balances.append((day, balance))
        day, balance = max(balances, default=(None, None))
        player = find_record(records, "player", lambda obj: isinstance(obj.get("skill_xp"), dict))
        active = mapping(mapping(player.get("stats")).get("perks_active"))
        xp = mapping(player.get("skill_xp")).get("cooking")
        return cls(day, balance, frozenset(key for key in PERKS if active.get(key) is True), save_integer(xp))


def load_snapshot(path):
    return Snapshot.from_records(existing_save(path).read())


def wait_for_day(path, day, timeout=25):
    for _ in polls(timeout, interval=0.5):
        try:
            latest = load_snapshot(path)
        except (OSError, SaveError):
            continue  # The game may still be writing the save.
        if latest.day is not None and latest.day > day:
            return latest
    raise BakeryError("No new overnight balance in the chosen save. Check the game before running another batch.")


@dataclass(frozen=True)
class Step:
    label: str
    guards: tuple[Guard, ...]
    action: tuple[str, ...]


def action_words(text, size):
    if not isinstance(text, str):
        raise BakeryError("each action must be a command string")
    words = shlex.split(text)
    if not words:
        raise BakeryError("empty action")
    kind, *args = words
    if kind == "click" and len(args) == 2:
        natural(int(args[0]), "click x", 0, size[0] - 1)
        natural(int(args[1]), "click y", 0, size[1] - 1)
    elif kind in {"key", "hold"} and len(args) == (1 if kind == "key" else 2):
        if not re.fullmatch(r"[a-z0-9]+(?:\+[a-z0-9]+)*" if kind == "key" else r"[a-z0-9]+", args[0]):
            raise BakeryError("invalid key name")
        if kind == "hold" and not 0.05 <= float(args[1]) <= 5:
            raise BakeryError("hold duration must be 0.05 to 5 seconds")
    elif kind == "text" and len(args) == 1 and re.fullmatch(r"[A-Za-z0-9 ]{1,40}", args[0]):
        pass
    else:
        raise BakeryError("actions must be click X Y, key KEY, hold KEY SECONDS, or text 'WORDS'")
    return tuple(words)


class Profile:
    def __init__(self, path, stages, *, cycle=False):
        raw = read_profile(path)
        self.size = profile_size(raw)

        def guards(refs):
            if not isinstance(refs, list) or not refs:
                raise BakeryError("every action needs at least one screenshot check")
            return tuple(load_mark(path.parent, ref, self.size, "screenshot check") for ref in refs)

        self.stages = {}
        for stage in stages:
            steps = raw["stages"].get(stage)
            if not isinstance(steps, list) or not steps:
                raise BakeryError(f"No calibrated steps for {stage!r}")
            self.stages[stage] = [Step(item["label"], guards(item["see"]), action_words(item["do"], self.size)) for item in steps]
        if cycle:
            self.lot = natural(raw["lot_bags"], "lot_bags", 1, 9999)
            self.empty = guards(raw["refund_empty"])


class Runner:
    def __init__(self, game, profile, timeout):
        self.game, self.profile, self.timeout = game, profile, timeout

    def match(self, label, *options):
        for _ in polls(self.timeout):
            frame = check_size(self.game.frame(), self.profile.size)
            matched = [i for i, guards in enumerate(options) if shows(frame, guards)]
            if len(matched) == 1:
                return matched[0]
            if matched:
                raise BakeryError(f"Ambiguous screen checks at {label}; nothing was pressed")
        raise BakeryError(f"Stopped before {label}: expected screen not found. Check the game before retrying.")

    def stage(self, name, execute):
        steps = self.profile.stages[name]
        for step in steps if execute else steps[:1]:
            self.match(step.label, step.guards)
            print(f"{name}: {step.label}{'' if execute else ' (matched; no input)'}", flush=True)
            if execute:
                self.game.action(step.action)
                time.sleep(0.25)

    def cycle(self, save, goal, rounds, reserve):
        snapshot = load_snapshot(save)
        for _ in range(rounds):
            if snapshot.balance is None:
                raise BakeryError("No recorded overnight balance. Sleep in-game and select that autosave first.")
            print(f"Saved day {snapshot.day}: {snapshot.balance:,}t / {goal:,}t", flush=True)
            if snapshot.balance >= goal:
                print("Wallet goal reached; no more flour purchased.")
                return
            missing = [PERKS[key] for key in PERKS if key not in snapshot.perks]
            if missing:
                raise BakeryError("Automatic rounds require these enabled perks: " + ", ".join(missing))
            cost = self.profile.lot * FLOUR
            if snapshot.balance - cost < reserve:
                raise BakeryError(f"A {cost:,}t lot would go below the {reserve:,}t reserve. Use a smaller calibrated lot.")
            self.stage("buy", True)
            self.stage("bake", True)
            first = self.profile.stages["rebake"][0]
            for attempt in range(25):
                if self.match("check for refunded flour", self.profile.empty, first.guards) == 0:
                    break
                if attempt == 24:
                    raise BakeryError("Refund loop limit reached; check the remaining flour")
                self.stage("rebake", True)
            self.stage("ship", True)
            self.stage("sleep", True)
            snapshot = wait_for_day(save, snapshot.day)
            if snapshot.balance >= goal:
                print(f"Wallet goal reached: {snapshot.balance:,}t on saved day {snapshot.day}.")
                return
        print(f"Round limit reached; last saved balance: {snapshot.balance:,}t.")


def run(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m fields_of_mistria.bakery", description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    plan = subs.add_parser("plan", help="estimate profit after rebaking all refunds")
    plan.add_argument("--bags", type=int, default=100)
    plan.add_argument("--perks", choices=("none", "refund", "both"), default="both")
    status = subs.add_parser("status", help="read the last overnight balance and baking perks")
    status.add_argument("save", type=Path, nargs="?")
    capture = subs.add_parser("capture", help="capture a private game screen or a guard crop")
    capture.add_argument("output", type=Path)
    capture.add_argument("--crop", type=int, nargs=4, metavar=("X", "Y", "W", "H"))
    stage = subs.add_parser("stage", help="run or check one calibrated stage")
    stage.add_argument("stage", choices=STAGES)
    cycle = subs.add_parser("cycle", help="buy, bake, rebake, ship and sleep up to N times")
    cycle.add_argument("--save", type=Path, required=True, help="exact autosave file (not a directory)")
    cycle.add_argument("--rounds", type=int, required=True)
    cycle.add_argument("--goal", type=int, default=GOAL)
    cycle.add_argument("--reserve", type=int, default=1000)
    for cmd in (capture, stage, cycle):
        cmd.add_argument("--session", default="mistria", help="detached private game session")
    for cmd in (stage, cycle):
        cmd.add_argument("--profile", type=Path, required=True)
        cmd.add_argument("--timeout", type=float, default=8, help="seconds to wait for a screen check")
        add_dry_run(cmd, "only check the first screen; send no input")
    args = parser.parse_args(argv)
    if args.command == "plan":
        bags = natural(args.bags, "bags", high=1_000_000)
        attempts, loaves, profit = estimate(bags, args.perks)
        print(f"Buy {bags:,} flour for {bags * FLOUR:,}t. After reusing refunds, expected "
              f"{float(attempts):,.1f} attempts, {float(loaves):,.1f} loaves, and {float(profit):+,.1f}t profit.")
        return 0
    if args.command == "status":
        save = newest_save(args.save.expanduser() if args.save else None)
        if save is None:
            raise BakeryError("No .sav found; pass the local autosave path")
        stats = Snapshot.from_records(save.read())
        print(f"Save: {save.path}")
        print(f"Last overnight balance: {stats.balance:,}t (day {stats.day})" if stats.balance is not None else "No overnight balance recorded")
        print(f"Cooking XP: {stats.cooking_xp if stats.cooking_xp is not None else 'not recorded'}")
        for key, name in PERKS.items():
            print(f"{name}: {'enabled' if key in stats.perks else 'not confirmed enabled'}")
        return 0

    with tempfile.TemporaryDirectory(prefix="mistria-bakery-") as tmp:
        game = PrivateGame(args.session, Path(tmp))
        if args.command == "capture":
            image = game.frame()
            if args.crop:
                image = crop_frame(image, args.crop)
            write_png(image, args.output)
            print(f"Saved {args.output} ({image.width}x{image.height})")
        else:
            if not math.isfinite(args.timeout) or not 0 <= args.timeout <= 60:
                raise BakeryError("timeout must be between 0 and 60 seconds")
            is_cycle = args.command == "cycle"
            stages = ("buy", "bake", "rebake", "ship", "sleep") if is_cycle else (args.stage,)
            profile = Profile(args.profile.expanduser(), stages, cycle=is_cycle)
            runner = Runner(game, profile, args.timeout)
            if is_cycle and args.execute:
                save = existing_save(args.save, note="cycle needs the game session's autosave")
                runner.cycle(save.path, natural(args.goal, "goal", high=1_000_000_000), natural(args.rounds, "rounds", high=100),
                             natural(args.reserve, "reserve", 0, 1_000_000_000))
            else:
                runner.stage(stages[0], args.execute)
    return 0


def main():
    try:
        return run()
    except KeyboardInterrupt:
        print("Stopped; check the game before resuming.", file=sys.stderr)
        return 130
    except (OSError, ImportError, ValueError, KeyError, TypeError) as exc:
        print(f"Bakery: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    log_command()
    sys.exit(main())
