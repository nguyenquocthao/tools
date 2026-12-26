# SPDX-License-Identifier: AGPL-3.0-only

from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from ..command_log import LOGGED, log_command
from .test_code_map import modules

ROOT = Path(__file__).parents[1]


class CommandLogTests(TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.log = Path(scratch.name) / "commands.log"
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop(LOGGED, None)

    def run_command(self, *words):
        with patch.object(sys, "orig_argv", ["python", "-m", *words]):
            log_command(self.log)

    def test_adds_one_line_per_command(self):
        self.run_command("fields_of_mistria.play", "go-to", "farm")
        os.environ[LOGGED] = "1"  # Left by another process, such as a parent.
        self.run_command("fields_of_mistria.game_data", "search", "two words")
        first, second = self.log.read_text().splitlines()
        self.assertRegex(first, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d  python -m fields_of_mistria\.play go-to farm$")
        self.assertTrue(second.endswith("  python -m fields_of_mistria.game_data search 'two words'"))

    def test_a_rerun_in_the_same_process_is_logged_once(self):
        self.run_command("fields_of_mistria.control", "pause")
        self.run_command("fields_of_mistria.control", "pause")
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_an_unwritable_log_does_not_stop_the_command(self):
        self.log.mkdir()
        with redirect_stderr(StringIO()) as err:
            self.run_command("fields_of_mistria.control", "pause")
        self.assertIn("Command not logged", err.getvalue())

    def test_every_command_logs_itself_first(self):
        found = 0
        for path in modules():
            text = path.read_text(encoding="utf-8")
            if match := re.search(r'^if __name__ == "__main__":\n(.*)', text, re.MULTILINE):
                found += 1
                with self.subTest(command=path.relative_to(ROOT).as_posix()):
                    self.assertEqual(match[1].strip(), "log_command()")
        self.assertEqual(found, 6)
