# SPDX-License-Identifier: AGPL-3.0-only
"""Read the native 1280×800 English 12-hour HUD clock without OCR."""

import re

from ..checks import RouteError
from ..steam import open_assets, read_sprite

# Fixed top-right HUD pixel locations, verified on daytime and midnight replays.
SIZE = (1280, 800)
LAYOUTS = (986, 995)
SHEETS = (
    ("Fonts/Baked Text Assets/spr_ui_hud_clock_hours_baked_text.png", 20, 24, 0, 82),
    ("Fonts/Baked Text Assets/spr_ui_hud_clock_minutes_baked_text.png", 20, 60, 84, 82),
    ("HUD/spr_ui_hud_font_daytime_amppm.png", 16, 2, 150, 88),
    ("HUD/spr_ui_hud_font_daytime_colon.png", 6, 1, 63, 82),
)


def day_minute(hour, minute):
    """Midnight and later are part of the current farming day until dawn."""
    return (hour + (24 if hour < 6 else 0)) * 60 + minute


def parse_cutoff(value):
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
        raise RouteError("clock cutoff must be HH:MM in 24-hour time")
    return day_minute(*map(int, value.split(":")))


def clock_label(minutes):
    hours, minute = divmod(minutes, 60)
    return f"{hours % 24:02d}:{minute:02d}"


class FarmClock:
    def __init__(self, archive=None):
        import numpy as np

        assets = open_assets(archive)
        self.glyphs = []
        for name, width, count, dx, y in SHEETS:
            try:
                pixels = read_sprite(assets, f"animations/UI NEW/{name}")
            except KeyError as exc:
                raise RouteError("installed archive does not contain the supported HUD clock") from exc
            if pixels.shape[1] != width * count:
                raise RouteError("unsupported HUD clock sprite sheet")
            masks = []
            for sprite in np.split(pixels, count, axis=1):
                opaque = sprite[:, :, 3] == 255
                masks.append((opaque & (sprite[:, :, :3] == 255).all(axis=2),
                              opaque & (sprite[:, :, :3] == 0).all(axis=2)))
            self.glyphs.append((dx, y, masks))

    def read(self, frame):
        """Return minutes since midnight, or None unless exactly one time is shown."""
        import numpy as np

        if frame.size != SIZE:
            return None
        results = []
        for origin in LAYOUTS:
            values = []
            for dx, y, masks in self.glyphs:
                height, width = masks[0][0].shape
                x = origin + dx
                pixels = np.asarray(frame.crop((x, y, x + width * 3, y + height * 3)).convert("RGB"))[::3, ::3]
                maximum, minimum = pixels.max(axis=2), pixels.min(axis=2)
                white = (minimum >= 228) & (maximum - minimum <= 14)
                black = maximum <= 32
                hits = [i for i, (lit, ink) in enumerate(masks)
                        if bool(lit.any()) and np.array_equal(white, lit) and black[ink].all()]
                if len(hits) != 1:
                    break
                values.append(hits[0])
            if len(values) == 4:
                hour, minute, pm, _ = values
                if 1 <= hour <= 12 and (hour >= 10) == (origin == LAYOUTS[1]):
                    results.append(day_minute(hour % 12 + 12 * pm, minute))
        return results[0] if len(results) == 1 else None
