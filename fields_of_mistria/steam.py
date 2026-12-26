# SPDX-License-Identifier: AGPL-3.0-only
"""Find the Steam install and read game assets in place, without extracting them."""

from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .checks import MistriaError

GAME_NAME = "Fields of Mistria"


def steam_roots():
    home = Path.home()
    roots = [
        Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "Steam",
        home / ".local/share/Steam",
        home / ".steam/steam",
        home / ".var/app/com.valvesoftware.Steam/data/Steam",
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        home / "Library/Application Support/Steam",
    ]
    if windows := os.environ.get("ProgramFiles(x86)") or os.environ.get("ProgramFiles"):
        roots.append(Path(windows) / "Steam")
    return list(dict.fromkeys(roots))


def archive_path(explicit):
    if explicit is not None:
        path = explicit.expanduser()
        if path.is_dir():
            path /= "assets.zip"
        if path.suffix.casefold() != ".zip" or path.name.casefold().startswith(".env"):
            raise MistriaError("--archive must point to a ZIP file or the game directory")
        return path
    for root in steam_roots():
        path = root / "steamapps/common" / GAME_NAME / "assets.zip"
        if path.is_file():
            return path
    raise MistriaError("game archive not found; use --archive with assets.zip or the game directory")


@lru_cache(maxsize=1)
def _open_archive(path, modified, size):
    try:
        return ZipFile(path)
    except BadZipFile as exc:
        raise MistriaError(f"can't read game archive {path}: {exc}") from exc


def open_assets(archive=None):
    """Return the shared open archive.

    Indexing its 124,000 members takes about half a second, so one command
    reuses the handle for the clock, Journal, and debris sprites. Don't close it.
    """
    path = archive_path(archive)
    info = path.stat()
    return _open_archive(path, info.st_mtime_ns, info.st_size)


def read_sprite(assets, member):
    """Decode a PNG member to a signed RGBA array, ready for color differences."""
    import numpy as np
    from PIL import Image

    with Image.open(BytesIO(assets.read(member))) as image:
        return np.asarray(image.convert("RGBA"), dtype=np.int16)
