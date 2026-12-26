# SPDX-License-Identifier: AGPL-3.0-only
"""Load calibrated profiles: marks, and routes whose every input has screen checks."""

from dataclasses import dataclass
import json
import os
from pathlib import Path

from ..checks import RouteError, natural, seconds, sequence
from ..vision.frames import Guard, load_mark, profile_size, shows

GUIDE = "fields_of_mistria/docs/PLAY.md"
MOVES = ("w", "a", "s", "d", "up", "left", "down", "right")
TOOL_KEYS = "1234567890"
STEP_KINDS = ("dialogue", "choice", "walk", "key", "water", "harvest")


def default_profile(name="chores.json"):
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "fields_of_mistria" / name


def read_profile(path):
    return json.loads(path.read_text(encoding="utf-8"))


def configured_autosave(path, raw):
    """The profile's autosave, relative to the profile unless it is absolute."""
    value = raw.get("autosave")
    return path.parent / Path(value).expanduser() if value else None


def screen_point(value, size, label, name):
    x, y = sequence(value, 2, label)
    return natural(x, f"{name} x", 0, size[0] - 1), natural(y, f"{name} y", 0, size[1] - 1)


def mouse_hold(point, duration):
    return "mousehold", str(point[0]), str(point[1]), str(duration)


@dataclass(frozen=True)
class Popup:
    guards: tuple
    words: tuple

    def matches(self, frame):
        return shows(frame, self.guards)


def checked_popup(raw, marks, size):
    point = screen_point(raw["at"], size, "popup close button", "popup")
    names = raw["before"]
    guards = tuple(marks[name] for name in names) if isinstance(names, list) and 2 <= len(names) <= 8 else ()
    if {guard.covers(point) for guard in guards} != {False, True}:
        raise RouteError("Popup close requires a button and a separate modal mark")
    return Popup(guards, mouse_hold(point, 0.25))


@dataclass(frozen=True)
class Action:
    """One input, sent once, with the screens required before and after it."""

    label: str
    kind: str
    before: tuple[Guard, ...]
    after: tuple[Guard, ...]
    words: tuple[str, ...]
    limit: int = 1
    pause: float = 0.35
    skip_if_after: bool = False
    popup: Popup | None = None
    tile: tuple | None = None


class RouteProfile:
    def __init__(self, path):
        self.path = path
        self.raw = read_profile(path)
        self.size = profile_size(self.raw)
        self.autosave = configured_autosave(path, self.raw)
        self.marks = {name: load_mark(path.parent, ref, self.size, f"mark {name!r}")
                      for name, ref in self.raw["marks"].items()}

    @classmethod
    def load(cls, path, kind):
        path = path.expanduser()
        if not path.is_file():
            raise RouteError(f"No {kind} profile at {path}; see {GUIDE} for setup")
        return cls(path)

    def route(self, name):
        return Route(self.path, name, profile=self)


class Route:
    def __init__(self, path, name, *, profile=None):
        profile = RouteProfile(path) if profile is None else profile
        self.size = profile.size
        steps = profile.raw["routes"][name]
        if not isinstance(steps, list) or not 1 <= len(steps) <= 60:
            raise RouteError("a route must have between 1 and 60 steps")
        self.actions = [parse_step(step, profile.marks, self.size) for step in steps]
        if sum(action.limit for action in self.actions) > 90:
            raise RouteError("a route may send at most 90 inputs; split it into shorter routes")


def parse_step(step, marks, size):
    """Check one route step and turn it into the exact input it may send."""
    label, kind = step["label"], step["kind"]
    if not isinstance(label, str) or not label.strip():
        raise RouteError("every step needs a label")
    if kind not in STEP_KINDS:
        raise RouteError(f"{label}: use {', '.join(STEP_KINDS[:-1])}, or {STEP_KINDS[-1]}")

    def mark_names(key):
        names = step[key]
        if not isinstance(names, list) or not names or any(
            not isinstance(name, str) or name not in marks for name in names
        ):
            raise RouteError(f"{label}: {key} must name existing marks")
        return frozenset(names)

    before, after = mark_names("before"), mark_names("after")
    if not before - after or not after - before:
        raise RouteError(f"{label}: before and after must each have a distinguishing mark")
    fields = {"label", "kind", "before", "after"}
    options = {}
    if kind == "dialogue":
        fields |= {"limit", "pause"}
        options["limit"] = natural(step.get("limit", 16), "dialogue press limit", 1, 30)
        options["pause"] = seconds(step.get("pause", 1.05), 0.85, 4, "dialogue pause")
        words = ("hold", "e", "0.24")
    elif kind == "walk":
        fields |= {"key", "seconds"}
        if step["key"] not in MOVES:
            raise RouteError(f"{label}: walk requires a movement key")
        words = ("hold", step["key"], str(seconds(step["seconds"], 0.05, 3, "walk duration")))
    elif kind == "key":
        fields.add("key")
        key = step["key"]
        if key not in (*TOOL_KEYS, "e", "escape", "enter", "space"):
            raise RouteError(f"{label}: key must be a tool hotkey or an interaction key")
        if key in TOOL_KEYS:
            fields.add("skip_if_after")
            options["skip_if_after"] = skip = step.get("skip_if_after", False)
            if type(skip) is not bool:
                raise RouteError(f"{label}: skip_if_after must be true or false")
        words = ("hold", key, "0.20")
    else:
        fields |= {"at", "hold"}
        point = screen_point(step["at"], size, "click target", "click")
        duration = seconds(step.get("hold", 0.46 if kind == "water" else 0.24), 0.05, 1, "click hold")
        options["pause"] = 0.55
        words = mouse_hold(point, duration)

        def covering(names):
            """Which of these marks are on the target, and which are elsewhere."""
            return {marks[name].covers(point) for name in names}

        if kind == "choice":
            if True not in covering(before - after):
                raise RouteError(f"{label}: include a distinct mark covering the chosen reply")
        elif True not in covering(before - after) or True not in covering(after - before):
            raise RouteError(f"{label}: the distinct before and after crops must both cover the tile")
        elif kind == "water":
            if False not in covering(before & after):
                raise RouteError(f"{label}: include a shared mark for the selected watering can away from the tile")
        else:
            fields.add("popup")
            if False not in covering(before - after):
                raise RouteError(f"{label}: include a separate Harvest prompt mark")
            words, options["tile"] = ("hold", "e", str(duration)), point
            if "popup" in step:
                options["popup"] = checked_popup(step["popup"], marks, size)
    if extra := step.keys() - fields:
        raise RouteError(f"{label}: unknown fields: {', '.join(sorted(extra))}")
    return Action(label, kind, tuple(marks[n] for n in sorted(before)), tuple(marks[n] for n in sorted(after)),
                  words, **options)
