# SPDX-License-Identifier: AGPL-3.0-only
"""Steer toward a point by measuring how a landmark shifts on screen."""

import time


class WalkError(ValueError):
    pass


class Landmark:
    def __init__(self, frame, center, size):
        import numpy as np

        self.np = np
        self.left = size // 2
        self.right = size - self.left
        box = self.box(center)
        if box[0] < 0 or box[1] < 0 or box[2] > frame.width or box[3] > frame.height:
            raise WalkError("Landmark crop is off screen; pick a point farther from the edge")
        patch = self.gray(frame.crop(box))
        if patch.std() < 7:
            raise WalkError("Landmark has too little detail; use --landmark on a distinctive nearby feature")
        self.template = patch - patch.mean()
        self.energy = float((self.template ** 2).sum())

    def box(self, center):
        x, y = center
        return x - self.left, y - self.left, x + self.right, y + self.right

    def gray(self, image):
        return self.np.asarray(image.convert("L"), dtype=self.np.float64)

    def locate(self, frame, near, radius):
        """Find a distinct match in the area this landmark could plausibly move into."""
        np = self.np
        x, y = near
        l, t = max(0, x - radius - self.left), max(0, y - radius - self.left)
        r, b = min(frame.width, x + radius + self.right), min(frame.height, y + radius + self.right)
        pixels = self.gray(frame.crop((l, t, r, b)))
        h, w = self.template.shape
        if pixels.shape[0] < h or pixels.shape[1] < w:
            raise WalkError("Landmark left the searchable area")

        def sums(values):
            table = np.pad(values.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
            return table[h:, w:] - table[h:, :-w] - table[:-h, w:] + table[:-h, :-w]

        total = sums(pixels)
        variance = sums(pixels ** 2) - total ** 2 / (h * w)
        # Only the valid top-left positions are read, so wrapped matches are excluded.
        shape = tuple(1 << (length - 1).bit_length() for length in pixels.shape)
        axes = (0, 1)
        screen_fft = np.fft.rfft2(pixels, s=shape, axes=axes)
        patch_fft = np.fft.rfft2(self.template, s=shape, axes=axes)
        scores = np.fft.irfft2(screen_fft * patch_fft.conj(), s=shape, axes=axes)
        score = scores[:variance.shape[0], :variance.shape[1]]
        score /= np.sqrt(np.maximum(variance, 1) * self.energy)
        row, col = np.unravel_index(score.argmax(), score.shape)
        best = score[row, col]
        if best < 0.88:
            raise WalkError(f"Lost landmark (best match {best:.2f})")
        # Ignore neighboring pixels around the same peak, not other copies of the feature.
        margin = max(4, self.left // 2)
        score[max(0, row - margin):row + margin + 1, max(0, col - margin):col + margin + 1] = -1
        if best - score.max() < 0.05:
            raise WalkError("Landmark has multiple similar matches; choose a more distinctive feature")
        return int(l + col + self.left), int(t + row + self.left)


class Walker:
    def __init__(self, game, *, sleep=time.sleep):
        self.game = game
        self.sleep = sleep
        self.last_frame = None

    def frame(self):
        self.last_frame = self.game.frame()
        return self.last_frame

    def walk(self, target, *, player=None, feature=None, patch=40, tolerance=16, steps=30, execute=False):
        first = self.frame()
        w, h = first.size
        anchor = player if player is not None else (w // 2, h // 2)
        points = [("target", target), ("player", anchor)]
        if feature is not None:
            points.append(("landmark", feature))
        for label, (x, y) in points:
            if not (0 <= x < w and 0 <= y < h):
                raise WalkError(f"{label} coordinate {(x, y)} is outside the {w}x{h} screenshot")

        delta = tuple(a - b for a, b in zip(target, anchor))
        if max(map(abs, delta)) <= tolerance:
            return f"Already within {tolerance}px of {target}; no movement"
        radius = max(64, round(w * 0.13), patch * 2)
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
                tracker = Landmark(first, position, patch)
                if tracker.locate(first, position, radius) != position:
                    raise WalkError("Could not confirm the selected landmark in the starting frame")
            except WalkError:
                if feature is not None:
                    raise
            else:
                break
        else:
            raise WalkError("No distinctive landmark near the target; use --landmark to select one")
        feature = position
        offset = tuple(a - b for a, b in zip(target, feature))
        if not execute:
            return f"Tracking {feature} toward {target} from {anchor} (dry run; no input)"

        speed = [w * 0.17] * 2  # Initial estimate, then measured per direction from camera motion.
        for count in range(1, steps + 1):
            axis = max(range(2), key=lambda i: abs(delta[i]))
            sign = 1 if delta[axis] > 0 else -1
            key = (("a", "d"), ("w", "s"))[axis][sign > 0]
            duration = max(0.06, min(0.38, 0.8 * abs(delta[axis]) / speed[axis]))
            self.game.action(("hold", key, f"{duration:.3f}"))
            self.sleep(0.26)
            for _ in range(3):
                frame = self.frame()
                if frame.size != first.size:
                    raise WalkError("Display size changed while walking")
                try:
                    moved = tracker.locate(frame, position, radius)
                except WalkError as error:
                    reason = str(error)
                else:
                    along = sign * (position[axis] - moved[axis])
                    across = abs(position[1 - axis] - moved[1 - axis])
                    if along >= 2 and across <= max(5, along * 0.65):
                        break
                    reason = "Camera did not move as expected (obstacle, map edge, or changed scene)"
                self.sleep(0.16)  # Recheck a delayed camera update without sending another key.
            else:
                raise WalkError(f"{reason}; stopped after {count} movement input(s)")
            position = moved
            next_delta = tuple(p + o - a for p, o, a in zip(position, offset, anchor))
            if max(map(abs, next_delta)) <= tolerance:
                return f"Reached within {tolerance}px of the destination in {count} movement input(s)"
            if sum(map(abs, next_delta)) >= sum(map(abs, delta)):
                raise WalkError("Not getting closer to the destination; stopped")
            delta = next_delta
            speed[axis] = max(w * 0.07, min(w * 0.8, (speed[axis] + along / duration) / 2))
        raise WalkError(f"Travel limit reached; destination still at screen offset {delta}")
