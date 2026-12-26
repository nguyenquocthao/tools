# SPDX-License-Identifier: AGPL-3.0-only
"""Read the day, health, stamina, tesserae, and essence from the native 1280×800 English HUD."""

from ..checks import RouteError
from ..steam import open_assets, read_sprite
from .clock import SIZE

FONTS = "animations/UI NEW/Fonts"
SEASONS = ("spring", "summer", "fall", "winter")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DAYS = 28
CALENDAR = (1197, 12)

# Numbers end at the same place, just before their icon, and grow to the left.
NUMBER_END = 1230
TESSERAE_TOP, ESSENCE_TOP = 129, 159
NUMBER_SIZE = (8, 10)  # of one character in the font sheet
CHARACTERS = {**{str(digit): (digit, 7) for digit in range(10)}, "1": (1, 5), ",": (10, 3)}  # sheet index, width

# The bars are in game pixels, 3 screen pixels each. One column stands for two points.
# Health is hidden while it is full, except in the mines, and stamina moves up into its place.
BAR_LEFT, METER_LEFT, LONGEST = 16, 19, 150
HEALTH_TOP, STAMINA_TOP, STAMINA_TOP_ALONE = 5, 20, 7
HEALTH_COLORS = ((167, 56, 54), (239, 81, 62))
STAMINA_COLORS = ((36, 144, 62), (55, 189, 47))


def bar(frame, top, colors):
    """Return (points, most points) of the bar at this height, or None if it isn't there."""
    import numpy as np

    # Between its rounded corners, the frame is one black and two white columns, then the reverse.
    left, right = BAR_LEFT * 3, (METER_LEFT + LONGEST + 3) * 3
    pixels = np.asarray(frame.crop((left, (top + 3) * 3, right, (top + 10) * 3)).convert("RGB")).astype(int)[1::3, 1::3]
    white, black = (pixels >= 250).all(axis=(0, 2)), (pixels <= 5).all(axis=(0, 2))
    start = METER_LEFT - BAR_LEFT
    ends = np.flatnonzero(white[start:-2] & white[start + 1:-1] & black[start + 2:])
    if not (black[0] and white[1] and white[2] and len(ends)):
        return None
    meter = pixels[:, start:start + ends[0]]
    lit = np.any([(np.abs(meter - color).max(axis=2) <= 8).any(axis=0) for color in colors], axis=0).nonzero()[0]
    return (2 * (int(lit[-1]) + 1) if len(lit) else 0), 2 * int(ends[0])


def vitals(frame):
    """Return the health and stamina bars. Health is "full" when the game hides its bar for that."""
    if stamina := bar(frame, STAMINA_TOP_ALONE, STAMINA_COLORS):
        return "full", stamina
    return bar(frame, HEALTH_TOP, HEALTH_COLORS), bar(frame, STAMINA_TOP, STAMINA_COLORS)


class StatusReader:
    """Match the HUD's calendar and numbers against the installed game's own pictures."""

    def __init__(self, archive=None):
        import numpy as np

        assets = open_assets(archive)
        try:
            self.calendars = [
                read_sprite(assets, f"{FONTS}/Baked Text Assets/spr_ui_hud_calendar_baked_text_eng_{season}.png")
                for season in SEASONS]
            font = read_sprite(assets, f"{FONTS}/spr_ui_hud_font_currency.png")
        except KeyError as exc:
            raise RouteError("installed archive does not contain the supported HUD") from exc
        if any(sheet.shape[1] % DAYS for sheet in self.calendars) or font.shape[0] != NUMBER_SIZE[1]:
            raise RouteError("unsupported HUD sprite sheet")
        self.characters = []
        for text, (index, width) in CHARACTERS.items():
            sprite = font[:, index * NUMBER_SIZE[0]:][:, :width]
            opaque = sprite[:, :, 3] == 255
            self.characters.append((text, width, opaque & (sprite[:, :, :3] == 255).all(axis=2),
                                    opaque & (sprite[:, :, :3] == 0).all(axis=2)))
        self.characters.sort(key=lambda character: -character[1])
        self.np = np

    def day(self, frame):
        """Return (season, day of the month), or None unless the calendar shows exactly one day."""
        np, found = self.np, []
        for season, sheet in zip(SEASONS, self.calendars):
            height, width = sheet.shape[0], sheet.shape[1] // DAYS
            x, y = CALENDAR
            shown = np.asarray(frame.crop((x, y, x + width * 3, y + height * 3)).convert("RGB")).astype(int)[1::3, 1::3]
            for index, page in enumerate(np.split(sheet, DAYS, axis=1)):
                different = (np.abs(shown - page[:, :, :3]).max(axis=2) > 12) & (page[:, :, 3] == 255)
                if not different.any():
                    found.append((season, index + 1))
        return found[0] if len(found) == 1 else None

    def number(self, frame, top):
        """Return the number that ends beside its icon, or None if there is none."""
        np, digits, end = self.np, "", NUMBER_END
        while True:
            for text, width, lit, ink in self.characters:
                area = (end - width * 3, top, end, top + NUMBER_SIZE[1] * 3)
                pixels = np.asarray(frame.crop(area).convert("RGB")).astype(int)[1::3, 1::3]
                lowest, highest = pixels.min(axis=2), pixels.max(axis=2)
                if np.array_equal((lowest >= 228) & (highest - lowest <= 14), lit) and (highest[ink] <= 32).all():
                    digits, end = text + digits, area[0]
                    break
            else:
                break
        # Left of a whole number is plain background. Anything else is a part that could not be read.
        beside = np.asarray(frame.crop((end - 3, top + 3, end, top + 24)).convert("RGB")).astype(int)[1::3, 1]
        whole = digits.strip(",") and beside.min() > 32 and (beside.max(axis=0) - beside.min(axis=0)).max() <= 8
        return int(digits.replace(",", "")) if whole else None

    def tesserae(self, frame):
        return self.number(frame, TESSERAE_TOP)

    def essence(self, frame):
        return self.number(frame, ESSENCE_TOP)


def day_label(day):
    season, number = day
    return f"{season.capitalize()} {number}, {WEEKDAYS[(number - 1) % 7]}"
