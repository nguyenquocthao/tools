#!/usr/bin/env python3
"""Combine local ActivityWatch, browser, and Anki activity for a time period.

Supply one or more sources explicitly; no activity is collected by default.
Use --include-details to include titles, URLs, and source identifiers in the CSV.

The end is exclusive. Browser visits and Anki reviews are points in time; their
duration is not inferred. ActivityWatch durations are clipped to the period.
"""

import argparse
import configparser
import csv
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from urllib.request import urlopen
from zoneinfo import ZoneInfo


FIELDS = ("start", "end", "source", "activity", "title", "url", "duration_seconds", "detail")
CHROME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)


def parse_time(value, tz):
    value = value.strip().replace(" ", "T", 1)
    result = datetime.fromisoformat(value)
    return result.replace(tzinfo=tz) if result.tzinfo is None else result.astimezone(tz)


def local_iso(dt, tz):
    return dt.astimezone(tz).isoformat(timespec="seconds")


def clean_url(value):
    """Keep site and path, excluding query strings, fragments, and credentials."""
    if not value:
        return ""
    try:
        u = urlsplit(value)
        host = u.hostname or ""
        if u.port:
            host += f":{u.port}"
        return urlunsplit((u.scheme, host, u.path, "", ""))
    except ValueError:
        return ""


def row(start, end, source, activity, title="", url="", duration=None, detail="", tz=None):
    return {
        "start": local_iso(start, tz),
        "end": local_iso(end, tz) if end else "",
        "source": source,
        "activity": activity,
        "title": title or "",
        "url": clean_url(url),
        "duration_seconds": round(duration, 3) if duration is not None else "",
        "detail": detail,
    }


@contextmanager
def sqlite_snapshot(source):
    """Read a live browser/Anki database without changing its original files."""
    source = Path(source).expanduser()
    if not source.is_file():
        raise FileNotFoundError(f"Database not found: {source}")
    with tempfile.TemporaryDirectory(prefix="activity-timeline-") as tmp:
        target = Path(tmp) / "snapshot.sqlite"
        for suffix in ("", "-wal", "-shm"):
            original = Path(str(source) + suffix)
            if original.exists():
                shutil.copyfile(original, Path(str(target) + suffix))
        conn = sqlite3.connect(target.as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            yield conn
        finally:
            conn.close()


def firefox_database():
    roots = [
        Path.home() / "snap/firefox/common/.mozilla/firefox",
        Path.home() / ".mozilla/firefox",
    ]
    for root in roots:
        ini = root / "profiles.ini"
        if not ini.exists():
            continue
        config = configparser.ConfigParser()
        config.read(ini)
        for section in config.sections():
            if not section.startswith("Profile") or config.get(section, "Default", fallback="0") != "1":
                continue
            path = Path(config.get(section, "Path"))
            if config.get(section, "IsRelative", fallback="1") == "1":
                path = root / path
            db = path / "places.sqlite"
            if db.exists():
                return db
    raise FileNotFoundError("No default Firefox profile with places.sqlite found")


def read_firefox(start, end, tz, path=None):
    output = []
    with sqlite_snapshot(path if path is not None else firefox_database()) as db:
        query = """SELECT v.visit_date, p.url, p.title FROM moz_historyvisits v
                   JOIN moz_places p ON p.id = v.place_id
                   WHERE v.visit_date >= ? AND v.visit_date < ?"""
        for stamp, url, title in db.execute(query, (int(start.timestamp() * 1_000_000), int(end.timestamp() * 1_000_000))):
            when = datetime.fromtimestamp(stamp / 1_000_000, timezone.utc)
            output.append(row(when, None, "firefox-history", "visit", title, url, tz=tz))
    return output


def chrome_us(dt):
    return int((dt.astimezone(timezone.utc) - CHROME_EPOCH).total_seconds() * 1_000_000)


def read_chrome(start, end, tz, path):
    output = []
    with sqlite_snapshot(path) as db:
        query = """SELECT v.visit_time, u.url, u.title FROM visits v
                   JOIN urls u ON u.id = v.url
                   WHERE v.visit_time >= ? AND v.visit_time < ?"""
        for stamp, url, title in db.execute(query, (chrome_us(start), chrome_us(end))):
            when = CHROME_EPOCH + timedelta(microseconds=stamp)
            output.append(row(when, None, "chrome-history", "visit", title, url, tz=tz))
    return output


def read_anki(start, end, tz, path):
    output = []
    with sqlite_snapshot(path) as db:
        query = """SELECT r.id, r.cid, r.ease, r.time, d.name FROM revlog r
                   LEFT JOIN cards c ON c.id = r.cid
                   LEFT JOIN decks d ON d.id = c.did
                   WHERE r.id >= ? AND r.id < ?"""
        for stamp, cid, ease, elapsed_ms, deck in db.execute(query, (int(start.timestamp() * 1000), int(end.timestamp() * 1000))):
            when = datetime.fromtimestamp(stamp / 1000, timezone.utc)
            output.append(row(when, None, "anki", "review", deck or "Unknown deck", duration=elapsed_ms / 1000, detail=f"card={cid}; answer={ease}", tz=tz))
    return output


def api_json(base, path, params=None):
    url = base.rstrip("/") + path
    if params:
        url += "?" + urlencode(params)
    with urlopen(url, timeout=10) as response:
        return json.load(response)


def read_activitywatch(start, end, tz, base):
    output = []
    buckets = api_json(base, "/api/0/buckets/")
    types = {"currentwindow": "activitywatch-window", "afkstatus": "activitywatch-afk", "web.tab.current": "activitywatch-web"}
    for bucket_id, metadata in buckets.items():
        source = types.get(metadata.get("type"))
        if not source:
            continue
        events = api_json(base, f"/api/0/buckets/{quote(bucket_id, safe='')}/events", {
            "start": start.isoformat(), "end": end.isoformat(), "limit": -1,
        })
        for event in events:
            data = event.get("data") or {}
            if source == "activitywatch-web" and data.get("incognito"):
                continue
            event_start = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
            event_end = event_start + timedelta(seconds=float(event.get("duration", 0)))
            if event_end < start or event_start >= end:
                continue
            clipped_start = max(event_start, start)
            clipped_end = min(event_end, end)
            duration = max(0.0, (clipped_end - clipped_start).total_seconds())
            if source == "activitywatch-window":
                activity, title, url = data.get("app", ""), data.get("title", ""), ""
            elif source == "activitywatch-afk":
                activity, title, url = data.get("status", ""), "", ""
            else:
                activity, title, url = "tab", data.get("title", ""), data.get("url", "")
            output.append(row(clipped_start, clipped_end, source, activity, title, url, duration, bucket_id, tz))
    return output


def write_csv(path, rows):
    path = Path(path).expanduser()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", help="Inclusive date/time in the chosen timezone; default: today at 00:00")
    parser.add_argument("--end", help="Exclusive date/time in the chosen timezone; default: now")
    parser.add_argument("--timezone", default="UTC", help="IANA timezone name (default: UTC)")
    parser.add_argument("--firefox", nargs="?", const="auto", metavar="FILE", help="places.sqlite; omit the file to look for the Linux default profile")
    parser.add_argument("--chrome", type=Path, metavar="FILE", help="Chrome/Chromium History database")
    parser.add_argument("--anki", type=Path, metavar="FILE", help="Anki collection.anki2 database")
    parser.add_argument("--activitywatch", nargs="?", const="http://127.0.0.1:5600", metavar="URL", help="ActivityWatch server (default when selected: loopback port 5600)")
    parser.add_argument("--include-details", action="store_true", help="include titles, URLs and identifiers in the CSV; may expose private data")
    parser.add_argument("--output", help="CSV output path; default: activity-timeline-<start>-<end>.csv")
    args = parser.parse_args()
    if not any((args.activitywatch, args.firefox, args.chrome, args.anki)):
        parser.error("choose at least one source: --activitywatch, --firefox, --chrome, --anki")
    try:
        tz = timezone.utc if args.timezone == "UTC" else ZoneInfo(args.timezone)
        now = datetime.now(tz)
        start = parse_time(args.start, tz) if args.start else now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = parse_time(args.end, tz) if args.end else now
    except (ValueError, KeyError) as exc:
        parser.error(str(exc))
    if end <= start:
        parser.error("--end must be after --start")

    rows = []
    problems = []
    for name, selected, read in (
        ("ActivityWatch", args.activitywatch, lambda: read_activitywatch(start, end, tz, args.activitywatch)),
        ("Firefox", args.firefox, lambda: read_firefox(start, end, tz, None if args.firefox == "auto" else args.firefox)),
        ("Chrome", args.chrome, lambda: read_chrome(start, end, tz, args.chrome)),
        ("Anki", args.anki, lambda: read_anki(start, end, tz, args.anki)),
    ):
        if not selected:
            continue
        try:
            rows.extend(read())
        except (OSError, sqlite3.Error, ValueError, KeyError, json.JSONDecodeError) as exc:
            problems.append(f"{name}: {exc}")

    if not args.include_details:
        for entry in rows:
            for field in ("title", "url", "detail"):
                entry[field] = ""
    rows.sort(key=lambda item: (item["start"], item["source"]))
    default_name = f"activity-timeline-{start:%Y%m%dT%H%M}-{end:%Y%m%dT%H%M}.csv"
    try:
        destination = write_csv(args.output or default_name, rows)
    except FileExistsError as exc:
        parser.error(f"output already exists; choose a new --output path: {exc.filename}")
    counts = Counter(r["source"] for r in rows)
    window_seconds = defaultdict(float)
    for r in rows:
        if r["source"] == "activitywatch-window":
            window_seconds[r["activity"]] += float(r["duration_seconds"] or 0)
    print(f"Period: {local_iso(start, tz)} to {local_iso(end, tz)} (end exclusive)")
    print(f"CSV: {destination.resolve()} ({len(rows)} rows)")
    for source in ("activitywatch-window", "activitywatch-afk", "activitywatch-web", "firefox-history", "chrome-history", "anki"):
        print(f"  {source}: {counts[source]}")
    if window_seconds:
        print("Top window apps (ActivityWatch):")
        for app, seconds in sorted(window_seconds.items(), key=lambda item: -item[1])[:8]:
            print(f"  {app}: {seconds / 60:.1f} minutes")
    for problem in problems:
        print(f"Unavailable: {problem}", file=sys.stderr)
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
