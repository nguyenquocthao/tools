# SPDX-License-Identifier: AGPL-3.0-only
"""Load, crop, save, and compare native-resolution screenshots."""

from dataclasses import dataclass
from pathlib import Path

from ..checks import RouteError, natural, sequence


def image_rgb(path):
    from PIL import Image

    with Image.open(path) as source:
        return source.convert("RGB")


def distinct(image):
    return min(image.size) >= 8 and any(lo != hi for lo, hi in image.getextrema())


def crop_frame(frame, rect):
    x, y, w, h = rect
    if not (0 <= x < x + w <= frame.width and 0 <= y < y + h <= frame.height):
        raise RouteError("crop is outside the screenshot")
    return frame.crop((x, y, x + w, y + h))


def write_png(image, path):
    """Save a new PNG; an existing file is never overwritten."""
    with path.expanduser().open("xb") as output:
        image.save(output, "PNG")


def shows(frame, guards):
    return all(guard.matches(frame) for guard in guards)


def check_size(frame, size):
    if frame.size != size:
        raise RouteError(f"Display is {frame.size}, not the calibrated {size}")
    return frame


def profile_size(raw):
    w, h = sequence(raw["size"], 2, "size")
    return natural(w, "width", 1, 4096), natural(h, "height", 1, 4096)


@dataclass(frozen=True)
class Guard:
    """A calibrated crop that must still be on screen at the same position."""

    x: int
    y: int
    image: object

    def matches(self, frame):
        from PIL import ImageChops

        w, h = self.image.size
        area = frame.crop((self.x, self.y, self.x + w, self.y + h))
        diff = ImageChops.difference(area, self.image)
        r, g, b = diff.split()
        strongest = ImageChops.lighter(ImageChops.lighter(r, g), b)
        # Most pixels must still match, even if the game has slight render variation.
        return sum(strongest.histogram()[19:]) <= w * h * 0.025

    def covers(self, point):
        x, y = point
        return self.x <= x < self.x + self.image.width and self.y <= y < self.y + self.image.height


def load_mark(folder, ref, size, label):
    """Load an [x, y, "crop.png"] profile entry stored beside the profile."""
    x, y, filename = sequence(ref, 3, label)
    if not isinstance(filename, str) or Path(filename).name != filename or not filename.endswith(".png"):
        raise RouteError("mark crops must be PNG files beside the profile")
    image = image_rgb(folder / filename)
    if not distinct(image):
        raise RouteError(f"{label} needs a distinctive crop of at least 8x8 pixels")
    return Guard(natural(x, f"{label} x", 0, size[0] - image.width),
                 natural(y, f"{label} y", 0, size[1] - image.height), image)
