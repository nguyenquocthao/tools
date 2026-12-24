# SPDX-License-Identifier: AGPL-3.0-only
"""Automatically track Fields of Mistria progress from local saves."""

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
import math
import os
from pathlib import Path
import stat
import sys
import time

from .save import MAX_SAVE_BYTES, SaveError, decode_save
from .tracker import Catalog, progress

SAVE_SUBDIR = Path("AppData/Local/FieldsOfMistria/saves")


def default_directories():
    home = Path.home()
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        yield Path(local_app_data) / "FieldsOfMistria/saves"
    yield home / SAVE_SUBDIR
    steam_roots = (
        Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "Steam",
        home / ".steam/steam",
        home / ".var/app/com.valvesoftware.Steam/data/Steam",
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    )
    for steam in steam_roots:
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


def print_report(report, as_json):
    if as_json:
        print(json.dumps(report), flush=True)
        return
    print(f"\nSave: {report['save']} ({report['modified']})")
    print(f"Catalog: game version {report['catalog_version']}")
    for row in report["categories"].values():
        if row["completed"] is None:
            print(f"  {row['name']}: not recorded in this save")
            continue
        disabled = f" ({len(row['disabled'])} disabled)" if row.get("disabled") else ""
        print(f"  {row['name']}: {row['completed']}/{row['total']}{disabled}")
        if "missing" in row:
            by_group = {}
            for item in row["missing"]:
                by_group.setdefault(item["group"], []).append(item["name"])
            for group, names in by_group.items():
                print(f"    {group}: {', '.join(names)}")
    sys.stdout.flush()


def main(argv=None):
    catalog = Catalog()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path, help=".sav file or saves directory (default: discover local saves)")
    parser.add_argument("--once", action="store_true", help="report once and exit instead of watching")
    parser.add_argument("--interval", type=float, default=2, help="seconds between checks (default: 2)")
    parser.add_argument("--category", choices=catalog.entries, help="show only this checklist")
    parser.add_argument("--missing", action="store_true", help="list missing entries; may show spoilers")
    parser.add_argument("--json", action="store_true", help="print one JSON object per update")
    args = parser.parse_args(argv)
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be a finite number greater than zero")
    source = args.source.expanduser().absolute() if args.source is not None else None

    last_reported = last_error = None
    if not args.once:
        print("Watching for save changes. Press Ctrl+C to stop.", file=sys.stderr)
    try:
        while True:
            save = None
            try:
                save = newest_save(source)
                if save is None:
                    raise SaveError(f"no .sav files found in {source}" if source else
                                    "no .sav files found; pass the save file or directory explicitly")
                if save != last_reported:
                    categories = progress(save.read(), catalog, args.category, args.missing)
                    if args.category is None and all(row["completed"] is None for row in categories.values()):
                        raise SaveError("no recognized tracker fields in this save")
                    report = {
                        "save": str(save.path),
                        "modified": datetime.fromtimestamp(save.signature[0] / 1e9).astimezone().isoformat(timespec="seconds"),
                        "catalog_version": catalog.version,
                        "categories": categories,
                    }
                    print_report(report, args.json)
                    last_reported = save
                last_error = None
                if args.once:
                    return 0
            except (OSError, SaveError) as exc:
                error = f"{save.path}: {exc}" if save else str(exc)
                if error != last_error:
                    print(f"Tracker: {error}", file=sys.stderr, flush=True)
                    last_error = error
                if args.once:
                    return 1
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
