# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise visual discovery and checked watering without sending live input."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, call
import random

from ..play.chores import ChoreProfile
from ..play.watering import GridWaterer, WaterScan
from ..vision.frames import Guard

try:
    from PIL import Image, ImageDraw
    import numpy  # noqa: F401
except ImportError:
    Image = None


@skipIf(Image is None, "Pillow and NumPy are required")
class WaterTests(TestCase):
    def setUp(self):
        self.size = (200, 160)
        self.colors = {"dry": [188, 132, 82], "wet": [120, 78, 46], "other": [229, 189, 135]}
        self.mark = Image.new("RGB", (10, 10), "pink")
        ImageDraw.Draw(self.mark).rectangle((3, 3, 6, 6), fill="black")
        rng = random.Random(1)
        self.landmark = Image.frombytes("L", (24, 24), rng.randbytes(24 * 24)).convert("RGB")
        self.sprite = Image.frombytes("L", (12, 12), rng.randbytes(12 * 12)).convert("RGB")
        self.raw = {"origin": [90, 70], "tiles": [3, 1], "spacing": [24, 24], "sample": [-4, 2, 9, 5],
                    "colors": {state: [color] for state, color in self.colors.items()}, "patch": 24,
                    "landmark": [60, 38], "player": [90, 70], "reach": 30, "can_mark": "can"}
        self.marks = {"can": Guard(70, 129, self.mark), "plot": Guard(48, 26, self.landmark)}
        self.scan = WaterScan(self.raw, self.size, self.marks)

    def frame(self, states, *, shift=0, tool=True, player_x=None):
        frame = Image.new("RGB", self.size, "green")
        frame.paste(self.landmark, (48 + shift, 26))
        if player_x is not None:
            frame.paste(self.sprite, (player_x - 6, 46))
        draw = ImageDraw.Draw(frame)
        for index, state in enumerate(states):
            x, y = self.scan.centers[index]
            if state in self.colors:
                l, t, r, b = self.scan.box((x + shift, y))
                draw.rectangle((l, t, r - 1, b - 1), fill=tuple(self.colors[state]))
        if tool:
            frame.paste(self.mark, (70, 129))
        return frame

    def runner(self, *frames):
        game = Mock()
        game.frame.side_effect = frames
        return game, GridWaterer(game, game.frame, self.scan, sleep=Mock())

    def test_strict_crop_cells_stop_before_watering_when_any_is_unknown(self):
        raw = {key: value for key, value in self.raw.items() if key not in {"origin", "tiles"}}
        self.scan = WaterScan(raw | {"cells": [[90, 70], [138, 70]], "require_all": True}, self.size, self.marks)
        game, water = self.runner()
        with self.assertRaisesRegex(ValueError, "not all verified"):
            water.run(self.frame(["dry", "unknown"]), execute=True)
        game.action.assert_not_called()
        final = self.frame(["wet", "wet"])
        self.assertIn("2 wet", water.run(final, execute=True))
        game.action.assert_not_called()

    def test_preview_discovers_new_dry_tiles_without_input(self):
        game, water = self.runner()
        frame = self.frame(["wet", "unknown", "dry"])
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "preview.png"
            self.assertIn("1 dry, 1 wet, 1 unclassified: 138,70", water.run(frame, execute=False, overlay=p))
            self.assertTrue(p.is_file())
        game.action.assert_not_called()

    def test_waters_two_discovered_tiles_and_leaves_unknown_untouched(self):
        before = self.frame(["dry", "dry", "unknown"])
        game, water = self.runner(self.frame(["wet", "dry", "unknown"]), self.frame(["wet", "wet", "unknown"]))
        self.assertIn("watered 2; skipped 0 wet; 1 unclassified", water.run(before, execute=True))
        self.assertEqual(game.action.call_args_list, [call(("mousehold", "90", "70", "0.46")),
                                                      call(("mousehold", "114", "70", "0.46"))])

    def test_walks_toward_out_of_reach_tile_and_updates_click_coordinates(self):
        before = self.frame(["other", "wet", "dry"])
        game, water = self.runner(self.frame(["other", "wet", "dry"], shift=-28),
                                  self.frame(["other", "wet", "wet"], shift=-32))
        self.assertIn("watered 1", water.run(before, execute=True))
        move, click = game.action.call_args_list
        self.assertEqual(move.args[0][:2], ("hold", "d"))
        self.assertEqual(click, call(("mousehold", "110", "70", "0.46")))
        self.assertEqual(game.frame.call_count, 2)  # One arrival frame and one click verification.

    def test_rescans_a_tile_revealed_by_movement(self):
        before = self.frame(["other", "unknown", "dry"])
        game, water = self.runner(self.frame(["other", "dry", "dry"], shift=-28),
                                  self.frame(["other", "wet", "dry"], shift=-28),
                                  self.frame(["other", "wet", "wet"], shift=-28))
        self.assertIn("watered 2; skipped 0 wet; 0 unclassified", water.run(before, execute=True))
        self.assertEqual([entry.args[0][1] for entry in game.action.call_args_list], ["d", "86", "110"])

    def test_uses_player_marker_to_approach_on_a_fixed_camera(self):
        self.scan = WaterScan(self.raw | {"player_marker": [90, 52], "player_patch": 12}, self.size, self.marks)
        before = self.frame(["other", "wet", "dry"], player_x=90)
        game, water = self.runner(self.frame(["other", "wet", "dry"], player_x=118),
                                  self.frame(["other", "wet", "wet"], player_x=118))
        self.assertIn("watered 1", water.run(before, execute=True))
        move, click = game.action.call_args_list
        self.assertEqual(move.args[0][:2], ("hold", "d"))
        self.assertEqual(click, call(("mousehold", "138", "70", "0.46")))
        self.assertEqual(game.frame.call_count, 2)

    def test_rechecks_a_transiently_lost_landmark_without_clicking_again(self):
        before = self.frame(["dry", "other", "other"])
        game, water = self.runner(Image.new("RGB", self.size, "black"), self.frame(["wet", "other", "other"]))
        self.assertIn("watered 1", water.run(before, execute=True))
        game.action.assert_called_once_with(("mousehold", "90", "70", "0.46"))

    def test_does_not_walk_to_a_tile_already_wet_on_the_latest_frame(self):
        before = self.frame(["dry", "other", "dry"])
        game, water = self.runner(self.frame(["wet", "other", "wet"]))
        self.assertIn("watered 1; skipped 1 wet", water.run(before, execute=True))
        game.action.assert_called_once_with(("mousehold", "90", "70", "0.46"))

    def test_stops_without_retrying_unverified_click_and_wrong_tool(self):
        before = self.frame(["dry", "other", "other"])
        game, water = self.runner(before, before, before)
        with self.assertRaisesRegex(ValueError, "did not verify wet after one click"):
            water.run(before, execute=True)
        game.action.assert_called_once()
        game, water = self.runner()
        with self.assertRaisesRegex(ValueError, "watering can first"):
            water.run(self.frame(["dry"], tool=False), execute=True)
        game.action.assert_not_called()

    def test_profile_chooses_named_plot_and_preserves_legacy_mode(self):
        profile = SimpleNamespace(size=self.size, path=Path("chores.json"), marks=self.marks, autosave=None,
            raw={"locations": {"plot": ["plot"]}, "chores": {"water-all": {"default": "test",
                "plots": {"test": {"at": "plot", "scan": self.raw}}}}})
        self.assertEqual(ChoreProfile(profile, "water-all", plot="test").scan.centers, self.scan.centers)
        with self.assertRaisesRegex(ValueError, "Choose a plot"):
            ChoreProfile(profile, "water-all", plot="missing")
