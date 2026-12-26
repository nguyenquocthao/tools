# SPDX-License-Identifier: AGPL-3.0-only
"""Work around the farm by map position: walk, clear, water, and answer prompts.

Positions are game pixels on the farm map: a saved object's coordinate times 8.
A saved reference view gives the first position, and the camera's measured
movement updates it after every input.
"""

from dataclasses import dataclass

from ..checks import RouteError, natural, polls, sequence
from ..vision.camera import AGREEMENT, SCALE, SIZE, camera_shift, game_pixels, place_shift
from ..vision.frames import image_rgb
from ..vision.hud import new_item_card, prompt_shown, tool_selected
from ..vision.soil import daylight, soil_state
from ..vision.status import vitals
from .player import Player, ScreenPlayer
from .routes import mouse_hold

DIRECTIONS = ("w", "a", "s", "d")
SPEED = 120  # game pixels a second
HOLD_EXTRA = 0.1  # a held key stays down about this much longer than asked
TOLERANCE = 9  # the shortest tap moves about 16 game pixels
REACH = 30  # a tool works on the tile beside Rowan, or a trunk just past it
SPARE_SWINGS = 3  # a swing that misses costs no stamina
PATCH = 5  # half the width of the square compared at a target
ROWAN = (-8, -29, 8, 2)  # left, top, right, bottom around the screen centre
FIELDS = {
    "walk": {"walk"}, "tool": {"tool"}, "clear": {"clear", "hits", "watch"}, "water": {"water"},
    "press": {"press"}, "face": {"face"}, "route": {"route"}, "cross": {"cross", "to", "press"},
}


@dataclass(frozen=True)
class Place:
    """A saved view whose map position is known."""

    at: tuple
    view: tuple
    image: object = None


@dataclass(frozen=True)
class Step:
    kind: str
    label: str
    at: tuple | None = None
    slot: int = 0
    hits: int = 0
    watch: tuple | None = None
    prompt: object = None
    key: str | None = None
    route: object = None
    place: str | None = None


def map_point(value, label):
    x, y = sequence(value, 2, label)
    return natural(x, f"{label} x", 0, 4096), natural(y, f"{label} y", 0, 4096)


class Blocked(RouteError):
    """Something stopped Rowan while this key was held."""

    def __init__(self, message, key):
        super().__init__(message)
        self.key = key


class Farm:
    """The profile's farm section: places, prompts, and named farm routes."""

    def __init__(self, profile):
        raw = profile.raw.get("farm")
        if not isinstance(raw, dict):
            raise RouteError("farm:NAME steps need a farm section in the profile")
        if profile.size != SIZE:
            raise RouteError("Farm routes need the native 1280x800 display")
        self.profile = profile
        self.places = {}
        for name, place in raw["places"].items():
            filename = place["view"]
            if not isinstance(filename, str) or "/" in filename or not filename.endswith(".png"):
                raise RouteError(f"Place {name!r} needs a PNG screenshot beside the profile")
            image = image_rgb(profile.path.parent / filename)
            self.places[name] = Place(map_point(place["at"], f"place {name!r}"), game_pixels(image), image)
        self.prompts = {name: profile.marks[mark] for name, mark in raw["prompts"].items()}
        self.close_key = profile.marks[raw["close_key"]]
        self.can_slot = natural(raw.get("can_slot", 4), "watering can slot", 1, 9)
        self.routes = raw["routes"]

    def route(self, name):
        if name not in self.routes:
            raise RouteError(f"No configured farm route named {name}")
        return FarmRoute(self, name, self.routes[name])

    def place(self, name):
        if name not in self.places:
            raise RouteError(f"Unknown farm place {name!r}")
        return name


class FarmRoute:
    def __init__(self, farm, name, raw):
        if not isinstance(raw, dict) or raw.keys() != {"from", "steps"}:
            raise RouteError(f"Farm route {name} needs a starting place and steps")
        steps = raw["steps"]
        if not isinstance(steps, list) or not 1 <= len(steps) <= 90:
            raise RouteError(f"Farm route {name} needs between 1 and 90 steps")
        self.name, self.start = name, farm.place(raw["from"])
        self.steps = tuple(self.parse(farm, step) for step in steps)
        self.end = next((step.place for step in reversed(self.steps) if step.place), self.start)

    def parse(self, farm, raw):
        # A crossing may also name the prompt that opens its door, so look for it first.
        kind = next((kind for kind in reversed(FIELDS) if kind in raw), None) if isinstance(raw, dict) else None
        if kind is None or raw.keys() - FIELDS[kind]:
            raise RouteError(f"Farm route {self.name}: unrecognized step {raw}")
        value = raw[kind]
        label = f"{self.name}: {kind} {value}"
        options = {}
        if kind in ("walk", "clear", "water"):
            options["at"] = map_point(value, label)
            if kind == "clear":
                options["hits"] = natural(raw["hits"], f"{label} hits", 1, 8)
                # A trunk looks like its stump, so a tree's step watches its leaves.
                options["watch"] = map_point(raw["watch"], f"{label} watch") if "watch" in raw else options["at"]
        elif kind == "tool":
            options["slot"] = natural(value, "tool slot", 1, 9)
        elif kind == "route":
            options["route"] = farm.profile.route(value)
        if "press" in raw:
            if raw["press"] not in farm.prompts:
                raise RouteError(f"{label}: no prompt named {raw['press']!r}")
            options["prompt"] = farm.prompts[raw["press"]]
        if kind in ("cross", "face"):
            options["key"] = value
            if value not in DIRECTIONS:
                raise RouteError(f"{label}: use w, a, s, or d")
        if kind == "cross":
            options["place"] = farm.place(raw["to"])
        return Step(kind, label, **options)


class FarmPlayer(ScreenPlayer):
    """Keep Rowan's map position across a day's farm routes."""

    def __init__(self, game, farm, timeout, **timing):
        super().__init__(game, SIZE, timeout, **timing)
        self.farm = farm
        self.place = self.at = self.view = None
        self.trail = []

    # Looking

    def farm_view(self):
        """Capture the farm, closing the card that a first-time item opens."""
        for _ in range(3):
            frame = self.capture()
            if not new_item_card(frame, self.farm.close_key):
                break
            self.game.action(("hold", "escape", "0.05"))
            self.sleep(0.5)
        return game_pixels(frame)

    def look(self):
        """Update the position from the camera, and return how far it moved."""
        # A card or menu covers the farm while it fades, so give it a moment.
        for _ in polls(2, clock=self.clock, sleep=self.sleep):
            view = self.farm_view()
            shift, score = camera_shift(self.view, view)
            if score < AGREEMENT:
                shift = self.find_again(view)
            if shift is not None:
                self.view = view
                self.at = self.at[0] + shift[0], self.at[1] + shift[1]
                return shift
        raise RouteError(f"Lost track of the farm near {self.at}; stopped")

    def find_again(self, view):
        """How far the camera moved to a view that doesn't match the last one, if known."""
        return None

    def settle(self):
        """The camera trails Rowan, so wait until it stops."""
        for _ in polls(2, clock=self.clock, sleep=self.sleep, interval=0.08):
            if self.look() == (0, 0):
                return
        raise RouteError(f"The camera did not settle near {self.at}; stopped")

    def arrive(self, name, timeout):
        """Take the position from a place's saved view, once two looks agree."""
        place, last = self.farm.places[name], None
        for _ in polls(timeout, clock=self.clock, sleep=self.sleep):
            view = self.farm_view()
            shift = place_shift(place.view, view)
            if shift is not None and shift == last:
                self.place, self.view = name, view
                self.at = place.at[0] + shift[0], place.at[1] + shift[1]
                self.trail = [self.at]
                return
            last = shift
        raise RouteError(f"Could not verify arrival at {name}; stopped")

    def patch(self, target):
        """The colors of the last view in a square around a map position."""
        import numpy as np

        across, down = target[0] - self.at[0], target[1] - self.at[1]
        left, top, right, bottom = ROWAN
        behind = left - PATCH < across < right + PATCH and top - PATCH < down < bottom + PATCH
        column, row = SIZE[0] // SCALE // 2 + across, SIZE[1] // SCALE // 2 + down
        area = slice(row - PATCH, row + PATCH), slice(column - PATCH, column + PATCH)
        # In color, because gray rock and bare soil can be equally bright.
        colors = np.asarray(self.last_frame)[SCALE // 2::SCALE, SCALE // 2::SCALE][area].astype(int)
        if behind or row < PATCH or column < PATCH or colors.shape != (2 * PATCH, 2 * PATCH, 3):
            raise RouteError(f"{target} is hidden from {self.at}; no tool used")
        return colors

    def soil(self, target):
        """Return dry, wet, or None when the soil at a map position isn't clear."""
        place = self.farm.places[self.place]
        view = daylight(place.image, self.last_frame, (self.at[0] - place.at[0], self.at[1] - place.at[1]))
        if view is None:
            return None
        column, row = SIZE[0] // SCALE // 2 + target[0] - self.at[0], SIZE[1] // SCALE // 2 + target[1] - self.at[1]
        return soil_state(view, column, row)

    # Inputs

    def walk(self, target, *, record=True):
        axis = None
        for _ in range(12):
            gaps = target[0] - self.at[0], target[1] - self.at[1]
            longer = 0 if abs(gaps[0]) >= abs(gaps[1]) else 1
            if abs(gaps[longer]) <= TOLERANCE:
                break
            if record and axis is not None and longer != axis:
                self.trail.append(self.at)
            axis, start = longer, self.at
            key = (("a", "d"), ("w", "s"))[axis][gaps[axis] > 0]
            duration = min(1.5, max(0.05, abs(gaps[axis]) / SPEED - HOLD_EXTRA))
            self.game.action(("hold", key, f"{duration:.3f}"))
            self.settle()
            if (self.at[axis] - start[axis]) * (1 if gaps[axis] > 0 else -1) < 2:
                raise Blocked(f"Blocked at {self.at} on the way to {target}; stopped", key)
        else:
            raise RouteError(f"Did not reach {target}; stopped at {self.at}")
        if record:
            self.trail.append(self.at)

    def swing(self, target, duration):
        if max(abs(target[0] - self.at[0]), abs(target[1] - self.at[1])) > REACH:
            raise RouteError(f"Target {target} is out of reach from {self.at}; no tool used")
        point = (SIZE[0] // 2 + (target[0] - self.at[0]) * SCALE, SIZE[1] // 2 + (target[1] - self.at[1]) * SCALE)
        self.game.action(mouse_hold(point, duration))
        self.sleep(0.6)
        self.settle()

    def clear(self, step):
        """Swing until the target is gone, with a few spare swings for misses."""
        import numpy as np

        before = self.patch(step.watch)

        def gone():
            return float((np.abs(self.patch(step.watch) - before).max(axis=2) > 12).mean()) >= 0.4

        for _ in range(step.hits + SPARE_SWINGS):
            self.swing(step.at, 0.3)
            if gone():
                # Look again, in case the tool or a falling tree was in the way.
                self.sleep(0.4)
                self.settle()
                if gone():
                    return
        raise RouteError(f"{step.label}: still there after {step.hits + SPARE_SWINGS} swings; stopped")

    def water(self, step):
        dry = float(self.patch(step.at).mean())
        for _ in range(1 + SPARE_SWINGS):
            self.swing(step.at, 0.46)
            if float(self.patch(step.at).mean()) <= dry * 0.88:
                return
        raise RouteError(f"{step.label}: the soil did not darken; stopped")

    def select(self, step):
        if tool_selected(self.last_frame, step.slot):
            return
        self.game.action(("hold", str(step.slot), "0.05"))
        for _ in polls(self.timeout, clock=self.clock, sleep=self.sleep):
            self.look()
            if tool_selected(self.last_frame, step.slot):
                return
        raise RouteError(f"{step.label}: tool not selected; stopped")

    def face(self, step):
        """Take one short step, or just turn when something is in the way."""
        self.game.action(("hold", step.key, "0.05"))
        self.settle()

    def require_prompt(self, step):
        for frame in self.frames(self.last_frame):
            if prompt_shown(frame, step.prompt):
                return
        raise RouteError(f"{step.label}: prompt not shown at {self.at}; E not pressed")

    def press(self, step):
        """Press E once for a prompt. Whatever it opens is checked by the next step."""
        self.require_prompt(step)
        self.game.action(("hold", "e", "0.1"))
        for frame in self.frames():
            if not prompt_shown(frame, step.prompt):
                return
        raise RouteError(f"{step.label}: E pressed, but the prompt stayed; not retried")

    def cross(self, step):
        """Go through a doorway and take the position from the view on the other side."""
        if step.prompt is not None:
            # The opened door swings shut after about a second, so walk straight in.
            self.require_prompt(step)
            self.game.action(("hold", "e", "0.1"))
            self.sleep(0.25)
        self.game.action(("hold", step.key, "0.5"))
        self.arrive(step.place, max(self.timeout, 8))

    # Routes

    def play(self, route, *, execute, previous=None):
        if previous is not None:
            self.last_frame = previous
        if self.place is None or not execute:
            self.arrive(route.start, self.timeout)
        elif self.place != route.start:
            raise RouteError(f"Farm route {route.name} starts at {route.start}, not {self.place}")
        if not execute:
            print(f"farm:{route.name}: at {route.start} {self.at} (dry run; no input)", flush=True)
            return
        for step in route.steps:
            if step.kind == "walk":
                self.walk(step.at)
                continue
            if step.kind == "route":
                player = Player(self.game, step.route, self.timeout, clock=self.clock, sleep=self.sleep)
                with self.following(player):
                    player.play(execute=True, quiet=True)
                self.settle()
            else:
                {"tool": self.select, "clear": self.clear, "water": self.water,
                 "press": self.press, "face": self.face, "cross": self.cross}[step.kind](step)
            if step.kind not in ("tool", "face"):
                stamina = vitals(self.last_frame)[1]
                print(f"{step.label}: verified" + (f" (stamina about {stamina[0]})" if stamina else ""), flush=True)

    def retrace(self):
        """Walk back the way Rowan came, to where this place was entered."""
        self.settle()
        for point in reversed(self.trail):
            self.walk(point, record=False)
        self.trail = self.trail[:1]
