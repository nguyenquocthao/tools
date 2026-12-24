# SPDX-License-Identifier: AGPL-3.0-only
"""Run short, visually checked routes in a private Fields of Mistria window."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import sys
import tempfile
import time

from .__main__ import SaveFile
from .bakery import Guard, PrivateGame, natural, save_integer
from .save import SaveError


POLL_INTERVAL = 0.25
DAY_SECONDS = 86400


class RouteError(ValueError):
    pass


def sequence(value, length, label):
    if not isinstance(value, list) or len(value) != length:
        raise RouteError(f"{label} must be a list of {length} values")
    return value


def seconds(value, lower, upper, label):
    if type(value) not in (int, float) or not lower <= value <= upper:
        raise RouteError(f"{label} must be between {lower} and {upper} seconds")
    return value


def distinct(image):
    return min(image.size) >= 8 and any(lo != hi for lo, hi in image.getextrema())


def image_rgb(path):
    from PIL import Image

    with Image.open(path) as source:
        return source.convert("RGB")


def crop_frame(frame, rect):
    x, y, w, h = rect
    if not (0 <= x < x + w <= frame.width and 0 <= y < y + h <= frame.height):
        raise RouteError("crop is outside the screenshot")
    return frame.crop((x, y, x + w, y + h))


def save_date(save):
    data = save.read().get("gamedata")
    date = save_integer(data.get("date")) if isinstance(data, dict) else None
    if date is None or date < 0 or date % DAY_SECONDS:
        raise RouteError(f"Unrecognized save date in {save.path}")
    return date


def wait_for_next_date(baseline, date, timeout, *, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + timeout
    while True:
        current = SaveFile.scan(baseline.path)
        if current is not None and current != baseline:
            try:
                latest = save_date(current)
            except (OSError, SaveError):
                pass  # The game may still be writing the save.
            else:
                if latest == date + DAY_SECONDS:
                    return latest
                if latest != date:
                    raise RouteError(f"Expected the next morning, but the save date changed from {date} to {latest}")
        if clock() >= deadline:
            raise RouteError(f"No next-morning save verified at {baseline.path}; check before retrying")
        sleep(POLL_INTERVAL)


def write_png(image, path):
    with path.open("xb") as output:
        image.save(output, "PNG")


@dataclass(frozen=True)
class Action:
    label: str
    kind: str
    before: tuple[Guard, ...]
    after: tuple[Guard, ...]
    words: tuple[str, ...]
    limit: int = 1
    pause: float = 0.35
    skip_if_after: bool = False


class RouteProfile:
    def __init__(self, path):
        self.path = path
        self.raw = json.loads(path.read_text(encoding="utf-8"))
        w, h = sequence(self.raw["size"], 2, "size")
        self.size = natural(w, "width", 1, 4096), natural(h, "height", 1, 4096)
        marks = {}
        for mark, ref in self.raw["marks"].items():
            x, y, filename = sequence(ref, 3, f"mark {mark!r}")
            if not isinstance(filename, str) or Path(filename).name != filename or not filename.endswith(".png"):
                raise RouteError("mark crops must be PNG files beside the profile")
            image = image_rgb(path.parent / filename)
            if not distinct(image):
                raise RouteError(f"mark {mark!r} needs a distinctive crop of at least 8x8 pixels")
            natural(x, f"{mark} x", 0, w - image.width)
            natural(y, f"{mark} y", 0, h - image.height)
            marks[mark] = Guard(x, y, image)

        self.marks = marks

    def route(self, name):
        return Route(self.path, name, profile=self)


class Route:
    def __init__(self, path, name, *, profile=None):
        profile = RouteProfile(path) if profile is None else profile
        self.size = profile.size
        steps = profile.raw["routes"][name]
        if not isinstance(steps, list) or not 1 <= len(steps) <= 60:
            raise RouteError("a route must have between 1 and 60 steps")
        self.actions = [self.parse_action(step, profile.marks) for step in steps]
        if sum(action.limit for action in self.actions) > 90:
            raise RouteError("a route may send at most 90 inputs; split it into shorter routes")

    def parse_action(self, step, marks):
        label, kind = step["label"], step["kind"]
        if not isinstance(label, str) or not label.strip():
            raise RouteError("every step needs a label")

        def cover(key):
            names = step[key]
            if not isinstance(names, list) or not names or any(
                not isinstance(name, str) or name not in marks for name in names
            ):
                raise RouteError(f"{label}: {key} must name existing marks")
            return frozenset(names)

        before, after = cover("before"), cover("after")
        if not before - after or not after - before:
            raise RouteError(f"{label}: before and after must each have a distinguishing mark")
        allowed = {"label", "kind", "before", "after"}
        limit, pause, skip = 1, 0.35, False
        if kind == "dialogue":
            allowed |= {"limit", "pause"}
            limit = natural(step.get("limit", 16), "dialogue press limit", 1, 30)
            pause = seconds(step.get("pause", 1.05), 0.85, 4, "dialogue pause")
            words = ("hold", "e", "0.24")
        elif kind == "walk":
            allowed |= {"key", "seconds"}
            key = step["key"]
            if key not in ("w", "a", "s", "d", "up", "left", "down", "right"):
                raise RouteError(f"{label}: walk requires a movement key")
            duration = seconds(step["seconds"], 0.05, 3, "walk duration")
            words = ("hold", key, str(duration))
        elif kind == "key":
            allowed.add("key")
            key = step["key"]
            if key not in (*"1234567890", "e", "escape", "enter", "space"):
                raise RouteError(f"{label}: key must be a tool hotkey or an interaction key")
            if key in "0123456789":
                allowed.add("skip_if_after")
                skip = step.get("skip_if_after", False)
                if type(skip) is not bool:
                    raise RouteError(f"{label}: skip_if_after must be true or false")
            words = ("hold", key, "0.20")
        elif kind in ("water", "choice"):
            allowed |= {"at", "hold"}
            x, y = sequence(step["at"], 2, "click target")
            natural(x, "click x", 0, self.size[0] - 1)
            natural(y, "click y", 0, self.size[1] - 1)

            def covers_target(guard):
                return guard.x <= x < guard.x + guard.image.width and guard.y <= y < guard.y + guard.image.height

            if kind == "water":
                if not all(any(covers_target(marks[n]) for n in refs) for refs in (before - after, after - before)):
                    raise RouteError(f"{label}: the distinct dry and wet crops must both cover the click point")
                if not any(not covers_target(marks[n]) for n in before & after):
                    raise RouteError(f"{label}: include a shared mark for the selected watering can away from the tile")
            elif not any(covers_target(marks[n]) for n in before - after):
                raise RouteError(f"{label}: include a distinct mark covering the chosen reply")
            duration = seconds(step.get("hold", 0.19 if kind == "water" else 0.24), 0.05, 1, "click hold")
            words = ("mousehold", str(x), str(y), str(duration))
            pause = 0.55
        else:
            raise RouteError(f"{label}: use dialogue, choice, walk, key, or water")
        if extra := step.keys() - allowed:
            raise RouteError(f"{label}: unknown fields: {', '.join(sorted(extra))}")
        return Action(label, kind, tuple(marks[n] for n in sorted(before)), tuple(marks[n] for n in sorted(after)),
                      words, limit, pause, skip)


class Player:
    def __init__(self, game, route, timeout, *, clock=time.monotonic, sleep=time.sleep):
        self.game, self.route, self.timeout = game, route, timeout
        self.clock, self.sleep = clock, sleep
        self.last_frame = None

    def wait(self, action, *, after_only=False, previous=None):
        deadline = None
        while True:
            self.last_frame = frame = previous if previous is not None else self.game.frame()
            if frame.size != self.route.size:
                raise RouteError(f"Display is {frame.size}, not the calibrated {self.route.size}")
            before = all(guard.matches(frame) for guard in action.before)
            after = all(guard.matches(frame) for guard in action.after)
            if before and after:
                raise RouteError(f"{action.label}: both screen states matched; choose more distinctive marks")
            if after:
                return "after"
            if before and not after_only:
                return "before"
            if previous is not None:
                # An immediately preceding verified frame can satisfy the next step.
                # A mismatch is not an error until a fresh frame has been checked.
                previous = None
                continue
            if deadline is None:
                deadline = self.clock() + self.timeout
            if self.clock() >= deadline:
                if after_only:
                    raise RouteError(f"{action.label}: input sent, but result not verified; no input retried")
                raise RouteError(f"{action.label}: no expected screen; no input sent at this check")
            self.sleep(POLL_INTERVAL)

    def play(self, *, execute, previous=None, quiet=False):
        for action in self.route.actions if execute else self.route.actions[:1]:
            state = self.wait(action, previous=previous)
            if state == "after" and action.kind not in ("dialogue", "water") and not action.skip_if_after:
                raise RouteError(f"{action.label}: at the destination rather than the starting screen; no input sent")
            if not execute:
                print(f"{action.label}: {state} matched (dry run; no input)", flush=True)
                return
            if state == "after":
                if not quiet:
                    print(f"{action.label}: already complete", flush=True)
                previous = None
                continue
            if action.kind == "dialogue":
                for _ in range(action.limit):
                    self.game.action(action.words)
                    self.sleep(action.pause)
                    if self.wait(action) == "after":
                        break
                else:
                    raise RouteError(f"{action.label}: dialogue press limit reached before the end marker")
            else:
                self.game.action(action.words)
                self.sleep(action.pause)
                self.wait(action, after_only=True)
            previous = self.last_frame
            if not quiet:
                print(f"{action.label}: verified", flush=True)


def run(argv=None):
    from .chores import CHORES, ChorePlayer, ChoreProfile, default_profile

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture", help="save a private screenshot without sending game input")
    capture.add_argument("output", type=Path)
    crop = commands.add_parser("crop", help="extract a profile mark from a screenshot")
    crop.add_argument("frame", type=Path)
    crop.add_argument("output", type=Path)
    crop.add_argument("rect", type=int, nargs=4, metavar="N", help="left top width height, in native screenshot pixels")
    play = commands.add_parser("run", help="check a route's first screen, or run it with --execute")
    play.add_argument("profile", type=Path)
    play.add_argument("route")
    play.add_argument("--execute", action="store_true", help="send input after matching each expected screen")
    play.add_argument("--timeout", type=float, default=5, help="seconds to wait for each screen (0 to 30)")
    play.add_argument("--stop-frame", type=Path, help="write the last screenshot on a failed check, without overwriting")
    play.add_argument("--stop-crop", type=int, nargs=4, metavar="N", help="save only this left top width height crop of the stop frame")
    play.add_argument("--next-day-save", type=Path, help="verify this autosave advances one day after the route")
    play.add_argument("--save-timeout", type=float, default=25, help="seconds to wait for the autosave (0 to 60)")
    walk = commands.add_parser("walk-to", help="track a destination in the current screenshot and walk towards it")
    walk.add_argument("target", type=int, nargs=2, metavar="PIXEL", help="destination X Y in native screenshot pixels")
    walk.add_argument("--player", type=int, nargs=2, metavar="PIXEL", help="player's feet X Y (default: screen center)")
    walk.add_argument("--landmark", type=int, nargs=2, metavar="PIXEL", help="distinctive feature X Y near the destination")
    walk.add_argument("--patch", type=int, default=40, help="landmark crop width and height (16 to 128 pixels)")
    walk.add_argument("--tolerance", type=int, default=16, help="arrival tolerance in each axis (5 to 64 pixels)")
    walk.add_argument("--steps", type=int, default=30, help="maximum movement inputs (1 to 60)")
    walk.add_argument("--execute", action="store_true", help="send movement inputs; otherwise only check the screenshot")
    walk.add_argument("--stop-frame", type=Path, help="write the last screenshot on a failed check, without overwriting")
    walk.add_argument("--stop-crop", type=int, nargs=4, metavar="N", help="save only this left top width height crop of the stop frame")
    chores = []
    for name, help_text in CHORES.items():
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("--profile", type=Path, default=default_profile(), help="calibrated chores profile")
        cmd.add_argument("--execute", action="store_true", help="send input; otherwise preview the route")
        cmd.add_argument("--timeout", type=float, default=5, help="seconds to wait for each screen (0 to 30)")
        cmd.add_argument("--stop-frame", type=Path, help="save the last screenshot on a failed check")
        cmd.add_argument("--stop-crop", type=int, nargs=4, metavar="N", help="save only the specified crop of the stop frame")
        if name == "go-to-sleep":
            cmd.add_argument("--save", type=Path, help="existing autosave for this session (overrides profile)")
            cmd.add_argument("--save-timeout", type=float, default=25, help="seconds to wait for the autosave (0 to 60)")
        chores.append(cmd)
    for cmd in (capture, play, walk, *chores):
        cmd.add_argument("--session", default="mistria", help="detached private window-control session")
    args = parser.parse_args(argv)
    if args.command not in ("crop", "capture") and args.stop_crop and not args.stop_frame:
        parser.error("--stop-crop requires --stop-frame")
    if args.command == "run" and args.next_day_save and not args.execute:
        parser.error("--next-day-save requires --execute")
    player = None
    try:
        if args.command == "crop":
            frame = image_rgb(args.frame)
            x, y, _, _ = args.rect
            mark = crop_frame(frame, args.rect)
            if args.output.suffix != ".png" or not distinct(mark):
                raise RouteError("use a .png output and a distinctive crop of at least 8x8 pixels")
            write_png(mark, args.output)
            print(json.dumps([x, y, args.output.name]))
            return 0
        with tempfile.TemporaryDirectory(prefix="mistria-play-") as scratch:
            game = PrivateGame(args.session, Path(scratch))
            if args.command == "capture":
                frame = game.frame()
                write_png(frame, args.output)
                print(f"Saved {args.output} ({frame.width}x{frame.height})")
            elif args.command == "walk-to":
                from .walk import Walker

                player = Walker(game)
                print(player.walk(tuple(args.target), player=args.player, feature=args.landmark,
                                  patch=natural(args.patch, "landmark crop width", 16, 128),
                                  tolerance=natural(args.tolerance, "arrival tolerance", 5, 64),
                                  steps=natural(args.steps, "movement input limit", 1, 60), execute=args.execute))
            elif args.command in CHORES:
                path = args.profile.expanduser()
                if not path.is_file():
                    raise RouteError(f"No chores profile at {path}; see fields_of_mistria/PLAY.md for setup")
                profile = ChoreProfile(RouteProfile(path), args.command)
                player = ChorePlayer(game, profile, seconds(args.timeout, 0, 30, "screen timeout"))
                result = player.play(execute=args.execute, save=getattr(args, "save", None),
                                     save_timeout=seconds(getattr(args, "save_timeout", 25), 0, 60, "save timeout"))
                print(result, flush=True)
            else:
                timeout = seconds(args.timeout, 0, 30, "screen timeout")
                baseline = None
                if args.next_day_save:
                    save_timeout = seconds(args.save_timeout, 0, 60, "save timeout")
                    baseline = SaveFile.scan(args.next_day_save.expanduser())
                    if baseline is None:
                        raise RouteError("--next-day-save must point to an existing autosave file")
                    date = save_date(baseline)
                player = Player(game, Route(args.profile, args.route), timeout)
                player.play(execute=args.execute)
                if baseline is not None:
                    latest = wait_for_next_date(baseline, date, save_timeout)
                    print(f"Next morning saved: day {latest // DAY_SECONDS + 1} ({baseline.path.name})", flush=True)
        return 0
    except (ValueError, KeyError, TypeError, AttributeError, OSError, ImportError, KeyboardInterrupt) as exc:
        print(f"Stopped: {exc or 'interrupted'}", file=sys.stderr)
        if player and player.last_frame is not None and args.stop_frame:
            try:
                frame = player.last_frame
                if args.stop_crop:
                    frame = crop_frame(frame, args.stop_crop)
                write_png(frame, args.stop_frame)
                print(f"Last screenshot: {args.stop_frame}", file=sys.stderr)
            except (OSError, RouteError) as error:
                print(f"Could not save stop frame: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(run())
