# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise full-frame watering spot discovery without a route or game input."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipIf
from unittest.mock import patch

from ..play.cli import run
from ..vision.soil import scan_frame

try:
    from PIL import Image, ImageDraw
    import numpy  # noqa: F401
except ImportError:
    Image = None


@skipIf(Image is None, "Pillow and NumPy are required")
class ScreenWaterTests(TestCase):
    def fixture(self, points, *, scale=3):
        frame = Image.new("RGB", (780, 470), (123, 242, 181))
        draw = ImageDraw.Draw(frame)
        for x, y, state in points:
            core, body = {
                "dry": ((137, 90, 62), (187, 129, 81)),
                "shade": ((127, 85, 60), (165, 114, 74)),
                "wet": ((89, 55, 36), (120, 78, 46)),
            }[state]
            draw.ellipse((x - 7 * scale, y - 7 * scale, x + 7 * scale, y + 7 * scale), fill=body)
            draw.ellipse((x - 3 * scale, y + scale, x + 3 * scale, y + 4 * scale), fill=core)
        # Similar colors alone (wood and a streak with no surrounding soil).
        draw.rectangle((300, 62, 490, 99), fill=(187, 129, 81))
        draw.rectangle((30, 200, 40, 254), fill=(137, 90, 62))
        return frame

    def test_finds_scattered_tiles_and_neighboring_tiles_without_a_grid(self):
        points = [(22, 35, "dry"), (70, 35, "shade"), (118, 35, "wet"), (752, 431, "dry"), (534, 238, "wet")]
        tiles = scan_frame(self.fixture(points))
        self.assertEqual(len(tiles), len(points))
        for x, y, state in points:
            near = [tile for tile in tiles if abs(tile.center[0] - x) <= 4 and abs(tile.center[1] - y) <= 4]
            self.assertEqual([tile.state for tile in near], ["dry" if state == "shade" else state])

    def test_can_scan_other_integer_pixel_scales_and_ignore_color_only(self):
        tiles = scan_frame(self.fixture([(147, 221, "dry")], scale=2), tile_size=32)
        self.assertEqual(len(tiles), 1)
        self.assertLessEqual(abs(tiles[0].center[1] - 221), 3)
        self.assertEqual(scan_frame(self.fixture([])), [])

    def test_saved_frame_command_prints_all_spots_and_writes_overlay_without_connecting(self):
        points = [(34 + 50 * i, 342, "dry") for i in range(14)] + [(600, 162, "wet")]
        with TemporaryDirectory() as scratch:
            path, overlay = (Path(scratch) / name for name in ("frame.png", "marked.png"))
            self.fixture(points).save(path)
            with patch("fields_of_mistria.play.cli.PrivateGame") as game, redirect_stdout(StringIO()) as out:
                self.assertEqual(run(["scan-water", str(path), "--overlay", str(overlay)]), 0)
            game.assert_not_called()
            self.assertTrue(overlay.is_file())
        header, *coords = out.getvalue().splitlines()
        self.assertIn("14 dry, 1 wet", header)
        self.assertEqual(len(set(coords)), 14)

    def test_live_scan_captures_once_without_sending_input(self):
        with patch("fields_of_mistria.play.cli.PrivateGame") as game, redirect_stdout(StringIO()):
            game.return_value.frame.return_value = self.fixture([])
            self.assertEqual(run(["scan-water"]), 0)
        game.return_value.frame.assert_called_once_with()
        game.return_value.action.assert_not_called()
