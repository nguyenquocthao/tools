# SPDX-License-Identifier: AGPL-3.0-only
"""Find save files and read them without racing the game's own writes."""

from dataclasses import dataclass
import os
from pathlib import Path
import stat

from ..checks import SaveError
from ..steam import steam_roots
from .decode import MAX_SAVE_BYTES, decode_save

SAVE_SUBDIR = Path("AppData/Local/FieldsOfMistria/saves")


def default_directories():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        yield Path(local_app_data) / "FieldsOfMistria/saves"
    yield Path.home() / SAVE_SUBDIR
    for steam in steam_roots():
        users = steam / "steamapps/compatdata/2142790/pfx/drive_c/users"
        for user in users.glob("*"):
            yield user / SAVE_SUBDIR


@dataclass(frozen=True)
class SaveFile:
    path: Path
    signature: tuple[int, ...]

    @classmethod
    def scan(cls, path):
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        return cls(path, (info.st_mtime_ns, info.st_size, info.st_ctime_ns, info.st_ino, info.st_dev))

    def read(self):
        with self.path.open("rb") as file:
            data = file.read(MAX_SAVE_BYTES + 1)
        if self != self.scan(self.path):
            raise SaveError("file changed during the read")
        return decode_save(data)


def existing_save(path, *, kind="save", note="pass an existing .sav file"):
    """Scan one explicitly chosen save, or stop with a note on what to do."""
    path = path.expanduser()
    allowed = path.suffix.casefold() == ".sav" and not path.name.casefold().startswith(".env")
    save = SaveFile.scan(path) if allowed else None
    if save is None:
        raise SaveError(f"No {kind} at {path}; {note}")
    return save


def newest_save(source):
    roots = [source] if source is not None else default_directories()
    latest = None
    for root in roots:
        paths = root.rglob("*") if root.is_dir() else [root]
        for path in paths:
            if path.suffix.casefold() != ".sav":
                continue
            save = SaveFile.scan(path)
            if save and (latest is None or (save.signature[0], str(path)) > (latest.signature[0], str(latest.path))):
                latest = save
    return latest
