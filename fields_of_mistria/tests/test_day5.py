# SPDX-License-Identifier: AGPL-3.0-only
"""Check the screenshot planner without playing the day or reading a real save."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from ..play.cli import run
from ..play.day5 import DayStart, cleanup_pass, morning
from ..saves.days import DAY_SECONDS
from ..vision.debris import Target
from .test_tracker import save_bytes


class Day5Tests(TestCase):
    def fixture(self, *, day=5, weather="calm", pickaxe=False):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "auto.sav"
        path.write_bytes(save_bytes({
            "gamedata": {"date": (day - 1) * DAY_SECONDS, "weather": {"forecast": [weather] * 28}},
            "farm": {"object_list": ([{"object_id": "turnip", "stage": 4}] * 2
                                     + [{"object_id": "turnip", "stage": 3}]
                                     + [{"object_id": "tulip", "stage": 3}] * 3)},
            "player": {"stats": {"stamina_current": 100},
                       "inventory": [{"item": {"item_id": "pick_axe_worn" if pickaxe else "axe_worn"}}]},
        }))
        return path

    def test_morning_reserves_watering_and_detects_ripe_crops(self):
        self.assertEqual(morning(self.fixture()), DayStart(96, 4, 2, False, False))
        self.assertEqual(morning(self.fixture(weather="inclement", pickaxe=True)), DayStart(100, 0, 2, True, False))
        self.assertEqual(morning(self.fixture(), stamina=27, pickaxe_ready=True), DayStart(27, 4, 2, True, True))
        with self.assertRaisesRegex(ValueError, "--stamina"):
            morning(self.fixture(), stamina=101)

    def test_keeps_nearby_targets_and_does_not_reallocate_offscreen_rocks(self):
        tree, branch = Target("tree", "axe", 105, 11), Target("branch", "axe", 150, 11)
        rock = Target("rock", "pickaxe", 220, 10)
        unreachable_in_frame = Target("rock", "pickaxe", 500, 10)
        weed, distant_grass = Target("weed", "sword", 65, 22), Target("grass", "sword", 10, 100)
        plan = cleanup_pass([distant_grass, rock, tree, branch, weed, unreachable_in_frame], (10, 10),
                            stamina=96)
        self.assertEqual(plan.targets, [weed, tree, branch, rock])
        self.assertEqual((plan.wood_budget, plan.rock_slots, plan.finish_budget), (40, 15, 11))

    def test_caps_rock_count_to_available_stamina_and_can_redirect_budget(self):
        rock, axe = Target("rock", "pickaxe", 100, 10), Target("branch", "axe", 100, 16)
        plan = cleanup_pass([rock, axe], (50, 10), stamina=13)
        self.assertEqual((plan.rock_slots, plan.wood_budget, plan.finish_budget), (0, 2, 11))
        self.assertEqual(plan.targets, [axe])
        plan = cleanup_pass([rock, axe], (50, 10), stamina=40, rocks_left=0)
        self.assertEqual((plan.rock_slots, plan.wood_budget), (0, 29))

    def test_wrong_date_stops_before_capture_or_scan(self):
        with patch("fields_of_mistria.play.cli.PrivateGame") as game, redirect_stderr(StringIO()) as err:
            self.assertEqual(run(["plan-day5", "--save", str(self.fixture(day=6))]), 1)
        game.assert_not_called()
        self.assertIn("Spring 5", err.getvalue())

    def test_captures_once_and_never_sends_input(self):
        frame = Mock(width=1280, height=800)
        candidates = [Target("rock", "pickaxe", 670, 415)]
        with (patch("fields_of_mistria.play.cli.PrivateGame") as game,
              patch("fields_of_mistria.play.day5.FarmClock") as clock,
              patch("fields_of_mistria.play.day5.detect_targets", return_value=candidates) as detector,
              redirect_stdout(StringIO()) as out):
            game.return_value.frame.return_value = frame
            clock.return_value.read.return_value = 8 * 60
            self.assertEqual(run(["plan-day5", "--save", str(self.fixture())]), 0)
        game.return_value.frame.assert_called_once_with()
        game.return_value.action.assert_not_called()
        detector.assert_called_once_with(frame, archive=None, scale=3)
        self.assertIn("Pickaxe blocked", out.getvalue())
        self.assertIn("670,415", out.getvalue())
        self.assertIn("Rescan nearby for 14", out.getvalue())
