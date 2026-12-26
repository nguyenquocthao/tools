# SPDX-License-Identifier: AGPL-3.0-only
"""Check clock cutoffs without running the game."""

from unittest import TestCase
from unittest.mock import Mock

from ..checks import RouteError
from ..play.session import ClockGuard, WorkCutoff
from ..vision.clock import clock_label, day_minute, parse_cutoff


class ClockGuardTests(TestCase):
    def test_midnight_sorts_after_evening(self):
        self.assertEqual(clock_label(day_minute(0, 40)), "00:40")
        self.assertGreater(day_minute(0, 0), parse_cutoff("20:00"))
        with self.assertRaisesRegex(RouteError, "HH:MM"):
            parse_cutoff("9pm")

    def test_cutoff_blocks_work_but_allows_checked_bedtime(self):
        game = Mock()
        reader = Mock()
        reader.read.side_effect = [day_minute(19, 30), day_minute(19, 50)]
        guard = ClockGuard(game, reader, day_minute(20, 0), now=lambda: 10)
        guard.frame()
        guard.action(("early",))
        guard.frame()
        with self.assertRaises(WorkCutoff):
            guard.action(("late",))
        game.action.assert_called_once_with(("early",))
        guard.active = False
        guard.action(("bedtime",))
        self.assertEqual(game.action.call_count, 2)

    def test_missing_or_stale_hud_stops_before_input(self):
        game, reader, now = Mock(), Mock(), Mock(return_value=5)
        reader.read.side_effect = [None, day_minute(10, 10), None]
        guard = ClockGuard(game, reader, day_minute(20, 0), now=now)
        guard.frame()
        with self.assertRaisesRegex(RouteError, "unavailable"):
            guard.action(("untimed",))
        guard.frame()
        now.return_value = 25
        guard.frame()
        with self.assertRaisesRegex(RouteError, "unavailable"):
            guard.action(("stale",))
        game.action.assert_not_called()
