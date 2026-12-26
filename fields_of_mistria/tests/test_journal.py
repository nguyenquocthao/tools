# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise the Journal approach without sending input to a game."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from ..checks import WalkError
from ..play.journal import JournalView, JournalVision


class JournalApproachTests(unittest.TestCase):
    def setUp(self):
        self.x, self.y, self.north = 23, 69, False
        self.inputs = []
        self.camera = 0
        self.vision = object.__new__(JournalVision)
        self.vision.inspect = lambda frame: frame.view

    def capture(self):
        book = (623 - self.camera, 329)
        feet = (book[0] + self.x, book[1] + self.y)
        interact = abs(self.x) <= 30 and 59 <= self.y <= 80
        return SimpleNamespace(width=1280, height=800, size=(1280, 800),
                               view=JournalView(book, feet, self.north, interact))

    def move(self, words):
        command, key, duration = words
        self.assertEqual(command, 'hold')
        self.inputs.append(key)
        distance = round(340 * float(duration))
        dx, dy = {'a': (-distance, 0), 'd': (distance, 0),
                  's': (0, distance), 'w': (0, -distance)}[key]
        self.x += dx
        self.y += dy
        self.camera += round(dx * 0.8)
        self.north = key == 'w'

    def test_approaches_from_below_and_finishes_facing_north(self):
        self.assertTrue(self.capture().view.interact)
        self.assertFalse(self.capture().view.ready)
        view = self.vision.approach(SimpleNamespace(action=self.move), self.capture, sleep=Mock()).view
        self.assertEqual(self.inputs, ['s', 'a', 'w'])
        self.assertTrue(view.ready)

    def test_accepts_verified_interaction_before_reaching_pixel_target(self):
        def early_prompt(words):
            self.inputs.append(words[1])
            self.x, self.y, self.north = 17, 79, True

        result = self.vision.approach(SimpleNamespace(action=early_prompt), self.capture, sleep=Mock())
        self.assertTrue(result.view.ready)
        self.assertEqual(self.inputs, ['s'])

    def test_ready_requires_prompt_location_and_north_pose(self):
        def ready(x=0, y=67, north=True, interact=True):
            return JournalView((400, 300), (400 + x, 300 + y), north, interact).ready
        self.assertTrue(ready())
        for overrides in ({'x': 41}, {'y': -67}, {'north': False}, {'interact': False}):
            with self.subTest(overrides=overrides):
                self.assertFalse(ready(**overrides))

    def test_does_not_walk_after_the_north_prompt_is_already_verified(self):
        self.north = True
        action = Mock()
        result = self.vision.approach(SimpleNamespace(action=action), self.capture, sleep=Mock())
        self.assertTrue(result.view.ready)
        action.assert_not_called()

    def test_blocked_movement_is_not_retried(self):
        game = SimpleNamespace(action=Mock())
        with self.assertRaisesRegex(WalkError, 'Rowan did not move as expected'):
            self.vision.approach(game, self.capture, sleep=Mock())
        game.action.assert_called_once()
