# SPDX-License-Identifier: AGPL-3.0-only
"""Find and water dry soil on a calibrated grid, using only local screenshots."""

from collections import Counter
from math import hypot

from ..checks import RouteError, WalkError, natural, seconds, sequence
from ..vision.frames import check_size
from ..vision.landmark import Landmark, difference, marker_near_feet, search_radius
from ..vision.soil import Tile, write_overlay
from .routes import mouse_hold
from .walker import Walker


class WaterScan:
    def __init__(self, raw, size, marks):
        w, h = size
        self.size = size

        def point(name):
            x, y = sequence(raw[name], 2, name)
            return natural(x, name, 0, w - 1), natural(y, name, 0, h - 1)

        self.anchor, self.landmark = point("player"), point("landmark")
        self.patch = natural(raw.get("patch", 40), "landmark patch", 16, 128)
        self.player_marker = point("player_marker") if "player_marker" in raw else None
        self.player_patch = natural(raw.get("player_patch", 24), "player crop width", 12, 64)
        if self.player_marker is not None and not marker_near_feet(self.player_marker, self.anchor, h):
            raise RouteError("Player marker must be on Rowan near the calibrated feet position")
        self.reach = natural(raw["reach"], "watering reach", 20, 180)
        self.hold = seconds(raw.get("hold", .46), .05, 1, "watering hold")
        self.require_all = raw.get("require_all", False)
        if type(self.require_all) is not bool:
            raise RouteError("require_all must be true or false")
        dx, dy = sequence(raw["spacing"], 2, "tile spacing")
        dx, dy = natural(dx, "horizontal spacing", 8, 128), natural(dy, "vertical spacing", 8, 128)
        if "cells" in raw:
            if "origin" in raw or "tiles" in raw:
                raise RouteError("Use either explicit crop cells or a regular grid")
            cells = raw["cells"]
            if not isinstance(cells, list) or not 1 <= len(cells) <= 120:
                raise RouteError("Provide between 1 and 120 crop cells")
            self.centers = [(natural(x, "cell x", 0, w - 1), natural(y, "cell y", 0, h - 1))
                            for x, y in (sequence(cell, 2, "crop cell") for cell in cells)]
            if len(set(self.centers)) != len(self.centers):
                raise RouteError("Crop cells must be distinct")
        else:
            x, y = point("origin")
            cols, rows = sequence(raw["tiles"], 2, "tile grid size")
            cols, rows = natural(cols, "columns", 1, 32), natural(rows, "rows", 1, 32)
            if cols * rows > 120:
                raise RouteError("Scan up to 120 tiles at a time; split larger plots")
            self.centers = [(x + col * dx, y + row * dy) for row in range(rows) for col in range(cols)]
        sx, sy, sw, sh = sequence(raw["sample"], 4, "soil sample")
        self.sample = (natural(sx, "sample x offset", -dx // 2, dx // 2),
                       natural(sy, "sample y offset", -dy // 2, dy // 2),
                       natural(sw, "sample width", 3, dx), natural(sh, "sample height", 3, dy))
        if sx + sw > dx // 2 + 1 or sy + sh > dy // 2 + 1:
            raise RouteError("The soil sample must stay within its tile")
        if any(not self.visible(p) for p in self.centers):
            raise RouteError("The entire scan grid must be visible at its starting waypoint")
        self.palette = {}
        for state in ("dry", "wet", "other"):
            colors = raw["colors"].get(state, [])
            if not isinstance(colors, list) or len(colors) > 32 or not colors and state != "other":
                raise RouteError(f"Provide up to 32 RGB samples for {state} soil")
            self.palette[state] = [tuple(natural(v, "RGB component", 0, 255)
                                         for v in sequence(c, 3, "RGB sample")) for c in colors]
        self.distance = natural(raw.get("color_tolerance", 6), "RGB tolerance", 0, 20)
        self.can = marks[raw["can_mark"]]
        self.other_tool = marks[raw["other_tool_mark"]] if "other_tool_mark" in raw else None
        self.key = str(natural(raw.get("key", 4), "watering can slot key", 0, 9))

    def box(self, point):
        x, y = point
        sx, sy, w, h = self.sample
        return x + sx, y + sy, x + sx + w, y + sy + h

    def visible(self, point):
        l, t, r, b = self.box(point)
        w, h = self.size
        return 0 <= point[0] < w and 0 <= point[1] < h and 0 <= l < r <= w and 0 <= t < b <= h

    def classify(self, frame, point):
        if not self.visible(point):
            return "unknown"
        crop = frame.crop(self.box(point))
        votes = Counter()
        pixels = crop.get_flattened_data() if hasattr(crop, "get_flattened_data") else crop.getdata()
        for rgb, count in Counter(pixels).items():
            states = [state for state, colors in self.palette.items() if any(
                max(abs(a - b) for a, b in zip(rgb, color)) <= self.distance for color in colors)]
            if len(states) == 1:
                votes[states[0]] += count
        total = crop.width * crop.height
        # Neither a few random pixels nor ambiguous colors may trigger a click.
        for state in ("dry", "wet", "other"):
            runner_up = max(votes[other] for other in self.palette if other != state)
            if votes[state] >= total * .45 and votes[state] - runner_up >= total * .20:
                return state
        return "unknown"

    def scan(self, frame):
        check_size(frame, self.size)
        return [Tile(point, self.classify(frame, point)) for point in self.centers]


class GridWaterer:
    def __init__(self, game, contact, scan, *, sleep):
        self.game, self.contact, self.scan, self.sleep = game, contact, scan, sleep

    def run(self, start, *, execute, overlay=None):
        scan = self.scan
        region = scan.scan(start)
        if overlay is not None:
            write_overlay(start, region, overlay)
        if scan.require_all and any(tile.state not in ("dry", "wet") for tile in region):
            raise RouteError("Required crop tiles are not all verified as dry or wet; no watering input sent")
        pending = {tile.center for tile in region if tile.state == "dry"}
        wet = sum(tile.state == "wet" for tile in region)
        unresolved = {tile.center for tile in region if tile.state == "unknown"}
        if not execute or not pending:
            suffix = " (dry run; no input)" if not execute else ""
            points = ", ".join(f"{x},{y}" for x, y in sorted(pending))
            return f"{len(pending)} dry, {wet} wet, {len(unresolved)} unclassified{': ' + points if points else ''}{suffix}"

        radius = search_radius(start.width, scan.patch)
        current, near, player_marker = start, scan.landmark, scan.player_marker
        tracker = Landmark.pinned(start, near, scan.patch, radius, "Could not verify the plot landmark")
        sprite = (Landmark.pinned(start, player_marker, scan.player_patch, radius, "Could not verify the player marker")
                  if player_marker is not None else None)

        def update(frame=None):
            nonlocal current, near, player_marker
            frame = self.contact() if frame is None else frame
            if frame.size != scan.size:
                raise RouteError("Display changed while watering")
            new_near = tracker.locate(frame, near, radius)
            if sprite is not None:
                player_marker = sprite.locate(frame, player_marker, radius)
            current, near = frame, new_near

        def feet():
            if player_marker is None:
                return scan.anchor
            dx, dy = difference(player_marker, scan.player_marker)
            return scan.anchor[0] + dx, scan.anchor[1] + dy

        if not scan.can.matches(current):
            if scan.other_tool is None or not scan.other_tool.matches(current):
                raise RouteError("Select the watering can first; no verified tool to switch from")
            self.game.action(("hold", scan.key, "0.20"))
            self.sleep(.35)
            update()

        def project(point):
            dx, dy = difference(near, scan.landmark)
            return point[0] + dx, point[1] + dy

        def rescan_unclassified():
            nonlocal wet
            for tile in tuple(unresolved):
                state = scan.classify(current, project(tile))
                if state != "unknown":
                    unresolved.remove(tile)
                    if state == "dry":
                        pending.add(tile)
                    elif state == "wet":
                        wet += 1

        watered = moves = 0
        while pending:
            if not scan.can.matches(current):
                raise RouteError("Cannot verify the selected watering can; stopped")
            anchor = feet()
            visible = [point for point in pending if scan.visible(project(point))]
            if not visible:
                raise RouteError("A dry tile left the visible grid; stopped")
            tile = min(visible, key=lambda point: (hypot(*difference(project(point), anchor)), point))
            target = project(tile)
            state = scan.classify(current, target)
            if state == "wet":
                pending.remove(tile)
                wet += 1
                continue
            if state != "dry":
                if scan.require_all:
                    raise RouteError(f"Required crop tile at {target} is no longer recognizable; stopped")
                pending.remove(tile)
                if state == "unknown":
                    unresolved.add(tile)
                continue
            x, y = difference(target, anchor)
            distance = hypot(x, y)
            if distance > scan.reach:
                if moves >= 12:
                    raise RouteError("Watering movement limit reached; stopped")
                # Approach, not onto, the plant; keep the original plot reference in view.
                amount = min(distance - scan.reach * .5, radius * .5) / distance
                approach = (anchor[0] + round(x * amount), anchor[1] + round(y * amount))
                walker = Walker(self.game, sleep=self.sleep, capture=self.contact)
                walker.walk(approach, player=anchor, feature=near, patch=scan.patch, player_marker=player_marker,
                            player_patch=scan.player_patch, steps=8, tolerance=min(8, scan.reach // 4),
                            execute=True, previous=current)
                moves += 1
                update(walker.last_frame)
                rescan_unclassified()
                continue
            self.game.action(mouse_hold(target, scan.hold))
            reason = None
            for delay in (.55, .20, .20):
                self.sleep(delay)
                try:
                    update()
                except WalkError as exc:
                    reason = exc  # A transient overlay is not a reason to click again.
                    continue
                reason = None
                if scan.classify(current, project(tile)) == "wet":
                    break
            else:
                detail = f" ({reason})" if reason is not None else ""
                raise RouteError(f"Tile at {target} did not verify wet after one click{detail}; stopped")
            pending.remove(tile)
            watered += 1
            rescan_unclassified()
        return f"watered {watered}; skipped {wet} wet; {len(unresolved)} unclassified (not watered)"
