# SPDX-License-Identifier: AGPL-3.0-only
"""Read the native 1280×800 HUD around the clock: prompts, tools, and the new-item card."""

from ..checks import natural

SLOT_BORDER = (251, 220, 160)
CARD_AREA = (330, 60, 434, 345)
CARD_CREAM = (250, 219, 160)


def close_to(image, color, limit):
    import numpy as np

    return np.abs(np.asarray(image).astype(int) - color).max(axis=2) <= limit


def white_text(image):
    import numpy as np

    pixels = np.asarray(image).astype(int)
    lowest, highest = pixels.min(axis=2), pixels.max(axis=2)
    return (lowest >= 228) & (highest - lowest <= 14)


def prompt_shown(frame, mark):
    """Match a prompt's white letters. The farm shows through the panel behind them."""
    wanted = white_text(mark.image)
    width, height = mark.image.size
    shown = white_text(frame.crop((mark.x, mark.y, mark.x + width, mark.y + height)))
    return int((wanted ^ shown).sum()) <= wanted.sum() * 0.05


def tool_selected(frame, slot):
    left = 312 + 66 * (natural(slot, "tool slot", 1, 9) - 1)
    return bool(close_to(frame.crop((left, 720, left + 1, 721)), SLOT_BORDER, 8).all())


def new_item_card(frame, close_key):
    """The "New!" card stops play until Escape. Its text moves, so count its background."""
    return close_key.matches(frame) and int(close_to(frame.crop(CARD_AREA), CARD_CREAM, 6).sum()) > 2000
