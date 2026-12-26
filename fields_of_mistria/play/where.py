# SPDX-License-Identifier: AGPL-3.0-only
"""Tell where Rowan is, from the running game's own log, and how they are, from the HUD."""

import re

from ..checks import RouteError
from ..vision.clock import FarmClock, clock_label
from ..vision.status import StatusReader, day_label, vitals
from .session import game_log

# Name the script as well, so that other text in the log can't look like a move.
MOVES = re.compile(r"gml/objects/(?:Game\.gml:\d+ -- Loaded '([^']+)'|Setup\.gml:\d+ -- Starting Setup)")


def last_location(log):
    """Return the game's name for the last location it loaded since the main menu."""
    moves = MOVES.findall(log)
    if not moves or not moves[-1]:
        raise RouteError("No day is loaded; the game is on its main menu or still starting")
    return moves[-1]


def where(session):
    return last_location(game_log(session).read_text(encoding="utf-8", errors="replace"))


def status(location, frame, *, clock=None, reader=None):
    """Describe the location and one screenshot's HUD. Menus, scenes, and fades hide the HUD."""
    clock, reader = clock or FarmClock(), reader or StatusReader()
    day, minute, (health, stamina) = reader.day(frame), clock.read(frame), vitals(frame)

    def points(bar):
        return bar if bar is None or isinstance(bar, str) else f"{bar[0]}/{bar[1]}"

    lines = (("location", location),
             ("day", day and day_label(day)),
             ("time", None if minute is None else clock_label(minute)),
             ("health", points(health)),
             ("stamina", points(stamina)),
             ("tesserae", reader.tesserae(frame)),
             ("essence", reader.essence(frame)))
    return "\n".join(f"{name + ':':<10}{'not shown' if value is None else value}" for name, value in lines)
