#!/usr/bin/env python3
"""Summarize recorded Claude Code token usage without emitting transcript text."""

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

FIELDS = ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens', 'output_tokens')


def collect(root, start, now, tz):
    entries = {}
    counts = dict(files=0, unreadable_files=0, malformed_rows=0)
    for path in sorted(root.rglob('*.jsonl')):
        counts['files'] += 1
        try:
            with path.open(encoding='utf-8', errors='replace') as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        if not isinstance(row, dict) or row.get('type') != 'assistant':
                            continue
                        message = row['message']
                        usage = message.get('usage')
                        if not isinstance(usage, dict) or not any(k in usage for k in FIELDS):
                            continue
                        when = datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00'))
                        if when.tzinfo is None or when > now:
                            continue
                        msg_id = message.get('id')
                        if not isinstance(msg_id, str) or not msg_id:
                            continue  # Cannot safely deduplicate a streamed message without an ID.
                        tokens = tuple(usage.get(key, 0) for key in FIELDS)
                        if not all(type(value) is int and value >= 0 for value in tokens):
                            raise ValueError('invalid token count')
                        day = when.astimezone(tz).date()
                        if day < start:
                            continue
                        previous = entries.get(msg_id)
                        if previous is None or when >= previous[0]:
                            entries[msg_id] = when, day, tokens
                    except (ValueError, TypeError, AttributeError, KeyError):
                        counts['malformed_rows'] += 1
        except OSError:
            counts['unreadable_files'] += 1
    daily = defaultdict(lambda: dict(calls=0, **dict.fromkeys(FIELDS, 0)))
    for _, day, tokens in entries.values():
        dest = daily[day.isoformat()]
        dest['calls'] += 1
        for key, value in zip(FIELDS, tokens):
            dest[key] += value
    return dict(start=str(start), end=str(now.astimezone(tz).date()), timezone=str(tz),
                daily=dict(sorted(daily.items())), **counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--claude-home', type=Path,
                        default=Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude'))
    parser.add_argument('--days', type=int, default=14, help='calendar days including today (default: 14)')
    parser.add_argument('--timezone', default='UTC', help='IANA timezone name (default: UTC)')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    if args.days < 1:
        parser.error('--days must be positive')
    try:
        tz = timezone.utc if args.timezone == 'UTC' else ZoneInfo(args.timezone)
        now = datetime.now(tz)
        start = now.date() - timedelta(days=args.days - 1)
    except (KeyError, ValueError, OverflowError):
        parser.error('invalid timezone or number of days')
    root = args.claude_home.expanduser() / 'projects'
    if not root.is_dir():
        parser.error('Claude projects directory not found; set --claude-home to its parent')
    result = collect(root, start, now, tz)
    if args.json:
        print(json.dumps(result, indent=2))
        return
    print(f"Local Claude Code usage: {result['start']} to {result['end']} ({tz})")
    print('Date          Calls   New input  Cache write   Cache read       Output')
    for day, row in result['daily'].items():
        print(f"{day}  {row['calls']:7,}" + ''.join(f'{row[key]:13,}' for key in FIELDS))
    if not result['daily']:
        print('No recorded usage in this period.')
    print(f"Scanned {result['files']} logs; {result['malformed_rows']} malformed rows, "
          f"{result['unreadable_files']} unreadable files. Local estimates, not live quota or billing.")


if __name__ == '__main__':
    main()
