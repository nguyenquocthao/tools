# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic screenshots exercise the route runner without sending game input."""

import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from ..checks import RouteError, SaveError
from ..play.cli import run
from ..play.player import Player
from ..play.routes import Action, Popup, Route
from ..saves.days import DAY_SECONDS, wait_for_next_date
from ..vision.frames import Guard, crop_frame

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


class SaveVerificationTests(unittest.TestCase):
    def test_waits_for_rewrite_without_decoding_unchanged_or_partial_file(self):
        baseline = Mock(path=Path("rowan-autosave.sav"))
        partial = Mock()
        partial.read.side_effect = SaveError("incomplete write")
        next_day = Mock()
        next_day.read.return_value = {"gamedata": {"date": float(2 * DAY_SECONDS)}}
        with patch("fields_of_mistria.saves.files.SaveFile.scan", side_effect=(baseline, partial, next_day)) as scan:
            self.assertEqual(wait_for_next_date(baseline, DAY_SECONDS, 5, clock=Mock(side_effect=range(9)),
                                               sleep=Mock()), 2 * DAY_SECONDS)
        baseline.read.assert_not_called()
        self.assertEqual(scan.call_args_list, [call(baseline.path)] * 3)

    def test_rejects_unchanged_date_and_skipped_day(self):
        baseline = Mock(path=Path("rowan-autosave.sav"))
        for date, message in ((DAY_SECONDS, "No next-morning save"), (3 * DAY_SECONDS, "date changed")):
            current = Mock()
            current.read.return_value = {"gamedata": {"date": date}}
            with self.subTest(date=date), patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=current):
                with self.assertRaisesRegex(RouteError, message):
                    wait_for_next_date(baseline, DAY_SECONDS, 0)


    def test_does_not_count_faint_at_zero_as_normal_sleep(self):
        baseline, after = Mock(), Mock()
        after.read.return_value = {"gamedata": {"date": 2 * DAY_SECONDS},
                                  "player": {"stats": {"end_of_day_status": "fainted"}},
                                  "game_stats": {"end_of_day_stats": [{}, {"stamina": 0}]}}
        with patch("fields_of_mistria.saves.files.SaveFile.scan", return_value=after):
            with self.assertRaisesRegex(RouteError, "fainted"):
                wait_for_next_date(baseline, DAY_SECONDS, 0, normal_sleep=True, empty_stamina=True)
            after.read.return_value["player"]["stats"]["end_of_day_status"] = "normal"
            self.assertEqual(wait_for_next_date(baseline, DAY_SECONDS, 0, normal_sleep=True, empty_stamina=True),
                             2 * DAY_SECONDS)
            after.read.return_value["game_stats"]["end_of_day_stats"][-1]["stamina"] = 6
            with self.assertRaisesRegex(RouteError, "zero bedtime stamina"):
                wait_for_next_date(baseline, DAY_SECONDS, 0, normal_sleep=True, empty_stamina=True)


@unittest.skipIf(Image is None, "Pillow is not installed")
class PlayTests(unittest.TestCase):
    def setUp(self):
        self.size = (36, 24)
        self.unknown = Image.new("RGB", self.size, "black")
        self.frames = {}
        self.guards = {}
        for name, x, color in (
            ("dialogue", 0, "blue"), ("porch", 0, "red"), ("plot", 0, "green"),
            ("dry", 12, "orange"), ("wet", 12, "brown"), ("can", 24, "cyan"),
        ):
            image = Image.new("RGB", (10, 10), color)
            ImageDraw.Draw(image).rectangle((2, 2, 6, 6), fill="white")
            self.guards[name] = Guard(x, 1, image)

    def test_harvest_dismisses_a_known_popup_once_and_checks_tile_afterward(self):
        press = ("hold", "e", "0.24")
        close = ("mousehold", "25", "5", "0.25")
        popup = Popup((self.guards["dialogue"], self.guards["can"]), close)
        action = Action("harvest", "harvest", (self.guards["dry"],), (self.guards["wet"],), press, popup=popup)
        game = Mock()
        modal = self.frame("dialogue", "can")
        game.frame.side_effect = [self.frame("dry"), modal, modal, self.frame("wet")]
        route = SimpleNamespace(size=self.size, actions=[action])
        Player(game, route, 1, sleep=Mock()).play(execute=True, quiet=True)
        self.assertEqual(game.action.call_args_list, [call(press), call(close)])
        game.reset_mock()
        game.frame.side_effect = [self.frame("dry"), self.frame("dry")]
        with self.assertRaisesRegex(RouteError, "result not verified"):
            Player(game, route, 0, sleep=Mock()).play(execute=True, quiet=True)
        game.action.assert_called_once_with(press)

    def frame(self, *names):
        image = self.unknown.copy()
        for name in names:
            guard = self.guards[name]
            image.paste(guard.image, (guard.x, guard.y))
        return image

    def action(self, kind, before, after, words, limit=1):
        guards = lambda names: tuple(self.guards[name] for name in names.split())
        return Action(kind, kind, guards(before), guards(after), words, limit)

    def player(self, frames, *actions, timeout=0):
        game = Mock()
        game.frame.side_effect = frames
        route = SimpleNamespace(size=self.size, actions=actions)
        clock = Mock(side_effect=range(1000))
        return game, Player(game, route, timeout, clock=clock, sleep=Mock())

    def test_route_rechecks_dialogue_and_verifies_walking_and_watering(self):
        prompt, porch = self.frame("dialogue"), self.frame("porch")
        dry_plot, wet_plot = self.frame("plot", "can", "dry"), self.frame("plot", "can", "wet")
        dialogue = self.action("dialogue", "dialogue", "porch", ("hold", "e", "0.24"), 3)
        walk = self.action("walk", "porch", "plot", ("hold", "d", "0.5"))
        water = self.action("water", "plot can dry", "plot can wet", ("mousehold", "16", "8", "0.19"))
        game, player = self.player([prompt, self.unknown, prompt, porch, dry_plot, wet_plot],
                                   dialogue, walk, water, timeout=2)
        with contextlib.redirect_stdout(io.StringIO()):
            player.play(execute=True)
        self.assertEqual(game.action.call_args_list, [call(step.words) for step in (dialogue, dialogue, walk, water)])

    def test_dialogue_hands_off_to_choice_and_reuses_verified_frame(self):
        prompt, reply, porch = self.frame("dialogue"), self.frame("plot"), self.frame("porch")
        dialogue = self.action("dialogue", "dialogue", "plot", ("hold", "e", "0.24"), 3)
        choice = self.action("choice", "plot", "porch", ("mousehold", "5", "6", "0.24"))
        game, player = self.player([prompt, reply, porch], dialogue, choice)
        with contextlib.redirect_stdout(io.StringIO()):
            player.play(execute=True)
        self.assertEqual(game.frame.call_count, 3)  # No second screenshot at the reply menu.
        self.assertEqual(game.action.call_args_list, [call(dialogue.words), call(choice.words)])

    def test_choice_is_never_retried_and_stop_image_can_be_cropped(self):
        reply = self.frame("plot")
        choice = self.action("choice", "plot", "porch", ("mousehold", "5", "6", "0.24"))
        game, player = self.player([reply, self.unknown], choice)
        with self.assertRaisesRegex(RouteError, "no input retried"):
            player.play(execute=True)
        game.action.assert_called_once_with(choice.words)
        self.assertEqual(crop_frame(player.last_frame, (0, 0, 12, 8)).size, (12, 8))
        with self.assertRaisesRegex(RouteError, "outside"):
            crop_frame(player.last_frame, (0, 0, 100, 100))

    def test_dry_run_and_already_watered_do_not_send_input(self):
        water = self.action("water", "plot can dry", "plot can wet", ("mousehold", "16", "8", "0.19"))
        for frame, execute in ((self.frame("plot", "can", "dry"), False), (self.frame("plot", "can", "wet"), True)):
            game, player = self.player([frame], water)
            with contextlib.redirect_stdout(io.StringIO()):
                player.play(execute=execute)
            game.action.assert_not_called()

    def test_watering_requires_correct_tool_and_never_retries_unverified_click(self):
        water = self.action("water", "plot can dry", "plot can wet", ("mousehold", "16", "8", "0.19"))
        dry_without_can = self.frame("plot", "dry")
        game, player = self.player([dry_without_can], water)
        with self.assertRaisesRegex(RouteError, "no expected screen"):
            player.play(execute=True)
        game.action.assert_not_called()
        dry = self.frame("plot", "can", "dry")
        game, player = self.player([dry, dry], water)
        with self.assertRaisesRegex(RouteError, "result not verified"):
            player.play(execute=True)
        game.action.assert_called_once_with(water.words)

    def test_dialogue_stops_at_limit_or_unrecognized_screen(self):
        prompt = self.frame("dialogue")
        dialogue = self.action("dialogue", "dialogue", "porch", ("hold", "e", "0.24"), 2)
        for after, expected_count, error in ((prompt, 2, "press limit"), (self.unknown, 1, "no expected screen")):
            game, player = self.player([prompt, after, after], dialogue)
            with self.assertRaisesRegex(RouteError, error):
                player.play(execute=True)
            self.assertEqual(game.action.call_count, expected_count)

    def test_wrong_resolution_and_ambiguous_match_stop(self):
        action = self.action("walk", "porch", "plot", ("hold", "s", "0.3"))
        cases = [
            (action, Image.new("RGB", (12, 12)), "not the calibrated"),
            (Action("test", "walk", action.before, action.before, action.words), self.frame("porch"), "both screen states"),
            (action, self.frame("plot"), "destination rather than the starting screen"),
        ]
        for step, frame, error in cases:
            with self.subTest(error=error):
                game, player = self.player([frame], step)
                with self.assertRaisesRegex(RouteError, error):
                    player.play(execute=True)
                game.action.assert_not_called()

    def test_crop_and_profile_validation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            marks = {}
            for name in ("dry", "wet", "can"):
                frame = root / f"{name}-frame.png"
                self.frame(name).save(frame)
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    self.assertEqual(run(["crop", str(frame), str(root / f"{name}.png"),
                                          str(self.guards[name].x), "1", "10", "10"]), 0)
                marks[name] = json.loads(stdout.getvalue())
            step = {"label": "one tile", "kind": "water", "at": [16, 8],
                    "before": ["can", "dry"], "after": ["can", "wet"]}
            profile = root / "farm.json"
            data = {"size": self.size, "marks": marks, "routes": {"water": [step]}}
            profile.write_text(json.dumps(data))
            self.assertEqual(Route(profile, "water").actions[0].words, ("mousehold", "16", "8", "0.46"))
            for replacement in ({"at": [36, 8]}, {"after": ["can", "dry"]}, {"before": ["banana"]}, {"seconds": 30}):
                with self.subTest(replacement=replacement):
                    data["routes"]["water"] = [step | replacement]
                    profile.write_text(json.dumps(data))
                    with self.assertRaises(ValueError):
                        Route(profile, "water")
            data["routes"]["water"] = [step | {"hold": 0.38}]
            profile.write_text(json.dumps(data))
            self.assertEqual(Route(profile, "water").actions[0].words[-1], "0.38")
            choice = {"label": "pick reply", "kind": "choice", "before": ["dry"], "after": ["wet"], "at": [16, 8]}
            data["routes"]["water"] = [choice]
            profile.write_text(json.dumps(data))
            self.assertEqual(Route(profile, "water").actions[0].words[-1], "0.24")
            data["routes"]["water"] = [choice | {"at": [27, 8]}]
            profile.write_text(json.dumps(data))
            with self.assertRaisesRegex(RouteError, "covering the chosen reply"):
                Route(profile, "water")


if __name__ == "__main__":
    unittest.main()
