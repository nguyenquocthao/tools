# SPDX-License-Identifier: AGPL-3.0-only
"""Locate visible Spring farm debris by matching sprites in a screenshot."""

from dataclasses import asdict, dataclass
import json
import re

from ..checks import MistriaError
from ..steam import open_assets, read_sprite
from .frames import write_png

SPRITES = {
    "rock": r"farm_rock_small_t\d_c\d_spring",
    "tree": r"tree_(?:oak|pine)_spring_\d_main_stage[3-5]",
    "branch": r"farm_branch_t\d_c\d_spring",
    "stump": r"tree_(?:oak|pine)_stump_spring",
    "grass": r"farm_grass_(?:small|medium|big(?:_flower\d*)?)_c\d_spring_step",
    "weed": r"weed_small_spring_\d",
}
TOOLS = dict(zip(SPRITES, ("pickaxe", "axe", "axe", "axe", "sword", "sword")))
PATTERN = re.compile(r"spr_(?:" + "|".join(f"(?P<{k}>{v})" for k, v in SPRITES.items()) + r")\.png")
COLORS = {"pickaxe": "#73d5ff", "axe": "#ffb15e", "sword": "#e8f77d"}


@dataclass(frozen=True)
class Target:
    kind: str
    tool: str
    x: int
    y: int


def sprite_samples(rgba):
    """Select spatial samples across each opaque color, ignoring black outlines."""
    import numpy as np

    rgb = rgba[:, :, :3]
    mask = (rgba[:, :, 3] == 255) & (rgb.max(axis=2) > 35)
    coords = np.argwhere(mask)
    _, inverse, counts = np.unique(rgb[mask], axis=0, return_inverse=True, return_counts=True)
    groups = [np.flatnonzero(inverse == i) for i in np.argsort(-counts) if counts[i] >= 2]
    if len(groups) < 2:
        return None
    anchors = [coords[g[len(g) // 2]] for g in groups]
    fractions = (0, .10, .25, .38, .55, .62, .75, .9, .98)
    samples = [coords[g[round((len(g) - 1) * f)]] for f in fractions for g in groups]
    y, x = np.unique(samples + anchors, axis=0).T
    ay, ax = np.array(anchors).T
    # The point near the opaque base is more useful than the image's top-left.
    bottom = int(coords[:, 0].max())
    foot_x = int(np.median(coords[coords[:, 0] >= bottom - 2, 1]))
    return y, x, rgb[y, x], ay, ax, rgb[ay, ax], foot_x, bottom


def load_templates(path, tool):
    try:
        import tomllib
    except ImportError:
        raise MistriaError("scan-targets requires Python 3.11 or newer") from None

    assets = open_assets(path)
    members = [(member, match.lastgroup) for member in assets.namelist()
               if member.startswith("animations/") and (match := PATTERN.fullmatch(member.rpartition("/")[2]))]
    templates = []
    for member, kind in sorted(members):
        if tool and tool != TOOLS[kind]:
            continue
        metadata = tomllib.loads(assets.read(member[:-4] + ".meta.toml").decode("utf-8-sig"))
        props = metadata["asset_properties"]
        w, h = props["frame_size"]
        sheet = read_sprite(assets, member)
        for i in range(props.get("frame_len", 1)):
            frame = sheet[:h, w * i:w * (i + 1)]
            if frame.shape[:2] == (h, w) and (samples := sprite_samples(frame)) is not None:
                templates.append((kind, samples))
    if not templates:
        raise MistriaError("no supported Spring farm sprites found in the game archive")
    return templates


def near_color(pixels, color, limit):
    """Compare one channel at a time, several times faster than .all() over the last axis."""
    import numpy as np

    result = True
    for channel in range(3):
        result &= np.abs(pixels[..., channel] - color[..., channel]) <= limit
    return result


def sampled_grid(rgb, scale, x, y):
    """Take one screen pixel per game pixel, as signed values ready to subtract."""
    return rgb[y::scale, x::scale].astype("int16")


def matches(frame, samples, anchor_cache):
    """Yield (score, x, y) wherever a sprite's color samples agree with the frame.

    Positions are flat pixel indexes, because take() reads them about ten times
    faster than separate row and column indexes.
    """
    import numpy as np

    y, x, expected, ay, ax, anchors, foot_x, foot_y = samples
    height, width = frame.shape[:2]
    pixels = frame.reshape(-1, 3)
    key = tuple(anchors[0])
    if key not in anchor_cache:
        found = np.flatnonzero(near_color(frame, anchors[0], 40))
        anchor_cache[key] = found, *np.divmod(found, width)
    found, rows, cols = anchor_cache[key]
    rows, cols = rows - ay[0], cols - ax[0]
    found = found[(rows + y.min() >= 0) & (rows + y.max() < height) & (cols + x.min() >= 0) & (cols + x.max() < width)]
    shift = pixels.take(found, axis=0) - anchors[0]
    first, *others = ay * width + ax
    # One of the other anchors may be hidden, unless there is only one. Drop a
    # position as soon as it misses more, so later anchors check few candidates.
    allowed = min(1, len(ay) - 2)
    misses = np.zeros(len(found), dtype=int)
    for offset, color in zip(others, anchors[1:]):
        misses += ~near_color(pixels.take(found - first + offset, axis=0), color + shift, 17)
        keep = misses <= allowed
        found, shift, misses = found[keep], shift[keep], misses[keep]
    offsets = y * width + x - first
    for start in range(0, len(found), 1024):
        batch = found[start:start + 1024]
        # Remove a shared RGB shift to allow the mild lighting tints seen in daylight.
        changes = pixels.take(batch[:, None] + offsets, axis=0) - expected
        tint = np.median(changes, axis=1)
        error = np.abs(changes - tint[:, None, :]).max(axis=2)
        score = (error <= 11).mean(axis=1)
        keep = (score >= .89) & (np.abs(tint) <= 40).all(axis=1)
        rows, cols = np.divmod(batch[keep], width)
        yield from zip(score[keep], cols - ax[0] + foot_x, rows - ay[0] + foot_y)


def scan_frame(frame, templates, *, scale=3):
    """Return candidate positions from a native-resolution screenshot, not a save."""
    import numpy as np

    if not 1 <= scale <= 8:
        raise MistriaError("--scale must be an integer from 1 to 8")
    phase = scale // 2
    pixels = sampled_grid(np.asarray(frame.convert("RGB")), scale, phase, phase)
    anchor_cache = {}
    hits = [(score, Target(kind, TOOLS[kind], int(x) * scale + phase, int(y) * scale + phase))
            for kind, template in templates for score, x, y in matches(pixels, template, anchor_cache)]
    targets = []
    for _, target in sorted(hits, key=lambda hit: -hit[0]):
        if not any(old.kind == target.kind and abs(old.x - target.x) <= 2 * scale
                   and abs(old.y - target.y) <= 2 * scale for old in targets):
            targets.append(target)
    return sorted(targets, key=lambda target: (target.tool, target.y, target.x, target.kind))


def detect_targets(frame, *, archive=None, scale=3, tool=None):
    return scan_frame(frame, load_templates(archive, tool), scale=scale)


def write_overlay(frame, targets, overlay, *, numbered=False):
    from PIL import ImageDraw

    marked = frame.convert("RGB").copy()
    draw = ImageDraw.Draw(marked)
    for i, target in enumerate(targets, 1):
        x, y = target.x, target.y
        color = COLORS[target.tool]
        draw.ellipse((x - 5, y - 5, x + 5, y + 5), outline=color, width=2)
        if numbered:
            draw.text((x + 7, y - 10), str(i), fill=color, stroke_width=1, stroke_fill="black")
    write_png(marked, overlay)


def report(frame, *, archive=None, scale=3, tool=None, overlay=None, as_json=False):
    targets = detect_targets(frame, archive=archive, scale=scale, tool=tool)
    if overlay is not None:
        write_overlay(frame, targets, overlay)
    if as_json:
        return json.dumps([asdict(target) for target in targets], indent=2)
    header = f"{frame.width}x{frame.height}: {len(targets)} candidates (screen pixels; no input)"
    return "\n".join([header, *(f"{p.tool:7} {p.kind:6} {p.x},{p.y}" for p in targets)])
