# SPDX-License-Identifier: AGPL-3.0-only
"""Read a drawn HUD: the calendar, the numbers, and the health and stamina bars."""

from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

from ..play.where import status
from ..vision import status as hud

try:
    import numpy as np
    from PIL import Image
except ImportError:
    np = None

CREAM = (251, 230, 220)


def sheets(_, member):
    """Stand-ins for the game's pictures: every day and every character looks different."""
    if "calendar" in member:
        season = next(i for i, name in enumerate(hud.SEASONS) if name in member)
        sheet = np.full((34, 25 * hud.DAYS, 4), 255, dtype=np.int16)
        for index in range(hud.DAYS):
            sheet[5:20, 25 * index + 4:25 * index + 20, :3] = (60 * season, 36 * (index % 7), 60 * (index // 7))
        return sheet
    font = np.zeros((10, 8 * 19, 4), dtype=np.int16)
    for index, width in hud.CHARACTERS.values():
        cell = font[1:8, 8 * index:8 * index + width]
        cell[:, :, 3] = 255  # black, with the index in white dots
        for bit in range(4):
            if (index + 1) >> bit & 1:
                cell[1 + bit, 1, :3] = 255
    return font


def paste(frame, sprite, x, y):
    big = sprite.astype(np.uint8).repeat(3, axis=0).repeat(3, axis=1)
    frame.paste(Image.fromarray(big[:, :, :3]), (x, y), Image.fromarray(big[:, :, 3]))


def draw_number(frame, text, top):
    font, x = sheets(None, "font"), hud.NUMBER_END
    frame.paste(CREAM, (x - 200, top - 3, x, top + 30))
    for character in reversed(text):
        index, width = hud.CHARACTERS[character]
        x -= width * 3
        paste(frame, font[:, 8 * index:8 * index + width], x, top)


def draw_bar(frame, top, points, most, color):
    """A bar as the game draws it: one column for two points, inside a white frame."""
    def box(fill, left, first, right, last):
        frame.paste(fill, (left * 3, first * 3, right * 3, last * 3))

    columns, filled = most // 2, points // 2
    box((0, 0, 0), 16, top, 16 + columns + 6, top + 13)
    box((255, 255, 255), 17, top + 1, 16 + columns + 5, top + 12)
    for left in (17, 16 + columns + 4):  # Rounded corners tell a bar from one a little higher or lower.
        box((197, 190, 190), left, top + 2, left + 1, top + 3)
        box((197, 190, 190), left, top + 10, left + 1, top + 11)
    box((0, 0, 0), 19, top + 2, 19 + columns, top + 11)
    if filled:
        box(color, 19, top + 2, 19 + filled, top + 11)


@skipIf(np is None, "needs NumPy and Pillow")
class StatusTests(TestCase):
    def setUp(self):
        self.frame = Image.new("RGB", hud.SIZE, (72, 173, 134))
        with patch.object(hud, "open_assets"), patch.object(hud, "read_sprite", sheets):
            self.reader = hud.StatusReader()

    def test_reads_the_season_and_day(self):
        self.assertIsNone(self.reader.day(self.frame))
        for season, day, label in (("spring", 7, "Spring 7, Sunday"), ("fall", 1, "Fall 1, Monday"),
                                   ("winter", 27, "Winter 27, Saturday")):
            with self.subTest(label=label):
                sheet = sheets(None, f"calendar {season}")
                paste(self.frame, sheet[:, 25 * (day - 1):25 * day], *hud.CALENDAR)
                self.assertEqual(self.reader.day(self.frame), (season, day))
                self.assertEqual(hud.day_label((season, day)), label)

    def test_reads_whole_numbers_only(self):
        self.assertIsNone(self.reader.tesserae(self.frame))
        for text in ("0", "10", "170", "12,345", "1,111,111"):
            with self.subTest(text=text):
                draw_number(self.frame, text, hud.TESSERAE_TOP)
                self.assertEqual(self.reader.tesserae(self.frame), int(text.replace(",", "")))
        self.assertIsNone(self.reader.essence(self.frame))
        draw_number(self.frame, "170", hud.ESSENCE_TOP)
        self.frame.paste((90, 0, 0), (1170, 160, 1185, 175))  # Something covers the first digit.
        self.assertIsNone(self.reader.essence(self.frame))

    def test_reads_bars_and_knows_a_hidden_health_bar_is_full(self):
        red, green = hud.HEALTH_COLORS[1], hud.STAMINA_COLORS[1]
        self.assertEqual(hud.vitals(self.frame), (None, None))
        blank = self.frame.copy()
        for points, shown in ((100, 100), (75, 74), (2, 2), (0, 0)):
            with self.subTest(points=points):
                self.frame = blank.copy()
                draw_bar(self.frame, hud.STAMINA_TOP_ALONE, points, 100, green)
                self.assertEqual(hud.vitals(self.frame), ("full", (shown, 100)))
                self.frame = blank.copy()
                draw_bar(self.frame, hud.HEALTH_TOP, points, 100, red)
                draw_bar(self.frame, hud.STAMINA_TOP, 40, 130, green)
                self.assertEqual(hud.vitals(self.frame), ((shown, 100), (40, 130)))

    def test_status_says_what_the_hud_does_not_show(self):
        clock = Mock()
        clock.read.return_value = None
        text = status("inn", self.frame, clock=clock, reader=self.reader)
        self.assertEqual(text.splitlines()[0], "location: inn")
        self.assertEqual(text.count("not shown"), 6)
        clock.read.return_value = 24 * 60 + 30
        draw_bar(self.frame, hud.HEALTH_TOP, 0, 100, hud.HEALTH_COLORS[1])
        draw_number(self.frame, "0", hud.ESSENCE_TOP)
        lines = status("inn", self.frame, clock=clock, reader=self.reader).splitlines()
        self.assertEqual([lines[2], lines[3], lines[6]], ["time:     00:30", "health:   0/100", "essence:  0"])
