# SPDX-License-Identifier: AGPL-3.0-only
"""Automatically track Fields of Mistria progress from local saves."""

import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time

from .checks import SaveError
from .command_log import log_command
from .saves.files import newest_save
from .saves.tracker import Catalog, progress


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
    log_command()
    sys.exit(main())
