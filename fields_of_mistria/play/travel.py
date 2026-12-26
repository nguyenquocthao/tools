# SPDX-License-Identifier: AGPL-3.0-only
"""Walk Rowan from one location to another, from wherever they stand."""

from collections import deque
from concurrent.futures import ProcessPoolExecutor
from math import exp

from ..checks import RouteError, polls
from ..saves.days import DAY_SECONDS, DAYS_PER_SEASON, save_date
from ..vision.hud import prompt_shown
from ..vision.rooms import HOUSE, LAYOUTS, SEASONS, TILE, Room, drawn
from .errands import latest_save
from .farming import SPEED, Blocked, FarmPlayer
from .paths import MOVES, blocked_tiles, corners, find_path, middle, tile

LOCATIONS = tuple(LAYOUTS)
DETOURS = 6  # new paths to try around things that the save doesn't know about
# The camera trails Rowan. In steps of this many seconds, it leaves 1/e of the gap.
TRAIL = 0.15
LATE = 0.04  # seconds until a screenshot shows a key press or release
PACE = 0.1  # seconds to walk between two checks
LAST_CHECK = 0.25  # a check closer than this to the end of a stretch would come too late
LOADING = 2.0  # seconds for which a key stays down while a new room loads
FOLLOWED = 24  # game pixels after which the camera trails Rowan by nearly the full distance
LEASE = 1.0  # a key is released after this long unless a check extends it
SHORTEST = 0.02
OVERLAP = 0.3  # the game may miss a key pressed again within 20 ms, so keep it down this much longer instead
REPRESS = 0.07  # a key that was up for less than this long may not count when it's pressed again
CLOSE = 4  # game pixels that a point may be missed by
WINDOW = 0.15  # seconds over which the speed is measured
MOVING = 0.6  # below this share of the usual speed, Rowan may be stuck


class Rooms:
    """The rooms on a trip, as the newest save left them."""

    def __init__(self, autosave):
        save = latest_save(autosave)
        self.source, self.records = save.path.name, save.read()
        self.season = SEASONS[save_date(save, self.records) // DAY_SECONDS // DAYS_PER_SEASON % len(SEASONS)]
        self.rooms, self.blocked, self.coming = {}, {}, {}

    def prepare(self, names):
        """Draw rooms in another process, so that Rowan needn't wait there for the drawing to finish."""
        if names:
            worker = ProcessPoolExecutor(1)
            self.coming = {name: worker.submit(drawn, *self.details(name)) for name in names}
            worker.shutdown(wait=False)

    def room(self, name):
        if name not in self.rooms:
            *details, expanded = self.details(name)
            self.rooms[name] = Room(*details, expanded=expanded)
        return self.rooms[name]

    def picture(self, name):
        """The room, with its drawing if another process made one."""
        room = self.room(name)
        if name in self.coming:
            vars(room).update(self.coming.pop(name).result())
        return room

    def details(self, name):
        if name == HOUSE and self.records["game_stats"]["home_upgrades"]:
            raise RouteError("go-to can't walk through an upgraded farmhouse yet; no input sent")
        return name, self.season, self.records[name]["object_list"], bool(self.records["gamedata"].get("farm_expanded"))

    def tiles(self, name):
        if name not in self.blocked:
            self.blocked[name] = blocked_tiles(self.room(name))
        return self.blocked[name]

    def neighbors(self, name):
        if name == HOUSE:
            return ["farm"]
        return [way.to for way in self.room(name).exits() if way.to in LOCATIONS]

    def trip(self, start, goal):
        """The locations to pass through, from start to goal."""
        if start not in LOCATIONS:
            raise RouteError(f"go-to can't start from {start} yet, only from {', '.join(LOCATIONS)}; no input sent")
        came, queue = {start: None}, deque([start])
        while queue:
            name = queue.popleft()
            if name == goal:
                break
            for other in self.neighbors(name):
                if other not in came:
                    came[other] = name
                    queue.append(other)
        trip = [goal]
        while came[trip[-1]] is not None:
            trip.append(came[trip[-1]])
        return trip[::-1]


class Narrated:
    """The game, with each input told before it is sent."""

    def __init__(self, game, tell):
        self.game, self.tell = game, tell

    def __getattr__(self, name):
        return getattr(self.game, name)

    def action(self, words):
        if words[0] != "start-hold":  # The walk itself tells these, once each.
            self.tell(" ".join(words))
        return self.game.action(words)


class Traveler(FarmPlayer):
    def __init__(self, game, farm, timeout, rooms, location, *, verbose=False, **timing):
        super().__init__(Narrated(game, self.tell) if verbose else game, farm, timeout, **timing)
        self.verbose, self.started = verbose, self.clock()
        self.rooms, self.location = rooms, location  # location() reads the game's log
        self.room = None  # the room Rowan is in
        self.seen = 0.0  # when the last screenshot was taken
        self.idle, self.busy = 0.0, None  # seconds without a key held since the first one, and until when one is
        self.last, self.ups = None, {}  # the key pressed last, and when each of the others was released
        self.carried = None  # the key held on while the room changed
        self.stand()

    def tell(self, text):
        """With --verbose, print a detail after the seconds so far and Rowan's position."""
        if self.verbose:
            at = "({:.0f}, {:.0f})".format(*self.at) if self.at else "-"
            print(f"  {self.clock() - self.started:5.1f}s  {at:<12}  {text}", flush=True)

    # Checking the position, also while Rowan walks

    def stand(self):
        """Rowan isn't walking, and the camera has caught up."""
        self.ahead = self.gap = (0, 0)  # Rowan's distance from the camera: with this position, at the last key
        self.heading, self.pressed, self.released = (0, 0), 0.0, 0.0
        self.known = self.clock()  # the time of this position

    def hold(self, key, seconds):
        """Walk on without waiting for the end, so that screenshots work meanwhile."""
        if key != self.last:
            self.sleep(max(0, self.ups.get(key, -1) + REPRESS - self.clock()))
        now = self.clock()
        self.advance(now)
        self.gap = self.camera_gap(now)
        self.heading, self.pressed, self.released = MOVES[key], now, now + seconds
        self.press(key, seconds)

    def press(self, key, seconds):
        now = self.clock()
        if key != self.last:
            self.ups[self.last] = min(now, self.busy or now)
            self.last = key
        self.idle += max(0, now - self.busy) if self.busy else 0
        self.busy = now + seconds
        self.game.action(("start-hold", key, f"{seconds:.3f}"))

    def advance(self, now):
        """Add the walk since the last check to the position."""
        walked = SPEED * max(0, min(now, self.released) - max(self.known, self.pressed))
        self.known = max(self.known, now)
        if self.at and walked:
            self.at = tuple(at + way * walked for at, way in zip(self.at, self.heading))
            self.ahead = tuple(ahead + way * walked for ahead, way in zip(self.ahead, self.heading))

    def camera_gap(self, now):
        """How far Rowan is ahead of the camera, from the keys held until now."""
        walking = exp(-max(0, min(now, self.released) - self.pressed) / TRAIL)
        standing = exp(-max(0, now - self.released) / TRAIL)
        return tuple((way * SPEED * TRAIL * (1 - walking) + gap * walking) * standing
                     for way, gap in zip(self.heading, self.gap))

    def capture(self):
        self.seen = self.clock()
        return super().capture()

    def look(self):
        """Update the position from one screenshot. Rowan may be walking."""
        self.at = self.camera()
        shift = super().look()
        self.follow(self.at)
        return shift

    def camera(self):
        """The middle of the view, which the camera keeps inside the room."""
        return round(self.at[0] - self.ahead[0]), round(self.at[1] - self.ahead[1])

    def follow(self, camera):
        """Take the position from where the camera was in the last screenshot."""
        self.known = self.seen - LATE
        self.ahead = self.camera_gap(self.known)
        self.at = camera[0] + self.ahead[0], camera[1] + self.ahead[1]

    def settle(self):
        super().settle()
        self.at = self.camera()
        self.stand()

    def locate(self, name):
        """Take the position from the room's map. This works even while a new room is still fading in."""
        start, self.room = self.clock(), self.rooms.picture(name)
        for _ in polls(max(self.timeout, 8), clock=self.clock, sleep=self.sleep, interval=0.05):
            if self.carried and self.clock() < start + LOADING:
                self.hold(self.carried, LEASE)
            view = self.farm_view()
            camera = self.room.locate(view)
            if camera is not None:
                self.view, self.trail = view, []
                self.follow(camera)
                self.tell(f"found on the map of {name}")
                return
        raise RouteError(f"Could not tell where Rowan is in {name}; close any menu or dialogue and try again")

    def find_again(self, view):
        """Lightning changes the whole view at once, so look the position up on the map."""
        at = self.room and self.room.locate(view)
        self.tell("the view changed at once; " + ("found again on the map" if at else "not found on the map"))
        return at and (at[0] - self.at[0], at[1] - self.at[1])

    # Walking

    def stride(self, points, onward=None, close=CLOSE):
        """Walk through the points without stopping, up to the moment of coming close to the last one.

        Rowan stops there, unless the last key is the one that leads onward: the caller must hold it again at once.
        """
        for point, after in zip(points, [*points[1:], None]):
            self.advance(self.clock())
            main, other = sorted((0, 1), key=lambda axis: -abs(point[axis] - self.at[axis]))
            # The next stretch makes up for a miss on its own axis. A step for that would press its key twice.
            for axis in (main,) if after and after[other] != point[other] else (main, other):
                gap = point[axis] - self.at[axis]
                if abs(gap) > (CLOSE if after else close):
                    key = (("a", "d"), ("w", "s"))[axis][gap > 0]
                    self.stretch(axis, point[axis], key, OVERLAP if key == onward and point == points[-1] else 0)

    def stretch(self, axis, target, key, extra=0):
        """Walk straight to a target, checking the speed and the distance left on the way.

        The key stays down for some extra seconds after that.
        """
        way = sum(MOVES[key])

        def left():
            return (target - self.at[axis]) * way / SPEED

        then, before = self.clock(), self.at[axis]
        end = then + left()
        self.tell(f"walk {key} for {end - then:.2f}s")
        self.hold(key, min(LEASE, end - then + extra))
        while end - self.clock() > LAST_CHECK:
            self.sleep(PACE)
            self.look()
            self.tell(f"walking {key}, {max(0, (target - self.at[axis]) * way)} to go")
            shown = self.seen - LATE
            if shown - then >= WINDOW:
                if (self.at[axis] - before) * way < MOVING * SPEED * (shown - then):
                    self.check_stuck(key)
                    return self.stretch(axis, target, key, extra) if left() > SHORTEST else None
                then, before = shown, self.at[axis]
            end = shown + left()
            self.hold(key, min(LEASE, max(SHORTEST, end - self.clock() + extra)))
        self.sleep(max(0, end - self.clock()))
        self.advance(end)

    def check_stuck(self, key):
        """Rowan was slower than usual, so stop, and see whether they can go on."""
        self.hold(key, SHORTEST)
        self.settle()
        start = self.at
        self.hold(key, 0.1)
        self.sleep(0.2)
        self.settle()
        if sum((now - then) * way for now, then, way in zip(self.at, start, MOVES[key])) < 2:
            raise Blocked(f"Blocked at {self.at}; stopped", key)

    def walk_in(self, name, key):
        """Walk on into a new room until the camera follows.

        Only that shows when Rowan started: the log names the room while the game may still be loading it.
        """
        axis, start = 0 if key in "ad" else 1, self.camera()
        for _ in polls(2, clock=self.clock, sleep=self.sleep, interval=PACE):
            self.hold(key, LEASE)
            self.look()
            if abs(self.camera()[axis] - start[axis]) >= FOLLOWED:
                self.tell(f"walked into {name}")
                return
        self.hold(key, SHORTEST)  # Something is in the way, so the usual path has to lead around it.
        self.settle()

    def leave_edge(self, name):
        """Walk in from the room's edge, where the camera doesn't follow Rowan, until it trails them as usual."""
        left, top, right, bottom = self.rooms.room(name).camera
        for axis, low, high, keys in ((0, left, right, "da"), (1, top, bottom, "sw")):
            edge = self.camera()[axis]
            if low < edge < high:
                continue
            key = keys[edge >= high]
            self.tell(f"walk {key} from the edge of {name}")
            for _ in polls(4, clock=self.clock, sleep=self.sleep, interval=PACE):
                self.hold(key, LEASE)
                self.look()
                if abs(self.camera()[axis] - edge) >= FOLLOWED:
                    break
            else:
                self.hold(key, SHORTEST)
                raise RouteError(f"Rowan is stuck near the edge of {name}; stopped")

    def limits(self, name):
        """The tiles where the camera follows Rowan."""
        left, top, right, bottom = self.rooms.room(name).camera
        return (left // TILE + 1, top // TILE + 1, right // TILE - 1, bottom // TILE - 1)

    @staticmethod
    def doorway(way):
        """Whether an exit up or down is only as wide as a door."""
        return way.key in "ws" and way.width <= 2 * TILE

    def lanes(self, name, way):
        """The last row or column before an exit that the camera reaches, and the free lanes from there into it."""
        blocked, limits = self.rooms.tiles(name), self.limits(name)
        axis = 0 if way.key in "ad" else 1
        across = (way.top, way.height) if axis == 0 else (way.left, way.width)
        edge = {"w": way.top + way.height, "s": way.top, "a": way.left + way.width, "d": way.left}[way.key] // TILE
        if way.key in "wa":
            stand = max(edge, limits[axis])
            between = range(edge, stand + 1)
        else:
            stand = min(edge - 1, limits[axis + 2])
            between = range(stand, edge)
        rows = blocked if axis else blocked.T
        return stand, [lane for lane in range(across[0] // TILE + 1, (across[0] + across[1]) // TILE - 1)
                       if not rows[between.start:between.stop, lane - 1:lane + 2].any()]

    def at_exit(self, name, way):
        """Whether Rowan is so close to an exit at the room's edge that they only need to walk straight on."""
        axis = 0 if way.key in "ad" else 1
        edge = self.rooms.room(name).camera[axis if way.key in "wa" else axis + 2]
        return (self.camera()[axis] - edge) * sum(MOVES[way.key]) >= 0 and \
            tile(self.at)[1 - axis] in self.lanes(name, way)[1]

    def approach(self, name, way):
        """The tile to stand on, from which a straight walk leads into the exit."""
        stand, lanes = self.lanes(name, way)
        start, length = (way.top, way.height) if way.key in "ad" else (way.left, way.width)
        center = (start + length / 2) / TILE - 0.5
        if self.doorway(way):
            # A doorway has no room to spare, so line up in front of it.
            blocked, step, column = self.rooms.tiles(name), MOVES[way.key][1], int(center)
            for row in range(stand, self.limits(name)[1 if step > 0 else 3], -step):
                if not blocked[row, column - 1:column + 3].any():
                    return column, row
        if not lanes:
            raise RouteError(f"The way from {name} to {way.to} is blocked; stopped")
        lane = min(lanes, key=lambda lane: abs(lane - center))
        return (stand, lane) if way.key in "ad" else (lane, stand)

    def path(self, name, goal):
        return find_path(self.rooms.tiles(name), tile(self.at), goal, self.limits(name))

    def go(self, name, goal, x=None, onward=None, close=CLOSE):
        """Walk to a tile, at an exact x if given, and look for another way when something is in the way."""
        for attempt in range(1, DETOURS + 1):
            self.advance(self.clock())
            points = [middle(cell) for cell in corners(self.path(name, goal))]
            for index in reversed(range(len(points))):
                if x is None or points[index][0] != middle(goal)[0]:
                    break
                points[index] = x, points[index][1]
            self.tell(f"way {attempt} in {name}: " + (" ".join(f"({x}, {y})" for x, y in points) or "already there"))
            try:
                return self.stride(points, onward, close)
            except Blocked as stop:
                self.tell(f"blocked while holding {stop.key}")
                self.mark(name, stop.key)
        raise RouteError(f"Something keeps blocking the way in {name}; stopped at {self.at}")

    def mark(self, name, key):
        """Remember the tiles that stopped Rowan."""
        across, down = MOVES[key]
        x, y = self.at[0] + across * TILE, self.at[1] + down * TILE
        for side in (-4, 3):
            column, row = tile((x + side * (down != 0), y + side // 2 * (across != 0)))
            self.rooms.tiles(name)[row, column] = True

    def take_exit(self, name, way, onward):
        """Walk into the next room, and keep walking there if the trip goes on."""
        front = tuple(round(at) for at in self.at)
        if not self.at_exit(name, way):
            self.leave_edge(name)
            goal = self.approach(name, way)
            front = (way.left + way.width // 2, middle(goal)[1]) if self.doorway(way) else middle(goal)
            self.go(name, goal, front[0], way.key, CLOSE if self.doorway(way) else TILE)
        # The new room may open only at the far end of the exit.
        far = {"w": way.top, "s": way.top + way.height, "a": way.left, "d": way.left + way.width}[way.key]
        seconds = abs(far - front[0 if way.key in "ad" else 1]) / SPEED + 0.4
        self.tell(f"at the exit to {way.to}")
        for _ in range(3):
            self.tell(f"walk {way.key} for up to {seconds:.2f}s")
            end = self.clock() + seconds
            while (rest := end - self.clock()) > 0:
                self.hold(way.key, min(LEASE, max(SHORTEST, rest)))
                if self.entered(name, way.to, 0.2):
                    # In the new room the camera starts at Rowan. A key held on works there from the first moment,
                    # but not behind a door: there it only counts if it's pressed once the room is visible.
                    self.stand()
                    self.carried = way.key if onward and not self.doorway(way) else None
                    self.hold(way.key, LEASE if self.carried else SHORTEST)
                    return
            if self.entered(name, way.to, 1.5):
                return
            if self.doorway(way):  # Elsewhere, the camera may not reach this far.
                self.settle()
                self.walk(front, record=False)
        raise RouteError(f"Rowan did not get from {name} to {way.to}; stopped")

    def entered(self, old, new, timeout):
        for _ in polls(timeout, clock=self.clock, sleep=self.sleep, interval=0.05):
            now = self.location()
            if now == new:
                self.place = self.at = self.view = None
                return True
            if now != old:
                raise RouteError(f"Rowan is in {now} instead of {new}; stopped")
        return False

    def enter_home(self):
        """Walk up to the front door, open it with one press of E, and walk straight in."""
        self.leave_edge("farm")
        porch = self.farm.places["porch"].at
        door = next(step for step in self.farm.route("home").steps if step.kind == "cross")
        self.go("farm", tile(porch), porch[0], "w")
        self.tell("at the door")
        for _ in polls(3, clock=self.clock, sleep=self.sleep, interval=0.05):
            self.hold("w", LEASE)
            self.look()
            if prompt_shown(self.last_frame, door.prompt):
                break
        else:
            raise RouteError(f"No prompt at the front door, near {self.camera()}; E not pressed")
        self.tell("press e")
        self.press("e", 0.1)
        self.sleep(0.12)
        self.hold("w", LEASE)
        for _ in range(15):
            if self.entered("farm", HOUSE, 0.2):
                self.hold("w", SHORTEST)
                return
            self.hold("w", LEASE)
        raise RouteError("E was pressed once at the front door, but Rowan did not get in; stopped")

    def step(self, name, to, onward):
        if self.at is None:
            self.locate(name)
            if self.carried:
                self.walk_in(name, self.carried)
        if to == HOUSE:
            self.enter_home()
        else:
            self.take_exit(name, next(way for way in self.rooms.room(name).exits() if way.to == to), onward)


def go_to(player, goal, *, execute):
    start = player.location()
    if start == goal:
        return f"Already in {goal}."
    trip = player.rooms.trip(start, goal)
    plan = f"go-to {goal}: {' -> '.join(trip)}"
    player.tell(f"map from {player.rooms.source}, {player.rooms.season}")
    if not execute:
        player.locate(start)
        return f"{plan} (dry run; no input)"
    print(plan, flush=True)
    player.rooms.prepare(trip[1:-1])
    player.locate(start)
    for name, to in zip(trip, trip[1:]):
        player.step(name, to, onward=to != goal)
        print(f"{name} -> {to}: verified", flush=True)
    player.tell(f"no key was held for {player.idle:.1f}s of the walk")
    return f"Rowan is in {goal}."
