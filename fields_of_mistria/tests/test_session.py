# SPDX-License-Identifier: AGPL-3.0-only
"""Check process lifecycle and background key holds without a real process or keyboard."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import signal
from threading import Event
from unittest import TestCase
from unittest.mock import call, patch

from window_control import HeldKey, private_action

from ..checks import RouteError, SessionError
from ..play.chores import CHORES
from ..play.cli import build_parser, run
from ..play.session import PrivateGame, managed_pause


class ManagedPauseTests(TestCase):
    def test_pause_is_sent_once_on_failure_and_handle_is_closed(self):
        with patch("window_control.private_request", return_value="Running on :2 (1280x800), app PID 123") as status, \
             patch("fields_of_mistria.play.session.os.pidfd_open", return_value=7, create=True) as fd, \
             patch("fields_of_mistria.play.session.Path.readlink", return_value=Path("FieldsOfMistria")), \
             patch("fields_of_mistria.play.session.signal.pidfd_send_signal", create=True) as send, \
             patch("fields_of_mistria.play.session.os.close") as close, redirect_stdout(StringIO()):
            with self.assertRaisesRegex(ValueError, "guard failed"), managed_pause("mistria"):
                self.assertEqual(send.call_args_list, [call(7, signal.SIGCONT)])
                raise RouteError("guard failed")
            status.assert_called_once_with("mistria", ("status",), timeout=5)
            fd.assert_called_once_with(123)
            self.assertEqual(send.call_args_list, [call(7, signal.SIGCONT), call(7, signal.SIGSTOP)])
            close.assert_called_once_with(7)

    def test_non_game_process_never_receives_a_signal(self):
        with patch("window_control.private_request", return_value="Running on :2 (1280x800), app PID 123"), \
             patch("fields_of_mistria.play.session.os.pidfd_open", return_value=7, create=True), \
             patch("fields_of_mistria.play.session.Path.readlink", return_value=Path("OtherProgram")), \
             patch("fields_of_mistria.play.session.signal.pidfd_send_signal", create=True) as send, \
             patch("fields_of_mistria.play.session.os.close") as close:
            with self.assertRaisesRegex(RouteError, "no signals sent"), managed_pause("mistria"):
                self.fail("Should not start a run")
            send.assert_not_called()
            close.assert_called_once_with(7)


class FakeKeyboard:
    def __init__(self):
        self.sent, self.released = [], Event()

    def keyDown(self, key, _pause=True):
        self.sent.append(("down", key))

    def keyUp(self, key, _pause=True):
        self.sent.append(("up", key))
        self.released.set()


class StartHoldTests(TestCase):
    def setUp(self):
        self.keyboard = FakeKeyboard()
        self.held = HeldKey(self.keyboard)
        self.addCleanup(self.held.release)

    def test_returns_at_once_and_releases_by_itself(self):
        self.held.start("w", 0.05)
        self.assertEqual(self.keyboard.sent, [("down", "w")])
        self.assertTrue(self.keyboard.released.wait(5))
        self.assertEqual(self.keyboard.sent, [("down", "w"), ("up", "w")])

    def test_the_same_key_stays_down_and_another_takes_its_place(self):
        self.held.start("w", 60)
        first = self.held.timer
        self.held.start("w", 60)
        self.held.release(first)  # a timer that fired just before it was replaced
        self.assertEqual(self.keyboard.sent, [("down", "w")])
        self.held.start("a", 60)
        self.held.release()
        self.held.release()
        self.assertEqual(self.keyboard.sent, [("down", "w"), ("up", "w"), ("down", "a"), ("up", "a")])

    def test_checks_the_action(self):
        self.assertEqual(private_action("start-hold W 0.02", (1280, 800)), ("start-hold", ("w", 0.02)))
        for line in ("start-hold w 0.01", "start-hold w 6", "start-hold w"):
            with self.subTest(line=line), self.assertRaises(RuntimeError):
                private_action(line, (1280, 800))

    def test_an_older_window_asks_for_a_restart(self):
        with patch("window_control.private_request", side_effect=RuntimeError("Expected: screenshot FILE")):
            with self.assertRaisesRegex(SessionError, "Restart it"):
                PrivateGame("mistria", Path()).action(("start-hold", "w", "0.5"))


class DryRunTests(TestCase):
    COMMANDS = (("go-to", "farm"), ("manual-save",), ("run", "p.json", "r"), ("walk-to", "1", "2"),
                ("watch-run", "go-to-farm"), ("play-day", "7"), *((name,) for name in CHORES))

    def test_input_is_the_default_and_dry_run_turns_it_off(self):
        parser = build_parser()
        for command in self.COMMANDS:
            for flags, execute in (((), True), (("-e",), True), (("--execute",), True),
                                   (("-d",), False), (("--dry-run",), False)):
                with self.subTest(command=command[0], flags=flags):
                    self.assertIs(parser.parse_args([*command, *flags]).execute, execute)

    def test_dry_run_refuses_options_that_need_input(self):
        for argv in (("go-to", "farm", "-d", "-e"), ("watch-run", "go-to-farm", "--manage-pause", "-d"),
                     ("run", "p.json", "r", "--next-day-save", "a.sav", "-d")):
            with self.subTest(argv=argv), redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit):
                run(argv)
            self.assertIn("--dry-run", err.getvalue())
