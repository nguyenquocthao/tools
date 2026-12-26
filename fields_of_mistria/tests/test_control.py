# SPDX-License-Identifier: AGPL-3.0-only
"""Check the control commands without a game, a real process, or Pillow."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import signal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

from .. import control
from ..checks import RouteError, SessionError
from ..play import session
from ..play.session import game_paused


class Screens:
    """Stand in for ScreenPlayer: each wait reads the next list of frame names."""

    def __init__(self, *waits):
        self.waits, self.game, self.sleep = list(waits), Mock(), Mock()
        self.timeout, self.timeouts = None, []

    def frames(self):
        self.timeouts.append(self.timeout)
        return iter(self.waits.pop(0))


TITLE = SimpleNamespace(x=520, y=226, image=SimpleNamespace(size=(250, 60)), matches=lambda frame: frame == "title")
CLOCK = SimpleNamespace(read=lambda frame: 360 if frame == "farm" else None)


class LoadDayTests(TestCase):
    def test_continue_is_clicked_once_without_waiting_for_the_title(self):
        screens = Screens(["title"], ["title", "black", "farm"])
        self.assertEqual(control.load_day(screens, TITLE, CLOCK), "Day loaded, at 06:00.")
        self.assertEqual(screens.game.action.call_args_list, [call(("click", "645", "256"))])
        self.assertEqual(screens.timeouts, [0, control.LOAD_TIMEOUT])

    def test_no_click_without_the_title_screen(self):
        for frame, message in (("farm", "already loaded, at 06:00; no input sent"), ("black", "no input sent")):
            screens = Screens([frame])
            with self.subTest(frame=frame), self.assertRaisesRegex(RouteError, message):
                control.load_day(screens, TITLE, CLOCK)
            screens.game.action.assert_not_called()

    def test_unverified_load_is_reported_and_not_retried(self):
        screens = Screens(["title"], ["title", "black"])
        with self.assertRaisesRegex(RouteError, "Clicked Continue once"):
            control.load_day(screens, TITLE, CLOCK)
        self.assertEqual(screens.game.action.call_count, 1)


def mark(name, *also):
    return SimpleNamespace(x=100, y=200, image=SimpleNamespace(size=(20, 10)), matches=lambda frame: frame in (name, *also))


class LeaveDayTests(TestCase):
    # The gear tab stays visible on the later Settings pages, as in the game.
    MARKS = {"hud-book": mark("farm"), "menu-settings": mark("bag", "settings", "exit"),
             "menu-exit": mark("settings"), "menu-return": mark("exit"), control.TITLE: TITLE}
    ESCAPE, CLICK = call(("hold", "escape", "0.05")), call(("click", "110", "205"))

    def leave(self, *waits):
        self.screens = Screens(*waits)
        return control.leave_day(self.screens, self.MARKS)

    def test_each_screen_gets_one_input(self):
        self.assertIn("Main menu is showing", self.leave(
            ["farm"], ["farm", "bag"], ["bag", "settings"], ["settings", "exit"], ["exit", "black", "title"]))
        self.assertEqual(self.screens.game.action.call_args_list, [self.ESCAPE] + [self.CLICK] * 3)
        self.assertEqual(self.screens.timeouts, [0] + [control.LOAD_TIMEOUT] * 4)

    def test_starts_from_an_open_menu(self):
        self.leave(["exit"], ["exit", "title"])
        self.assertEqual(self.screens.game.action.call_args_list, [self.CLICK])

    def test_no_input_on_the_title_or_an_unknown_screen(self):
        self.assertIn("Already", self.leave(["title"]))
        self.screens.game.action.assert_not_called()
        with self.assertRaisesRegex(RouteError, "last input sent: Nothing"):
            self.leave(["dialogue"])
        self.screens.game.action.assert_not_called()

    def test_an_unchanged_screen_is_not_retried(self):
        with self.assertRaisesRegex(RouteError, "last input sent: hud-book"):
            self.leave(["farm"], ["farm", "farm"])
        self.assertEqual(self.screens.game.action.call_args_list, [self.ESCAPE])


class WaitForMenuTests(TestCase):
    def wait(self, frames):
        screens = Screens(frames)
        with patch.object(control, "screen_check") as check:
            check.return_value.__enter__.return_value = (screens, {control.TITLE: TITLE}, CLOCK)
            check.return_value.__exit__.return_value = False
            try:
                return control.wait_for_menu("mistria")
            finally:
                screens.game.action.assert_not_called()

    def test_waits_for_the_menu_without_input(self):
        self.assertIn("Main menu is showing", self.wait(["black", "logo", "title"]))
        self.assertIn("already loaded, at 06:00", self.wait(["farm"]))
        with self.assertRaisesRegex(RouteError, "not showing"):
            self.wait(["black", "logo"])


class CommandTests(TestCase):
    def run_command(self, *argv):
        with patch.object(control, "use_game_python"), redirect_stdout(StringIO()) as out, \
             redirect_stderr(StringIO()) as err:
            return control.main(argv), out.getvalue() + err.getvalue()

    def test_pause_and_unpause_signal_only_the_game(self):
        for name, sent in (("pause", signal.SIGSTOP), ("unpause", signal.SIGCONT)):
            for program, expected in (("FieldsOfMistria", [call(7, sent)]), ("OtherProgram", [])):
                with self.subTest(command=name, program=program), \
                     patch("fields_of_mistria.play.session.game_pid", return_value=123), \
                     patch("fields_of_mistria.play.session.os.pidfd_open", return_value=7, create=True), \
                     patch("fields_of_mistria.play.session.os.close"), \
                     patch("fields_of_mistria.play.session.Path.readlink", return_value=Path(program)), \
                     patch("fields_of_mistria.play.session.signal.pidfd_send_signal", create=True) as send:
                    code, _ = self.run_command(name)
                    self.assertEqual((code, send.call_args_list), (0 if expected else 1, expected))

    def test_paused_state_is_read_after_the_process_name(self):
        for state, paused in (("T", True), ("S", False)):
            with patch("fields_of_mistria.play.session.game_pid", return_value=123), \
                 patch("fields_of_mistria.play.session.Path.read_text", return_value=f"123 (a) T b) {state} 1 1"):
                self.assertEqual(game_paused("mistria"), paused)

    def test_continue_day_sends_nothing_while_paused(self):
        with patch.object(control, "game_paused", return_value=True), patch.object(control, "PrivateGame") as game:
            code, text = self.run_command("continue-day")
        self.assertEqual(code, 1)
        self.assertIn("run unpause first", text)
        game.assert_not_called()

    def test_start_does_not_launch_a_second_game(self):
        with patch.object(control, "running", return_value=True), patch.object(control.subprocess, "run") as launch:
            self.assertEqual(self.run_command("start")[0], 0)
        launch.assert_not_called()

    def test_start_waits_only_when_asked(self):
        for already in (True, False):
            for argv, waits in ((("start",), 0), (("start", "--wait"), 1)):
                with self.subTest(running=already, argv=argv), \
                     patch.object(control, "running", return_value=already), \
                     patch.object(control.subprocess, "run", return_value=SimpleNamespace(returncode=0)), \
                     patch.object(control, "wait_for_menu", return_value="menu") as wait:
                    self.assertEqual(self.run_command(*argv)[0], 0)
                    self.assertEqual(wait.call_count, waits)

    def test_start_reports_a_failed_launch(self):
        with patch.object(control, "running", return_value=False), \
             patch.object(control.subprocess, "run", return_value=SimpleNamespace(returncode=1)) as launch:
            self.assertEqual(self.run_command("start", "--session", "other")[0], 1)
        self.assertEqual(launch.call_args.kwargs["env"]["MISTRIA_SESSION"], "other")


class PythonTests(TestCase):
    def switch(self, *, missing, env):
        with patch.object(session, "find_spec", return_value=None if missing else object()), \
             patch.dict(os.environ, env), patch.object(session.os, "execv") as execv:
            if session.SWITCHED not in env:
                os.environ.pop(session.SWITCHED, None)
            session.use_game_python("fields_of_mistria.control", ["pause"])
        return execv.call_args_list

    def test_switches_only_when_packages_are_missing(self):
        env = {"MISTRIA_PYTHON": __file__}
        self.assertEqual(self.switch(missing=False, env=env), [])
        self.assertEqual(self.switch(missing=True, env=env),
                         [call(Path(__file__), [__file__, "-m", "fields_of_mistria.control", "pause"])])

    def test_switches_at_most_once(self):
        with self.assertRaisesRegex(SessionError, "packages missing"):
            self.switch(missing=True, env={"MISTRIA_PYTHON": __file__, session.SWITCHED: "1"})
