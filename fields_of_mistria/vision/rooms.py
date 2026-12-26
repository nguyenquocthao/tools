# SPDX-License-Identifier: AGPL-3.0-only
"""Draw a room as the game does, and find a screenshot on it.

The ground comes from the game's layout files, and plants, debris, and furniture from a save.

Positions are game pixels from the room's top left corner, as in the farm profile.
"""

from dataclasses import dataclass
from functools import cache, cached_property
import posixpath
import re
import tomllib
import xml.etree.ElementTree as ElementTree

from ..checks import RouteError
from ..steam import open_assets, read_sprite
from .camera import SCALE, SIZE, edges

TILE = 8
PROTOTYPES = "fiddle/object_prototypes/"
# A room that can be walked through needs only its layout file here.
HOUSE = "player_home"
LAYOUTS = {
    HOUSE: "tiled/rooms/Ari's Farm/rm_farmhouse.tmx",
    "farm": "tiled/rooms/Ari's Farm/rm_farm.tmx",
    "town": "tiled/rooms/Town/rm_town.tmx",
}
SEASONS = ("spring", "summer", "fall", "winter")
VIEW = -(-SIZE[0] // SCALE), -(-SIZE[1] // SCALE)  # game pixels across and down one screenshot
CENTER = SIZE[0] // SCALE // 2, SIZE[1] // SCALE // 2
CAMERA_EDGE = 16  # the camera never shows the outermost pixels of a room
FARM_LIMITS = 1504, 1136  # the camera also stays off the farm's unopened land
# Layers that aren't drawn on an ordinary day: rules, festivals, repairs, and other seasons.
UNSEEN = re.compile(r"Fixed|Festival|Market|Wedding|Upgrade|Victorian|Timbered|Leafy|Adobe|Priority|Collision|Rules"
                    r"|Forces|Footstep|Fish|Pathfinding|Meta|Instances|Shadows|Lighting|Trellis|Hubs|Summer|Fall|Winter")
ENLARGED = re.compile(r"Level_[2-4]")  # the farmhouse's walls after an upgrade
FACING = ("east", "north", "west", "south")  # a save's cardinal_index for furniture
FLIPS = 0x1FFFFFFF  # the bits above these mirror a tile
STRONG = 40  # so that a few very bright outlines don't outvote the rest
FAINT = 0.15  # the least contrast to assume, as a share of the most crowded view's
# In 100 saved frames, the right place scored at least 2 times the next best, and a wrong one up to 1.5.
CLEAR_WINNER = 1.75
# The farmhouse's long walls look alike a step up or down: 1.4 times when right, and up to 1.12 when wrong.
INDOOR_WINNER = 1.25


@dataclass(frozen=True)
class Exit:
    """The area that leads to another room, and the way Rowan walks into it."""

    to: str
    left: int
    top: int
    width: int
    height: int
    key: str


class Room:
    margin = 0, 0  # black pixels drawn left of and above the room
    winner = CLEAR_WINNER

    def __init__(self, name, season="spring", objects=(), *, expanded=False, archive=None):
        self.name, self.season, self.objects = name, season, objects  # objects as in the save's object_list
        self.assets = open_assets(archive)
        self.path = LAYOUTS[name]
        self.root = ElementTree.fromstring(self.assets.read(self.path))
        self.columns, self.rows = int(self.root.get("width")), int(self.root.get("height"))
        width, height = self.columns * TILE, self.rows * TILE
        if name == "farm":
            width, height = width if expanded else FARM_LIMITS[0], FARM_LIMITS[1]
        # Where the middle of the screen can be: left, top, right, bottom.
        self.camera = (CENTER[0] + CAMERA_EDGE, CENTER[1] + CAMERA_EDGE,
                       width - CAMERA_EDGE - (VIEW[0] - CENTER[0]), height - CAMERA_EDGE - (VIEW[1] - CENTER[1]))
        if name == HOUSE:
            # Indoors the camera follows Rowan past the walls.
            self.camera, self.margin, self.winner = (0, 0, width, height), CENTER, INDOOR_WINNER
        self.sets = sorted((int(item.get("firstgid")), self.beside(self.path, item.get("source")))
                           for item in self.root.iter("tileset"))
        self.sheets, self.sprites = {}, {}

    @staticmethod
    def beside(path, source):
        return posixpath.normpath(posixpath.join(posixpath.dirname(path), source))

    def layer(self, item):
        return [int(value) for value in item.find("data").text.split(",")]

    def exits(self):
        result = []
        for item in self.root.iter("object"):
            if item.get("type") != "obj_roomtransition":
                continue
            details = {value.get("name"): value.get("value") for value in item.iter("property")}
            # Shop doors give no direction and open with a prompt instead.
            key = {"0": "d", "90": "w", "180": "a", "270": "s"}.get(details.get("player_direction"))
            if key and details.get("home_upgrade_key", "0") == "0":  # the others need a larger farmhouse
                result.append(Exit(details.get("destination_id", "farm"),
                                   *(int(item.get(field, 16)) for field in ("x", "y", "width", "height")), key))
        return result

    def walls(self):
        """Which tiles the layout itself blocks: walls, ledges, and water."""
        import numpy as np

        first = next(first for first, source in self.sets if source.endswith("/tile_collision_info.tsx"))
        name = "Tiles_Collision_Zero" if self.name == HOUSE else "Tiles_Collision"
        layer = next(item for item in self.root.iter("layer") if item.get("name") == name)
        tiles = np.array(self.layer(layer), dtype=np.int64).reshape(self.rows, self.columns) & FLIPS
        return tiles > first  # the first collision tile means open ground

    @cached_property
    def prototypes(self):
        """The game's description of every placeable object: its file and fields."""
        result = {}
        for member in self.assets.namelist():
            if member.startswith(PROTOTYPES) and member.endswith(".toml"):
                entries = tomllib.loads(self.assets.read(member).decode("utf-8"))
                shared = entries.get("default", {})
                for name, entry in entries.items():
                    if isinstance(entry, dict):
                        result[name] = member.rpartition("/")[2], {**shared, **entry}
        return result

    # Drawing

    def tileset(self, source):
        """A sheet cut into tiles, or the separate pictures of a collection."""
        if source not in self.sheets:
            for season in (self.season, {"fall": "autumn"}.get(self.season, self.season)):
                other = source.replace("_spring.tsx", f"_{season}.tsx")
                if other in self.assets.namelist():
                    source = other
                    break
            root = ElementTree.fromstring(self.assets.read(source))
            image = root.find("image")
            if image is None:
                found = {int(tile.get("id")): self.beside(source, tile.find("image").get("source"))
                         for tile in root.iter("tile") if tile.find("image") is not None}
            else:
                found = self.cut(self.sprite(self.beside(source, image.get("source"))), int(root.get("tilewidth")))
            self.sheets[source] = found
        return self.sheets[source]

    def sprite(self, member):
        if member not in self.sprites:
            try:
                self.sprites[member] = read_sprite(self.assets, member).astype("float32")
            except KeyError:
                self.sprites[member] = None  # The layout names some pictures that aren't shipped.
        return self.sprites[member]

    @staticmethod
    def cut(sheet, size):
        if sheet is None:
            return None
        rows, columns = sheet.shape[0] // size, sheet.shape[1] // size
        return sheet[:rows * size, :columns * size].reshape(rows, size, columns, size, 4).swapaxes(1, 2).reshape(
            -1, size, size, 4)

    def draw_tiles(self, picture, item):
        import numpy as np

        raw = np.array(self.layer(item), dtype=np.int64)
        starts = [first for first, _ in self.sets]
        owners = np.searchsorted(starts, raw & FLIPS, side="right") - 1
        for owner in np.unique(owners[raw > 0]):
            first, source = self.sets[owner]
            tiles = self.tileset(source)
            if tiles is None or isinstance(tiles, dict):
                continue
            cells = np.nonzero((raw > 0) & (owners == owner))[0]
            cells = cells[(raw[cells] & FLIPS) - first < len(tiles)]
            # Tiles can be larger than a cell, so draw together only those that can't overlap.
            step = tiles.shape[1] // TILE
            row, column = cells // self.columns, cells % self.columns
            for turn in range(step * step):
                some = (row % step == turn // step) & (column % step == turn % step)
                if some.any():
                    self.stamp(picture, tiles, raw[cells[some]], first, row[some], column[some])

    @staticmethod
    def stamp(picture, tiles, numbers, first, row, column):
        import numpy as np

        size = tiles.shape[1]
        step = size // TILE
        chosen, flips = tiles[(numbers & FLIPS) - first], numbers >> 29
        for bit, change in ((1, lambda part: part.swapaxes(1, 2)), (4, lambda part: part[:, :, ::-1]),
                            (2, lambda part: part[:, ::-1])):
            turned = (flips & bit) > 0
            chosen[turned] = change(chosen[turned]).copy()
        part = picture[row[0] % step * TILE:, column[0] % step * TILE:]
        rows, columns = part.shape[0] // size, part.shape[1] // size
        grid = part[:rows * size, :columns * size].reshape(rows, size, columns, size, 3).swapaxes(1, 2)
        row, column = row // step, column // step
        # Most tiles are empty or solid, so blend only the others.
        alpha = chosen[..., 3]
        least, most = alpha.min(axis=(1, 2)), alpha.max(axis=(1, 2))
        whole = least == 255
        grid[row[whole], column[whole]] = chosen[whole, ..., :3]
        mixed = np.nonzero(~whole & (most > 0))[0]
        cell, chosen = (row[mixed], column[mixed]), chosen[mixed]
        solid = chosen[..., 3:] / 255
        grid[cell] = grid[cell] * (1 - solid) + chosen[..., :3] * solid

    @staticmethod
    def paste(picture, sprite, left, top):
        x, y = max(left, 0), max(top, 0)
        part = sprite[y - top:picture.shape[0] - top, x - left:picture.shape[1] - left]
        if part.size:
            area = picture[y:y + part.shape[0], x:x + part.shape[1]]
            solid = part[..., 3:] / 255
            area[:] = area * (1 - solid) + part[..., :3] * solid

    def draw_objects(self, picture, item):
        for thing in sorted(item.findall("object"), key=lambda thing: float(thing.get("y", 0))):
            number = int(thing.get("gid", 0))
            if not number:
                continue
            first, source = next(entry for entry in reversed(self.sets) if entry[0] <= number & FLIPS)
            pictures = self.tileset(source)
            member = pictures.get((number & FLIPS) - first) if isinstance(pictures, dict) else None
            sprite = self.sprite(member) if member else None
            if sprite is None:
                continue
            if number >> 29 & 4:
                sprite = sprite[:, ::-1]
            self.paste(picture, sprite, int(float(thing.get("x"))), int(float(thing.get("y"))) - sprite.shape[0])

    @cached_property
    def animations(self):
        ending = ".meta.toml"
        return {member.rpartition("/")[2].removesuffix(ending): member.removesuffix(ending)
                for member in self.assets.namelist() if member.startswith("animations/") and member.endswith(ending)}

    @cache
    def animation(self, name):
        """The first frame of a named sprite, and the point in it that marks its position."""
        member = self.animations.get(name)
        sheet = member and self.sprite(f"{member}.png")
        if sheet is None:
            return None
        details = tomllib.loads(self.assets.read(f"{member}.meta.toml").decode("utf-8"))["asset_properties"]
        width, height = details["frame_size"]
        origin = details.get("offset", {})
        named = {"Left": 0, "Top": 0, "Middle": 0.5, "Right": 1, "Bottom": 1}
        across, down = (int(named[value] * size if value in named else value) for value, size in
                        ((origin.get("horizontal", 0), width), (origin.get("vertical", 0), height)))
        return sheet[:height, :width], across, down

    def saved_sprite(self, item):
        """The sprite name and offset of a plant, rock, other debris, or furniture, or None for the rest."""
        kind, fields = self.prototypes.get(item["object_id"], ("", {}))
        offset = fields.get("offset", (0, 0))
        if kind == "tree.toml":
            stage = f"stage{int(item['stage']) + 1}"
            choices, offset = fields["sprites"][stage][self.season], fields["offsets"][stage]
        elif kind in ("breakable.toml", "grass.toml", "bush.toml"):
            choices = fields["sprites"]
            choices = choices.get(self.season) if isinstance(choices, dict) else None
        elif kind in ("stump.toml", "rock.toml"):
            plain = "sprites" if kind == "stump.toml" else "spring_sprites"
            choices = fields.get("winter_sprites" if self.season == "winter" else plain, fields.get(plain))
        elif kind == "furniture.toml" and self.name == HOUSE:
            side = fields.get(FACING[int(item.get("cardinal_index", 3))]) or {}
            choices, offset = side.get("sprite"), side.get("offset", (0, 0))
        else:
            return None
        if isinstance(choices, list) and choices:
            choices = choices[int(len(choices) * item.get("variant_idx", 0))]
        return (choices, offset) if isinstance(choices, str) else None

    def draw_saved(self, picture):
        def depth(item):  # rugs lie under everything else
            return not self.prototypes.get(item["object_id"], ("", {}))[1].get("rug"), item["top_left_y"]

        for item in sorted(self.objects, key=depth):
            name, offset = self.saved_sprite(item) or (None, None)
            drawn = name and self.animation(name)
            if drawn:
                sprite, across, down = drawn
                # Grass also has a small offset of its own.
                left = item["top_left_x"] * TILE + offset[0] + item.get("offset_x", 0) - across
                top = item["top_left_y"] * TILE + offset[1] + item.get("offset_y", 0) - down
                self.paste(picture, sprite, int(left), int(top))

    def draw(self):
        import numpy as np

        # The margin holds the overhang of large tiles in the last row and column.
        height, width = self.rows * TILE, self.columns * TILE
        picture = np.zeros((height + 4 * TILE, width + 4 * TILE, 3), dtype="float32")
        for item in self.root.iter():
            if item.tag in ("layer", "objectgroup") and not UNSEEN.search(item.get("name")) and not (
                    self.name == HOUSE and ENLARGED.search(item.get("name"))):
                (self.draw_tiles if item.tag == "layer" else self.draw_objects)(picture, item)
        self.draw_saved(picture)
        return picture[:height, :width]

    # Finding a screenshot

    @cached_property
    def outlines(self):
        import numpy as np

        gray = self.draw() @ np.array([0.299, 0.587, 0.114], dtype="float32")
        gray = np.pad(gray, [(size, size and size + 1) for size in self.margin[::-1]])
        return np.clip(edges(gray, np.ones(gray.shape, dtype=bool)), -STRONG, STRONG)

    @cached_property
    def contrast(self):
        """How strongly outlined the room is in the view at each camera position."""
        import numpy as np

        across, down = SIZE[0] // SCALE + 1, SIZE[1] // SCALE + 1
        total = np.pad((self.outlines.astype("float64") ** 2).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        views = total[down:, across:] - total[:-down, across:] - total[down:, :-across] + total[:-down, :-across]
        views = np.sqrt(np.maximum(views, 0))[self.positions]
        return np.maximum(views, FAINT * views.max())

    @property
    def positions(self):
        """The top left corners of the views that the camera can show."""
        left, top, right, bottom = self.camera
        across, down = self.margin[0] - CENTER[0], self.margin[1] - CENTER[1]
        return slice(top + down, bottom + down + 1), slice(left + across, right + across + 1)

    @cached_property
    def spectrum(self):
        import numpy as np

        return np.fft.rfft2(self.outlines)

    def locate(self, view):
        """Where the middle of this view is in the room, or None when no place clearly fits."""
        import numpy as np

        shape = self.outlines.shape
        shown = np.fft.rfft2(np.clip(edges(*view), -STRONG, STRONG), s=shape)
        scores = np.fft.irfft2(self.spectrum * np.conj(shown), s=shape)[self.positions]
        # Otherwise a crowded place would fit any view better than an empty one.
        scores = scores / self.contrast
        y, x = divmod(int(scores.argmax()), scores.shape[1])
        best = scores[y, x]
        scores[max(0, y - 6):y + 7, max(0, x - 6):x + 7] = 0
        if best <= 0 or best < self.winner * scores.max():
            return None
        return self.camera[0] + x, self.camera[1] + y


def drawn(name, season, objects, expanded):
    """What finding a view in a room needs, as a dictionary that another process can send back."""
    room = Room(name, season, objects, expanded=expanded)
    return {field: getattr(room, field) for field in ("outlines", "contrast", "spectrum")}
