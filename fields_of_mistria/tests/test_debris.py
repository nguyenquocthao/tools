# SPDX-License-Identifier: AGPL-3.0-only
"""Test screenshot cleanup target detection with generated sprites, not game assets."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipIf
from unittest.mock import patch
from zipfile import ZipFile

from ..play.cli import run
from ..vision.debris import Target, load_templates, scan_frame, sprite_samples

try:
    import numpy as np
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


@skipIf(Image is None or sys.version_info < (3, 11), "needs Pillow, NumPy, and tomllib")
class ScreenTargetsTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.archive = self.directory / "assets.zip"
        self.assets = {
            "rock": ("spr_farm_rock_small_t1_c1_spring", (148, 130, 112)),
            "tree": ("spr_tree_oak_spring_1_main_stage4", (56, 156, 91)),
            "weed": ("spr_weed_small_spring_1", (52, 198, 150)),
        }
        self.sprites = {}
        with ZipFile(self.archive, "w") as archive:
            for kind, (name, color) in self.assets.items():
                sprite = Image.new("RGBA", (18, 20))
                draw = ImageDraw.Draw(sprite)
                draw.ellipse((2, 3, 15, 13), fill=(*color, 255))
                draw.rectangle((5, 5, 10, 10), fill=(*[c - 35 for c in color], 255))
                draw.rectangle((7, 11, 11, 15), fill=(*[c + 44 for c in color], 255))
                self.sprites[kind] = sprite
                buffer = BytesIO()
                sprite.save(buffer, "PNG")
                member = f"animations/{name}"
                archive.writestr(member + ".png", buffer.getvalue())
                archive.writestr(member + ".meta.toml", "[asset_properties]\nframe_size = [18, 20]\n")

    def scene(self, scale, *targets):
        frame = Image.new("RGB", (140, 90), (116, 235, 194))
        for kind, x, y in targets:
            raw = np.array(self.sprites[kind], dtype=np.int16)
            raw[..., :3] = (raw[..., :3] + (13, -9, 11)).clip(0, 255)
            sprite = Image.fromarray(raw.astype(np.uint8), "RGBA")
            frame.paste(sprite, (x, y), sprite)
        return frame.resize((frame.width * scale, frame.height * scale), Image.Resampling.NEAREST)

    def test_finds_pixels_with_a_light_tint_and_ignores_color_alone(self):
        template = sprite_samples(np.array(self.sprites["rock"], dtype=np.int16))
        frame = self.scene(2, ("rock", 34, 25), ("rock", 54, 25))
        ImageDraw.Draw(frame).rectangle((180, 70, 240, 110), fill=(148, 130, 112))
        self.assertEqual(scan_frame(frame, [("rock", template)] * 2, scale=2), [
            Target("rock", "pickaxe", 87, 81), Target("rock", "pickaxe", 127, 81),
        ])
        self.assertEqual(scan_frame(self.scene(3), [("rock", template)]), [])

    def test_tool_filter_only_loads_matching_sprites(self):
        self.assertEqual([kind for kind, _ in load_templates(self.archive, "sword")], ["weed"])
        frame = self.scene(3, ("rock", 19, 16), ("tree", 56, 32), ("weed", 89, 48))
        results = scan_frame(frame, load_templates(self.archive, None))
        self.assertEqual({(r.kind, r.tool) for r in results},
                         {("rock", "pickaxe"), ("tree", "axe"), ("weed", "sword")})

    def test_saved_frame_outputs_coordinates_and_overlay_without_game_connection(self):
        path, overlay = (self.directory / n for n in ("frame.png", "overlay.png"))
        self.scene(3, ("rock", 34, 25)).save(path)
        with patch("fields_of_mistria.play.cli.PrivateGame") as game, redirect_stdout(StringIO()) as stdout:
            code = run(["scan-targets", str(path), "--archive", str(self.archive), "--tool", "pickaxe",
                        "--overlay", str(overlay), "--json"])
        self.assertEqual(code, 0)
        game.assert_not_called()
        self.assertEqual(json.loads(stdout.getvalue()), [{"kind": "rock", "tool": "pickaxe", "x": 130, "y": 121}])
        self.assertTrue(overlay.is_file())

    def test_live_frame_is_captured_once_and_no_input_is_sent(self):
        with patch("fields_of_mistria.play.cli.PrivateGame") as game, redirect_stdout(StringIO()) as stdout:
            game.return_value.frame.return_value = self.scene(3)
            self.assertEqual(run(["scan-targets", "--archive", str(self.archive), "--json"]), 0)
        game.return_value.frame.assert_called_once_with()
        game.return_value.action.assert_not_called()
        self.assertEqual(json.loads(stdout.getvalue()), [])
