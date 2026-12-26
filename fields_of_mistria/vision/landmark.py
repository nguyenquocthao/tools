# SPDX-License-Identifier: AGPL-3.0-only
"""Track a small distinctive patch between screenshots by normalized correlation."""

from ..checks import WalkError


def difference(point, origin):
    return point[0] - origin[0], point[1] - origin[1]


def search_radius(width, patch):
    """How far a landmark could plausibly move between two checks."""
    return max(64, round(width * 0.13), patch * 2)


def marker_near_feet(marker, feet, height):
    return max(map(abs, difference(marker, feet))) <= max(24, round(height * 0.09))


class SearchArea:
    """One screenshot region, prepared once for every landmark of the same size."""

    def __init__(self, frame, near, radius, size):
        import numpy as np

        self.left = size // 2
        right = size - self.left
        x, y = near
        self.x, self.y = max(0, x - radius - self.left), max(0, y - radius - self.left)
        pixels = gray(frame.crop((self.x, self.y, min(frame.width, x + radius + right), min(frame.height, y + radius + right))))
        if min(pixels.shape) < size:
            raise WalkError("Landmark left the searchable area")

        def sums(values):
            table = np.pad(values.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
            return table[size:, size:] - table[size:, :-size] - table[:-size, size:] + table[:-size, :-size]

        self.variance = sums(pixels ** 2) - sums(pixels) ** 2 / (size * size)
        self.shape = tuple(1 << (length - 1).bit_length() for length in pixels.shape)
        self.spectrum = np.fft.rfft2(pixels, s=self.shape, axes=(0, 1))


def gray(image):
    import numpy as np

    return np.asarray(image.convert("L"), dtype=np.float64)


class Landmark:
    def __init__(self, frame, center, size):
        self.size = size
        left = size // 2
        x, y = center[0] - left, center[1] - left
        if x < 0 or y < 0 or x + size > frame.width or y + size > frame.height:
            raise WalkError("Landmark crop is off screen; pick a point farther from the edge")
        patch = gray(frame.crop((x, y, x + size, y + size)))
        if patch.std() < 7:
            raise WalkError("Landmark has too little detail; use --landmark on a distinctive nearby feature")
        self.template = patch - patch.mean()
        self.energy = float((self.template ** 2).sum())
        self.spectra = {}

    @classmethod
    def pinned(cls, frame, center, size, radius, error):
        """Select a landmark only if it is the one match at its own position."""
        landmark = cls(frame, center, size)
        if landmark.locate(frame, center, radius) != center:
            raise WalkError(error)
        return landmark

    def locate(self, frame, near, radius):
        """Find a distinct match in the area this landmark could plausibly move into."""
        return self.find(SearchArea(frame, near, radius, self.size))

    def find(self, area):
        import numpy as np

        if area.shape not in self.spectra:
            self.spectra[area.shape] = np.fft.rfft2(self.template, s=area.shape, axes=(0, 1)).conj()
        scores = np.fft.irfft2(area.spectrum * self.spectra[area.shape], s=area.shape, axes=(0, 1))
        # Only the valid top-left positions are read, so wrapped matches are excluded.
        score = scores[:area.variance.shape[0], :area.variance.shape[1]]
        score /= np.sqrt(np.maximum(area.variance, 1) * self.energy)
        row, col = np.unravel_index(score.argmax(), score.shape)
        best = score[row, col]
        if best < 0.88:
            raise WalkError(f"Lost landmark (best match {best:.2f})")
        # Ignore neighboring pixels around the same peak, not other copies of the feature.
        margin = max(4, area.left // 2)
        score[max(0, row - margin):row + margin + 1, max(0, col - margin):col + margin + 1] = -1
        if best - score.max() < 0.05:
            raise WalkError("Landmark has multiple similar matches; choose a more distinctive feature")
        return int(area.x + col + area.left), int(area.y + row + area.left)
