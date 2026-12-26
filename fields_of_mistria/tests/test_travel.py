# SPDX-License-Identifier: AGPL-3.0-only
"""Check go-to: reading a room's layout, finding a way through it, and changing rooms."""

from concurrent.futures import Future
from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import patch
from zipfile import ZipFile

from ..checks import RouteError
from ..play import cli, farming, travel
from ..play.farming import Blocked
from ..play.paths import corners, find_path, footprint, middle, tile
from ..play.travel import Traveler, go_to

try:
    import numpy as np
    from PIL import Image
    from ..vision import rooms
    from ..vision.rooms import Exit, Room
except ImportError:
    np = None

LAYOUT = """<map width="4" height="3">
<tileset firstgid="1" source="tiles_spring.tsx"/><tileset firstgid="5" source="sets/tile_collision_info.tsx"/>
<group><layer name="Ground" width="4" height="3"><data>
0,0,0,0,
0,2,0,2147483650,
0,0,0,0</data></layer>
<layer name="Tiles_Collision" width="4" height="3"><data>5,8,0,5,5,5,5,5,9,5,5,5</data></layer></group>
<objectgroup name="Meta">
<object type="obj_roomtransition" x="8" y="0" width="16" height="8"><properties>
<property name="destination_id" value="town"/><property name="player_direction" value="90"/></properties></object>
<object type="obj_roomtransition" x="0" y="16" width="16" height="8"><properties>
<property name="player_direction" value="270"/></properties></object>
<object type="obj_roomtransition" x="0" y="0" width="8" height="8"><properties>
<property name="destination_id" value="inn"/></properties></object></objectgroup></map>"""


def layout_archive():
    sheet = Image.new("RGBA", (16, 8), (10, 20, 30, 255))
    sheet.paste((200, 100, 50, 255), (8, 0, 12, 8))
    sheet.paste((0, 0, 0, 0), (12, 0, 16, 8))
    picture, data = BytesIO(), BytesIO()
    sheet.save(picture, "PNG")
    with ZipFile(data, "w") as archive:
        archive.writestr("rooms/a.tmx", LAYOUT)
        archive.writestr("rooms/tiles_spring.tsx",
                         '<tileset tilewidth="8"><image source="../art/sheet.png"/></tileset>')
        archive.writestr("art/sheet.png", picture.getvalue())
    return ZipFile(data)


@skipIf(np is None, "needs NumPy and Pillow")
class RoomTests(TestCase):
    def room(self):
        with patch.object(rooms, "open_assets", lambda archive: layout_archive()), \
                patch.dict(rooms.LAYOUTS, {"a": "rooms/a.tmx"}):
            return Room("a")

    def test_reads_exits_but_not_shop_doors(self):
        self.assertEqual(self.room().exits(), [Exit("town", 8, 0, 16, 8, "w"), Exit("farm", 0, 16, 16, 8, "s")])

    def test_walls_are_every_collision_tile_but_open_ground(self):
        self.assertEqual(np.argwhere(self.room().walls()).tolist(), [[0, 1], [2, 0]])

    def test_draws_plain_mirrored_and_transparent_tiles(self):
        picture = self.room().draw()
        self.assertEqual(picture.shape, (24, 32, 3))
        self.assertEqual(picture[10, 9].tolist(), [200, 100, 50])
        self.assertEqual(picture[10, 13].tolist(), [0, 0, 0])
        self.assertEqual((picture[10, 25].tolist(), picture[10, 30].tolist()), ([0, 0, 0], [200, 100, 50]))

    def test_draws_saved_debris_where_the_game_does(self):
        room = self.room()
        room.prototypes = {
            "rock": ("rock.toml", {"spring_sprites": ["other", "rock"], "offset": [8, 0]}),
            "chest": ("furniture.toml", {}),
        }
        sprite = np.full((2, 2, 4), 255, dtype="float32")
        with patch.object(Room, "animation", lambda room, name: {"rock": (sprite, 4, -3)}[name]):
            room.objects = [{"object_id": name, "top_left_x": 1.0, "top_left_y": 1.0, "variant_idx": 0.5}
                            for name in ("rock", "chest", "unknown")]
            white = np.argwhere((room.draw() == 255).all(axis=2))
        self.assertEqual(white.tolist(), [[11, 12], [11, 13], [12, 12], [12, 13]])

    def test_the_house_keeps_to_its_first_size_and_shows_past_its_walls(self):
        large = """<object type="obj_roomtransition" x="8" y="8"><properties>
<property name="player_direction" value="270"/><property name="home_upgrade_key" value="1"/></properties></object>"""
        walls = f'<layer name="Tiles_Collision_Zero"><data>8{",5" * 11}</data></layer>'
        ceiling = f'<layer name="Level_2_Ceiling"><data>2{",2" * 11}</data></layer>'
        layout = LAYOUT.replace("</group>", f"{walls}{ceiling}</group>")
        layout = layout.replace("</objectgroup>", f"{large}</objectgroup>")
        with patch(f"{__name__}.LAYOUT", layout), patch.dict(rooms.LAYOUTS, {rooms.HOUSE: "rooms/a.tmx"}), \
                patch.object(rooms, "open_assets", lambda archive: layout_archive()):
            room = Room(rooms.HOUSE)
        self.assertEqual([way.to for way in room.exits()], ["town", "farm"])
        self.assertEqual(np.argwhere(room.walls()).tolist(), [[0, 0]])
        self.assertEqual(room.draw()[1, 1].tolist(), [0, 0, 0])
        self.assertEqual(room.outlines.shape, (24 + 267, 32 + 427))
        self.assertEqual(room.positions, (slice(0, 25), slice(0, 33)))

    def test_draws_furniture_only_in_the_house(self):
        room = self.room()
        item = {"object_id": "chair", "cardinal_index": 2, "top_left_x": 1, "top_left_y": 1}
        room.prototypes = {"chair": ("furniture.toml", {"west": {"sprite": "seat", "offset": [8, 0]}})}
        self.assertIsNone(room.saved_sprite(item))
        room.name = rooms.HOUSE
        self.assertEqual(room.saved_sprite(item), ("seat", [8, 0]))
        self.assertIsNone(room.saved_sprite({**item, "cardinal_index": 3}))

    def test_a_crowded_place_does_not_outvote_the_right_one(self):
        random = np.random.default_rng(3)
        drawn = random.integers(-4, 5, (600, 900)).astype("float32")
        drawn[:, 520:] *= 10
        room = Room.__new__(Room)
        room.outlines, room.camera = drawn, (229, 149, 670, 450)
        gray = np.cumsum(drawn[250 - 133:250 - 133 + 267, 240 - 213:240 - 213 + 427], axis=1)
        self.assertEqual(room.locate((gray, np.ones(gray.shape, dtype=bool))), (240, 250))

    def test_locates_a_view_only_where_it_clearly_fits(self):
        drawn = np.random.default_rng(1).integers(-40, 40, (600, 900)).astype("float32")
        room = Room.__new__(Room)
        room.outlines, room.camera = drawn, (229, 149, 670, 450)
        gray = np.cumsum(drawn[250 - 133:250 - 133 + 267, 400 - 213:400 - 213 + 427], axis=1)
        self.assertEqual(room.locate((gray, np.ones(gray.shape, dtype=bool))), (400, 250))
        other = np.random.default_rng(2).integers(0, 40, gray.shape).astype("float32")
        self.assertIsNone(room.locate((other, np.ones(gray.shape, dtype=bool))))


@skipIf(np is None, "needs NumPy")
class PathTests(TestCase):
    def test_objects_block_their_own_tiles(self):
        for kind, fields, tiles in (
            ("grass.toml", {"size": [1, 1]}, 0), ("breakable.toml", {"collideable": False}, 0),
            ("tree.toml", {}, 4), ("rock.toml", {"size": [4, 4]}, 16), ("", {}, 4),
            ("furniture.toml", {"collision_grid": "0"}, 0),
            ("furniture.toml", {"size": [4, 4], "collision_grid": "2"}, 16),
            ("bush.toml", {"size": [2, 2], "collides": ["00", "11"]}, 2),
        ):
            with self.subTest(kind=kind, fields=fields):
                self.assertEqual(len(footprint(kind, fields)), tiles)

    def test_furniture_turned_sideways_blocks_the_turned_tiles(self):
        fields = {"size": [3, 2], "collision_grid": ["110", "000"]}
        self.assertEqual(footprint("furniture.toml", fields), [(0, 0), (1, 0)])
        self.assertEqual(footprint("furniture.toml", fields, sideways=True), [(0, 0), (0, 1)])

    def test_path_goes_around_a_wall_and_keeps_clear_of_it(self):
        blocked = np.zeros((30, 30), dtype=bool)
        blocked[15, :20] = True
        path = find_path(blocked, (5, 5), (5, 25), (0, 0, 29, 29))
        self.assertEqual((path[0], path[-1]), ((5, 5), (5, 25)))
        self.assertGreaterEqual(min(x for x, y in path if y == 15), 21)
        points = corners(path)
        self.assertEqual(points[-1], (5, 25))
        for before, after in zip([path[0], *points], points):
            self.assertIn(0, (before[0] - after[0], before[1] - after[1]))
        self.assertEqual(corners([(x, 5) for x in range(90)]), [(89, 5)])

    def test_no_path_is_an_error(self):
        blocked = np.zeros((30, 30), dtype=bool)
        blocked[15, :] = True
        with self.assertRaisesRegex(RouteError, "No clear way"):
            find_path(blocked, (5, 5), (5, 25), (0, 0, 29, 29))


class World:
    """The farm, joined to the town at its top, and the house, with a bed between Rowan and the door."""

    camera = (229, 149, 670, 650)
    leads = True  # whether the exits work

    def __init__(self, hidden=()):
        self.maps = {name: np.zeros((120, 113), dtype=bool) for name in ("player_home", "farm", "town")}
        self.maps["player_home"][31:, :22] = self.maps["player_home"][31:, 24:] = True
        self.maps["player_home"][:, :9] = self.maps["player_home"][:13] = True
        self.maps["player_home"][13:18, 12:18] = True
        self.maps["farm"][36:40, 36:44] = True  # the front of the house
        self.hidden, self.season, self.source = set(hidden), "spring", "game.sav"

    def room(self, name):
        if name == "player_home":
            return SimpleNamespace(camera=(0, 0, 416, 448), exits=lambda: [Exit("farm", 176, 264, 16, 16, "s")],
                                   locate=lambda view: view[:2] if view[3] else None)
        way = Exit("town", 400, 80, 80, 80, "w") if name == "farm" else Exit("farm", 400, 800, 80, 64, "s")
        home = [Exit("player_home", 300, 304, 32, 16, "w")] if name == "farm" else []
        return SimpleNamespace(camera=self.camera, exits=lambda: [*home, way], locate=lambda view: view[:2] if view[3] else None)

    def tiles(self, name):
        return self.maps[name]

    def prepare(self, names):
        pass

    picture = room
    neighbors, trip = travel.Rooms.neighbors, travel.Rooms.trip


class SimulatedGame:
    """Rowan walks while a key is down and stops at walls, and the camera trails them."""

    TICK = 0.005

    def __init__(self, world, name, at, *, speed=120):
        self.world, self.now, self.speed = world, name, speed
        self.at, self.camera = list(at), list(at)
        self.time, self.keys, self.sent = 0.0, [], []
        self.opened, self.presses = 0.0, 0  # until when the front door is open
        self.down, self.until, self.missed = None, 0.0, False
        self.dead, self.door = None, False
        self.misses, self.ups, self.loaded = 0, {}, 0.0
        self.pressed = None
        self.stops, self.stood = 0, 1.0  # how often Rowan stood still, and how long now

    def sleep(self, duration):
        for _ in range(round(duration / self.TICK)):
            self.time += self.TICK
            key = next((key for key, start, end in self.keys if start <= self.time - travel.LATE < end), None)
            self.walk(key)
            left, top, right, bottom = self.world.room(self.now).camera
            for axis, low, high in ((0, left, right), (1, top, bottom)):
                aim = min(max(self.at[axis], low), high)
                self.camera[axis] += (aim - self.camera[axis]) * self.TICK / travel.TRAIL

    def prompt(self):
        return self.now == "farm" and abs(self.at[0] - 316) <= 8 and self.at[1] < 325

    def walk(self, key):
        before, self.stood = self.stood, 0 if key else self.stood + self.TICK
        self.stops += before <= 0.03 < self.stood
        if key == "e" and self.pressed != "e":
            self.presses += 1
            self.opened = self.time + 1 if self.prompt() else 0
        self.pressed = key
        if self.time < self.loaded and self.door:
            self.dead = key  # behind a door, a key pressed before the room is visible doesn't count
        elif key != self.dead:
            self.dead = None
        if key not in travel.MOVES or self.time < self.loaded or key == self.dead:
            return
        ahead = [at + way * self.speed * self.TICK for at, way in zip(self.at, travel.MOVES[key])]
        if not self.world.tiles(self.now)[tile(ahead)[::-1]] and tile(ahead) not in self.world.hidden:
            self.at = ahead
        for way in self.world.room(self.now).exits():
            if self.world.leads and way.to != "player_home" and way.left <= self.at[0] < way.left + way.width and \
                    0 <= self.at[1] - way.top - (way.key == "s") * way.height / 2 < way.height / 2:
                self.enter(way.to, [440, 700] if way.to == "town" else [316, 323] if self.at[1] < 300 else [440, 130])
        if self.now == "farm" and key == "w" and self.prompt() and self.at[1] < 321 and self.time < self.opened:
            self.enter("player_home", [184, 240])

    def enter(self, name, at):
        self.door = "player_home" in (self.now, name)
        self.now, self.at, self.halts, self.loaded = name, at, self.stops, self.time + 0.5
        left, top, right, bottom = self.world.room(name).camera
        self.camera = [min(max(at[0], left), right), min(max(at[1], top), bottom)]

    def action(self, words):
        self.sent.append(words)
        key, seconds = words[1], float(words[2])
        end = self.time + seconds + 0.1 * (words[0] == "hold")
        if key != self.down or self.time >= self.until:
            # The game misses a second press of a key that was up for less than a few frames.
            self.ups[self.down] = min(self.time, self.until)
            self.missed = self.time - self.ups.get(key, -1) < 0.06
        self.down, self.until = key, end
        self.misses += self.missed
        self.keys = [(old, start, min(stop, self.time)) for old, start, stop in self.keys]
        self.keys.append((None if self.missed else key, self.time, end))
        if words[0] == "hold":
            self.sleep(seconds + 0.2)

    def frame(self):
        self.sleep(0.01)
        shown = (*(round(at) for at in self.camera), self.prompt(), self.time >= self.loaded)
        self.sleep(0.08)
        return shown


class FakeTraveler(Traveler):
    def __init__(self, world, name, at, *, speed=120, **options):
        self.play = game = SimulatedGame(world, name, at, speed=speed)
        porch = SimpleNamespace(at=(316, 324))
        steps = [SimpleNamespace(kind="cross", place="house", prompt="door")]
        farm = SimpleNamespace(places={"porch": porch}, route=lambda name: SimpleNamespace(name=name, steps=steps))
        super().__init__(game, farm, 1, world, lambda: game.now, clock=lambda: game.time, sleep=game.sleep, **options)

    def farm_view(self):
        return self.capture()


@skipIf(np is None, "needs NumPy")
class TrackingTests(TestCase):
    """The view changes brightness while a room fades in and when lightning strikes."""

    def traveler(self, frames):
        self.time, views = 0.0, iter(frames)
        room = SimpleNamespace(locate=lambda view: view.at)
        player = Traveler(None, None, 1, SimpleNamespace(room=lambda name: room, picture=lambda name: room), None,
                          clock=lambda: self.time, sleep=self.pause)
        player.farm_view = lambda: next(views)
        return player

    def pause(self, duration):
        self.time += duration

    def test_arrival_takes_the_first_view_that_fits(self):
        frames = [SimpleNamespace(at=at) for at in (None, (500, 301), (500, 302))]
        player = self.traveler(frames)
        player.locate("farm")
        self.assertIs(player.view, frames[1])
        self.assertEqual(player.at, (500, 301))

    def test_lost_track_is_found_again_on_the_map_outdoors_only(self):
        for room, expected in (("farm", (0, 12)), (None, None)):
            player = self.traveler([])
            player.room, player.at = room and player.rooms.room(room), (500, 300)
            player.view = "before"
            views = iter([SimpleNamespace(at=None)] + [SimpleNamespace(at=(500, 312))] * 99)
            player.farm_view = lambda: next(views)
            with self.subTest(room=room), patch.object(farming, "camera_shift", lambda a, b: ((0, 0), 0.1)):
                if expected:
                    self.assertEqual(player.look(), expected)
                    self.assertEqual(player.at, (500, 312))
                else:
                    with self.assertRaisesRegex(RouteError, "Lost track"):
                        player.look()


@skipIf(np is None, "needs NumPy")
class GoToTests(TestCase):
    def setUp(self):
        for module, name, fake in (
            (farming, "camera_shift", lambda old, new: ((new[0] - old[0], new[1] - old[1]), 1.0)),
            (travel, "prompt_shown", lambda frame, mark: mark == "door" and frame[2]),
        ):
            patcher = patch.object(module, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def go(self, player, goal, execute=True):
        with redirect_stdout(StringIO()):
            return go_to(player, goal, execute=execute)

    def test_walks_between_every_pair_of_locations(self):
        for start, at in (("player_home", (92, 109)), ("farm", (500, 500)), ("town", (440, 690)), ("town", (500, 400))):
            for goal in ("player_home", "farm", "town"):
                with self.subTest(start=start, goal=goal):
                    player = FakeTraveler(World(), start, at)
                    message = self.go(player, goal)
                    self.assertEqual(player.play.now, goal)
                    self.assertEqual(message, f"Already in {goal}." if start == goal else f"Rowan is in {goal}.")
                    self.assertEqual(player.play.presses, start != goal == "player_home")
                    self.assertEqual(player.play.misses, 0)
                    if start != goal:
                        self.assertLessEqual(player.play.halts, (goal == "player_home") + (start == "player_home"))

    def test_preview_sends_no_input(self):
        player = FakeTraveler(World(), "town", (440, 500))
        self.assertIn("town -> farm -> player_home (dry run", self.go(player, "player_home", execute=False))
        self.assertEqual(player.play.sent, [])

    def test_position_is_right_in_every_screenshot_of_a_walk(self):
        for speed in (112, 120):
            player, misses = FakeTraveler(World(), "farm", (380, 600), speed=speed), []
            look = player.look

            def check():
                shift = look()
                misses.append(max(abs(a - b) for a, b in zip(player.at, player.play.shown)))
                return shift

            frame = player.play.frame

            def shoot():
                player.play.sleep(0.01)
                player.play.shown = tuple(player.play.at)
                return frame()

            player.look, player.play.frame = check, shoot
            player.locate("farm")
            player.stride([(380, 200), (600, 200), (600, 260)])
            with self.subTest(speed=speed):
                self.assertGreater(len(misses), 20)
                self.assertLess(max(misses), 6)
                self.assertEqual(player.play.stops, 0)
                player.settle()
                self.assertLess(max(abs(player.at[0] - 600), abs(player.at[1] - 260)), 8)

    def test_a_key_is_never_held_much_longer_than_checked(self):
        player = FakeTraveler(World(), "farm", (380, 600))
        player.locate("farm")
        player.stride([(380, 200)])
        self.assertLessEqual(max(float(words[2]) for words in player.play.sent), travel.LEASE)

    def test_prints_the_plan_before_moving(self):
        player, out = FakeTraveler(World(), "player_home", (92, 109)), StringIO()
        locate, before = player.locate, []
        player.locate = lambda name: (before.append(out.getvalue()), locate(name))
        with redirect_stdout(out):
            go_to(player, "town", execute=True)
        plan = "go-to town: player_home -> farm -> town\n"
        self.assertEqual(before[0], plan)
        self.assertEqual(out.getvalue(), plan + "player_home -> farm: verified\nfarm -> town: verified\n")

    def test_verbose_tells_inputs_ways_and_detours(self):
        hidden, outputs = {(column, 40) for column in range(50, 60)}, []
        for verbose in (False, True):
            player, out = FakeTraveler(World(hidden), "farm", (440, 500), verbose=verbose), StringIO()
            with redirect_stdout(out):
                go_to(player, "town", execute=True)
            outputs.append(out.getvalue().splitlines())
        plain, detailed = outputs
        self.assertEqual(plain, ["go-to town: farm -> town", "farm -> town: verified"])
        details = [line for line in detailed if line not in plain]
        self.assertEqual(len(details), len(detailed) - len(plain))
        for text in ("map from game.sav, spring", "way 1 in farm: (", "blocked while holding w", "way 2 in farm: (",
                     "walking w, ", "at the exit to town", "walk w for up to "):
            self.assertTrue(any(text in line for line in details), text)
        self.assertRegex(details[-1], r"no key was held for \d\.\ds")
        self.assertRegex(details[-2], r"^ +\d+\.\ds  \(\d+, \d+\) +walk w for up to \d")

    def test_leaves_the_house_from_behind_the_bed(self):
        player = FakeTraveler(World(), "player_home", (92, 109))
        self.go(player, "farm")
        self.assertEqual((player.play.now, player.play.halts, player.play.misses), ("farm", 0, 0))

    def test_an_upgraded_house_is_an_error(self):
        known = travel.Rooms.__new__(travel.Rooms)
        known.rooms, known.records = {}, {"game_stats": {"home_upgrades": ["size"]}}
        with self.assertRaisesRegex(RouteError, "upgraded farmhouse"):
            known.room("player_home")

    def test_uses_the_drawing_from_the_other_process(self):
        known, sent = travel.Rooms.__new__(travel.Rooms), Future()
        known.rooms, known.coming = {"farm": SimpleNamespace(outlines=None)}, {"farm": sent}
        sent.set_result({"outlines": "drawn"})
        self.assertEqual([known.picture("farm").outlines for _ in range(2)], ["drawn"] * 2)

    def test_a_key_pressed_again_too_soon_waits(self):
        player = FakeTraveler(World(), "farm", (440, 500))
        for key in "wdw":
            player.hold(key, 0.02)
            player.sleep(0.02)
        self.assertEqual(player.play.misses, 0)
        self.assertGreater(player.play.time, travel.REPRESS)

    def test_goes_around_something_the_save_does_not_know(self):
        world = World(hidden={(column, 40) for column in range(50, 60)})
        player = FakeTraveler(world, "farm", (440, 500))
        self.go(player, "town")
        self.assertEqual(player.play.now, "town")

    def test_stops_when_the_way_stays_blocked(self):
        world = World(hidden={(column, 40) for column in range(113)})
        with self.assertRaisesRegex(RouteError, "keeps blocking"):
            self.go(FakeTraveler(world, "farm", (440, 500)), "town")

    def test_stops_when_the_exit_does_not_open(self):
        player = FakeTraveler(World(), "farm", (440, 500))
        player.location = lambda: "farm"
        with patch.object(World, "leads", False), self.assertRaisesRegex(RouteError, "did not get from farm to town"):
            self.go(player, "town")

    def test_stops_in_an_unexpected_room(self):
        player = FakeTraveler(World(), "farm", (440, 500))
        player.entered = lambda *args: setattr(player.play, "now", "haydens_farm") or Traveler.entered(player, *args)
        with self.assertRaisesRegex(RouteError, "in haydens_farm instead of town"):
            self.go(player, "town")

    def test_unknown_start_sends_nothing(self):
        player = FakeTraveler(World(), "haydens_farm", (0, 0))
        with self.assertRaisesRegex(RouteError, "can't start from haydens_farm"):
            self.go(player, "town")
        self.assertEqual(player.play.sent, [])

    def test_approach_faces_the_exit_where_the_camera_still_follows(self):
        player = FakeTraveler(World(), "farm", (440, 500))
        for name in ("farm", "town"):
            way = next(way for way in player.rooms.room(name).exits() if way.to != "player_home")
            x, y = middle(player.approach(name, way))
            self.assertLessEqual(abs(x - 440), 8)
            self.assertTrue(149 < y < 650)


class CommandTests(TestCase):
    def run_cli(self, *argv):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.run(argv)
        return code, out.getvalue() + err.getvalue()

    def test_already_there_and_paused(self):
        with patch.object(cli.RouteProfile, "load"), patch.object(cli, "where", lambda session: "farm"), \
                patch.object(cli, "game_paused", lambda session: True):
            self.assertEqual(self.run_cli("go-to", "farm", "--execute"), (0, "Already in farm.\n"))
            code, text = self.run_cli("go-to", "town", "--execute")
        self.assertEqual(code, 1)
        self.assertIn("paused", text)

    def test_only_known_locations(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            cli.run(["go-to", "moon"])
