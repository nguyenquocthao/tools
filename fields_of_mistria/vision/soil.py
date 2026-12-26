# SPDX-License-Identifier: AGPL-3.0-only
"""Locate visible tilled soil in a screenshot without a plot or camera reference."""

from dataclasses import dataclass

from ..checks import natural
from .camera import SCALE, game_pixels
from .frames import write_png

# Sample the lower half of the soil sprite, where crops are less likely to hide
# it. A dark center alone is not enough: lighter soil has to flank it and run
# below it. Offsets are in game pixels (a tile is 16 game pixels across).
CORE = ((-2, 3), (-1, 3), (0, 3), (1, 3), (2, 3),
        (-1, 2), (0, 2), (1, 2), (-1, 4), (0, 4), (1, 4))
BODY = ((-4, 2), (4, 2), (-4, 3), (4, 3), (-4, 4), (4, 4),
        (-2, 5), (0, 5), (2, 5), (-2, 6), (0, 6), (2, 6))
# Colors observed in outdoor daylight, including shadowed soil.
SOIL = {
    "dry": (((137, 90, 62), (143, 95, 65), (127, 85, 60)), ((187, 129, 81), (165, 114, 74))),
    "wet": (((88, 55, 36),), ((120, 78, 46), (161, 111, 70))),
}
OUTLINES = {"dry": "orange", "wet": "deepskyblue", "unknown": "yellow"}


@dataclass(frozen=True)
class Tile:
    center: tuple[int, int]
    state: str


def write_overlay(frame, tiles, path):
    from PIL import ImageDraw

    image = frame.copy()
    draw = ImageDraw.Draw(image)
    for tile in tiles:
        if tile.state in OUTLINES:
            x, y = tile.center
            draw.rectangle((x - 7, y - 7, x + 7, y + 7), outline=OUTLINES[tile.state], width=2)
    write_png(image, path)


def scan_frame(frame, *, tile_size=48):
    """Return one dry or wet candidate per recognized tile, in screen pixels."""
    import numpy as np

    natural(tile_size, "tile size", 16, 128)
    w, h = frame.size
    red, green, blue = np.moveaxis(np.asarray(frame.convert("RGB"), dtype=np.int16), -1, 0)

    def color_mask(colors):
        result = np.zeros((h, w), dtype=bool)
        for r, g, b in colors:
            result |= (np.abs(red - r) <= 2) & (np.abs(green - g) <= 2) & (np.abs(blue - b) <= 2)
        return result

    def pixels(units):
        return round(units * tile_size / 16)

    hits = []
    for state, (core_colors, body_colors) in SOIL.items():
        core, body = color_mask(core_colors), color_mask(body_colors)
        y, x = np.nonzero(core)
        y -= pixels(3)
        valid = (x >= pixels(4)) & (x < w - pixels(4)) & (y >= 0) & (y < h - pixels(6))
        x, y = x[valid], y[valid]

        def votes(mask, offsets):
            return sum(mask[y + pixels(dy), x + pixels(dx)].astype(np.uint8) for dx, dy in offsets)

        inside, around = votes(core, CORE), votes(body, BODY)
        matched = (inside >= 6) & (around >= 8)
        scores = 2 * inside[matched] + around[matched]
        hits.extend((score, px, py, state) for score, px, py in
                    zip(scores.tolist(), x[matched].tolist(), y[matched].tolist()))

    # Nearby pixel matches describe the same tile. Keep the strongest cluster
    # without suppressing the next tile (one tile width away).
    hits.sort(reverse=True, key=lambda hit: hit[0])
    radius_squared = (tile_size * .75) ** 2
    tiles = []
    while hits:
        score, x, y, state = hits[0]
        tied, remaining = [], []
        for hit in hits:
            value, px, py, kind = hit
            if (px - x) ** 2 + (py - y) ** 2 >= radius_squared:
                remaining.append(hit)
            elif value == score and kind == state:
                tied.append((px, py))
        center = tuple(round(sum(axis) / len(tied)) for axis in zip(*tied))
        tiles.append(Tile(center, state))
        hits = remaining
    return sorted(tiles, key=lambda tile: (tile.center[1], tile.center[0]))


def game_colors(image):
    import numpy as np

    return np.asarray(image.convert("RGB"))[SCALE // 2::SCALE, SCALE // 2::SCALE].astype(float)


def daylight(reference, frame, shift):
    """Undo the tint of the time of day, using a daylight view of the same scenery.

    Returns the frame's game pixels in the reference's colors, and which of
    them show the world.
    """
    import numpy as np

    dx, dy = shift
    colors, (_, world) = game_colors(frame), game_pixels(frame)
    height, width = world.shape
    rows, cols = height - abs(dy), width - abs(dx)
    if rows < height // 3 or cols < width // 3:
        return None
    old = slice(max(dy, 0), max(dy, 0) + rows), slice(max(dx, 0), max(dx, 0) + cols)
    new = slice(max(-dy, 0), max(-dy, 0) + rows), slice(max(-dx, 0), max(-dx, 0) + cols)
    both = game_pixels(reference)[1][old] & world[new]
    wanted, seen = game_colors(reference)[old][both], colors[new][both]
    seen = np.c_[seen, np.ones(len(seen))]
    keep = np.ones(len(seen), dtype=bool)
    # Refit without what changed, such as petals, crops, and cleared debris.
    for _ in range(6):
        tint = np.linalg.lstsq(seen[keep], wanted[keep], rcond=None)[0]
        errors = np.abs(seen @ tint - wanted).max(axis=1)
        keep = errors <= max(6, np.percentile(errors, 55))
    return np.c_[colors.reshape(-1, 3), np.ones(height * width)].dot(tint).reshape(colors.shape), world


def soil_state(view, column, row):
    """Return dry or wet for the tile centered here, or None if its soil isn't clear."""
    import numpy as np

    pixels, world = view
    area = slice(max(row - 8, 0), row + 8), slice(max(column - 8, 0), column + 8)
    tile = pixels[area][world[area]]

    def distance(state):
        colors = np.array([color for group in SOIL[state] for color in group])
        return np.abs(tile[:, None] - colors[None]).max(axis=2).min(axis=1)

    if len(tile) < 100:
        return None
    dry, wet = distance("dry"), distance("wet")
    counts = {"dry": int(((dry <= 9) & (dry < wet)).sum()), "wet": int(((wet <= 9) & (wet < dry)).sum())}
    state = max(counts, key=counts.get)
    # A tile has 256 game pixels, and its crop hides part of them.
    clear = sum(counts.values()) >= 100 and counts[state] >= 2.5 * min(counts.values())
    return state if clear else None


def report(frame, *, tile_size=48, overlay=None):
    tiles = scan_frame(frame, tile_size=tile_size)
    if overlay is not None:
        write_overlay(frame, tiles, overlay)
    dry = [tile.center for tile in tiles if tile.state == "dry"]
    header = f"{frame.width}x{frame.height}: {len(dry)} dry, {len(tiles) - len(dry)} wet (screen pixels; no input)"
    return "\n".join([header, *(f"{x},{y}" for x, y in dry)])
