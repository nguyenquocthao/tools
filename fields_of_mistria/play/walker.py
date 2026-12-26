# SPDX-License-Identifier: AGPL-3.0-only
"""Steer toward an original-screen target by estimating camera and player motion."""

from dataclasses import dataclass
import time

from ..checks import WalkError
from ..vision.landmark import Landmark, difference, marker_near_feet, search_radius


@dataclass(frozen=True)
class Motion:
    scenery: tuple[int, int]
    player: tuple[int, int]

    def relative_to(self, origin):
        """Movement in original screen pixels, with camera translation removed."""
        return difference(difference(self.player, origin.player), difference(self.scenery, origin.scenery))


class Walker:
    def __init__(self, game, *, sleep=time.sleep, on_start=None, capture=None):
        self.game = game
        self.sleep = sleep
        self.on_start = on_start
        self.capture = game.frame if capture is None else capture
        self.last_frame = None

    def frame(self):
        self.last_frame = self.capture()
        return self.last_frame

    def walk(self, target, *, player=None, feature=None, patch=40, player_marker=None, player_patch=24,
             tolerance=16, steps=30, execute=False, previous=None, locate_motion=None, arrived=None):
        # An immediate caller can reuse its verified frame, before any new input.
        self.last_frame = first = self.frame() if previous is None else previous
        if self.on_start is not None:
            self.on_start(first)
        w, h = first.size
        anchor = tuple(player) if player is not None else (w // 2, h // 2)
        points = [("target", target), ("player", anchor)]
        if feature is not None:
            points.append(("landmark", feature))
        if player_marker is not None:
            player_marker = tuple(player_marker)
            points.append(("player marker", player_marker))
        for label, (x, y) in points:
            if not (0 <= x < w and 0 <= y < h):
                raise WalkError(f"{label} coordinate {(x, y)} is outside the {w}x{h} screenshot")

        goal = delta = difference(target, anchor)
        if max(map(abs, delta)) <= tolerance:
            return f"Already within {tolerance}px of {target}; no movement"
        if locate_motion is not None:
            origin = locate_motion(first, None)
            if not execute:
                return f"Tracking {origin.scenery} toward {target} from {anchor}; dry run; no input"
            return self.steer(first, origin, goal, locate_motion, tolerance, steps, tracked=True, arrived=arrived)
        radius = search_radius(w, patch)
        x, y = target
        # An offset patch is less likely to be occluded by Rowan at arrival.
        gap = patch + tolerance
        nearby = [(x + dx * gap, y + dy * gap) for dx, dy in
                  ((0, -1), (1, 0), (-1, 0), (0, 1), (1, -1), (-1, -1), (1, 1), (-1, 1))]
        candidates = [tuple(feature)] if feature is not None else nearby + [tuple(target)]
        for position in candidates:
            try:
                if max(abs(a - p) for a, p in zip(anchor, position)) < patch:
                    raise WalkError("Landmark is too close to the player sprite")
                tracker = Landmark.pinned(first, position, patch, radius,
                                          "Could not confirm the selected landmark in the starting frame")
            except WalkError:
                if feature is not None:
                    raise
            else:
                break
        else:
            raise WalkError("No distinctive landmark near the target; use --landmark to select one")
        sprite = None
        if player_marker is not None:
            if not marker_near_feet(player_marker, anchor, h):
                raise WalkError("Player marker must be on Rowan near the starting feet position")
            try:
                sprite = Landmark.pinned(first, player_marker, player_patch, radius,
                                         "Could not confirm the selected player marker in the starting frame")
            except WalkError as error:
                raise WalkError(f"Player marker: {error}") from error
        origin = Motion(position, anchor if player_marker is None else player_marker)
        if not execute:
            mode = "camera follows Rowan" if sprite is None else f"player marker {player_marker}"
            return f"Tracking {position} toward {target} from {anchor}; goal dx={goal[0]}, dy={goal[1]} ({mode}; dry run; no input)"

        def locate_motion(frame, previous):
            scenery = tracker.locate(frame, previous.scenery, radius)
            try:
                player_now = anchor if sprite is None else sprite.locate(frame, previous.player, radius)
            except WalkError as error:
                raise WalkError(f"Player marker: {error}") from error
            return Motion(scenery, player_now)

        return self.steer(first, origin, goal, locate_motion, tolerance, steps, tracked=sprite is not None)

    def steer(self, first, origin, goal, locate_motion, tolerance, steps, *, tracked, arrived=None):
        w = first.width
        previous = origin
        delta = goal
        speed = [w * 0.24] * 2  # Updated per axis from measured world motion.
        corrected = [False, False]
        for count in range(1, steps + 1):
            axis = max(range(2), key=lambda i: abs(delta[i]))
            sign = 1 if delta[axis] > 0 else -1
            key = (("a", "d"), ("w", "s"))[axis][sign > 0]
            duration = max(0.05, min(0.38, 0.8 * abs(delta[axis]) / speed[axis]))
            self.game.action(("hold", key, f"{duration:.3f}"))
            self.sleep(0.26)
            for attempt in range(3):
                frame = self.frame()
                if frame.size != first.size:
                    raise WalkError("Display size changed while walking")
                try:
                    current = locate_motion(frame, previous)
                except WalkError as error:
                    reason = str(error)
                else:
                    if arrived is not None and arrived():
                        return f"Verified arrival after {count} movement input(s)"
                    measured_step = current.relative_to(previous)
                    along = sign * measured_step[axis]
                    across = abs(measured_step[1 - axis])
                    if along >= 2 and across <= max(5, along * 0.65):
                        break
                    reason = ("Rowan did not move as expected after removing camera motion" if tracked
                              else "Camera did not move as expected (obstacle, map edge, or changed scene)")
                if attempt < 2:
                    self.sleep(0.16)  # Recheck a delayed frame without sending another key.
            else:
                raise WalkError(f"{reason}; stopped after {count} movement input(s)")
            previous = current
            # Measure cumulative progress against the original screenshot each time.
            moved = current.relative_to(origin)
            next_delta = difference(goal, moved)
            if max(map(abs, next_delta)) <= tolerance:
                return (f"Reached within {tolerance}px of the destination in {count} movement input(s) "
                        f"(moved dx={moved[0]}, dy={moved[1]}; remaining dx={next_delta[0]}, dy={next_delta[1]})")
            measured = max(w * 0.07, min(w * 0.8, along / duration))
            crossed = sign * next_delta[axis] < -tolerance
            if crossed:
                if corrected[axis]:
                    raise WalkError("Repeatedly overshot the destination; stopped")
                corrected[axis] = True
                speed[axis] = max(speed[axis], measured)
            else:
                if sum(map(abs, next_delta)) >= sum(map(abs, delta)):
                    raise WalkError("Not getting closer to the destination; stopped")
                speed[axis] = (speed[axis] + measured) / 2
            delta = next_delta
        raise WalkError(f"Travel limit reached; destination still at screen offset {delta}")
