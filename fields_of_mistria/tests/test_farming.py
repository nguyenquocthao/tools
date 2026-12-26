# SPDX-License-Identifier: AGPL-3.0-only
"""Run farm routes on a simulated farm that scrolls, breaks, and gets wet."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock

from ..checks import RouteError
from ..play.farming import Farm, FarmPlayer
from ..play.session import WorkCutoff
from ..vision.camera import AGREEMENT, camera_shift, game_pixels, place_shift
from ..vision.frames import Guard
from ..vision.hud import SLOT_BORDER, new_item_card, prompt_shown, tool_selected

try:
    import numpy as np
    from PIL import Image
except ImportError:
    np = None

MOVES = {"w": (0, -1), "s": (0, 1), "a": (-1, 0), "d": (1, 0)}


def letters(seed, background):
    """A prompt: white shapes on whatever is behind them."""
    image = np.full((34, 140, 3), background, dtype=np.uint8)
    image[np.random.default_rng(seed).random((34, 140)) < 0.2] = 255
    return Image.fromarray(image)


class SimulatedFarm:
    """The parts of the game a farm route relies on, one screenshot at a time."""

    session = "test"

    def __init__(self):
        rng = np.random.default_rng(6)
        self.maps = {name: np.repeat(np.repeat(rng.integers(40, 200, (130, 150, 3)), 8, 0), 8, 1)
                     for name in ("yard", "house")}
        self.map, self.at = "yard", [500, 500]
        self.objects = {}  # target: [slot, hits left, square it leaves]
        self.wall = None  # Rowan can't go east of this
        self.slot, self.drops, self.prompt = 1, 0, None
        self.sent = []

    def add(self, target, slot, hits, *, watch=None):
        self.objects[target] = [slot, hits, watch or target]

    def frame(self):
        x, y = self.at
        view = self.maps[self.map][y - 133:y + 134, x - 213:x + 214]
        pixels = np.repeat(np.repeat(view, 3, 0), 3, 1)[:800, :1280].astype(np.uint8)
        pixels[720, 312 + 66 * (self.slot - 1)] = SLOT_BORDER
        image = Image.fromarray(pixels)
        if self.prompt is not None:
            image.paste(letters(self.prompt, 40), (76, 740))
        return image

    def action(self, words):
        self.sent.append(words)
        if words[0] == "mousehold":
            return self.use(*map(int, words[1:3]))
        key, duration = words[1], float(words[2])
        if key in MOVES:
            distance = round((duration + 0.1) * 120)
            x, y = (at + step * distance for at, step in zip(self.at, MOVES[key]))
            self.at = [x if self.wall is None else min(x, self.wall), y]
            if key == "w" and self.prompt == "opened":
                self.map, self.at, self.prompt = "house", [600, 600], None
        elif key == "e":
            self.prompt = "opened" if self.prompt == 1 else None
        elif key.isdigit():
            self.slot = int(key)

    def use(self, px, py):
        target = self.at[0] + (px - 640) // 3, self.at[1] + (py - 400) // 3
        if self.drops:
            self.drops -= 1
        elif target in self.objects and self.objects[target][0] == self.slot:
            self.objects[target][1] -= 1
            if self.objects[target][1] == 0:
                x, y = self.objects.pop(target)[2]
                self.maps[self.map][y - 8:y + 8, x - 8:x + 8] = 20


@skipIf(np is None, "Pillow and NumPy are not installed")
class FarmTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        folder = Path(directory.name)
        self.game = SimulatedFarm()
        self.game.frame().save(folder / "yard.png")
        self.game.map, self.game.at = "house", [600, 600]
        self.game.frame().save(folder / "house.png")
        self.game.map, self.game.at = "yard", [500, 500]
        self.now = 0
        self.raw = {
            "places": {"yard": {"view": "yard.png", "at": [500, 500]}, "house": {"view": "house.png", "at": [600, 600]}},
            "prompts": {"Use Door": "door", "Harvest": "harvest"}, "close_key": "close", "routes": {},
        }
        marks = {"door": Guard(76, 740, letters(1, 90)), "harvest": Guard(76, 740, letters(2, 90)),
                 "close": Guard(20, 734, letters(3, 0))}
        self.profile = SimpleNamespace(raw={"farm": self.raw}, size=(1280, 800), marks=marks, path=folder / "chores.json",
                                       route=Mock())

    def sleep(self, seconds):
        self.now += seconds

    def player(self, *steps, start="yard"):
        self.raw["routes"]["work"] = {"from": start, "steps": list(steps)}
        farm = Farm(self.profile)
        return FarmPlayer(self.game, farm, 1, clock=lambda: self.now, sleep=self.sleep), farm.route("work")

    def play(self, *steps, execute=True):
        player, route = self.player(*steps)
        with redirect_stdout(StringIO()):
            player.play(route, execute=execute)
        return player

    def test_preview_finds_the_starting_place_without_input(self):
        self.game.at = [507, 496]
        self.assertEqual(self.play({"walk": [600, 500]}, execute=False).at, (507, 496))
        self.assertEqual(self.game.sent, [])

    def test_walk_measures_the_position_and_corrects_a_slide(self):
        self.game.at = [503, 498]
        player = self.play({"walk": [600, 500]}, {"walk": [600, 580]})
        self.assertEqual(list(player.at), self.game.at)
        self.assertLessEqual(max(abs(self.game.at[0] - 600), abs(self.game.at[1] - 580)), 9)

    def test_blocked_walk_stops_after_one_input_without_movement(self):
        self.game.wall = 500
        with self.assertRaisesRegex(RouteError, "Blocked"):
            self.play({"walk": [600, 500]})
        self.assertEqual(len(self.game.sent), 1)

    def test_clear_swings_until_gone_and_allows_a_missed_swing(self):
        self.game.add((520, 500), 7, 3)
        self.game.drops = 1
        self.play({"tool": 7}, {"clear": [520, 500], "hits": 3})
        self.assertEqual(self.game.objects, {})
        self.assertEqual(sum(words[0] == "mousehold" for words in self.game.sent), 4)

    def test_clear_stops_after_its_spare_swings(self):
        with self.assertRaisesRegex(RouteError, "still there after 6 swings"):
            self.play({"clear": [520, 500], "hits": 3})
        self.assertEqual(len(self.game.sent), 6)

    def test_tree_is_down_when_its_leaves_are_gone(self):
        self.game.add((520, 500), 1, 5, watch=(520, 472))
        self.play({"clear": [520, 500], "hits": 5, "watch": [520, 472]})
        self.assertEqual(self.game.objects, {})

    def test_hidden_or_distant_target_gets_no_swing(self):
        for target, reason in ([500, 490], "hidden"), ([540, 500], "out of reach"):
            with self.subTest(target), self.assertRaisesRegex(RouteError, reason):
                self.play({"clear": target, "hits": 3})
        self.assertEqual(self.game.sent, [])

    def test_water_checks_that_the_soil_darkens(self):
        self.game.add((520, 500), 4, 1)
        self.play({"tool": 4}, {"water": [520, 500]})
        with self.assertRaisesRegex(RouteError, "did not darken"):
            self.play({"water": [520, 500]})

    def test_press_needs_its_own_prompt(self):
        self.game.prompt = 1
        with self.assertRaisesRegex(RouteError, "prompt not shown"):
            self.play({"press": "Harvest"})
        self.assertEqual(self.game.sent, [])
        self.game.prompt = 2
        self.play({"press": "Harvest"})
        self.assertEqual(self.game.sent, [("hold", "e", "0.1")])

    def test_cross_goes_straight_through_the_door_and_finds_the_new_place(self):
        self.game.prompt = 1
        player = self.play({"cross": "w", "to": "house", "press": "Use Door"})
        self.assertEqual((player.place, player.at), ("house", (600, 600)))
        self.assertEqual([words[1] for words in self.game.sent], ["e", "w"])

    def test_cutoff_can_retrace_the_same_corners(self):
        player, route = self.player({"walk": [580, 500]}, {"walk": [580, 570]}, {"walk": [640, 570]})
        action = self.game.action

        def stop_on_last_leg(words):
            if self.game.at[1] > 560:
                raise WorkCutoff("late")
            action(words)

        self.game.action = stop_on_last_leg
        with self.assertRaises(WorkCutoff):
            player.play(route, execute=True)
        self.game.action = action
        self.game.sent.clear()
        player.retrace()
        self.assertEqual([words[1] for words in self.game.sent], ["w", "a"])
        self.assertLessEqual(max(abs(at - 500) for at in self.game.at), 9)

    def test_routes_are_checked_before_playing(self):
        for step in ({"clear": [1, 1]}, {"walk": [1]}, {"press": "Sleep"}, {"cross": "e", "to": "yard"},
                     {"cross": "w", "to": "town"}, {"walk": [1, 1], "hits": 3}, {"dig": [1, 1]}, "walk"):
            with self.subTest(step), self.assertRaises((ValueError, KeyError)):
                self.player(step)

    def test_a_route_must_start_where_the_last_one_ended(self):
        player, _ = self.player({"walk": [500, 500]})
        with redirect_stdout(StringIO()):
            player.play(player.farm.route("work"), execute=True)
            self.raw["routes"]["work"]["from"] = "house"
            with self.assertRaisesRegex(RouteError, "starts at house"):
                player.play(player.farm.route("work"), execute=True)


@skipIf(np is None, "Pillow and NumPy are not installed")
class ScreenTests(TestCase):
    def test_camera_shift_measures_movement_and_rejects_another_view(self):
        game = SimulatedFarm()
        before = game_pixels(game.frame())
        game.at = [537, 481]
        shift, score = camera_shift(before, game_pixels(game.frame()))
        self.assertEqual(shift, (37, -19))
        self.assertGreater(score, 0.9)
        game.map = "house"
        self.assertLess(camera_shift(before, game_pixels(game.frame()))[1], AGREEMENT)

    def test_a_place_is_recognized_in_storm_light_but_another_is_not(self):
        def storm(frame):
            return frame.point([round(value * 0.45 + 10) for value in range(256)] * 3)

        game = SimulatedFarm()
        saved = game_pixels(game.frame())
        game.at = [537, 481]
        view = game_pixels(storm(game.frame()))
        self.assertLess(camera_shift(saved, view)[1], AGREEMENT)
        self.assertEqual(place_shift(saved, view), (37, -19))
        game.map = "house"
        self.assertIsNone(place_shift(saved, game_pixels(storm(game.frame()))))

    def test_hud_reads_tools_and_prompts(self):
        frame = Image.new("RGB", (1280, 800))
        frame.putpixel((312 + 66 * 4, 720), SLOT_BORDER)
        self.assertEqual([slot for slot in range(1, 10) if tool_selected(frame, slot)], [5])
        frame.paste(letters(1, 30), (76, 740))
        self.assertTrue(prompt_shown(frame, Guard(76, 740, letters(1, 120))))
        self.assertFalse(prompt_shown(frame, Guard(76, 740, letters(2, 120))))

    def test_new_item_card_needs_both_the_key_and_the_banner(self):
        close = Guard(20, 734, letters(3, 0))
        frame = Image.new("RGB", (1280, 800))
        frame.paste(close.image, (20, 734))
        self.assertFalse(new_item_card(frame, close))
        frame.paste((250, 219, 160), (330, 60, 400, 200))
        self.assertTrue(new_item_card(frame, close))
