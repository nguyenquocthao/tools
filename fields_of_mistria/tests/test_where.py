# SPDX-License-Identifier: AGPL-3.0-only
"""Check the location read from the game's log. The lines are from a real log."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from ..checks import RouteError
from ..play import cli, session, where

MENU = "[7D] TRACE gml/objects/Setup.gml:30 -- Starting Setup Create...\n"
SAVE = "[E4] TRACE gml/scripts/GameplaySystems/Cycle/LoadGame.gml:306 -- loading town\n"


def enter(room):
    return (f"[73 | 6:26am]  TRACE gml/scripts/GameplaySystems/Locations/Taxi.gml:308 -- Executing a swap to '{room}'\n"
            f"[73 | 6:26am]  TRACE gml/objects/Game.gml:837 -- Loaded '{room}' in 0.535596s\n")


class WhereTests(TestCase):
    def test_the_last_loaded_location_is_printed_as_the_game_names_it(self):
        for room in ("player_home", "farm", "town", "haydens_farm", "small_coop<dyn 2>", "Dungeon<rm_mines_tide_fork>"):
            with self.subTest(room=room):
                self.assertEqual(where.last_location(MENU + enter("player_home") + SAVE + enter(room)), room)

    def test_no_location_on_the_main_menu_or_before_it(self):
        for log in ("", SAVE, enter("farm") + MENU):
            with self.subTest(log=log), self.assertRaisesRegex(RouteError, "No day is loaded"):
                where.last_location(log)

    def test_the_command_reads_the_log_that_the_game_has_open(self):
        with TemporaryDirectory() as folder:
            log = Path(folder) / "FieldsOfMistria" / "log.txt"
            log.parent.mkdir()
            log.write_text(enter("town"))
            (Path(folder) / "log.txt").write_text(enter("farm"))
            opened = Path(folder) / "fd"
            opened.mkdir()
            (opened / "1").symlink_to("pipe:[123]")
            (opened / "2").symlink_to(Path(folder) / "log.txt")
            with patch.object(session, "game_pid", return_value=123), \
                 patch.object(session, "open_files", return_value=opened), \
                 redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                self.assertEqual(cli.run(["where"]), 1)
                self.assertIn("log", err.getvalue())
                (opened / "3").symlink_to(log)
                with patch.object(cli.PrivateGame, "frame", return_value="screenshot"), \
                     patch.object(cli, "status", side_effect=lambda location, frame: f"{location} {frame}"):
                    self.assertEqual(cli.run(["where"]), 0)
            self.assertEqual(out.getvalue(), "town screenshot\n")
