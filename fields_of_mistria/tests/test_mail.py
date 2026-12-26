# SPDX-License-Identifier: AGPL-3.0-only
"""Test inbox reporting without starting a game session."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from ..checks import RouteError
from ..play.cli import run
from ..saves.mail import check_mail


class MailTests(TestCase):
    def test_reports_unread_separately_from_old_mail(self):
        save = Mock()
        save.read.return_value = {"player": {"inbox": [
            {"path": "old_letter", "read": True}, {"path": "bridge_notice", "read": False},
        ]}}
        with patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=save):
            result = check_mail(Path("farm-autosave.sav"))
        self.assertIn("1 unread / 2 total", result)
        self.assertIn("- bridge_notice", result)
        self.assertNotIn("old_letter", result)

    def test_empty_inbox_is_not_the_same_as_unrecognized_data(self):
        save = Mock()
        with patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=save):
            save.read.return_value = {"player": {"inbox": []}}
            self.assertIn("0 unread / 0 total", check_mail(Path("farm-autosave.sav")))
            for player in ({}, {"inbox": [{"path": "letter", "read": "false"}]}):
                with self.subTest(player=player), self.assertRaisesRegex(RouteError, "mail status is unknown"):
                    save.read.return_value = {"player": player}
                    check_mail(Path("farm-autosave.sav"))

    def test_cli_uses_profile_save_or_explicit_override_without_connecting(self):
        with TemporaryDirectory() as scratch:
            folder = Path(scratch)
            profile = folder / "chores.json"
            profile.write_text(json.dumps({"autosave": "configured.sav"}))
            for override in (None, folder / "override.sav"):
                with self.subTest(override=override), patch("fields_of_mistria.play.cli.PrivateGame") as game, \
                     patch("fields_of_mistria.play.cli.check_mail", return_value="1 unread") as check, \
                     redirect_stdout(StringIO()) as output:
                    args = ["check-mail", "--profile", str(profile)]
                    if override is not None:
                        args.extend(["--save", str(override)])
                    self.assertEqual(run(args), 0)
                    self.assertEqual(output.getvalue().strip(), "1 unread")
                    check.assert_called_once_with(override or folder / "configured.sav")
                    game.assert_not_called()
