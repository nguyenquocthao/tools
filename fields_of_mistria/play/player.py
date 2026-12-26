# SPDX-License-Identifier: AGPL-3.0-only
"""Play one route: check the screen, send an input once, and check the result."""

from contextlib import contextmanager
import time

from ..checks import RouteError, polls
from ..vision.frames import check_size, shows


class ScreenPlayer:
    """Check fresh frames of one calibrated size, keeping the last for a stop report."""

    def __init__(self, game, size, timeout, *, clock=time.monotonic, sleep=time.sleep):
        self.game, self.size, self.timeout = game, size, timeout
        self.clock, self.sleep = clock, sleep
        self.last_frame = None

    def capture(self):
        self.last_frame = self.game.frame()
        return self.last_frame

    def frames(self, previous=None):
        """Yield frames to check until the timeout.

        An immediately preceding verified frame can satisfy the next check, but a
        mismatch on it is not final: a fresh frame always follows.
        """
        if previous is not None:
            self.last_frame = previous
            yield check_size(previous, self.size)
        for _ in polls(self.timeout, clock=self.clock, sleep=self.sleep):
            yield check_size(self.capture(), self.size)

    @contextmanager
    def following(self, player):
        """Keep the last frame a nested player saw, even when it stops."""
        try:
            yield player
        finally:
            if player.last_frame is not None:
                self.last_frame = player.last_frame


class Player(ScreenPlayer):
    def __init__(self, game, route, timeout, **timing):
        super().__init__(game, route.size, timeout, **timing)
        self.route = route

    def wait(self, action, *, after_only=False, previous=None):
        popup_closed = False
        for frame in self.frames(previous):
            if after_only and action.popup and action.popup.matches(frame):
                if not popup_closed:
                    self.game.action(action.popup.words)
                    popup_closed = True
                continue
            before, after = shows(frame, action.before), shows(frame, action.after)
            if before and after:
                raise RouteError(f"{action.label}: both screen states matched; choose more distinctive marks")
            if after:
                return "after"
            if before and not after_only:
                return "before"
        if after_only:
            raise RouteError(f"{action.label}: input sent, but result not verified; no input retried")
        raise RouteError(f"{action.label}: no expected screen; no input sent at this check")

    def play(self, *, execute, previous=None, quiet=False, verify_final=None, start_at=0):
        if not 0 <= start_at < len(self.route.actions):
            raise RouteError("Route start must name an existing step; no input sent")
        actions = self.route.actions[start_at:] if execute else self.route.actions[start_at:start_at + 1]
        for index, action in enumerate(actions):
            state = self.wait(action, previous=previous)
            if state == "after" and action.kind not in ("dialogue", "water") and not action.skip_if_after:
                raise RouteError(f"{action.label}: at the destination rather than the starting screen; no input sent")
            if not execute:
                print(f"{action.label}: {state} matched (dry run; no input)", flush=True)
                return
            if state == "after":
                if not quiet:
                    print(f"{action.label}: already complete", flush=True)
                previous = None
                continue
            if action.kind == "dialogue":
                for _ in range(action.limit):
                    self.game.action(action.words)
                    self.sleep(action.pause)
                    if self.wait(action) == "after":
                        break
                else:
                    raise RouteError(f"{action.label}: dialogue press limit reached before the end marker")
            else:
                self.game.action(action.words)
                if verify_final is not None and index == len(actions) - 1:
                    return verify_final()
                self.sleep(action.pause)
                self.wait(action, after_only=True)
            previous = self.last_frame
            if not quiet:
                print(f"{action.label}: verified", flush=True)
