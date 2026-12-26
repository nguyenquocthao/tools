# SPDX-License-Identifier: AGPL-3.0-only
"""Run short, visually checked routes in a private Fields of Mistria window."""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import tempfile
import time

from ..checks import RouteError, natural, seconds
from ..saves.days import day_number, save_date, wait_for_next_date
from ..saves.files import existing_save
from ..saves.mail import check_mail
from ..vision import debris, soil
from ..vision.frames import crop_frame, distinct, image_rgb, write_png
from . import day5, errands
from .chores import CHORES, ChorePlayer, ChoreProfile
from .day_plan import DayPlan
from .farming import Farm, FarmPlayer
from .journal import JournalVision
from .manual_save import ManualSave
from .player import Player
from .routes import Route, RouteProfile, configured_autosave, default_profile, read_profile
from .session import PrivateGame, add_dry_run, game_paused
from .travel import LOCATIONS, Rooms, Traveler, go_to
from .walker import Walker
from .watch import WatchRun
from .where import status, where

PAUSED = "The game is paused; run fields_of_mistria.control unpause first"


class Command:
    """One command's arguments, and the player whose last frame explains a stop."""

    def __init__(self, args):
        self.args = args
        self.player = None

    @contextmanager
    def game(self):
        with tempfile.TemporaryDirectory(prefix="mistria-play-") as scratch:
            yield PrivateGame(self.args.session, Path(scratch))

    def view(self):
        """The given screenshot, or a fresh one of the current game view."""
        if self.args.frame is not None:
            return image_rgb(self.args.frame)
        with self.game() as game:
            return game.frame()

    @property
    def timeout(self):
        return seconds(self.args.timeout, 0, 30, "screen timeout")

    @property
    def save_timeout(self):
        return seconds(self.args.save_timeout, 0, 60, "save timeout")

    def save_stop_frame(self):
        if self.player is None or self.player.last_frame is None or not self.args.stop_frame:
            return
        try:
            frame = self.player.last_frame
            if getattr(self.args, "stop_crop", None):
                frame = crop_frame(frame, self.args.stop_crop)
            write_png(frame, self.args.stop_frame)
            print(f"Last screenshot: {self.args.stop_frame}", file=sys.stderr)
        except (OSError, RouteError) as error:
            print(f"Could not save stop frame: {error}", file=sys.stderr)


# Each handler below returns the text to print, or None if it already reported progress.

def mail_command(command):
    path = command.args.save
    if path is None:
        profile = command.args.profile.expanduser()
        if not profile.is_file():
            raise RouteError("Pass an existing game save with --save, or configure autosave in --profile")
        # Read only the save path, so mail can be checked before any marks are calibrated.
        path = configured_autosave(profile, read_profile(profile))
        if path is None:
            raise RouteError("Set autosave in the chores profile or pass --save")
    return check_mail(path)


def capture_command(command):
    output = command.args.output
    with command.game() as game:
        frame = game.frame()
    write_png(frame, output)
    return f"Saved {output} ({frame.width}x{frame.height})"


def where_command(command):
    location = where(command.args.session)
    with command.game() as game:
        return status(location, game.frame())


def go_to_command(command):
    args = command.args
    profile = RouteProfile.load(args.profile, "chores")
    if where(args.session) == args.location:
        return f"Already in {args.location}."
    if game_paused(args.session):
        raise RouteError(PAUSED)
    with command.game() as game:
        command.player = Traveler(game, Farm(profile), command.timeout, Rooms(profile.autosave),
                                  lambda: where(args.session), verbose=args.verbose, clock=time.monotonic, sleep=time.sleep)
        return go_to(command.player, args.location, execute=args.execute)


def crop_command(command):
    args = command.args
    mark = crop_frame(image_rgb(args.frame), args.rect)
    if args.output.suffix != ".png" or not distinct(mark):
        raise RouteError("use a .png output and a distinctive crop of at least 8x8 pixels")
    write_png(mark, args.output)
    return json.dumps([*args.rect[:2], args.output.name])


def scan_water_command(command):
    args = command.args
    return soil.report(command.view(), tile_size=args.tile_size, overlay=args.overlay)


def scan_targets_command(command):
    args = command.args
    return debris.report(command.view(), archive=args.archive, scale=args.scale, tool=args.tool,
                         overlay=args.overlay, as_json=args.json)


def day5_command(command):
    args = command.args
    # Check the save before connecting to the game.
    day = day5.morning(args.save, stamina=args.stamina, pickaxe_ready=args.pickaxe_ready)
    return day5.report(command.view(), day, archive=args.archive, scale=args.scale, player=args.player,
                       radius=args.radius, rocks_left=args.rocks_left, overlay=args.overlay)


def run_command(command):
    args, timeout = command.args, command.timeout
    baseline = None
    if args.next_day_save:
        save_timeout = command.save_timeout
        baseline = existing_save(args.next_day_save, kind="autosave", note="check --next-day-save")
        date = save_date(baseline)
    route = Route(args.profile, args.route)
    with command.game() as game:
        command.player = Player(game, route, timeout)
        command.player.play(execute=args.execute)
    if baseline is None:
        return None
    latest = wait_for_next_date(baseline, date, save_timeout)
    return f"Next morning saved: day {day_number(latest)} ({baseline.path.name})"


def walk_command(command):
    args = command.args
    limits = {"player_patch": natural(args.player_patch, "player crop width", 12, 64),
              "patch": natural(args.patch, "landmark crop width", 16, 128),
              "tolerance": natural(args.tolerance, "arrival tolerance", 5, 64),
              "steps": natural(args.steps, "movement input limit", 1, 60)}
    with command.game() as game:
        command.player = Walker(game, on_start=(lambda frame: write_png(frame, args.start_frame))
                                if args.start_frame else None)
        return command.player.walk(tuple(args.target), player=args.player, feature=args.landmark,
                                   player_marker=args.player_marker, execute=args.execute, **limits)


def manual_save_command(command):
    args = command.args
    profile = RouteProfile.load(args.profile, "Journal")
    vision = JournalVision(profile) if args.route is None else None
    with command.game() as game:
        command.player = ManualSave(game, profile.route(args.route or "manual-save"), command.timeout, vision=vision)
        return command.player.play(execute=args.execute, save=args.save or profile.autosave,
                                   save_timeout=command.save_timeout)


def watch_command(command):
    args = command.args
    profile = RouteProfile.load(args.profile, "chores")
    timeout, save_timeout = command.timeout, command.save_timeout
    day = natural(args.expect_day, "expected day") if args.expect_day is not None else None
    with command.game() as game:
        command.player = WatchRun(game, profile, args.steps, timeout=timeout, plot=args.plot)
        command.player.play(execute=args.execute, save=args.save, save_timeout=save_timeout,
                            manage_pause=args.manage_pause, expect_day=day,
                            skip_rain_water=args.skip_rain_water, work_until=args.work_until)


def play_day_command(command):
    args = command.args
    profile = RouteProfile.load(args.profile, "chores")
    timeout, save_timeout = command.timeout, command.save_timeout
    day = natural(args.day, "expected day")
    plan = DayPlan.load(profile, day)
    with command.game() as game:
        command.player = WatchRun(game, profile, plan.steps, timeout=timeout, plot=plan.plot)
        command.player.play(execute=args.execute, save=args.save, save_timeout=save_timeout,
                            manage_pause=args.execute, expect_day=day, skip_rain_water=plan.skip_rain_water,
                            work_until=plan.work_until, morning_start=plan.start,
                            opens=plan.opens, wake=plan.wake)


def water_crops(command, profile):
    """water-all by map position, for a profile with a farm section."""
    args = command.args
    if args.plot or args.scan_overlay:
        raise RouteError("--plot and --scan-overlay need a water-all chore in the profile")
    crops, reason = errands.crops_to_water(profile.autosave)
    if reason is not None:
        return reason
    if game_paused(args.session):
        raise RouteError(PAUSED)
    with command.game() as game:
        command.player = FarmPlayer(game, Farm(profile), command.timeout, clock=time.monotonic, sleep=time.sleep)
        return errands.run(command.player, crops, execute=args.execute)


def chore_command(command):
    args = command.args
    profile = RouteProfile.load(args.profile, "chores")
    if args.command == "water-all" and "farm" in profile.raw and "water-all" not in profile.raw["chores"]:
        return water_crops(command, profile)
    options = {}
    if args.command == "go-to-sleep":
        options = {"save": args.save, "save_timeout": command.save_timeout}
    elif args.command == "water-all":
        options = {"overlay": args.scan_overlay}
    profile = ChoreProfile(profile, args.command, plot=getattr(args, "plot", None))
    with command.game() as game:
        command.player = ChorePlayer(game, profile, command.timeout)
        return command.player.play(execute=args.execute, **options)


def build_parser():
    def shared(*args, **kwargs):
        parent = argparse.ArgumentParser(add_help=False)
        parent.add_argument(*args, **kwargs)
        return parent

    # Options with the same meaning everywhere are declared once and reused.
    session = shared("--session", default="mistria", help="detached private window-control session")
    screen = shared("--timeout", type=float, default=5, help="seconds to wait for each screen (0 to 30)")
    stop = shared("--stop-frame", type=Path, help="save the last screenshot on a failed check, without overwriting")
    stop_crop = shared("--stop-crop", type=int, nargs=4, metavar="N",
                       help="save only this left top width height crop of the stop frame")
    chores_profile = shared("--profile", type=Path, default=default_profile(), help="calibrated chores profile")
    autosave = shared("--save", type=Path, help="this farm's existing autosave (overrides the profile)")
    view = shared("frame", type=Path, nargs="?", help="existing screenshot; otherwise capture the current game view")
    archive = shared("--archive", type=Path, help="installed game folder or assets.zip (auto-detected by default)")
    scale = shared("--scale", type=int, default=3, help="integer game pixel scale (default: 3)")

    parser = argparse.ArgumentParser(prog="python3 -m fields_of_mistria.play", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, handler, help_text, *parents):
        cmd = commands.add_parser(name, help=help_text, parents=parents)
        cmd.set_defaults(handler=handler)
        return cmd

    def save_timeout(cmd, default, subject="autosave"):
        cmd.add_argument("--save-timeout", type=float, default=default,
                         help=f"seconds to wait for the {subject} (0 to 60; default: {default})")

    cmd = add("check-mail", mail_command, "list unread mail from the last save without opening the game")
    cmd.add_argument("--save", type=Path, help="game save to check (overrides profile autosave)")
    cmd.add_argument("--profile", type=Path, default=default_profile(), help="chores profile with an autosave path")

    add("where", where_command, "print the location, day, time, health, stamina, tesserae, and essence", session)

    cmd = add("go-to", go_to_command, "walk to a location from wherever Rowan is", chores_profile, screen, stop,
              stop_crop, session)
    cmd.add_argument("location", choices=LOCATIONS)
    add_dry_run(cmd, "only find Rowan and print the way; send no input")
    cmd.add_argument("-v", "--verbose", action="store_true", help="also print the time, position, and each input")

    cmd = add("capture", capture_command, "save a private screenshot without sending game input", session)
    cmd.add_argument("output", type=Path)

    cmd = add("manual-save", manual_save_command, "make a guarded Journal save in the current session",
              autosave, screen, stop, session)
    cmd.add_argument("--profile", type=Path, default=default_profile("journal.json"),
                     help="calibrated Journal routes and optional autosave path")
    cmd.add_argument("--route", help="use a named fixed route instead of screenshot-guided approach")
    add_dry_run(cmd, "only find the Journal and Rowan; send no input")
    save_timeout(cmd, 15, "manual save")

    cmd = add("scan-water", scan_water_command, "list dry watering spots from the whole screenshot without input",
              view, session)
    cmd.add_argument("--tile-size", type=int, default=48, help="width of one tile in screenshot pixels (default: 48)")
    cmd.add_argument("--overlay", type=Path, help="save a screenshot with recognized dry and wet tiles marked")

    cmd = add("scan-targets", scan_targets_command, "list visible farm cleanup targets without input",
              view, archive, scale, session)
    cmd.add_argument("--tool", choices=("axe", "pickaxe", "sword"), help="only list targets for this tool")
    cmd.add_argument("--overlay", type=Path, help="save a new screenshot with candidates marked")
    cmd.add_argument("--json", action="store_true", help="print candidate positions as JSON")

    cmd = add("plan-day5", day5_command, "preview a screenshot-driven Spring 5 cleanup pass",
              view, archive, scale, session)
    cmd.add_argument("--save", required=True, type=Path, help="Spring 5 start autosave for this farm")
    cmd.add_argument("--overlay", type=Path, help="write the numbered target list onto a new screenshot")
    cmd.add_argument("--player", nargs=2, type=int, metavar=("X", "Y"), help="Rowan's feet in screenshot pixels")
    cmd.add_argument("--radius", type=int, default=320, help="maximum candidate distance in screen pixels")
    cmd.add_argument("--stamina", type=int, help="live HUD stamina after watering (default: morning estimate)")
    cmd.add_argument("--rocks-left", type=int, default=15, help="remaining small-rock goal, from 0 to 15")
    cmd.add_argument("--pickaxe-ready", action="store_true", help="confirm Olric's worn pickaxe is now in inventory")

    cmd = add("crop", crop_command, "extract a profile mark from a screenshot")
    cmd.add_argument("frame", type=Path)
    cmd.add_argument("output", type=Path)
    cmd.add_argument("rect", type=int, nargs=4, metavar="N", help="left top width height, in native screenshot pixels")

    cmd = add("run", run_command, "run a route, or check its first screen with --dry-run",
              screen, stop, stop_crop, session)
    cmd.add_argument("profile", type=Path)
    cmd.add_argument("route")
    add_dry_run(cmd, "only check the first expected screen; send no input")
    cmd.add_argument("--next-day-save", type=Path, help="verify this autosave advances one day after the route")
    save_timeout(cmd, 25)

    cmd = add("walk-to", walk_command, "track a destination in the current screenshot and walk towards it",
              stop, stop_crop, session)
    cmd.add_argument("target", type=int, nargs=2, metavar="PIXEL", help="destination X Y in native screenshot pixels")
    cmd.add_argument("--player", type=int, nargs=2, metavar="PIXEL", help="player's feet X Y (default: screen center)")
    cmd.add_argument("--landmark", type=int, nargs=2, metavar="PIXEL", help="distinctive feature X Y near the destination")
    cmd.add_argument("--patch", type=int, default=40, help="landmark crop width and height (16 to 128 pixels)")
    cmd.add_argument("--player-marker", type=int, nargs=2, metavar="PIXEL", help="track a distinctive detail on Rowan to measure on-screen movement")
    cmd.add_argument("--player-patch", type=int, default=24, help="player marker crop size (12 to 64 pixels)")
    cmd.add_argument("--start-frame", type=Path, help="save the original reference screenshot without overwriting")
    cmd.add_argument("--tolerance", type=int, default=16, help="arrival tolerance in each axis (5 to 64 pixels)")
    cmd.add_argument("--steps", type=int, default=30, help="maximum movement inputs (1 to 60)")
    add_dry_run(cmd, "only check the screenshot; send no input")

    cmd = add("watch-run", watch_command, "chain calibrated chores and routes without pausing between them",
              chores_profile, autosave, screen, stop, stop_crop, session)
    cmd.add_argument("steps", nargs="+", help="chores, route:NAME, or farm:NAME, in order (go-to-sleep must be last)")
    add_dry_run(cmd, "only print the plan and check the first starting view; send no input")
    cmd.add_argument("--manage-pause", action="store_true", help="resume the private game once, pause when the run stops")
    cmd.add_argument("--plot", help="choose the named water-all plot")
    cmd.add_argument("--expect-day", type=int, help="require this autosave day number (Spring 1 = 1)")
    cmd.add_argument("--skip-rain-water", action="store_true",
                     help="skip outdoor water-all only on a rainy forecast for the expected saved day")
    cmd.add_argument("--work-until", help="24-hour HUD cutoff for work, e.g. 19:00")
    save_timeout(cmd, 25)

    cmd = add("play-day", play_day_command, "play one calibrated day using watch-run, never raw inputs",
              chores_profile, autosave, screen, stop, stop_crop, session)
    cmd.add_argument("day", type=int, help="absolute saved day number (Spring 1 = 1); the profile needs its day_plans entry")
    add_dry_run(cmd, "only print the plan and check the morning view; send no input")
    save_timeout(cmd, 45)

    for name, help_text in CHORES.items():
        extra = [autosave] if name == "go-to-sleep" else []
        cmd = add(name, chore_command, help_text, chores_profile, *extra, screen, stop, stop_crop, session)
        add_dry_run(cmd, "only print the route; send no input")
        if name == "water-all":
            cmd.add_argument("--plot", help="choose a named plot from the profile")
            cmd.add_argument("--scan-overlay", type=Path, help="save the first scan with dry, wet, and unknown tiles marked")
        if name == "go-to-sleep":
            save_timeout(cmd, 25)
    return parser


def run(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "stop_crop", None) and not args.stop_frame:
        parser.error("--stop-crop requires --stop-frame")
    if args.command == "run" and args.next_day_save and not args.execute:
        parser.error("--next-day-save can't be used with --dry-run")
    if args.command == "watch-run" and args.manage_pause and not args.execute:
        parser.error("--manage-pause can't be used with --dry-run")
    command = Command(args)
    try:
        if (message := args.handler(command)) is not None:
            print(message, flush=True)
        return 0
    except (ValueError, KeyError, TypeError, AttributeError, OSError, ImportError, KeyboardInterrupt) as exc:
        print(f"Stopped: {exc or 'interrupted'}", file=sys.stderr)
        command.save_stop_frame()
        return 1
