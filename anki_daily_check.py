#!/usr/bin/env python3
"""Show days in a chosen period when Anki review counts are below your goals.

Counts are answer-log entries, not unique cards. --goal counts every answer;
--review-goal counts review answers only. Today's counts are still in progress.
"""

import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from activity_timeline import sqlite_snapshot


def daily_counts(db, start, end, tz, targets):
    decks = {name: did for did, name in db.execute("SELECT id, name FROM decks")}
    missing = [name for name, _, _ in targets if name not in decks]
    if missing:
        raise ValueError("Anki deck(s) missing: " + ", ".join(missing))

    counts = Counter()
    query = """SELECT r.id, c.did, r.type FROM revlog r
               JOIN cards c ON c.id = r.cid
               WHERE r.id >= ? AND r.id < ?"""
    start_ms = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    deck_ids = {decks[name]: (name, mode) for name, _, mode in targets}
    for stamp, deck_id, answer_type in db.execute(query, (start_ms, end_ms)):
        target = deck_ids.get(deck_id)
        if target is None:
            continue
        name, mode = target
        if mode == "review" and answer_type != 1:
            continue
        day = datetime.fromtimestamp(stamp / 1000, tz).date()
        counts[day, name] += 1
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--as-of", type=date.fromisoformat, help="Last date to include (YYYY-MM-DD; default: today)")
    parser.add_argument("--days", type=int, default=30, help="Number of calendar days (default: 30)")
    parser.add_argument("--timezone", default="UTC", help="IANA timezone name (default: UTC)")
    parser.add_argument("--collection", type=Path, required=True, help="Anki collection.anki2 file")
    parser.add_argument("--goal", action="append", nargs=2, metavar=("DECK", "COUNT"), default=[], help="minimum daily answers for this deck; repeat for multiple decks")
    parser.add_argument("--review-goal", action="append", nargs=2, metavar=("DECK", "COUNT"), default=[], help="like --goal but count only review answers")
    args = parser.parse_args()
    targets = []
    seen = set()
    for mode, goals in (("all", args.goal), ("review", args.review_goal)):
        for deck, count in goals:
            try:
                minimum = int(count)
                if minimum < 1:
                    raise ValueError
            except ValueError:
                parser.error("goal counts must be positive integers")
            if deck in seen:
                parser.error(f"each deck can have only one goal: {deck}")
            seen.add(deck)
            targets.append((deck, minimum, mode))
    if not targets:
        parser.error("set at least one --goal or --review-goal")
    if args.days < 1:
        parser.error("--days must be at least 1")
    try:
        tz = timezone.utc if args.timezone == "UTC" else ZoneInfo(args.timezone)
    except (KeyError, ValueError) as exc:
        parser.error(f"invalid timezone: {exc}")
    today = datetime.now(tz).date()
    as_of = args.as_of or today
    if as_of > today:
        parser.error("--as-of cannot be in the future")
    first = as_of - timedelta(days=args.days - 1)
    start = datetime.combine(first, time.min, tz)
    end = datetime.combine(as_of + timedelta(days=1), time.min, tz)
    try:
        with sqlite_snapshot(args.collection) as db:
            counts = daily_counts(db, start, end, tz, targets)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.error(str(exc))

    print(f"{first} to {as_of} ({args.timezone}); only dates below a target")
    print("Date", *(f"{deck} ({mode}, min {limit})" for deck, limit, mode in targets), sep="\t")
    matched = 0
    for offset in range(args.days):
        day = first + timedelta(days=offset)
        values = [counts[day, name] for name, _, _ in targets]
        if not any(value < limit for value, (_, limit, _) in zip(values, targets)):
            continue
        matched += 1
        cells = [f"{value}{'*' if value < limit else ''}" for value, (_, limit, _) in zip(values, targets)]
        print(day, *cells, *(["today, in progress"] if day == today else []), sep="\t")
    print("* below target; counts are answer-log entries, not unique cards")
    if not matched:
        print("No dates below a target.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
