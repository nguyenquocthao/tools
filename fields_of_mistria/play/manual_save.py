# SPDX-License-Identifier: AGPL-3.0-only
"""Make and verify a farmhouse Journal save in an existing private session."""

from copy import copy
from dataclasses import replace
import re

from ..checks import RouteError, SaveError, polls
from ..saves.days import day_number, save_date
from ..saves.files import SaveFile, existing_save
from ..vision.frames import shows
from .player import Player
from .session import managed_pause


class ManualSave(Player):
    def __init__(self, game, route, timeout, *, pause_session=managed_pause, vision=None, **timing):
        actions = route.actions
        if (len(actions) < 2 or any(action.kind != 'walk' for action in actions[:-2])
                or actions[-2].kind != 'key' or actions[-2].words[:2] != ('hold', 'e')
                or actions[-1].kind != 'choice' or actions[-2].after != actions[-1].before):
            raise RouteError('Journal route must end with guarded E to open Save Game and a guarded Yes click; '
                             'only calibrated walks may precede them')

        super().__init__(game, route, timeout, **timing)
        self.pause_session = pause_session
        self.vision = vision
        if vision is not None:
            # Keep the calibrated confirmation modal and click, but check the room dynamically.
            self.route = copy(route)
            self.route.actions = [replace(actions[-2], before=(vision,)), replace(actions[-1], after=(vision,))]

    def start_index(self):
        journal = len(self.route.actions) - 2
        for frame in self.frames():
            starts = [i for i in sorted({0, journal}) if shows(frame, self.route.actions[i].before)]
            if len(starts) > 1:
                raise RouteError('Both the approach and Journal views matched; no input sent')
            if starts:
                if shows(frame, self.route.actions[starts[0]].after):
                    raise RouteError('Both sides of the starting action matched; no input sent')
                return starts[0]
        raise RouteError('Journal route: no expected screen at the approach start or Journal; no input sent')

    def play(self, *, execute, save, save_timeout):
        if save is None:
            raise RouteError("Pass this farm's autosave with --save or set autosave in the Journal profile")
        save = save.expanduser()
        match = re.fullmatch(r'(game-[0-9]+)-autosave\.sav', save.name)
        if not match:
            raise RouteError("Pass the live farm's game-<id>-autosave.sav, not a manual save or backup")
        baseline = existing_save(save, kind='autosave', note='no input sent')
        date = save_date(baseline)
        manual_name = re.compile(re.escape(match[1]) + r'-[0-9]+\.sav')

        def manual_files():
            return {path for path in save.parent.iterdir() if manual_name.fullmatch(path.name)}

        if self.vision is None:
            start = self.start_index()
            position = 'at the Journal' if start == len(self.route.actions) - 2 else 'at the approach start'
        else:
            start = 0
            view = self.vision.inspect(self.capture())
            position = f'Journal at {view.book}, Rowan at {view.feet}'
        if not execute:
            return f'Journal save preview for day {day_number(date)}: {position}; no input sent'

        with self.pause_session(self.game.session):
            old = manual_files()

            def verify():
                path = self.wait_for_file(baseline, date, lambda: manual_files() - old, save_timeout)
                return f'Manual save verified: day {day_number(date)} ({path}); autosave unchanged'

            if SaveFile.scan(save) != baseline:
                raise RouteError('Autosave changed since preview; no input sent')
            frame = self.vision.approach(self.game, self.capture, sleep=self.sleep) if self.vision else None
            return super().play(execute=True, verify_final=verify, start_at=start, previous=frame)

    def wait_for_file(self, baseline, date, new_files, timeout):
        """Require one complete new save of the same day, a settled view, and the same autosave."""
        for _ in polls(timeout, clock=self.clock, sleep=self.sleep):
            if SaveFile.scan(baseline.path) != baseline:
                raise RouteError('Autosave changed during the Journal interaction; no input retried')
            new = new_files()
            if len(new) > 1:
                raise RouteError('Multiple new manual saves found; no input retried')
            if not new or (candidate := SaveFile.scan(path := new.pop())) is None:
                continue
            try:
                saved_date = save_date(candidate)
            except (OSError, SaveError):
                continue  # A newly created file may not be finished yet.
            if saved_date != date:
                raise RouteError(f'Manual save {path.name} is on a different day; no input retried')
            try:
                self.wait(self.route.actions[-1], after_only=True)
            except RouteError as exc:
                raise RouteError(f'Manual save verified at {path}, but the Journal view did not settle; '
                                 'no input retried') from exc
            if SaveFile.scan(baseline.path) != baseline:
                raise RouteError(f'Manual save verified at {path}, but the autosave changed')
            return path
        raise RouteError('No new manual save verified; check Load Game before trying again')
