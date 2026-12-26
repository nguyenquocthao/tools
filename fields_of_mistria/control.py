# SPDX-License-Identifier: AGPL-3.0-only
"""Control the private game: open, close, and pause it, and use its main menu."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from .checks import RouteError, SessionError, polls
from .command_log import log_command
from .play.player import ScreenPlayer
from .play.routes import RouteProfile, default_profile
from .play.session import PrivateGame, game_paused, pause_game, unpause_game, use_game_python
from .vision.clock import FarmClock, clock_label

LAUNCHER = Path(__file__).with_name("start.sh")
TITLE = "title-continue"
# The way out of a day: each screen's mark, and the one input it gets. None clicks the mark.
MENU_STEPS = {"hud-book": ("hold", "escape", "0.05"), "menu-settings": None, "menu-exit": None, "menu-return": None}
TITLE_TIMEOUT, LOAD_TIMEOUT = 90, 30  # The game can take over 30 seconds to reach the title.


def running(session):
    from window_control import private_request

    try:
        private_request(session, ("status",), timeout=5)
    except RuntimeError as exc:
        if "No running private session" in str(exc):
            return False
        raise
    return True


def start(args):
    if running(args.session):
        return wait_for_menu(args.session) if args.wait else "The game is already running."
    env = {"MISTRIA_PYTHON": sys.executable, **os.environ, "MISTRIA_SESSION": args.session}
    if subprocess.run([LAUNCHER], env=env).returncode:
        raise SessionError("The game did not start")
    return wait_for_menu(args.session) if args.wait else "Game started. Run continue-day once the main menu is showing."


def quit_game(args):
    from window_control import private_request

    if not running(args.session):
        return "The game is not running."
    private_request(args.session, ("quit",), timeout=15)
    for _ in polls(15):
        try:
            if not running(args.session):
                return "Game closed."
        except (OSError, RuntimeError):
            pass  # The session is still shutting down.
    raise SessionError("Asked the game to quit, but its session is still open")


def pause(args):
    pause_game(args.session)
    return "Game paused."


def unpause(args):
    unpause_game(args.session)
    return "Game unpaused."


def click(mark):
    width, height = mark.image.size
    return "click", str(mark.x + width // 2), str(mark.y + height // 2)


def find_title(player, title, clock, *, timeout):
    """Look for the title screen. Return the farm time instead if a day is already loaded."""
    player.timeout = timeout
    for frame in player.frames():
        if title.matches(frame):
            return None
        if (minute := clock.read(frame)) is not None:
            return minute
    raise RouteError("The title screen's Continue button is not showing; no input sent")


def load_day(player, title, clock):
    """Click Continue once, only if the title screen is showing now, then wait for the farm clock."""
    if (minute := find_title(player, title, clock, timeout=0)) is not None:
        raise RouteError(f"Not on the title screen: the day is already loaded, at {clock_label(minute)}; no input sent")
    player.timeout = LOAD_TIMEOUT
    player.game.action(click(title))
    for frame in player.frames():
        if not title.matches(frame) and (minute := clock.read(frame)) is not None:
            return f"Day loaded, at {clock_label(minute)}."
    raise RouteError("Clicked Continue once, but could not see the farm clock; check the game window")


def leave_day(player, marks):
    """Go through the in-game menu to the title screen, sending each input at most once."""
    left, sent = list(MENU_STEPS), "Nothing"
    player.timeout = 0  # Like continue-day, the first screen must be showing already.
    while True:
        for frame in player.frames():
            if marks[TITLE].matches(frame):
                return "Already on the main menu." if sent == "Nothing" else "Main menu is showing. Next: continue-day"
            # The furthest screen wins, so this also works from an open menu.
            if (name := next((name for name in reversed(left) if marks[name].matches(frame)), None)) is not None:
                break
        else:
            raise RouteError(f"Could not find the way to the main menu; last input sent: {sent}")
        left = left[left.index(name) + 1:]
        player.game.action(MENU_STEPS[name] or click(marks[name]))
        player.sleep(0.5)
        sent, player.timeout = name, LOAD_TIMEOUT


@contextmanager
def screen_check(session, *names):
    """Yield a player, the title mark plus any named marks, and the clock, for a game that is not paused."""
    if game_paused(session):
        raise RouteError("The game is paused; run unpause first")
    profile = RouteProfile.load(default_profile(), "chores")
    names = (TITLE, *names)
    if missing := [name for name in names if name not in profile.marks]:
        raise RouteError(f"Marks missing from {profile.path}: {', '.join(missing)}")
    clock = FarmClock()
    with tempfile.TemporaryDirectory(prefix="mistria-control-") as scratch:
        game = PrivateGame(session, Path(scratch))
        player = ScreenPlayer(game, profile.size, TITLE_TIMEOUT, clock=time.monotonic, sleep=time.sleep)
        yield player, {name: profile.marks[name] for name in names}, clock


def wait_for_menu(session):
    with screen_check(session) as (player, marks, clock):
        print("Waiting for the title screen...", flush=True)
        if (minute := find_title(player, marks[TITLE], clock, timeout=TITLE_TIMEOUT)) is not None:
            return f"The day is already loaded, at {clock_label(minute)}."
    return "Main menu is showing. Next: continue-day"


def continue_day(args):
    with screen_check(args.session) as (player, marks, clock):
        return load_day(player, marks[TITLE], clock)


def main_menu(args):
    with screen_check(args.session, *MENU_STEPS) as (player, marks, _):
        return leave_day(player, marks)


COMMANDS = {
    "start": (start, "open the game in its private window"),
    "quit": (quit_game, "close the game without saving"),
    "pause": (pause, "freeze the game"),
    "unpause": (unpause, "resume a frozen game"),
    "continue-day": (continue_day, "click Continue if the title screen is showing, and wait for the farm"),
    "main-menu": (main_menu, "go back to the main menu without saving"),
}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="python3 -m fields_of_mistria.control", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (handler, text) in COMMANDS.items():
        command = commands.add_parser(name, help=text, description=text)
        command.add_argument("--session", default="mistria", help="private window-control session (default: mistria)")
        if name == "start":
            command.add_argument("--wait", action="store_true", help="return only once the main menu is showing")
        command.set_defaults(handler=handler)
    args = parser.parse_args(argv)
    try:
        use_game_python("fields_of_mistria.control", argv)
        print(args.handler(args), flush=True)
        return 0
    except (ValueError, KeyError, OSError, RuntimeError, ImportError, KeyboardInterrupt) as exc:
        print(f"Stopped: {exc or 'interrupted'}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    log_command()
    sys.exit(main())
