#!/usr/bin/env python3
"""Record one CPU and memory sample for running Linux processes.

CPU percent is relative to one CPU core (100% = one fully occupied core).
RSS is resident memory at the end of the sample. Process command lines are
deliberately excluded because they can contain private data.
"""

import argparse
import csv
from datetime import datetime, timedelta
import math
import os
from pathlib import Path
import sys
import time


PREFIX = "process-usage-"
DEFAULT_OUTPUT = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "process-usage"
FIELDS = ("timestamp", "seconds", "pid", "process", "cpu_pct", "rss_mib")


def processes():
    result = {}
    for entry in os.scandir("/proc"):
        if not entry.name.isdecimal():
            continue
        try:
            stat = (Path(entry.path) / "stat").read_text()
            end = stat.rfind(")")
            name = stat[stat.find("(") + 1 : end]
            fields = stat[end + 2 :].split()
            # Fields after the name start at the process state (field 3).
            ticks = int(fields[11]) + int(fields[12])
            start = int(fields[19])
            rss_pages = int(fields[21])
            result[(int(entry.name), start)] = (name, ticks, rss_pages)
        except (FileNotFoundError, PermissionError, ProcessLookupError, ValueError, IndexError):
            # A process may exit while /proc is being scanned.
            continue
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=5.0, help="sample interval (default: 5 seconds)")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT, help="directory for daily CSV files (default: $XDG_STATE_HOME/process-usage, or ~/.local/state/process-usage)")
    parser.add_argument("--retention-days", type=int, help="optionally prune this tool's daily CSV files older than this many days, including today in the retention window")
    args = parser.parse_args()
    if sys.platform != "linux" or not Path("/proc/stat").is_file():
        parser.error("this tool requires Linux /proc")
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be positive and finite")
    if args.retention_days is not None and args.retention_days < 1:
        parser.error("--retention-days must be positive")
    output = args.output_dir.expanduser()
    before_time = time.monotonic()
    before = processes()
    time.sleep(args.seconds)
    after = processes()
    seconds = time.monotonic() - before_time
    timestamp = datetime.now().astimezone()
    tick_rate = os.sysconf("SC_CLK_TCK")
    page_size = os.sysconf("SC_PAGE_SIZE")

    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = output / f"{PREFIX}{timestamp:%Y-%m-%d}.csv"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "a", newline="") as stream:
        writer = csv.writer(stream)
        if stream.tell() == 0:
            writer.writerow(FIELDS)
        for (pid, start), (name, ticks, rss_pages) in sorted(after.items()):
            old_ticks = before.get((pid, start), (None, ticks, None))[1]
            cpu_pct = max(0, ticks - old_ticks) / tick_rate / seconds * 100
            writer.writerow((timestamp.isoformat(timespec="seconds"),
                             f"{seconds:.2f}", pid, name,
                             f"{cpu_pct:.2f}", f"{rss_pages * page_size / 1048576:.2f}"))

    if args.retention_days is not None:
        cutoff = timestamp.date() - timedelta(days=args.retention_days - 1)
        for old in output.glob(f"{PREFIX}????-??-??.csv"):
            try:
                if datetime.strptime(old.stem.removeprefix(PREFIX), "%Y-%m-%d").date() < cutoff:
                    old.unlink(missing_ok=True)
            except ValueError:
                continue
    print(f"Saved process sample to {path}")


if __name__ == "__main__":
    main()
