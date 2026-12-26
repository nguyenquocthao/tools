# SPDX-License-Identifier: AGPL-3.0-only
"""Test the bakery math and automation without a live game."""

import contextlib
from fractions import Fraction
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from .. import bakery
from ..bakery import BakeryError, Runner, Snapshot, Step, action_words, estimate
from ..checks import MistriaError
from ..vision.frames import Guard

try:
    from PIL import Image
except ImportError:
    Image = None


class BakeryTests(unittest.TestCase):
    def test_profit_reuses_refunds(self):
        self.assertEqual(estimate(90, "both"), (100, 105, 1950))
        self.assertEqual(estimate(90, "refund"), (100, 100, 1000))
        self.assertEqual(estimate(90, "none"), (90, 90, -900))
        self.assertEqual(estimate(100, "both")[-1], Fraction(6500, 3))

    def test_saved_wallet_and_only_enabled_perks(self):
        state = Snapshot.from_records({
            "game_stats": {"end_of_day_balance": [{"day": 6.0, "balance": 700.0}, {"day": 2, "balance": 1000}, {"day": 7, "balance": 800.25}]},
            "player": {"skill_xp": {"cooking": 43.0}, "stats": {"perks_active": {
                "waste_not_want_not": True, "time_to_eat": True, "dinner_for_two": False,
            }}},
        })
        self.assertEqual(state, Snapshot(6, 700, frozenset({"waste_not_want_not", "time_to_eat"}), 43))

    def test_action_validation(self):
        self.assertEqual(action_words("text 'Bramblebun Farm'", (1280, 800)), ("text", "Bramblebun Farm"))
        self.assertEqual(action_words("hold d 0.5", (1280, 800)), ("hold", "d", "0.5"))
        for action in ("click -1 4", "click 1280 16", "hold d 15", "quit", "screenshot elsewhere"):
            with self.subTest(action=action), self.assertRaises(MistriaError):
                action_words(action, (1280, 800))

    def test_cycle_rebakes_before_shipping_and_checks_new_wallet(self):
        profile = SimpleNamespace(stages={"rebake": [Step("return", (), ())]}, empty=(), lot=10)
        runner = Runner(Mock(), profile, 0)
        runner.stage = Mock()
        runner.match = Mock(side_effect=(1, 0))
        save = Path("farm.sav")
        perks = frozenset({"waste_not_want_not", "dinner_for_two", "time_to_eat"})
        with contextlib.redirect_stdout(io.StringIO()), patch(
            "fields_of_mistria.bakery.load_snapshot", return_value=Snapshot(6, 9000, perks, 1000)
        ), patch("fields_of_mistria.bakery.wait_for_day", return_value=Snapshot(7, 9300, perks, 1050)) as wait:
            runner.cycle(save, 9200, 3, 1000)
        wait.assert_called_once_with(save, 6)
        self.assertEqual(runner.stage.call_args_list, [call(name, True) for name in ("buy", "bake", "rebake", "ship", "sleep")])

    def test_cycle_does_not_buy_under_reserve_or_after_goal(self):
        profile = SimpleNamespace(lot=10)
        runner = Runner(Mock(), profile, 0)
        runner.stage = Mock()
        perks = frozenset({"waste_not_want_not", "dinner_for_two", "time_to_eat"})
        with contextlib.redirect_stdout(io.StringIO()), patch(
            "fields_of_mistria.bakery.load_snapshot", return_value=Snapshot(6, 2500, perks, 1000)
        ):
            with self.assertRaisesRegex(BakeryError, "reserve"):
                runner.cycle(Path("farm.sav"), 1_000_000, 1, 1000)
            runner.cycle(Path("farm.sav"), 2500, 1, 0)
        runner.stage.assert_not_called()

    @unittest.skipIf(Image is None, "Pillow is not installed")
    def test_a_stage_runs_unless_it_is_a_dry_run(self):
        for flags, execute in (((), True), (("-e",), True), (("-d",), False)):
            with self.subTest(flags=flags), patch.object(bakery, "PrivateGame"), patch.object(bakery, "Profile"), \
                 patch.object(bakery, "Runner") as runner:
                bakery.run(["stage", "buy", "--profile", "p.json", *flags])
                runner.return_value.stage.assert_called_once_with("buy", execute)

    def test_a_dry_cycle_only_checks_the_first_stage(self):
        with patch.object(bakery, "PrivateGame"), patch.object(bakery, "Profile"), \
             patch.object(bakery, "Runner") as runner:
            bakery.run(["cycle", "--save", "a.sav", "--rounds", "1", "--profile", "p.json", "--dry-run"])
        runner.return_value.stage.assert_called_once_with("buy", False)
        runner.return_value.cycle.assert_not_called()

    def test_visual_mismatch_and_dry_run_never_send_input(self):
        frame = Image.new("RGB", (24, 24), "white")
        reference = Image.new("RGB", (8, 8), "black")
        guards = (Guard(5, 5, reference),)
        profile = SimpleNamespace(size=frame.size, stages={"buy": [Step("buy flour", guards, ("click", "5", "5"))]})
        game = Mock()
        game.frame.return_value = frame
        runner = Runner(game, profile, 0)
        with self.assertRaisesRegex(BakeryError, "Stopped before buy flour"):
            runner.stage("buy", True)
        frame.paste(reference, (5, 5))
        with contextlib.redirect_stdout(io.StringIO()):
            runner.stage("buy", False)
        game.action.assert_not_called()
        with self.assertRaisesRegex(BakeryError, "Ambiguous"):
            runner.match("flour amount", guards, guards)


if __name__ == "__main__":
    unittest.main()
