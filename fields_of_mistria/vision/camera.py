# SPDX-License-Identifier: AGPL-3.0-only
"""Measure how far the camera moved between two native 1280×800 frames, in game pixels."""

from ..checks import RouteError

SCALE = 3
SIZE = (1280, 800)
# Screen areas that don't move with the world: bars, calendar, prompt, toolbar, and Rowan.
FIXED = ((0, 0, 225, 105), (945, 0, 1280, 200), (0, 715, 290, 800), (285, 705, 1000, 800),
         (1130, 725, 1280, 800), (590, 310, 690, 410))
AGREEMENT = 0.45
# Wrong places score up to 0.13 in relit_agreement, and a storm at a known place about 0.4.
RELIT_AGREEMENT = 0.3
OUTLINE = 12


def game_pixels(frame):
    """One gray sample per game pixel, and which samples show the world."""
    import numpy as np

    if frame.size != SIZE:
        raise RouteError(f"Camera tracking needs a {SIZE[0]}x{SIZE[1]} frame, not {frame.size}")
    gray = np.asarray(frame.convert("L"))[SCALE // 2::SCALE, SCALE // 2::SCALE].astype("float32")
    world = np.ones(gray.shape, dtype=bool)
    for left, top, right, bottom in FIXED:
        world[top // SCALE:-(-bottom // SCALE), left // SCALE:-(-right // SCALE)] = False
    return gray, world


def edges(gray, world):
    """Outlines survive a change of daylight better than brightness does."""
    import numpy as np

    result = np.zeros_like(gray)
    result[:, 1:] = gray[:, 1:] - gray[:, :-1]
    return np.where(world, result, 0)


def overlap(before, after, dx, dy):
    """The outlines both frames show after moving by dx, dy, and where both show the world."""
    (a, seen_a), (b, seen_b) = before, after
    height, width = a.shape
    rows, cols = height - abs(dy), width - abs(dx)
    if rows < height // 3 or cols < width // 3:
        return None
    old = slice(max(dy, 0), max(dy, 0) + rows), slice(max(dx, 0), max(dx, 0) + cols)
    new = slice(max(-dy, 0), max(-dy, 0) + rows), slice(max(-dx, 0), max(-dx, 0) + cols)
    return edges(a, seen_a)[old], edges(b, seen_b)[new], seen_a[old] & seen_b[new]


def agreement(before, after, dx, dy):
    """The share of outlined pixels that line up again after moving by dx, dy."""
    import numpy as np

    shared = overlap(before, after, dx, dy)
    if shared is None:
        return 0.0
    first, second, seen = shared
    use = seen & ((np.abs(first) > OUTLINE) | (np.abs(second) > OUTLINE))
    if use.sum() < 400:
        return 0.0
    return float((np.abs(first - second)[use] <= 10).mean())


def relit_agreement(before, after, dx, dy):
    """Like agreement, after undoing the weaker contrast of a storm or the evening."""
    import numpy as np

    shared = overlap(before, after, dx, dy)
    if shared is None:
        return 0.0
    first, second, seen = shared
    outlined = seen & (np.abs(first) > OUTLINE)
    if outlined.sum() < 400:
        return 0.0
    contrast = float((first[outlined] * second[outlined]).sum() / (first[outlined] ** 2).sum())
    if not 0.2 <= contrast <= 1.5:
        return 0.0
    second = second / contrast
    use = outlined | (seen & (np.abs(second) > OUTLINE))
    return float((np.abs(first - second)[use] <= np.maximum(10, 0.35 * np.abs(first[use]))).mean())


def place_shift(saved, view):
    """How far the camera is from a place's saved view, in any light, or None elsewhere."""
    for score, enough in ((agreement, AGREEMENT), (relit_agreement, RELIT_AGREEMENT)):
        shift, found = camera_shift(saved, view, score)
        if found >= enough:
            return shift
    return None


def camera_shift(before, after, agreement=agreement):
    """Return ((dx, dy), agreement): how the camera moved, by phase correlation."""
    import numpy as np

    a, b = edges(*before), edges(*after)
    spectrum = np.fft.rfft2(a) * np.conj(np.fft.rfft2(b))
    peaks = np.fft.irfft2(spectrum / np.maximum(np.abs(spectrum), 1e-3), s=a.shape)
    height, width = a.shape
    best = ((0, 0), agreement(before, after, 0, 0))
    for flat in np.argpartition(peaks.ravel(), -6)[-6:]:
        y, x = divmod(int(flat), width)
        dy, dx = y - height if y > height // 2 else y, x - width if x > width // 2 else x
        score = agreement(before, after, dx, dy)
        if score > best[1]:
            best = ((dx, dy), score)
    return best
