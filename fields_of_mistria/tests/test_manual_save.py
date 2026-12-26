# SPDX-License-Identifier: AGPL-3.0-only
"""Journal saves are checked with fake frames and files, never a second game."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ..checks import RouteError, SaveError, WalkError
from ..play.journal import JournalView
from ..play.manual_save import ManualSave
from ..play.routes import Action
from ..saves.days import DAY_SECONDS
from ..saves.files import SaveFile


class Frame(tuple):
    size = (1280, 800)


class Mark(str):
    def matches(self, frame):
        return self in frame


class ManualSaveTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.save = self.root / 'game-12-autosave.sav'
        self.save.write_text('5')
        self.new = self.root / 'game-12-222.sav'
        (self.root / 'game-12-111.sav').write_text('5')
        (self.root / 'game-98-333.sav').write_text('5')
        self.walk_words = ('hold', 'd', '0.43')
        self.open_words = ('hold', 'e', '0.20')
        self.yes_words = ('mousehold', '770', '500', '0.24')
        journal, confirm = (Mark('journal'),), (Mark('confirm'),)
        self.actions = [Action('Journal', 'key', journal, confirm, self.open_words),
                        Action('Yes', 'choice', confirm, journal, self.yes_words)]
        self.frame = Frame(('journal',))
        self.calls = []
        self.transitions = []
        self.on_confirm = lambda: self.new.write_text('5')
        self.after_open = Frame(('confirm',))
        self.after_confirm = Frame(('journal',))
        game = SimpleNamespace(frame=lambda: self.frame, action=self.act, session='current')
        self.player = ManualSave(game, SimpleNamespace(actions=self.actions, size=self.frame.size), 0,
                                 pause_session=self.pause, clock=lambda: 0, sleep=lambda seconds: None)

        def read(file):
            try:
                day = int(file.path.read_text())
            except ValueError as exc:
                raise SaveError('partial write') from exc
            return {'gamedata': {'date': day * DAY_SECONDS}}

        mock_read = patch.object(SaveFile, 'read', read)
        mock_read.start()
        self.addCleanup(mock_read.stop)

    @contextmanager
    def pause(self, session):
        self.transitions.append(('resume', session))
        try:
            yield
        finally:
            self.transitions.append(('pause', session))

    def act(self, words):
        self.calls.append(words)
        if words == self.walk_words:
            self.frame = Frame(('journal',))
        elif words == self.open_words:
            self.frame = self.after_open
        elif words == self.yes_words:
            self.on_confirm()
            self.frame = self.after_confirm
        else:
            self.fail(f'unexpected input: {words}')

    def play(self, execute=True, save=None):
        return self.player.play(execute=execute, save=save or self.save, save_timeout=0)

    def test_preview_never_resumes_or_sends_input(self):
        self.assertIn('preview for day 6', self.play(execute=False))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.transitions, [])

    def test_only_opens_and_confirms_once_and_checks_new_file(self):
        self.assertIn(f'day 6 ({self.new}); autosave unchanged', self.play())
        self.assertEqual(self.calls, [self.open_words, self.yes_words])
        self.assertEqual(self.transitions, [('resume', 'current'), ('pause', 'current')])

    def add_approach(self):
        self.actions.insert(0, Action('Walk to the Journal', 'walk', (Mark('bed'),),
                                      (Mark('journal'),), self.walk_words))

    def test_bed_route_skips_walk_when_already_at_the_journal(self):
        self.add_approach()
        self.assertIn('at the Journal', self.play(execute=False))
        self.assertIn('Manual save verified', self.play())
        self.assertEqual(self.calls, [self.open_words, self.yes_words])

    def test_bed_route_walks_once_when_the_bed_view_matches(self):
        self.add_approach()
        self.frame = Frame(('bed',))
        self.assertIn('at the approach start', self.play(execute=False))
        self.assertIn('Manual save verified', self.play())
        self.assertEqual(self.calls, [self.walk_words, self.open_words, self.yes_words])

    def test_ambiguous_journal_approach_never_resumes(self):
        self.add_approach()
        self.frame = Frame(('bed', 'journal'))
        with self.assertRaisesRegex(RouteError, 'Both the approach and Journal views matched'):
            self.play()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.transitions, [])

    def vision_player(self, vision):
        original = self.player
        self.player = ManualSave(original.game, original.route, 0, vision=vision,
                                 pause_session=self.pause, clock=lambda: 0, sleep=lambda seconds: None)

    def test_vision_walks_before_opening_and_uses_the_original_confirmation_marks(self):
        vision = Mock()
        vision.inspect.return_value = JournalView((400, 300), (420, 370), False, True)
        vision.matches.side_effect = Mark('vision-ready').matches
        self.frame = Frame(('beside-journal',))
        self.after_confirm = Frame(('vision-ready',))

        def approach(game, capture, *, sleep):
            self.assertEqual(capture(), ('beside-journal',))
            self.assertEqual(self.calls, [])
            self.assertEqual(self.transitions, [('resume', 'current')])
            self.frame = Frame(('vision-ready',))
            return capture()

        vision.approach.side_effect = approach
        self.vision_player(vision)
        self.assertIn('Journal at (400, 300)', self.play(execute=False))
        vision.approach.assert_not_called()
        self.assertIn('Manual save verified', self.play())
        vision.approach.assert_called_once()
        self.assertEqual(self.calls, [self.open_words, self.yes_words])

    def test_vision_failure_pauses_without_opening_journal(self):
        vision = Mock()
        vision.approach.side_effect = WalkError('north-facing view not verified')
        self.vision_player(vision)
        with self.assertRaisesRegex(WalkError, 'north-facing'):
            self.play()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.transitions, [('resume', 'current'), ('pause', 'current')])

    def test_unknown_start_does_not_resume(self):
        self.frame = Frame(('bed',))
        with self.assertRaisesRegex(RouteError, 'no expected screen'):
            self.play()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.transitions, [])

    def test_unrecognized_confirmation_never_clicks_yes(self):
        self.after_open = Frame(('capacity warning',))
        with self.assertRaisesRegex(RouteError, 'result not verified'):
            self.play()
        self.assertEqual(self.calls, [self.open_words])
        self.assertEqual(self.transitions[-1], ('pause', 'current'))

    def test_ignores_partial_unrelated_and_old_saves(self):
        def partial():
            self.new.write_text('')
            (self.root / 'game-12-111.sav').write_text('5')
            (self.root / 'game-98-444.sav').write_text('5')
            (self.root / 'game-12-555.new.sav').write_text('5')

        self.on_confirm = partial
        with self.assertRaisesRegex(RouteError, 'No new manual save verified'):
            self.play()
        self.assertEqual(self.calls, [self.open_words, self.yes_words])
        self.assertEqual(self.transitions[-1], ('pause', 'current'))

    def test_rejects_wrong_day_and_autosave_change(self):
        self.on_confirm = lambda: self.new.write_text('6')
        with self.assertRaisesRegex(RouteError, 'different day'):
            self.play()
        self.on_confirm = lambda: self.save.write_text('6')
        self.frame = Frame(('journal',))
        with self.assertRaisesRegex(RouteError, 'Autosave changed during'):
            self.play()

    def test_reports_verified_save_even_if_return_view_does_not_settle(self):
        self.after_confirm = Frame(('loading',))
        with self.assertRaisesRegex(RouteError, 'Manual save verified .* view did not settle'):
            self.play()
        self.assertEqual(self.calls, [self.open_words, self.yes_words])

    def test_does_not_accept_manual_file_as_autosave_or_malformed_route(self):
        with self.assertRaisesRegex(RouteError, 'not a manual save'):
            self.play(save=self.new)
        with self.assertRaisesRegex(RouteError, 'route must end'):
            ManualSave(None, SimpleNamespace(actions=self.actions[::-1]), 0)
        self.assertEqual(self.transitions, [])
