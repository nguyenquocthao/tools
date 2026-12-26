# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise camera-relative walking without opening or controlling the game."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch
import random

from ..checks import WalkError
from ..play.cli import run
from ..play.walker import Walker
from ..vision.landmark import Landmark

try:
    import numpy  # noqa: F401
    from PIL import Image
except ImportError:
    Image = None


@skipIf(Image is None, "Pillow and NumPy required")
class WalkTests(TestCase):
    def setUp(self):
        self.size = (260, 200)
        self.anchor = (130, 100)
        rng = random.Random(6)
        self.detail = Image.frombytes("L", (32, 32), rng.randbytes(32 * 32)).convert("RGB")
        self.sprite = Image.frombytes("L", (18, 18), rng.randbytes(18 * 18)).convert("RGB")

    def frame(self, *points, player=None):
        image = Image.new("RGB", self.size, "darkgreen")
        for x, y in points:
            image.paste(self.detail, (x - 16, y - 16))
        if player is not None:
            x, y = player
            image.paste(self.sprite, (x - 9, y - 9))
        return image

    def test_tracks_both_axes_to_destination_offset_from_landmark(self):
        # The rock is 45 px above the destination. It shifts left as Rowan
        # walks right, then up as Rowan walks down.
        points = [(183, 92), (151, 92), (151, 61), (130, 61)]
        game = Mock()
        game.frame.side_effect = [self.frame(point) for point in points]
        result = Walker(game, sleep=Mock()).walk((183, 137), player=self.anchor,
                                                 feature=points[0], patch=32, tolerance=6, execute=True)
        self.assertIn("in 3 movement input(s)", result)
        self.assertEqual([call.args[0][:2] for call in game.action.call_args_list],
                         [("hold", "d"), ("hold", "s"), ("hold", "d")])

    def test_corrects_one_confirmed_overshoot(self):
        game = Mock()
        game.frame.side_effect = [self.frame(pt) for pt in [(187, 63), (125, 63), (152, 63)]]
        result = Walker(game, sleep=Mock()).walk((166, 100), feature=(187, 63), patch=32,
                                                 tolerance=8, execute=True)
        self.assertIn("in 2 movement input(s)", result)
        self.assertEqual([entry.args[0][1] for entry in game.action.call_args_list], ["d", "a"])

    def test_tracks_rowan_when_camera_is_fixed(self):
        game = Mock()
        game.frame.side_effect = [self.frame((180, 55), player=(x, 83)) for x in (130, 151, 175)]
        start = Mock()
        result = Walker(game, sleep=Mock(), on_start=start).walk(
            (175, 100), player=self.anchor, feature=(180, 55), patch=32,
            player_marker=(130, 83), player_patch=18, tolerance=6, execute=True,
        )
        self.assertIn("moved dx=45, dy=0; remaining dx=0, dy=0", result)
        self.assertEqual([entry.args[0][1] for entry in game.action.call_args_list], ["d", "d"])
        start.assert_called_once()

    def test_subtracts_camera_motion_from_player_motion_on_both_axes(self):
        game = Mock()
        game.frame.side_effect = [self.frame(rock, player=player) for rock, player in (
            ((190, 55), (130, 83)), ((167, 55), (152, 83)), ((166, 43), (151, 100)),
        )]
        result = Walker(game, sleep=Mock()).walk(
            (175, 129), player=self.anchor, feature=(190, 55), patch=32,
            player_marker=(130, 83), player_patch=18, tolerance=6, execute=True,
        )
        self.assertIn("moved dx=45, dy=29; remaining dx=0, dy=0", result)
        self.assertEqual([entry.args[0][1] for entry in game.action.call_args_list], ["d", "s"])

    def test_camera_only_motion_is_not_progress_and_missing_sprite_stops(self):
        first = self.frame((190, 55), player=(130, 83))
        for next_frame, message in ((self.frame((167, 55), player=(107, 83)), "Rowan did not move"),
                                    (self.frame((167, 55)), "Player marker: Lost landmark")):
            with self.subTest(message=message):
                game = Mock()
                game.frame.side_effect = [first] + [next_frame] * 3
                with self.assertRaisesRegex(WalkError, message):
                    Walker(game, sleep=Mock()).walk(
                        (175, 100), player=self.anchor, feature=(190, 55), patch=32,
                        player_marker=(130, 83), player_patch=18, tolerance=6, execute=True,
                    )
                game.action.assert_called_once()

    def test_cli_saves_original_frame_without_sending_input(self):
        game = Mock()
        original = self.frame((190, 55), player=(130, 83))
        game.frame.return_value = original
        with TemporaryDirectory() as directory, patch("fields_of_mistria.play.cli.PrivateGame", return_value=game):
            ref = Path(directory) / "start.png"
            command = ["walk-to", "175", "100", "--landmark", "190", "55", "--player-marker", "130", "83",
                       "--patch", "32", "--player-patch", "18", "--start-frame", str(ref), "--dry-run"]
            with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
                self.assertEqual(run(command), 0)
                self.assertEqual(run(command), 1)  # Do not overwrite the saved reference.
            self.assertIn("goal dx=45, dy=0", output.getvalue())
            with Image.open(ref) as saved:
                self.assertEqual(saved.tobytes(), original.tobytes())
            game.action.assert_not_called()

    def test_dry_run_finds_landmark_next_to_plain_destination(self):
        game = Mock()
        game.frame.return_value = self.frame((200, 67))
        result = Walker(game, sleep=Mock()).walk((200, 115), patch=32)
        self.assertIn("Tracking (200, 67)", result)
        self.assertIn("dry run", result)
        game.action.assert_not_called()

    def test_no_input_on_ambiguous_or_blank_landmark(self):
        for frame, error in ((self.frame((191, 80), (191, 135)), "multiple"),
                             (self.frame(), "little detail")):
            with self.subTest(error=error):
                game = Mock()
                game.frame.return_value = frame
                with self.assertRaisesRegex(WalkError, error):
                    Walker(game).walk((195, 120), feature=(191, 80), patch=32, execute=True)
                game.action.assert_not_called()

    def test_never_sends_another_key_when_landmark_stalls_is_lost_or_moves_wrong_way(self):
        start = self.frame((180, 55))
        for later, error in ((start, "Camera did not move"), (self.frame(), "Lost landmark"),
                             (self.frame((194, 55)), "Camera did not move")):
            with self.subTest(error=error):
                game = Mock()
                game.frame.side_effect = [start] + [later] * 3
                with self.assertRaisesRegex(WalkError, error):
                    Walker(game, sleep=Mock()).walk((180, 120), feature=(180, 55), patch=32, execute=True)
                game.action.assert_called_once()

    def test_landmark_matches_clipped_search_window(self):
        tracker = Landmark(self.frame((21, 24)), (21, 24), 32)
        self.assertEqual(tracker.locate(self.frame((17, 36)), (21, 24), 64), (17, 36))

    def test_cli_saves_only_requested_crop_on_failure(self):
        game = Mock()
        game.frame.return_value = self.frame()
        with TemporaryDirectory() as directory, patch("fields_of_mistria.play.cli.PrivateGame", return_value=game):
            stop = Path(directory) / "stop.png"
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors:
                result = run(["walk-to", "200", "130", "--landmark", "200", "70", "--execute",
                              "--stop-frame", str(stop), "--stop-crop", "12", "20", "32", "30"])
            self.assertEqual(result, 1)
            self.assertIn("too little detail", errors.getvalue())
            with Image.open(stop) as image:
                self.assertEqual(image.size, (32, 30))
            game.action.assert_not_called()
