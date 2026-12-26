# SPDX-License-Identifier: AGPL-3.0-only
"""Find and approach a visible farmhouse Journal on the native game screen."""

from dataclasses import dataclass

from ..checks import WalkError
from ..steam import open_assets, read_sprite
from ..vision.clock import FarmClock, SIZE
from ..vision.debris import matches, sampled_grid, sprite_samples
from ..vision.landmark import Landmark, SearchArea
from .walker import Motion, Walker

BOOK = 'animations/Placeables/Objects/spr_object_journal_spring.png'
CLEAR_ROW = 96  # Screen pixels south of the book's placement point at 3×.
FRONT_ROW = 67
TOLERANCE = 8


@dataclass(frozen=True)
class JournalView:
    book: tuple[int, int]
    feet: tuple[int, int]
    north: bool
    interact: bool

    @property
    def offset(self):
        return self.feet[0] - self.book[0], self.feet[1] - self.book[1]

    @property
    def ready(self):
        dx, dy = self.offset
        return self.north and self.interact and abs(dx) <= 40 and 53 <= dy <= 86


class JournalVision:
    def __init__(self, profile, archive=None):
        settings = profile.raw.get('journal_vision')
        if not isinstance(settings, dict):
            raise WalkError('Add journal_vision player and prompt marks to the Journal profile')
        if profile.size != SIZE:
            raise WalkError('Journal detection needs the native 1280×800 English HUD')
        self.prompt = profile.marks[settings['prompt']]
        self.players = []
        for name, facing in settings['players'].items():
            if facing not in {'north', 'other'}:
                raise WalkError('Journal player marks must be north or other')
            mark = profile.marks[name].image
            width, height = mark.size
            if width != height or not 16 <= width <= 40:
                raise WalkError('Journal player marks must be square head crops (16–40 pixels)')
            self.players.append((Landmark(mark, (width // 2, height // 2), width), facing == 'north'))
        if {north for _, north in self.players} != {False, True}:
            raise WalkError('Calibrate a north-facing and another player head crop')
        self.clock = FarmClock(archive)
        rgba = read_sprite(open_assets(archive), BOOK)
        # The lower part can be covered by Rowan. Use several sizes of the top of the book.
        self.book_samples = tuple(samples for height in (6, 7, 8)
                                  if (samples := sprite_samples(rgba[:height])) is not None)
        if not self.book_samples:
            raise WalkError('Unsupported farmhouse Journal sprite')

    def locate_book(self, frame):
        import numpy as np

        rgb = np.asarray(frame.convert('RGB'))
        hits = []
        for phase_y in range(3):
            for phase_x in range(3):
                grid = sampled_grid(rgb, 3, phase_x, phase_y)
                cache = {}
                for sample in self.book_samples:
                    ax, ay = sample[-2:]
                    hits.extend((score, int(x - ax + 8) * 3 + phase_x, int(y - ay + 8) * 3 + phase_y)
                                for score, x, y in matches(grid, sample, cache))
        if not hits:
            raise WalkError('Farmhouse Journal is not visible')
        _, x, y = max(hits)
        if any(max(abs(x - bx), abs(y - by)) > 4 for _, bx, by in hits):
            raise WalkError('More than one Journal-like sprite is visible')
        # Center the matching 3× pixel rather than using whichever sampling phase tied for best.
        return round(sum(h[1] for h in hits) / len(hits)), round(sum(h[2] for h in hits) / len(hits))

    def inspect(self, frame):
        if self.clock.read(frame) is None:
            raise WalkError('Normal gameplay HUD is not visible; Journal approach not verified')
        book = self.locate_book(frame)
        players, areas = [], {}
        for marker, north in self.players:
            if marker.size not in areas:  # Same-size head crops share one prepared search area.
                areas[marker.size] = SearchArea(frame, (frame.width // 2, frame.height // 2 - 56), 166, marker.size)
            try:
                x, y = marker.find(areas[marker.size])
            except WalkError:
                continue
            players.append((x, y, north))
        if not players:
            raise WalkError('Rowan could not be located from the calibrated head crops')
        x, y, north = players[0]
        if any(max(abs(x - bx), abs(y - by)) > 4 or north != facing for bx, by, facing in players):
            raise WalkError('Rowan’s position or facing is ambiguous')
        view = JournalView(book, (x, y + 58), north, self.prompt.matches(frame))
        if max(map(abs, view.offset)) > 220:
            raise WalkError('The Journal is too far away for the short indoor approach')
        return view

    def matches(self, frame):
        """Player guard: the visible book, north-facing Rowan, and the prompt must agree."""
        try:
            return self.inspect(frame).ready
        except WalkError:
            return False

    def approach(self, game, capture, *, sleep):
        walker = Walker(game, capture=capture, sleep=sleep)
        latest = None

        def locate_motion(frame, previous):
            nonlocal latest
            latest = self.inspect(frame)
            return Motion(latest.book, latest.feet)

        def leg(frame, view, target, label):
            try:
                walker.walk(target, player=view.feet, tolerance=TOLERANCE, steps=4, execute=True,
                            previous=frame, locate_motion=locate_motion, arrived=lambda: latest.ready)
            except WalkError as exc:
                raise WalkError(f'{label}: {exc}') from exc
            return walker.last_frame, latest if latest is not None else view

        frame = capture()
        view = self.inspect(frame)
        if view.ready:
            return frame
        # Clear the furniture before stepping across, then approach from the south.
        if view.offset[1] < CLEAR_ROW - TOLERANCE:
            frame, view = leg(frame, view, (view.feet[0], view.book[1] + CLEAR_ROW), 'Clear Journal furniture')
            if view.ready:
                return frame
        if abs(view.offset[0]) > TOLERANCE:
            frame, view = leg(frame, view, (view.book[0], view.feet[1]), 'Align south of Journal')
            if view.ready:
                return frame
        if abs(view.offset[0]) > TOLERANCE:
            raise WalkError('Could not align below the Journal; no interaction sent')
        # Keep the last leg vertical so the verified arrival is facing up.
        frame, view = leg(frame, view, (view.feet[0], view.book[1] + FRONT_ROW), 'Approach Journal facing up')
        if not view.ready:
            raise WalkError('Facing up with the Journal interaction prompt could not be verified; no interaction sent')
        return frame
