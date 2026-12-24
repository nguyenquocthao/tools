# SPDX-License-Identifier: AGPL-3.0-only
"""Test whole chores with synthetic screens and an isolated save stub."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipIf
from unittest.mock import Mock, call, patch

from .chores import ChorePlayer, ChoreProfile
from .play import DAY_SECONDS, RouteProfile, run

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


@skipIf(Image is None, "Pillow is not installed")
class ChoreTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "chores.json"
        self.images = {}
        self.data = {
            "size": [70, 25], "marks": {},
            "locations": {name: [name] for name in ("room", "yard", "town", "plot")},
            "paths": [{"from": src, "to": dest, "route": f"{src}-{dest}"} for src, dest in
                      [("room", "yard"), ("yard", "plot"), ("plot", "yard"), ("town", "yard"), ("yard", "room")]],
            "chores": {
                "go-out": {"at": ["yard", "plot"]},
                "go-to-farm": {"at": ["yard", "plot"]},
                "water-all": {"at": "plot", "route": "water"},
                "go-to-sleep": {"at": "room", "route": "sleep"},
            },
            "autosave": "test-autosave.sav",
            "routes": {},
        }
        for name, x, color in (
            ("room", 0, "brown"), ("yard", 0, "red"), ("town", 0, "blue"), ("plot", 0, "green"),
            ("can", 12, "cyan"), ("other", 12, "yellow"), ("dry1", 24, "orange"), ("wet1", 24, "navy"),
            ("dry2", 36, "orange"), ("wet2", 36, "navy"), ("bed", 0, "purple"), ("next", 0, "pink"),
        ):
            image = Image.new("RGB", (10, 10), color)
            ImageDraw.Draw(image).rectangle((2, 2, 6, 6), fill="white")
            image.save(self.path.with_name(f"{name}.png"))
            self.data["marks"][name] = [x, 0, f"{name}.png"]
            self.images[name] = (image, x)
        routes = self.data["routes"]
        for leg in self.data["paths"]:
            routes[leg["route"]] = [self.step("walk", [leg["from"]], [leg["to"]], key="s", seconds=.5)]
        routes["water"] = [self.step("key", ["plot", "other"], ["plot", "can"], key="2", skip_if_after=True)]
        for i, x in enumerate((28, 40), 1):
            routes["water"].append(self.step("water", ["plot", "can", f"dry{i}"], ["plot", "can", f"wet{i}"],
                                             at=[x, 5]))
        routes["sleep"] = [self.step("key", [src], [dest], key="e") for src, dest in
                           [("room", "bed"), ("bed", "next"), ("next", "room")]]

    @staticmethod
    def step(kind, before, after, **options):
        return dict(label=f"{kind}: {' '.join(after)}", kind=kind, before=before, after=after, **options)

    def frame(self, *names):
        image = Image.new("RGB", (70, 25), "black")
        for name in names:
            mark, x = self.images[name]
            image.paste(mark, (x, 0))
        return image

    def setup_chore(self, command, *frames):
        self.path.write_text(json.dumps(self.data))
        game = Mock()
        game.frame.side_effect = frames
        profile = ChoreProfile(RouteProfile(self.path), command)
        return game, ChorePlayer(game, profile, 0, sleep=Mock())

    def test_farm_return_and_exit_choose_route_or_stop_if_already_outside(self):
        for command, place in [("go-out", "room"), ("go-to-farm", "town")]:
            with self.subTest(command=command):
                game, chore = self.setup_chore(command, self.frame(place), self.frame("yard"))
                self.assertIn("arrived at yard", chore.play(execute=True))
                game.action.assert_called_once_with(("hold", "s", "0.5"))
        game, chore = self.setup_chore("go-to-farm", self.frame("plot"))
        self.assertIn("already at plot", chore.play(execute=True))
        game.action.assert_not_called()

    def test_water_all_navigates_and_skips_already_selected_can_and_wet_tile(self):
        start = self.frame("plot", "can", "wet1", "dry2")
        done = self.frame("plot", "can", "wet1", "wet2")
        game, chore = self.setup_chore("water-all", self.frame("town"), self.frame("yard"), start, start, start, done)
        self.assertIn("verified 2", chore.play(execute=True))
        self.assertEqual(game.action.call_args_list, [call(("hold", "s", "0.5"))] * 2 +
                         [call(("mousehold", "40", "5", "0.19"))])

    def test_unknown_location_and_unverified_arrival_send_no_followup(self):
        game, chore = self.setup_chore("go-out", self.frame())
        with self.assertRaisesRegex(ValueError, "No calibrated starting location"):
            chore.play(execute=True)
        game.action.assert_not_called()
        self.data["routes"]["room-yard"][0]["after"] = ["town"]
        game, chore = self.setup_chore("go-out", self.frame("room"), self.frame("town"), self.frame("town"))
        with self.assertRaisesRegex(ValueError, "Could not verify arrival"):
            chore.play(execute=True)
        game.action.assert_called_once()

    def test_sleep_checks_save_before_input_and_waits_after_next_day(self):
        sleep_frames = [self.frame(place) for place in ("yard", "room", "bed", "next", "room")]
        game, chore = self.setup_chore("go-to-sleep", *sleep_frames)
        with self.assertRaisesRegex(ValueError, "No autosave"):
            chore.play(execute=True)
        game.action.assert_not_called()
        game, chore = self.setup_chore("go-to-sleep", *sleep_frames)
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": DAY_SECONDS}}
        with patch("fields_of_mistria.chores.SaveFile.scan", return_value=saved), \
             patch("fields_of_mistria.chores.wait_for_next_date") as wait:
            def verified(*args, **kwargs):
                self.assertEqual(game.action.call_count, 4)
                return 2 * DAY_SECONDS
            wait.side_effect = verified
            self.assertIn("next morning saved (day 3", chore.play(execute=True))
            self.assertEqual(wait.call_args.args[:3], (saved, DAY_SECONDS, 25))

    def test_cli_preview_prints_plan_without_input(self):
        game, _ = self.setup_chore("water-all", self.frame("town"))
        with patch("fields_of_mistria.play.PrivateGame", return_value=game), redirect_stdout(StringIO()) as output:
            self.assertEqual(run(["water-all", "--profile", str(self.path)]), 0)
        self.assertIn("town → yard → plot → task (dry run; no input)", output.getvalue())
        game.action.assert_not_called()
