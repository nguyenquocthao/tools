# SPDX-License-Identifier: AGPL-3.0-only
"""Test whole chores with synthetic screens and an isolated save stub."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipIf
from unittest.mock import Mock, call, patch

from ..play.chores import ChorePlayer, ChoreProfile
from ..checks import RouteError
from ..play.cli import run
from ..play.day_plan import DayPlan
from ..play.routes import RouteProfile
from ..play.session import WorkCutoff
from ..play.watch import WatchRun
from ..saves.days import DAY_SECONDS

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


@skipIf(Image is None, "Pillow is not installed")
class ChoreTests(TestCase):
    def setUp(self):
        no_waiting = patch("time.sleep")
        no_waiting.start()
        self.addCleanup(no_waiting.stop)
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
                "go-inside-house": {"at": ["room"]},
                "go-to-farm": {"at": ["yard", "plot"]},
                "water-all": {"at": "plot", "route": "water"},
                "go-to-sleep": {"at": "room", "route": "sleep"},
                "open-mail": {"at": "yard", "route": "mail"},
            },
            "autosave": "test-autosave.sav",
            "routes": {},
        }
        for name, x, color in (
            ("room", 0, "brown"), ("yard", 0, "red"), ("town", 0, "blue"), ("plot", 0, "green"),
            ("entry", 0, "teal"), ("can", 12, "cyan"), ("other", 12, "yellow"), ("dry1", 24, "orange"), ("wet1", 24, "navy"),
            ("mail-ready", 12, "silver"), ("inbox", 0, "gold"), ("unread", 12, "magenta"),
            ("letter", 24, "wheat"), ("dry2", 36, "orange"), ("wet2", 36, "navy"), ("bed", 0, "purple"), ("next", 0, "pink"),
        ):
            image = Image.new("RGB", (10, 10), color)
            ImageDraw.Draw(image).rectangle((2, 2, 6, 6), fill="white")
            image.save(self.path.with_name(f"{name}.png"))
            self.data["marks"][name] = [x, 0, f"{name}.png"]
            self.images[name] = (image, x)
        routes = self.data["routes"]
        for leg in self.data["paths"]:
            routes[leg["route"]] = [self.step("walk", [leg["from"]], [leg["to"]], key="s", seconds=.5)]
        routes["yard-room"] = [self.step("key", ["yard"], ["room"], key="e")]
        routes["mail"] = [self.step("key", ["yard", "mail-ready"], ["inbox"], key="e")]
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

    def test_go_to_farm_chooses_a_route_or_stops_if_already_there(self):
        for place in ("room", "town"):
            with self.subTest(place=place):
                game, chore = self.setup_chore("go-to-farm", self.frame(place), self.frame("yard"))
                self.assertIn("arrived at yard", chore.play(execute=True))
                game.action.assert_called_once_with(("hold", "s", "0.5"))
        game, chore = self.setup_chore("go-to-farm", self.frame("plot"))
        self.assertIn("already at plot", chore.play(execute=True))
        game.action.assert_not_called()

    def test_go_inside_house_routes_via_the_porch_and_stops_just_inside(self):
        game, chore = self.setup_chore("go-inside-house", self.frame("plot"), self.frame("yard"), self.frame("room"))
        self.assertEqual(chore.play(execute=True), "go-inside-house: arrived at room")
        self.assertEqual(game.action.call_args_list, [call(("hold", "s", "0.5")), call(("hold", "e", "0.20"))])
        game, chore = self.setup_chore("go-inside-house", self.frame("room"))
        self.assertEqual(chore.play(execute=True), "go-inside-house: already at room")
        game.action.assert_not_called()

    def test_go_inside_house_does_not_retry_an_unverified_entry(self):
        porch = self.frame("yard")
        game, chore = self.setup_chore("go-inside-house", porch, porch)
        with self.assertRaisesRegex(ValueError, "result not verified; no input retried"):
            chore.play(execute=True)
        game.action.assert_called_once()
        game, chore = self.setup_chore("go-inside-house", self.frame())
        with self.assertRaisesRegex(ValueError, "No calibrated starting location"):
            chore.play(execute=True)
        game.action.assert_not_called()

    def test_go_inside_house_cli_preview_without_input(self):
        game, _ = self.setup_chore("go-inside-house", self.frame("yard"))
        with patch("fields_of_mistria.play.cli.PrivateGame", return_value=game), redirect_stdout(StringIO()) as output:
            self.assertEqual(run(["go-inside-house", "--profile", str(self.path), "--dry-run"]), 0)
        self.assertIn("yard → room (dry run; no input)", output.getvalue())
        game.action.assert_not_called()

    def test_water_all_navigates_and_skips_already_selected_can_and_wet_tile(self):
        start = self.frame("plot", "can", "wet1", "dry2")
        done = self.frame("plot", "can", "wet1", "wet2")
        game, chore = self.setup_chore("water-all", self.frame("town"), self.frame("yard"), start, start, start, done)
        self.assertIn("verified 2", chore.play(execute=True))
        self.assertEqual(game.action.call_args_list, [call(("hold", "s", "0.5"))] * 2 +
                         [call(("mousehold", "40", "5", "0.46"))])

    def test_unknown_location_and_unverified_arrival_send_no_followup(self):
        game, chore = self.setup_chore("go-to-farm", self.frame())
        with self.assertRaisesRegex(ValueError, "No calibrated starting location"):
            chore.play(execute=True)
        game.action.assert_not_called()
        self.data["routes"]["room-yard"][0]["after"] = ["town"]
        game, chore = self.setup_chore("go-to-farm", self.frame("room"), self.frame("town"), self.frame("town"))
        with self.assertRaisesRegex(ValueError, "Could not verify arrival"):
            chore.play(execute=True)
        game.action.assert_called_once()

    def test_open_mail_walks_to_mailbox_and_verifies_inbox(self):
        frames = [self.frame("plot"), self.frame("yard", "mail-ready"), self.frame("inbox")]
        game, chore = self.setup_chore("open-mail", *frames)
        self.assertIn("inbox opened and verified", chore.play(execute=True))
        self.assertEqual(game.action.call_args_list, [call(("hold", "s", "0.5")), call(("hold", "e", "0.20"))])

    def test_open_mail_does_not_press_e_without_mailbox_prompt(self):
        game, chore = self.setup_chore("open-mail", self.frame("yard"), self.frame("yard"))
        with self.assertRaisesRegex(ValueError, "no expected screen"):
            chore.play(execute=True)
        game.action.assert_not_called()

    def test_open_mail_only_clicks_verified_letter(self):
        self.data["routes"]["mail"].append(self.step("choice", ["inbox", "unread"], ["inbox", "letter"], at=[16, 5]))
        mailbox = self.frame("yard", "mail-ready")
        game, chore = self.setup_chore("open-mail", mailbox, self.frame("inbox", "unread"), self.frame("inbox", "letter"))
        self.assertIn("letter opened and verified", chore.play(execute=True))
        self.assertEqual(game.action.call_args_list, [call(("hold", "e", "0.20")),
                                                      call(("mousehold", "16", "5", "0.24"))])
        game, chore = self.setup_chore("open-mail", mailbox, self.frame("inbox"), self.frame("inbox"))
        with self.assertRaisesRegex(ValueError, "no expected screen"):
            chore.play(execute=True)
        game.action.assert_called_once_with(("hold", "e", "0.20"))

    def test_open_mail_rejects_extra_menu_input(self):
        self.data["routes"]["mail"].append(self.step("key", ["inbox"], ["letter"], key="e"))
        with self.assertRaisesRegex(ValueError, "one guarded letter click"):
            self.setup_chore("open-mail")

    def configure_separate_house_entry(self):
        self.data["locations"]["entry"] = ["entry"]
        self.data["chores"]["go-inside-house"] = {"at": "entry"}
        for source, target, step in (
            ("yard", "entry", self.step("key", ["yard"], ["entry"], key="e")),
            ("entry", "room", self.step("walk", ["entry"], ["room"], key="w", seconds=.4)),
        ):
            route = f"{source}-{target}"
            self.data["paths"].append({"from": source, "to": target, "route": route})
            self.data["routes"][route] = [step]

    def test_sleep_previews_house_entry_only_when_outside(self):
        self.configure_separate_house_entry()
        for place, plan in (("plot", "plot → yard → entry → room"), ("entry", "entry → room"), ("room", "room")):
            with self.subTest(place=place):
                game, chore = self.setup_chore("go-to-sleep", self.frame(place))
                self.assertIn(f"{plan} → task (dry run; no input)", chore.play(execute=False))
                game.action.assert_not_called()

    def test_sleep_verifies_entry_before_walking_to_bed(self):
        self.configure_separate_house_entry()
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": DAY_SECONDS}}
        for arrival in ("entry", "yard"):
            with self.subTest(arrival=arrival):
                frames = [self.frame(place) for place in ("yard", arrival, "room", "bed", "next")]
                game, chore = self.setup_chore("go-to-sleep", *frames)
                with patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved), \
                     patch("fields_of_mistria.play.chores.wait_for_next_date", return_value=2 * DAY_SECONDS) as wait:
                    if arrival == "entry":
                        self.assertIn("next morning saved", chore.play(execute=True))
                        self.assertEqual(game.action.call_args_list,
                                         [call(("hold", "e", "0.20")), call(("hold", "w", "0.4"))]
                                         + [call(("hold", "e", "0.20"))] * 3)
                        wait.assert_called_once()
                    else:
                        with self.assertRaisesRegex(ValueError, "result not verified"):
                            chore.play(execute=True)
                        game.action.assert_called_once_with(("hold", "e", "0.20"))
                        wait.assert_not_called()

    def test_sleep_does_not_enter_without_a_complete_route_to_bed(self):
        self.configure_separate_house_entry()
        self.data["paths"].pop()  # Remove the leg from inside the door to the bed.
        game, chore = self.setup_chore("go-to-sleep", self.frame("yard"))
        with self.assertRaisesRegex(ValueError, "No calibrated route from entry to room"):
            chore.play(execute=True)
        game.action.assert_not_called()

    def test_sleep_checks_save_before_input_and_waits_after_next_day(self):
        del self.data["chores"]["go-inside-house"]  # Legacy sleep-only profile.
        sleep_frames = [self.frame(place) for place in ("yard", "room", "bed", "next")]
        game, chore = self.setup_chore("go-to-sleep", *sleep_frames)
        with self.assertRaisesRegex(ValueError, "No autosave"):
            chore.play(execute=True)
        game.action.assert_not_called()
        game, chore = self.setup_chore("go-to-sleep", *sleep_frames)
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": DAY_SECONDS}}
        with patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved), \
             patch("fields_of_mistria.play.chores.wait_for_next_date") as wait:
            def verified(*args, **kwargs):
                self.assertEqual(game.action.call_count, 4)
                return 2 * DAY_SECONDS
            wait.side_effect = verified
            self.assertIn("next morning saved (day 3", chore.play(execute=True))
            self.assertEqual(wait.call_args.args[:3], (saved, DAY_SECONDS, 25))
            # Four frames are enough: the autosave verifies the final input even
            # when no morning screenshot is available.
            self.assertEqual(game.frame.call_count, 4)
        game, chore = self.setup_chore("go-to-sleep", *sleep_frames[:3], self.frame())
        with patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved), \
             patch("fields_of_mistria.play.chores.wait_for_next_date") as wait:
            with self.assertRaisesRegex(ValueError, "result not verified"):
                chore.play(execute=True)
            wait.assert_not_called()
            self.assertEqual(game.action.call_count, 3)

    def test_play_day_refuses_missing_day_or_later_route_before_capture(self):
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": 5 * DAY_SECONDS}}
        for schedule, message in (({}, "No calibrated day plan"),
                                  ({"6": {"start": "room", "steps": ["go-to-farm", "route:missing", "go-to-sleep"]}},
                                   "No configured route named missing")):
            with self.subTest(message=message):
                self.data["day_plans"] = schedule
                game, _ = self.setup_chore("go-to-farm")
                with (patch("fields_of_mistria.play.cli.PrivateGame", return_value=game),
                      patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved),
                      patch("fields_of_mistria.play.watch.managed_pause") as lifecycle,
                      redirect_stderr(StringIO()) as error):
                    status = run(["play-day", "6", "--profile", str(self.path), "--execute", "--timeout", "0"])
                self.assertEqual(status, 1)
                self.assertIn(message, error.getvalue())
                lifecycle.assert_not_called()
                game.frame.assert_not_called()
                game.action.assert_not_called()

    def test_play_day_refuses_a_same_date_but_partly_played_morning(self):
        self.data["day_plans"] = {"6": {"start": "room", "steps": ["go-to-farm", "go-to-sleep"]}}
        game, _ = self.setup_chore("go-to-farm", self.frame("room"))
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": 5 * DAY_SECONDS}}
        with (patch("fields_of_mistria.play.cli.PrivateGame", return_value=game),
              patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved),
              patch("fields_of_mistria.play.watch.FarmClock") as reader,
              patch("fields_of_mistria.play.watch.SIZE", (70, 25)),
              patch("fields_of_mistria.play.watch.managed_pause") as lifecycle, redirect_stderr(StringIO()) as error):
            reader.return_value.read.return_value = 8 * 60
            status = run(["play-day", "6", "--profile", str(self.path), "--execute", "--timeout", "0"])
        self.assertEqual(status, 1)
        self.assertIn("not verified at 06:00", error.getvalue())
        lifecycle.assert_not_called()
        game.action.assert_not_called()

    def test_play_day_reuses_scripted_cutscene_and_return_then_pauses_at_dawn(self):
        self.data["day_plans"] = {"6": {"start": "room",
                                       "steps": ["go-to-farm", "route:visit", "go-to-farm", "go-to-sleep"]}}
        self.data["routes"]["visit"] = [self.step("dialogue", ["yard"], ["town"], limit=3)]
        game, _ = self.setup_chore("go-to-farm", *[self.frame(n) for n in
                                  ("room", "yard", "town", "yard", "room", "bed", "next", "room")])
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": 5 * DAY_SECONDS}}
        events = []

        @contextmanager
        def lifecycle(session):
            self.assertEqual(game.frame.call_count, 1)  # Verified while paused.
            events.append("resume")
            yield
            self.assertEqual(game.frame.call_count, 8)  # Dawn frame checked before pausing.
            events.append("pause")

        def verified(*args, **kwargs):
            self.assertTrue(kwargs["normal_sleep"])
            events.append("saved")
            return 6 * DAY_SECONDS

        with (patch("fields_of_mistria.play.cli.PrivateGame", return_value=game),
              patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved),
              patch("fields_of_mistria.play.chores.wait_for_next_date", side_effect=verified),
              patch("fields_of_mistria.play.watch.managed_pause", lifecycle),
              patch("fields_of_mistria.play.watch.FarmClock") as reader,
              patch("fields_of_mistria.play.watch.SIZE", (70, 25)),
              redirect_stdout(StringIO()) as output):
            reader.return_value.read.return_value = 6 * 60
            status = run(["play-day", "6", "--profile", str(self.path), "--execute", "--timeout", "0"])
        self.assertEqual(status, 0)
        self.assertEqual(events, ["resume", "saved", "pause"])
        self.assertIn("[2/4] route:visit", output.getvalue())
        self.assertIn("go-to-farm: arrived at yard", output.getvalue())
        self.assertEqual(game.action.call_args_list,
                         [call(("hold", "s", "0.5")), call(("hold", "e", "0.24")),
                          call(("hold", "s", "0.5"))] + [call(("hold", "e", "0.20"))] * 4)

    def test_late_morning_closes_its_message_before_checking_the_opening_time(self):
        self.data["routes"]["wake"] = [self.step("key", ["letter"], ["room"], key="e")]
        self.data["day_plans"] = {"6": {"start": "room", "steps": ["go-to-farm", "go-to-sleep"],
                                       "opens": "10:00", "wake": "wake"}}
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": 5 * DAY_SECONDS}}
        for opened, status in ((10 * 60, 0), (6 * 60, 1)):
            with self.subTest(opened=opened):
                game, _ = self.setup_chore("go-to-farm", *[self.frame(n) for n in
                                           ("letter", "room", "room", "yard", "room", "bed", "next", "room")])
                with (patch("fields_of_mistria.play.cli.PrivateGame", return_value=game),
                      patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved),
                      patch("fields_of_mistria.play.chores.wait_for_next_date", return_value=6 * DAY_SECONDS),
                      patch("fields_of_mistria.play.watch.managed_pause"),
                      patch("fields_of_mistria.play.watch.FarmClock") as reader,
                      patch("fields_of_mistria.play.watch.SIZE", (70, 25)),
                      redirect_stdout(StringIO()), redirect_stderr(StringIO()) as error):
                    # The next morning opens at 06:00 as usual.
                    reader.return_value.read.side_effect = lambda frame: opened if game.action.call_count < 5 else 6 * 60
                    self.assertEqual(run(["play-day", "6", "--profile", str(self.path), "--execute",
                                          "--timeout", "0"]), status)
                if status:
                    self.assertIn("not verified at 10:00", error.getvalue())
                    self.assertEqual(game.action.call_count, 1)

    def farm_day(self, *names, ends=("yard", "yard", "house")):
        """A watch run whose farm steps are recorded instead of played."""
        self.path.write_text(json.dumps(self.data))
        with patch("fields_of_mistria.play.watch.Farm"), patch("fields_of_mistria.play.watch.FarmPlayer") as farm:
            watch = WatchRun(Mock(), RouteProfile(self.path), names, timeout=0)
        routes = {name: Mock(start="yard", end=end) for name, end in zip(("dig", "chop", "home"), ends)}
        for name, route in routes.items():
            route.name = name
        farm.return_value.farm.route.side_effect = routes.get
        farm.return_value.last_frame = None
        return watch, farm.return_value, routes

    def test_cutoff_on_the_farm_retraces_then_goes_home_and_sleeps(self):
        watch, farm, routes = self.farm_day("farm:dig", "farm:chop", "farm:home", "go-to-sleep")
        farm.play.side_effect = [WorkCutoff("late"), None]
        guard = Mock(active=True)
        steps = tuple(watch.configured_steps(watch.names))
        watch.check_way_home(steps)
        with patch("fields_of_mistria.play.watch.ChorePlayer") as sleeper, redirect_stdout(StringIO()):
            sleeper.return_value.last_frame = None
            watch.run_steps(steps, guard, {"save": None, "save_timeout": 1})
        self.assertFalse(guard.active)
        self.assertEqual([entry[0] for entry in farm.method_calls if entry[0] != "farm.route"],
                         ["play", "retrace", "play"])
        self.assertIs(farm.play.call_args.args[0], routes["home"])
        sleeper.return_value.play.assert_called_once()

    def test_farm_day_needs_connected_routes_and_a_way_home(self):
        for names, ends, message in (
            (("farm:dig", "go-to-farm", "go-to-sleep"), ("yard",) * 3, "route home"),
            (("farm:dig", "farm:home", "go-to-sleep"), ("house",) * 3, "ends at house"),
        ):
            with self.subTest(names):
                watch, _, _ = self.farm_day(*names, ends=ends)
                with self.assertRaisesRegex(RouteError, message):
                    watch.check_way_home(tuple(watch.configured_steps(names)))

    def test_day_plan_checks_the_opening_time_and_wake_route(self):
        for extra in ({"opens": "05:00"}, {"opens": "20:00"}, {"opens": 10}, {"wake": "missing"}, {"nap": True}):
            with self.subTest(extra), self.assertRaises(ValueError):
                self.data["day_plans"] = {"6": {"start": "room", "steps": ["go-to-sleep"], **extra}}
                self.path.write_text(json.dumps(self.data))
                DayPlan.load(RouteProfile(self.path), 6)

    def test_overnight_modal_between_next_day_and_save_is_serviced_once(self):
        self.data["chores"]["go-to-sleep"]["overnight_popup"] = {"before": ["inbox", "unread"], "at": [15, 5]}
        modal = self.frame("inbox", "unread")
        game, chore = self.setup_chore("go-to-sleep", self.frame("room"), self.frame("bed"), self.frame("next"), modal)
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": DAY_SECONDS}}

        def verified(*args, **kwargs):
            self.assertTrue(kwargs["normal_sleep"])
            kwargs["on_wait"]()
            kwargs["on_wait"]()
            self.assertEqual(game.action.call_args_list, [call(("hold", "e", "0.20"))] * 3
                             + [call(("mousehold", "15", "5", "0.25"))])
            return 2 * DAY_SECONDS

        with patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved), \
             patch("fields_of_mistria.play.chores.wait_for_next_date", side_effect=verified):
            self.assertIn("next morning saved", chore.play(execute=True))

    def test_late_watch_run_skips_work_and_runs_checked_sleep(self):
        game, _ = self.setup_chore("go-to-farm", self.frame("room"), self.frame("bed"), self.frame("next"))
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": 4 * DAY_SECONDS}}

        @contextmanager
        def lifecycle(session):
            yield

        with (patch("fields_of_mistria.play.cli.PrivateGame", return_value=game),
              patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved),
              patch("fields_of_mistria.play.chores.wait_for_next_date", return_value=5 * DAY_SECONDS),
              patch("fields_of_mistria.play.watch.managed_pause", lifecycle),
              patch("fields_of_mistria.play.watch.FarmClock") as reader,
              patch("fields_of_mistria.play.watch.SIZE", (70, 25)), redirect_stdout(StringIO()) as output):
            reader.return_value.read.return_value = 20 * 60
            status = run(["watch-run", "go-to-farm", "go-to-sleep", "--profile", str(self.path), "--expect-day", "5",
                          "--execute", "--manage-pause", "--timeout", "0", "--work-until", "20:00"])
        self.assertEqual(status, 0)
        self.assertIn("skipping remaining work", output.getvalue())
        self.assertEqual(game.action.call_args_list, [call(("hold", "e", "0.20"))] * 3)

    def test_watch_run_stays_running_until_save_and_reuses_arrival_frames(self):
        game, _ = self.setup_chore("go-to-farm", *[self.frame(n) for n in ("room", "yard", "room", "bed", "next")])
        events = []

        @contextmanager
        def lifecycle(session):
            events.append("resume")
            try:
                yield
            finally:
                events.append("pause")

        def verified(*args, **kwargs):
            self.assertEqual(events, ["resume"])
            events.append("saved")
            return 2 * DAY_SECONDS

        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": DAY_SECONDS}}
        with patch("fields_of_mistria.play.cli.PrivateGame", return_value=game), \
             patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved), \
             patch("fields_of_mistria.play.chores.wait_for_next_date", side_effect=verified), \
             patch("fields_of_mistria.play.watch.managed_pause", lifecycle), redirect_stdout(StringIO()) as output:
            status = run(["watch-run", "go-to-farm", "route:yard-room", "go-to-sleep", "--profile", str(self.path),
                          "--execute", "--manage-pause", "--timeout", "0"])
        self.assertEqual(status, 0)
        self.assertIn("[2/3] route:yard-room", output.getvalue())
        self.assertEqual(events, ["resume", "saved", "pause"])
        self.assertEqual(game.frame.call_count, 5)  # No extra captures at chore boundaries.
        self.assertEqual(game.action.call_args_list, [call(("hold", "s", "0.5"))] + [call(("hold", "e", "0.20"))] * 4)

    def test_watch_run_stops_on_failed_guard_and_saves_the_last_frame(self):
        game, _ = self.setup_chore("go-to-farm", self.frame("room"), self.frame("town"))
        stop = self.path.with_name("stop.png")
        with patch("fields_of_mistria.play.cli.PrivateGame", return_value=game), \
             redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
            status = run(["watch-run", "go-to-farm", "route:yard-room", "--profile", str(self.path),
                          "--execute", "--timeout", "0", "--stop-frame", str(stop)])
        self.assertEqual(status, 1)
        self.assertIn("result not verified", errors.getvalue())
        self.assertNotIn("[2/2]", output.getvalue())
        with Image.open(stop) as frame:
            self.assertEqual(frame.tobytes(), self.frame("town").tobytes())
        game.action.assert_called_once()

    def test_watch_run_preview_never_executes_and_validates_later_steps(self):
        for step, status in (("go-to-sleep", 0), ("route:missing", 1)):
            with self.subTest(step=step):
                game, _ = self.setup_chore("go-to-farm", self.frame("room"))
                with patch("fields_of_mistria.play.cli.PrivateGame", return_value=game), \
                     patch("fields_of_mistria.play.watch.managed_pause") as lifecycle, \
                     redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
                    self.assertEqual(run(["watch-run", "go-to-farm", step, "--profile", str(self.path), "-d"]), status)
                game.action.assert_not_called()
                lifecycle.assert_not_called()
                if status:
                    game.frame.assert_not_called()
                else:
                    game.frame.assert_called_once()
                    self.assertIn("Only the first step's starting view", output.getvalue())

    def test_watch_run_day_four_rain_skips_plot_but_calm_or_unknown_keeps_it(self):
        args = ["watch-run", "go-to-farm", "water-all", "go-to-sleep", "--profile", str(self.path),
                "--expect-day", "4", "--skip-rain-water"]
        for weather in ("inclement", "heavy_inclement", "calm", None):
            with self.subTest(weather=weather):
                forecast = ["calm"] * 28
                forecast[3] = weather
                saved = Mock(path=self.path.with_name("test-autosave.sav"))
                saved.read.return_value = {"gamedata": {"date": 3 * DAY_SECONDS, "weather": {"forecast": forecast}}}
                game, _ = self.setup_chore("go-to-farm", self.frame("room"))
                with patch("fields_of_mistria.play.cli.PrivateGame", return_value=game), \
                     patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved), redirect_stdout(StringIO()) as out:
                    self.assertEqual(run([*args, "--dry-run"]), 0)
                if weather in ("inclement", "heavy_inclement"):
                    self.assertIn("skipping outdoor watering", out.getvalue())
                    self.assertIn("Plan: go-to-farm → go-to-sleep", out.getvalue())
                else:
                    self.assertIn("keeping watering", out.getvalue())
                    self.assertIn("Plan: go-to-farm → water-all → go-to-sleep", out.getvalue())
                game.action.assert_not_called()

    def test_watch_run_refuses_day_five_before_capture_or_resume(self):
        game, _ = self.setup_chore("go-to-farm")
        saved = Mock(path=self.path.with_name("test-autosave.sav"))
        saved.read.return_value = {"gamedata": {"date": 4 * DAY_SECONDS}}
        with patch("fields_of_mistria.play.cli.PrivateGame", return_value=game), \
             patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=saved), \
             patch("fields_of_mistria.play.watch.managed_pause") as lifecycle, redirect_stderr(StringIO()) as out:
            status = run(["watch-run", "go-to-farm", "go-to-sleep", "--profile", str(self.path), "--expect-day", "4",
                          "--execute", "--manage-pause"])
        self.assertEqual(status, 1)
        self.assertIn("Expected save day 4, found day 5", out.getvalue())
        lifecycle.assert_not_called()
        game.frame.assert_not_called()
        game.action.assert_not_called()

    def test_watch_run_missing_save_stops_before_resuming(self):
        game, _ = self.setup_chore("go-to-farm")
        with patch("fields_of_mistria.play.cli.PrivateGame", return_value=game), \
             patch("fields_of_mistria.play.watch.managed_pause") as lifecycle, redirect_stderr(StringIO()) as errors:
            status = run(["watch-run", "go-to-farm", "go-to-sleep", "--profile", str(self.path),
                          "--execute", "--manage-pause"])
        self.assertEqual(status, 1)
        self.assertIn("No autosave", errors.getvalue())
        lifecycle.assert_not_called()
        game.action.assert_not_called()

    def test_cli_preview_prints_plan_without_input(self):
        game, _ = self.setup_chore("water-all", self.frame("town"))
        with patch("fields_of_mistria.play.cli.PrivateGame", return_value=game), redirect_stdout(StringIO()) as output:
            self.assertEqual(run(["water-all", "--profile", str(self.path), "-d"]), 0)
        self.assertIn("town → yard → plot → task (dry run; no input)", output.getvalue())
        game.action.assert_not_called()
