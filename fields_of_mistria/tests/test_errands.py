# SPDX-License-Identifier: AGPL-3.0-only
"""Check water-all by map position: where it starts, which crops get water, and reading soil."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import patch

from ..checks import RouteError
from ..play import cli, errands
from ..saves.crops import crop_centers

try:
    import numpy as np
    from PIL import Image
    from ..vision.soil import daylight, soil_state
except ImportError:
    np = None


class FakeFarm:
    """Rowan on a farm where each tile is dry, wet, or unreadable (None)."""

    def __init__(self, place, soil=None, at=(808, 311)):
        self.where, self.tiles, self.at = place, soil or {}, at
        self.farm = SimpleNamespace(route=lambda name: name, can_slot=4)
        self.log = []

    def arrive(self, name, timeout):
        if name != self.where:
            raise RouteError("not here")

    def play(self, route, *, execute):
        self.log.append(route)
        self.where, self.at = "porch", (808, 311) if route == "leave" else (820, 405)

    def soil(self, target):
        return self.tiles[target]

    def walk(self, target):
        self.log.append(("walk", target))
        self.at = target

    def select(self, step):
        self.log.append(("tool", step.slot))

    def water(self, step):
        self.log.append(("water", step.at))
        self.tiles[step.at] = "wet"


ROW = ((776, 424), (792, 424), (808, 424))


class LeaveHouseTests(TestCase):
    def test_leaves_only_from_the_house(self):
        for place, routes in (("bed", ["leave"]), ("porch", [])):
            player = FakeFarm(place)
            errands.leave_house(player)
            self.assertEqual(player.log, routes)

    def test_an_unknown_place_gets_no_input(self):
        player = FakeFarm("town")
        with self.assertRaisesRegex(RouteError, "no input sent"):
            errands.leave_house(player)
        self.assertEqual(player.log, [])


class WaterAllTests(TestCase):
    def test_waters_each_dry_crop_once_from_within_reach(self):
        player = FakeFarm("bed", dict.fromkeys(ROW, "dry"))
        self.assertIn("3 watered, 0 already wet", errands.water_all(player, ROW))
        self.assertEqual(player.log[:2], ["leave", "plot"])
        self.assertEqual(sorted(entry[1] for entry in player.log if entry[0] == "water"), sorted(ROW))
        self.assertIn(("walk", (776, 407)), player.log)

    def test_wet_crops_are_skipped(self):
        player = FakeFarm("porch", {**dict.fromkeys(ROW, "wet"), ROW[0]: "dry"}, at=(792, 407))
        self.assertIn("1 watered, 2 already wet", errands.water_all(player, ROW))
        self.assertEqual(player.log, [("tool", 4), ("water", ROW[0])])

    def test_unreadable_soil_is_reported_and_not_watered(self):
        player = FakeFarm("porch", {**dict.fromkeys(ROW, "wet"), ROW[1]: None}, at=(792, 407))
        with self.assertRaisesRegex(RouteError, r"2 already wet; could not tell .*\(792, 424\)"):
            errands.water_all(player, ROW)
        self.assertNotIn("water", [entry[0] for entry in player.log])

    def test_a_preview_only_looks(self):
        player = FakeFarm("bed", dict.fromkeys(ROW, "dry"))
        self.assertIn("no input", errands.run(player, ROW, execute=False))
        self.assertEqual(player.log, [])

    def test_only_crops_are_listed_from_the_save(self):
        objects = [{"object_id": "tulip", "stage": 4, "regrow_cycle": False, "top_left_x": 96.0, "top_left_y": 52},
                   {"object_id": "weed", "top_left_x": 92, "top_left_y": 50}]
        self.assertEqual(crop_centers({"farm": {"object_list": objects}}), [(776, 424)])


class CommandTests(TestCase):
    def run_command(self, *argv, chores=(), paused=False):
        profile = SimpleNamespace(raw={"chores": dict.fromkeys(chores), "farm": {}}, autosave=None)
        with patch.object(cli.RouteProfile, "load", return_value=profile), patch.object(cli, "Farm"), \
             patch.object(cli, "game_paused", return_value=paused), \
             patch.object(cli, "FarmPlayer") as self.player, patch.object(cli, "ChoreProfile") as self.marks, \
             patch.object(cli, "ChorePlayer"), patch.object(cli.errands, "run", return_value="done") as self.errand, \
             redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            return cli.run(argv), out.getvalue() + err.getvalue()

    def test_waters_by_map_position_unless_the_profile_calibrates_the_chore(self):
        with patch.object(errands, "crops_to_water", return_value=(ROW, None)):
            for argv, execute in ((("water-all",), True), (("water-all", "-e"), True), (("water-all", "-d"), False)):
                self.assertEqual(self.run_command(*argv)[0], 0)
                self.assertIs(self.errand.call_args.kwargs["execute"], execute)
                self.marks.assert_not_called()
            self.run_command("water-all", chores=("water-all",))
        self.marks.assert_called_once()
        self.errand.assert_not_called()

    def test_a_paused_game_gets_no_input(self):
        with patch.object(errands, "crops_to_water", return_value=(ROW, None)):
            code, text = self.run_command("water-all", "--execute", paused=True)
        self.assertEqual(code, 1)
        self.assertIn("unpause first", text)
        self.player.assert_not_called()

    def test_go_out_is_gone(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            cli.run(["go-out"])

    def test_water_all_sends_nothing_when_it_rains_or_nothing_grows(self):
        save = SimpleNamespace(read=lambda: {"farm": {"object_list": []}})
        for weather, message in (("heavy_inclement", "waters the whole farm"), ("calm", "No crops")):
            with patch.object(errands, "latest_save", return_value=save), patch.object(errands, "save_date"), \
                 patch.object(errands, "saved_weather", return_value=weather):
                code, text = self.run_command("water-all", "--execute")
            self.assertEqual(code, 0)
            self.assertIn(message, text)
            self.player.assert_not_called()


@skipIf(np is None, "Pillow and NumPy are not installed")
class SoilStateTests(TestCase):
    def test_reads_soil_through_the_morning_tint(self):
        land = np.random.default_rng(3).integers(60, 230, (300, 460, 3))
        day, morning = land.copy(), land.copy()
        for column, color in ((150, (187, 129, 81)), (180, (120, 78, 46))):
            morning[142:158, column - 8 + 5:column + 8 + 5] = color
        morning = morning * (0.8, 0.85, 0.95) + (4, 6, 20)

        def screen(view):
            return Image.fromarray(np.repeat(np.repeat(view, 3, 0), 3, 1)[:800, :1280].astype(np.uint8))

        view = daylight(screen(day[:267, :427]), screen(morning[:267, 5:432]), (5, 0))
        self.assertEqual([soil_state(view, column, 150) for column in (150, 180, 250)], ["dry", "wet", None])
