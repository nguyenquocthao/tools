# SPDX-License-Identifier: AGPL-3.0-only
"""Find a walkable path through a room, over tiles of 8 game pixels.

Rowan covers one tile, so standing at a tile's middle needs only that tile free.
"""

from heapq import heappop, heappush

from ..checks import RouteError
from ..vision.rooms import FACING, TILE

MOVES = {"w": (0, -1), "a": (-1, 0), "s": (0, 1), "d": (1, 0)}
# These never stop Rowan. An object missing from the prototypes blocks two tiles by two.
WALKED_THROUGH = {"grass.toml", "crop.toml"}
TURN = 6  # tiles of detour that a corner is worth
TOUCHING, NEAR = 10, 1  # a walk ends up to a tile away from its target, so keep clear of obstacles


def footprint(kind, fields, *, sideways=False):
    """The tiles an object blocks, from its top left tile."""
    if kind in WALKED_THROUGH or fields.get("collideable") is False:
        return []
    if kind == "tree.toml":
        return [(x, y) for x in (2, 3) for y in (2, 3)]  # only the trunk
    width, height = fields.get("size", (2, 2))
    grid = fields.get("collides" if kind == "bush.toml" else "collision_grid")
    if isinstance(grid, str):
        grid = [grid * width] * height
    if sideways:
        width, height = height, width
        grid = grid and ["".join(row) for row in zip(*grid)]
    return [(x, y) for y in range(height) for x in range(width) if not grid or grid[y][x] not in "0-"]


def blocked_tiles(room):
    """The layout's walls and the objects that the save places in the room."""
    blocked = room.walls()
    for item in room.objects:
        kind, fields = room.prototypes.get(item["object_id"], ("", {}))
        sideways = kind == "furniture.toml" and FACING[int(item.get("cardinal_index", 3))] in ("east", "west")
        for x, y in footprint(kind, fields, sideways=sideways):
            column, row = int(item["top_left_x"]) + x, int(item["top_left_y"]) + y
            if 0 <= row < blocked.shape[0] and 0 <= column < blocked.shape[1]:
                blocked[row, column] = True
    return blocked


def grown(blocked, by):
    """Tiles within a distance of a blocked one."""
    import numpy as np

    rows, columns = blocked.shape
    wide = np.pad(blocked, by, constant_values=True)
    return np.any([wide[y:y + rows, x:x + columns] for y in range(2 * by + 1) for x in range(2 * by + 1)], axis=0)


def tile(point):
    return int(point[0] // TILE), int(point[1] // TILE)


def middle(cell):
    return cell[0] * TILE + TILE // 2, cell[1] * TILE + TILE // 2


def find_path(blocked, start, goal, limits):
    """The tiles from start to goal that stay clear of obstacles and turn seldom.

    Limits are the first and last column and row to use, widened to include the start.
    """
    left, top = min(limits[0], start[0]), min(limits[1], start[1])
    right, bottom = max(limits[2], start[0]), max(limits[3], start[1])
    cost = (1 + TOUCHING * grown(blocked, 1) + NEAR * grown(blocked, 2)).tolist()
    walls = blocked.tolist()
    best, came = {(start, None): 0}, {}
    queue = [(0, 0, start, "")]
    while queue:
        _, spent, cell, key = heappop(queue)
        if cell == goal:
            path, state = [cell], (cell, key or None)
            while state in came:
                state = came[state]
                path.append(state[0])
            return path[::-1]
        if spent > best[cell, key or None]:
            continue
        for turn, (across, down) in MOVES.items():
            column, row = step = cell[0] + across, cell[1] + down
            if not (left <= column <= right and top <= row <= bottom) or walls[row][column]:
                continue
            total = spent + cost[row][column] + (TURN if key and key != turn else 0)
            if total < best.get((step, turn), float("inf")):
                best[step, turn], came[step, turn] = total, (cell, key or None)
                ahead = abs(goal[0] - column) + abs(goal[1] - row)
                heappush(queue, (total + ahead, total, step, turn))
    raise RouteError(f"No clear way on foot from {middle(start)} to {middle(goal)}")


def corners(path):
    """Shorten a path to the points where it turns, and its end."""
    points = []
    for index, cell in enumerate(path[1:], 1):
        before = path[index - 1]
        after = path[index + 1] if index + 1 < len(path) else None
        if after is None or (after[0] - cell[0], after[1] - cell[1]) != (cell[0] - before[0], cell[1] - before[1]):
            points.append(cell)
    return points
