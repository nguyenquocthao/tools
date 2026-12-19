#!/usr/bin/env python3
"""Claude Code 5-hour / weekly quota change per user message; Python 3.11+.

Claude Code transcripts don't record plan quota, so hooks in ~/.claude/settings.json
(UserPromptSubmit, Stop, PreCompact, PostCompact) run `claude_usage.py hook`, which reads the
account usage (GET api.anthropic.com/api/oauth/usage with the Claude Code login) and appends
one line to the snapshot log. The report's "Now" line and `now` reuse the last log row when it
has usage; otherwise `now` or `--live` can fetch and log the current reading. The report pairs each prompt snapshot with the turn's end
snapshot and adds the turn's token totals from the transcript; each compaction in the
transcript gets its own row, bracketed by the snapshots around it. Quota rises between consecutive
snapshots are split over the rows running at the time (attribute()), and time when no turn ran gets a
'[between turns]' row, so the +pp column adds up to the account's usage.
"""
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

CLAUDE_HOME = Path(os.environ.get('CLAUDE_CONFIG_DIR', Path.home() / '.claude'))
LOG = Path(os.environ.get('CLAUDE_USAGE_LOG', CLAUDE_HOME / 'usage' / 'snapshots.jsonl'))
USAGE_URL = 'https://api.anthropic.com/api/oauth/usage'
WINDOWS = (('five_hour', 'five_hour_added_pp'), ('seven_day', 'weekly_added_pp'))
REUSE_SECONDS = 30   # hook: a snapshot this fresh is copied instead of calling the API
# Cache-read price / input price; other models 0.1.
CACHE_READ_PRICE = {'claude-opus-5-5': 0.05, 'claude-sonnet-5-5': 0.05, 'claude-fable-5-2': 0.025,
                    'claude-mythos-5-2': 0.025}


def stamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def fetch_usage(timeout=5):
    """Current plan usage: {'five_hour': {utilization, resets_at}, 'seven_day': {...}}."""
    token = os.environ.get('CLAUDE_USAGE_TOKEN')
    if not token:
        creds = json.loads((CLAUDE_HOME / '.credentials.json').read_text())
        token = creds['claudeAiOauth']['accessToken']
    from _read_api import NoRedirect
    req = urllib.request.Request(USAGE_URL, headers={
        'Authorization': f'Bearer {token}', 'anthropic-beta': 'oauth-2025-04-20',
        'User-Agent': 'claude-code'})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as resp:
        data = json.loads(resp.read())
    return {w: {k: (data.get(w) or {}).get(k) for k in ('utilization', 'resets_at')}
            for w, _ in WINDOWS}


def hook():
    """Hook entry point: never fails, never prints (stdout would reach the model)."""
    now = datetime.now(timezone.utc).isoformat()
    try:
        event = json.load(sys.stdin)
    except ValueError:
        event = {}
    row = dict(time=now, event=event.get('hook_event_name'), session_id=event.get('session_id'),
               transcript_path=event.get('transcript_path'), cwd=event.get('cwd'))
    if event.get('hook_event_name') == 'UserPromptSubmit' and os.environ.get('CLAUDE_USAGE_CAPTURE_PROMPTS') == '1':
        # IDE context (opened file, selection) is prepended to the prompt; keep only the user's words.
        text = re.sub(r'<(ide_\w+)>.*?</\1>', '', event.get('prompt') or '', flags=re.S)
        row['prompt'] = short_message(text)
    # The usage API rate-limits hard (429 for ~20 min after a burst), so reuse a fresh snapshot
    # from any session (the quota is account-wide) instead of calling it again.
    fresh = latest_good_snapshot(REUSE_SECONDS)
    if fresh:
        row.update({w: fresh[w] for w, _ in WINDOWS}, reused_from=fresh['time'])
        append_log(row)
    else:
        call_and_log(row)


def call_and_log(row):
    """Call the usage API, add the result (or the error) to row and append it to the log."""
    try:
        row.update(fetch_usage())
    except (OSError, KeyError, ValueError, urllib.error.URLError) as e:
        row['error'] = f'{type(e).__name__}'
    append_log(row)
    return row


def append_log(row):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(LOG, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'a', encoding='utf-8') as f:
            f.write(json.dumps(row) + '\n')
    except OSError:
        pass


def load_snapshots():
    rows = []
    try:
        with LOG.open() as f:
            for line in f:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    rows.sort(key=lambda r: r['time'])
    return rows


def good(s):
    """Snapshot has quota numbers (the API call didn't fail)."""
    return bool(s) and (s.get('five_hour') or {}).get('utilization') is not None


def log_tail():
    """Rows from the last 16 KB of the log, oldest first."""
    try:
        with LOG.open('rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 16384))
            lines = f.read().decode(errors='replace').splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def latest_good_snapshot(max_age):
    """Newest snapshot with quota numbers if it is under max_age seconds old."""
    now = datetime.now(timezone.utc)
    s = next((r for r in reversed(log_tail()) if good(r)), None)
    return s if s and 0 <= (now - stamp(s['time'])).total_seconds() < max_age else None


def current_snapshot(event, live=False):
    """Usage for the report / `now`: the last log row if it has usage and its 5-hour window hasn't
    reset since, else one API call appended to the log as `event`. Returns (row, source)."""
    rows = log_tail()
    last = rows[-1] if rows else None
    if good(last):
        try:
            reset = stamp(last['five_hour']['resets_at']) <= datetime.now(timezone.utc)
        except (KeyError, TypeError, AttributeError, ValueError):
            reset = False
        if not reset:
            return last, 'last log row'
    if not live:
        return next((s for s in reversed(load_snapshots()) if good(s)), None), "latest recorded (offline)"
    row = call_and_log(dict(time=datetime.now(timezone.utc).isoformat(), event=event))
    if good(row):
        return row, 'live, logged'
    snap = next((s for s in reversed(load_snapshots()) if good(s)), None)
    return snap, f"API failed ({row['error'][:40]}), latest good log row"


def nearest_good(s, snaps, later):
    """s if it has quota numbers, else the nearest one before it (later=False) or after it, from
    any session since the quota is account-wide. Returns (snapshot, substituted)."""
    if s is None or good(s):
        return s, False
    t = stamp(s['time'])
    pool = [x for x in snaps if good(x) and (stamp(x['time']) >= t if later else stamp(x['time']) <= t)]
    if not pool:
        return s, False
    return (pool[0] if later else pool[-1]), True


def same_window(a, b):
    """resets_at carries sub-second jitter between calls; a real reset moves it by hours."""
    try:
        return abs((stamp(a) - stamp(b)).total_seconds()) < 120
    except (TypeError, AttributeError, ValueError):
        return False


def transcript_entries(path, cache):
    """Deduplicated assistant usage per message id from a transcript and its subagents."""
    if path in cache:
        return cache[path]
    files = [(Path(path), True)]
    files += [(p, False) for p in sorted(Path(path).with_suffix('').glob('subagents/*.jsonl'))]
    entries = {}
    for file, main in files:
        try:
            stream = file.open()
        except OSError:
            continue
        with stream:
            for line in stream:
                if '"assistant"' not in line:
                    continue
                try:
                    r = json.loads(line)
                    msg = r.get('message') or {}
                    if r.get('type') != 'assistant' or not msg.get('usage') or not msg.get('id'):
                        continue
                    entries[msg['id']] = dict(time=stamp(r['timestamp']), model=msg.get('model'),
                                              usage=msg['usage'], main=main and not r.get('isSidechain'))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    cache[path] = sorted(entries.values(), key=lambda e: e['time'])
    return cache[path]


def weighted_input(u, model):
    """Prompt tokens priced as uncached input: cache reads are 5% of the input price on Opus/Sonnet 5.5
    (2.5% on Fable 5.2, 10% on older models), cache writes 125% (5-minute TTL) or 200% (1-hour TTL,
    what Claude Code uses). Split unknown -> 125%."""
    read = CACHE_READ_PRICE.get(model, 0.1)
    split = u.get('cache_creation') or {}
    if split:
        write = 1.25 * int(split.get('ephemeral_5m_input_tokens') or 0) + 2 * int(split.get('ephemeral_1h_input_tokens') or 0)
    else:
        write = 1.25 * int(u.get('cache_creation_input_tokens') or 0)
    return int(u.get('input_tokens') or 0) + write + read * int(u.get('cache_read_input_tokens') or 0)


def turn_tokens(path, start, end, cache):
    out = dict(model=None, model_calls=None, context_tokens=None, input_tokens=None,
               weighted_input_tokens=None, output_tokens=None)
    if not path:
        return out
    entries = [e for e in transcript_entries(path, cache)
               if start <= e['time'] and (end is None or e['time'] <= end)]
    if not entries:
        return out
    prompt_in = lambda u: sum(int(u.get(k) or 0) for k in
                              ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'))
    main = [e for e in entries if e['main']]
    models = Counter(e['model'] for e in main or entries if e['model'])
    out.update(model=models.most_common(1)[0][0] if models else None, model_calls=len(entries),
               input_tokens=sum(prompt_in(e['usage']) for e in entries),
               weighted_input_tokens=round(sum(weighted_input(e['usage'], e['model']) for e in entries)),
               output_tokens=sum(int(e['usage'].get('output_tokens') or 0) for e in entries),
               context_tokens=prompt_in(main[-1]['usage']) if main else None)
    return out


def compactions(path):
    """Compaction boundaries in a transcript. The summary call has no usage entry; preTokens is
    the context it read, durationMs how long it took (the boundary is written at the end)."""
    out = []
    try:
        stream = open(path)
    except (OSError, TypeError):
        return out
    with stream:
        for line in stream:
            if '"compact_boundary"' not in line:
                continue
            try:
                r = json.loads(line)
                if r.get('subtype') != 'compact_boundary':
                    continue
                meta = r.get('compactMetadata') or {}
                end = stamp(r['timestamp'])
                out.append(dict(start=end - timedelta(milliseconds=meta.get('durationMs') or 0), end=end,
                                trigger=meta.get('trigger'), tokens=meta.get('preTokens')))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return out


def add_quota(row, a, b, snaps):
    """Quota before/after the row from snapshots a and b (either may be None; a failed one is replaced
    by the nearest good one). The +pp fields are set later by attribute()."""
    a, _ = nearest_good(a, snaps, later=False)
    b, _ = nearest_good(b, snaps, later=True)
    row['quota_approx'] = False
    for window, field in WINDOWS:
        row[f'{window}_before'] = ((a or {}).get(window) or {}).get('utilization')
        row[f'{window}_after'] = ((b or {}).get(window) or {}).get('utilization')
        row[field] = None


def turn_end(p, later, cache, now):
    """(end snapshot, end time) of the turn opened by prompt snapshot p; later = the session's snapshots
    after p. A Stop ends it. Without one (interrupted, Stop hook missing, session killed) it ends at its
    last transcript entry before the next prompt, or now if the transcript was written in the last 15 min,
    so a dead session doesn't count as running for days."""
    end = next((x for x in later if x.get('event') in ('Stop', 'UserPromptSubmit')), None)
    if end and end.get('event') == 'Stop':
        return end, stamp(end['time'])
    start, limit = stamp(p['time']), stamp(end['time']) if end else now
    path = p.get('transcript_path')
    times = [e['time'] for e in (transcript_entries(path, cache) if path else []) if start <= e['time'] <= limit]
    if not end and times and now - times[-1] < timedelta(minutes=15):
        return None, now
    return end, times[-1] if times else (limit if end else start)


def compaction_end(p, cache, now):
    """End of the compaction opened by PreCompact snapshot p when its session logged nothing after it
    (killed mid-compaction): its compact boundary or last transcript entry from p on, or now if that is under
    15 min old (still compacting), so a dead session doesn't count as compacting for days."""
    start, path = stamp(p['time']), p.get('transcript_path')
    times = [start] + [e['time'] for e in (transcript_entries(path, cache) if path else []) if e['time'] >= start]
    times += [c['end'] for c in compactions(path) if c['end'] >= start]
    return now if now - max(times) < timedelta(minutes=15) else max(times)


def busy_spans(snaps, since, now, cache):
    """{(session, start, end): opening snapshot} of every turn (turn_end) and compaction (PreCompact to the
    session's next snapshot, or compaction_end) in the snapshots of all sessions."""
    by_sid = {}
    for s in snaps:
        if stamp(s['time']) >= since - timedelta(hours=6):
            by_sid.setdefault(s.get('session_id'), []).append(s)
    spans = {}
    for sid, ss in by_sid.items():
        for i, s in enumerate(ss):
            if s.get('event') == 'UserPromptSubmit':
                spans[(sid, stamp(s['time']), turn_end(s, ss[i + 1:], cache, now)[1])] = s
            elif s.get('event') == 'PreCompact':
                end = next((x for x in ss[i + 1:] if x.get('event') != 'PreCompact'), None)
                spans[(sid, stamp(s['time']), stamp(end['time']) if end else compaction_end(s, cache, now))] = s
    return spans


def window_added(x, y):
    """Quota added between two good snapshots' window dicts; a different resets_at means the window reset
    (or none was open before: resets_at null), so everything in y is new."""
    if x.get('utilization') is None or y.get('utilization') is None:
        return 0
    if same_window(x.get('resets_at'), y.get('resets_at')):
        return max(0, y['utilization'] - x['utilization'])
    return y['utilization']


def attribute(rows, snaps, session, now, cache):
    """Split the account quota added between each pair of consecutive good snapshots (any session) over
    the turns/compactions running then, by time overlap, so parallel sessions aren't counted twice.
    Time with nothing running becomes '[between turns]' rows (background agents, other clients).
    Sets the +pp fields of rows (quota_approx if a share was split) and returns the gap rows."""
    if not rows:
        return []
    since = min(r['_span'][1] for r in rows)
    pts = [(stamp(s['time']), s) for s in snaps if good(s)]
    first = max((i for i, (t, _) in enumerate(pts) if t <= since), default=0)
    pts = pts[first:]
    if len(pts) < 2:
        return []
    busy = busy_spans(snaps, since, now, cache)
    shown = {r['_span'] for r in rows}
    spans = sorted(set(busy) | shown, key=lambda k: k[1])
    gaps, cur = [], pts[0][0]
    for _, a, b in spans:
        if a > cur:
            gaps.append(('', cur, a))
        cur = max(cur, b)
    if cur < max(now, pts[-1][0]):
        gaps.append(('', cur, max(now, pts[-1][0])))
    share = {k: dict.fromkeys((w for w, _ in WINDOWS), 0.0) for k in spans + gaps}
    split = set()
    for (ta, a), (tb, b) in zip(pts, pts[1:]):
        weights = {k: (min(k[2], tb) - max(k[1], ta)).total_seconds() for k in share}
        weights = {k: w for k, w in weights.items() if w > 0}
        total = sum(weights.values())
        for window, _ in WINDOWS:
            d = window_added(a.get(window) or {}, b.get(window) or {})
            if not d or not total:
                continue
            for k, w in weights.items():
                share[k][window] += d * w / total
                if w < total:
                    split.add(k)
    for r in rows:
        k = r.pop('_span')
        r['quota_approx'] = k in split
        for window, field in WINDOWS:
            r[field] = round(share[k][window], 2)
    # Extra rows so nothing is dropped: gaps, compactions with no transcript boundary (a subagent's,
    # whose transcript isn't read) and turns older than --recent that overlap the shown ones.
    extra = [(k, None) for k in gaps] + [(k, s) for k, s in busy.items() if k not in shown]
    out = []
    for k, opener in extra:
        if max(share[k].values()) < 0.05:
            continue
        # A gap belongs to the session whose snapshot opened it (its turn just ended).
        prev = opener or next((s for s in reversed(snaps) if s.get('session_id') and stamp(s['time']) <= k[1]), {})
        sid = prev.get('session_id')
        if session and not (sid or '').startswith(session):
            continue
        compact = prev.get('event') == 'PreCompact'
        label = '[between turns]' if opener is None else '[compact]' if compact else prev.get('prompt', '')
        row = dict(timestamp=k[1].isoformat(), session_id=sid, cwd=prev.get('cwd'), user_message=label,
                   end_event='pending' if k[2] >= now else 'gap' if opener is None else 'compact' if compact else 'Stop',
                   quota_approx=k in split)
        row.update(turn_tokens(None if compact else prev.get('transcript_path'), k[1], k[2], cache))
        for window, field in WINDOWS:
            row[f'{window}_before'] = row[f'{window}_after'] = None
            row[field] = round(share[k][window], 2)
        out.append(row)
    return out


def prompt_row(p, snaps, cache, now):
    start = stamp(p['time'])
    # Compaction snapshots don't end a turn.
    later = [s for s in snaps if s.get('session_id') == p.get('session_id') and stamp(s['time']) > start]
    end, end_time = turn_end(p, later, cache, now)
    row = dict(timestamp=p['time'], session_id=p.get('session_id'), cwd=p.get('cwd'),
               user_message=p.get('prompt', ''), end_event=(end or {}).get('event') or 'pending',
               _span=(p.get('session_id'), start, end_time))
    row.update(turn_tokens(p.get('transcript_path'), start, stamp(end['time']) if end else None, cache))
    add_quota(row, p, end, snaps)
    return row


def compact_row(c, snaps, cache):
    same = [s for s in snaps if s.get('session_id') == c['session_id']]
    slack = timedelta(seconds=2)
    # With the PreCompact/PostCompact hooks these bracket the compaction; without, the nearest
    # snapshots around it (the previous Stop and the next prompt).
    before = next((s for s in reversed(same) if stamp(s['time']) <= c['start'] + slack), None)
    after = next((s for s in same if stamp(s['time']) >= c['end'] - slack
                  and s.get('event') != 'PreCompact'), None)
    earlier = [e for e in transcript_entries(c['transcript_path'], cache) if e['main'] and e['time'] < c['start']]
    label = '/compact' if c['trigger'] == 'manual' else f"{c['trigger'] or '?'} compact"
    row = dict(timestamp=c['start'].isoformat(), session_id=c['session_id'], cwd=(before or after or {}).get('cwd'),
               user_message=f'[{label}]', end_event=(after or {}).get('event') or 'boundary',
               model=earlier[-1]['model'] if earlier else None, model_calls=1,
               context_tokens=c['tokens'], input_tokens=c['tokens'], weighted_input_tokens=None,
               output_tokens=None,
               # No snapshot after it (session ended): the boundary is written when the compaction finishes.
               _span=(c['session_id'], stamp(before['time']) if before else c['start'],
                      stamp(after['time']) if after else c['end']))
    add_quota(row, before, after, snaps)
    return row


def recent_messages(limit, session=None, since=None):
    """The latest `limit` prompts/compactions (all of them from `since` on when since is set), plus
    attribute()'s gap rows."""
    snaps = load_snapshots()   # all sessions: failed snapshots fall back to any session's
    mine = [s for s in snaps if session is None or (s.get('session_id') or '').startswith(session)]
    items = [(stamp(s['time']), 'prompt', s) for s in mine if s.get('event') == 'UserPromptSubmit']
    paths = {s['transcript_path']: s.get('session_id') for s in mine if s.get('transcript_path')}
    for path, sid in paths.items():
        items += [(c['start'], 'compact', dict(c, session_id=sid, transcript_path=path))
                  for c in compactions(path)]
    items.sort(key=lambda i: i[0])
    items = [i for i in items if i[0] >= since] if since else items[-limit:]
    cache, now = {}, datetime.now(timezone.utc)
    rows = [prompt_row(x, snaps, cache, now) if kind == 'prompt' else compact_row(x, snaps, cache)
            for _, kind, x in items]
    rows += attribute(rows, snaps, session, now, cache)
    return sorted(rows, key=lambda r: stamp(r['timestamp']), reverse=True)


def short_message(text, width=100):
    text = ' '.join(text.split())
    return text if len(text) <= width else text[:width - 1] + '…'


def window_start(usage):
    """Start of the open 5-hour window of a snapshot (resets_at - 5h), or None if none is open."""
    try:
        reset = stamp(usage['five_hour']['resets_at'])
    except (KeyError, TypeError, AttributeError, ValueError):
        return None
    return reset - timedelta(hours=5) if reset > datetime.now(timezone.utc) else None


def current_usage(tz, snapshot):
    """One line from current_snapshot()'s (usage, source)."""
    usage, source = snapshot
    if not usage:
        return f'Now: unknown ({source}: none)'
    source += ' ' + stamp(usage['time']).astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')
    parts = []
    for window, name in (('five_hour', '5h'), ('seven_day', 'Week')):
        w = usage.get(window) or {}
        value = f"{w['utilization']:.0f}%" if w.get('utilization') is not None else '?'
        try:
            value += ' (resets ' + stamp(w['resets_at']).astimezone(tz).strftime('%a %H:%M') + ')'
        except (KeyError, TypeError, AttributeError, ValueError):
            pass
        parts.append(f'{name} {value}')
    return f"Now: {', '.join(parts)}  [{source}]"


def window_ratio(tz, days=7):
    """5h pp per weekly pp: the rises of both windows summed over consecutive good snapshot pairs (any
    session, last `days`) where neither window reset."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    snaps = [s for s in load_snapshots() if good(s) and (s.get('seven_day') or {}).get('utilization') is not None
             and stamp(s['time']) >= since]
    added_5h = added_week = 0
    for a, b in zip(snaps, snaps[1:]):
        if all(same_window(a[w].get('resets_at'), b[w].get('resets_at')) for w, _ in WINDOWS):
            added_5h += window_added(a['five_hour'], b['five_hour'])
            added_week += window_added(a['seven_day'], b['seven_day'])
    if added_week < 5:   # whole-percent steps: fewer is mostly rounding
        return f'1% of Week ≈ ? of 5h (only +{added_week:.0f} weekly pp in the last {days} days of snapshots)'
    ratio = added_5h / added_week
    line = (f'1% of Week ≈ {ratio:.1f}% of 5h; a full 5h window ≈ {100 / ratio:.0f}% of Week  '
            f'[+{added_5h:.0f} 5h pp / +{added_week:.0f} weekly pp since '
            f"{stamp(snaps[0]['time']).astimezone(tz).strftime('%Y-%m-%d %H:%M')}]")
    week = snaps[-1]['seven_day']
    if week.get('resets_at') and stamp(week['resets_at']) > datetime.now(timezone.utc):   # not reset since
        line += f"\nWeek left {100 - week['utilization']:.0f}% ≈ {(100 - week['utilization']) * ratio / 100:.1f} full 5h windows"
    return line


def parse_since(value):
    """'7d' / '36h' or an ISO date/time (UTC unless it has an offset)."""
    m = re.fullmatch(r'(\d+)([dh])', value)
    if m:
        return datetime.now(timezone.utc) - timedelta(**{'days' if m[2] == 'd' else 'hours': int(m[1])})
    t = datetime.fromisoformat(value)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def summarize(rows, since, tz, top=15):
    """Totals for the weekly review: +pp by project and session, the costliest prompts, and the weighting
    check (weighted tokens per weekly pp, output-heavy turns vs the rest). Returns a JSON-able dict."""
    snaps = [s for s in load_snapshots() if good(s)]
    first = next((s['time'] for s in snaps if stamp(s['time']) >= since), None)
    pp = lambda r, f: r.get(f) or 0
    units = lambda r: (r.get('weighted_input_tokens') or 0) + 5 * (r.get('output_tokens') or 0)
    total = {f: round(sum(pp(r, f) for r in rows), 1) for _, f in WINDOWS}

    def group(key):
        out = {}
        for r in rows:
            g = out.setdefault(key(r), dict(weekly_added_pp=0.0, five_hour_added_pp=0.0, prompts=0, units=0,
                                             first_message=None))
            for _, f in WINDOWS:
                g[f] += pp(r, f)
            g['units'] += units(r)
            if not r['user_message'].startswith('['):
                g['prompts'] += 1
                g['first_message'] = short_message(r['user_message'], 70)   # rows are newest first
        for g in out.values():
            for _, f in WINDOWS:
                g[f] = round(g[f], 1)
        return dict(sorted(out.items(), key=lambda kv: -kv[1]['weekly_added_pp']))

    by_project = group(lambda r: Path(r.get('cwd') or '?').name)
    by_session = group(lambda r: (r.get('session_id') or '?')[:8])
    prompts = sorted((r for r in rows if pp(r, 'weekly_added_pp')), key=lambda r: -r['weekly_added_pp'])[:top]
    # Only rows that didn't share a quota step: a shared step is split by time, not by tokens.
    check = {}
    for r in rows:
        if r.get('quota_approx') or not pp(r, 'weekly_added_pp') or not units(r):
            continue
        k = 'output > 30% of units' if 5 * (r.get('output_tokens') or 0) / units(r) > 0.3 else 'output <= 30%'
        c = check.setdefault(k, dict(rows=0, units=0, weekly_added_pp=0.0))
        c['rows'] += 1
        c['units'] += units(r)
        c['weekly_added_pp'] += r['weekly_added_pp']
    for c in check.values():
        c['units_per_weekly_pp'] = round(c['units'] / c['weekly_added_pp'])
    return dict(since=since.isoformat(), first_snapshot=first, total=total,
                units_per_weekly_pp=round(sum(map(units, rows)) / total['weekly_added_pp'])
                if total['weekly_added_pp'] else None,
                window_ratio=window_ratio(tz), by_project=by_project,
                by_session=dict(list(by_session.items())[:top]),
                top_prompts=[dict(time=stamp(r['timestamp']).astimezone(tz).strftime('%Y-%m-%d %H:%M'),
                                  session=(r.get('session_id') or '?')[:8],
                                  project=Path(r.get('cwd') or '?').name,
                                  weekly_added_pp=r['weekly_added_pp'], five_hour_added_pp=r['five_hour_added_pp'],
                                  context_tokens=r.get('context_tokens'), units=units(r),
                                  user_message=short_message(r['user_message'], 90)) for r in prompts],
                weighting_check=check)


def print_summary(s, tz):
    local = lambda t: stamp(t).astimezone(tz).strftime('%Y-%m-%d %H:%M')
    print(f"Plan usage since {local(s['since'])}: Week +{s['total']['weekly_added_pp']} pp, "
          f"5h +{s['total']['five_hour_added_pp']} pp")
    if not s['first_snapshot']:
        print('No snapshots in that span.')
        return
    if stamp(s['first_snapshot']) - stamp(s['since']) > timedelta(hours=6):
        print(f"Partial: snapshots start {local(s['first_snapshot'])}")
    print(s['window_ratio'])
    for title, key in (('By project', 'by_project'), ('By session (top)', 'by_session')):
        print(f'\n{title}:  Week pp   5h pp  prompts  units(M)')
        for name, g in s[key].items():
            print(f"  {name[:24]:24} {g['weekly_added_pp']:6.1f} {g['five_hour_added_pp']:7.1f} {g['prompts']:8} "
                  f"{g['units'] / 1e6:9.1f}" + (f"  {g['first_message']}" if key == 'by_session' else ''))
    print('\nCostliest prompts:  Week pp  5h pp   context  session   project')
    for p in s['top_prompts']:
        print(f"  {p['time']} {p['weekly_added_pp']:6.1f} {p['five_hour_added_pp']:6.1f} "
              f"{p['context_tokens'] or 0:9,}  {p['session']}  {p['project'][:20]:20} {p['user_message']}")
    print(f"\nWeighting check (units = weighted input + 5 x output; all rows {s['units_per_weekly_pp'] or 0:,} "
          'per Week pp). Rows that had a quota step to themselves:')
    for k, c in sorted(s['weighting_check'].items()):
        print(f"  {k:24} {c['rows']:4} rows  {c['units_per_weekly_pp']:>12,} units per Week pp")
    print('Fewer units per pp for output-heavy rows = output weighs more than 5x in the plan (or cache reads less).')


def quota_weeks(snaps):
    """Weekly quota windows from good snapshots' seven_day.resets_at, oldest first: dicts with start
    (resets_at - 7 days, or the previous window's early reset), end (the reset) and used_pct (the last
    utilization recorded in the window)."""
    weeks = []
    for s in snaps:
        w = s.get('seven_day') or {}
        try:
            reset = stamp(w['resets_at'])
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
        if not weeks or not same_window(weeks[-1]['resets_at'], w['resets_at']):
            weeks.append(dict(start=reset - timedelta(days=7)))
            if len(weeks) > 1:   # an early reset ends the previous window before its scheduled time
                weeks[-2]['end'] = min(weeks[-2]['end'], weeks[-1]['start'])
        weeks[-1].update(resets_at=w['resets_at'], end=reset, used_pct=w.get('utilization'))
    return weeks


def period_totals(by, since, session, tz):
    """--daily / --weekly: the report's rows (prompts, compactions, [between turns]) summed per local day
    or per weekly quota window, from `since` (aligned down to the day / window start). Returns a JSON-able
    dict; a row counts in the period where it started."""
    now = datetime.now(timezone.utc)
    snaps = [s for s in load_snapshots() if good(s)]
    weeks = quota_weeks(snaps)
    if by == 'day':
        since = since or now - timedelta(days=13)
        since = since.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        since = since or now - timedelta(days=21)
        since = next((w['start'] for w in weeks if w['start'] <= since < w['end']), since)
    first_snapshot = next((stamp(s['time']) for s in snaps), None)
    week_pct = {}   # day -> weekly utilization at its last snapshot
    for s in snaps:
        if (s.get('seven_day') or {}).get('utilization') is not None:
            week_pct[f"{stamp(s['time']).astimezone(tz):%Y-%m-%d}"] = s['seven_day']['utilization']
    out = {}
    for r in recent_messages(None, session, since):
        t = stamp(r['timestamp'])
        if by == 'day':
            key = f'{t.astimezone(tz):%Y-%m-%d}'
            start, end, used = None, None, week_pct.get(key)
        else:
            w = next((w for w in weeks if w['start'] <= t < w['end']), None)
            if w is None:
                key, start, end, used = '?', None, None, None
            else:
                start, end, used = w['start'].astimezone(tz), w['end'].astimezone(tz), w['used_pct']
                key = start.isoformat()
        g = out.setdefault(key, dict(start=start and start.isoformat(), end=end and end.isoformat(),
                                     prompts=0, model_calls=0, input_tokens=0, weighted_input_tokens=0,
                                     output_tokens=0, five_hour_added_pp=0.0, weekly_added_pp=0.0,
                                     week_used_pct=used,
                                     partial=bool(start and first_snapshot and first_snapshot > start)))
        if not r['user_message'].startswith('['):
            g['prompts'] += 1
        for f in ('model_calls', 'input_tokens', 'weighted_input_tokens', 'output_tokens'):
            g[f] += r.get(f) or 0
        for _, f in WINDOWS:
            g[f] += r.get(f) or 0
    for g in out.values():
        for _, f in WINDOWS:
            g[f] = round(g[f], 1)
    if by == 'day' and first_snapshot:
        for key, g in out.items():
            g['partial'] = key == f'{first_snapshot.astimezone(tz):%Y-%m-%d}'
    return dict(by=by, since=since.isoformat(), first_snapshot=first_snapshot and first_snapshot.isoformat(),
                periods=dict(sorted(out.items())))


def print_periods(p, tz):
    day = p['by'] == 'day'
    label = (lambda k, g: k) if day else (lambda k, g: k if k == '?' else
                                          f"{stamp(g['start']):%Y-%m-%d %H:%M} → {stamp(g['end']):%Y-%m-%d %H:%M}")
    width = 10 if day else 35
    print(f"{'Date' if day else 'Quota week (start → reset)':{width}}  Prompts    Calls        Input       Output"
          '    5h +pp  Week +pp  Week %')
    total = Counter()
    for k, g in p['periods'].items():
        used = f"{g['week_used_pct']:.0f}%" if g['week_used_pct'] is not None else '?'
        print(f"{label(k, g):{width}}  {g['prompts']:7,} {g['model_calls']:8,} {g['weighted_input_tokens']:12,} "
              f"{g['output_tokens']:12,} {g['five_hour_added_pp']:9.1f} {g['weekly_added_pp']:9.1f}  {used:>6}"
              + ('  [partial]' if g['partial'] else ''))
        total.update({f: g[f] for f in ('prompts', 'model_calls', 'weighted_input_tokens', 'output_tokens',
                                        'five_hour_added_pp', 'weekly_added_pp')})
    if not p['periods']:
        print(f'No prompt snapshots since {p["since"]} in {LOG}.')
        return
    print(f"{'Total':{width}}  {total['prompts']:7,} {total['model_calls']:8,} {total['weighted_input_tokens']:12,} "
          f"{total['output_tokens']:12,} {total['five_hour_added_pp']:9.1f} {total['weekly_added_pp']:9.1f}")
    print('\nRows (prompts, compactions, [between turns]) are counted in the period where they started; +pp is split')
    print('between rows as in the default report. Input = uncached-input price equivalent; Calls/Input/Output include')
    print('subagents. Week % = weekly utilization at the ' + ('day\'s last snapshot.' if day else
          'window\'s last snapshot (the current one: now). An early reset ends a window before its scheduled time.'))
    print(f"[partial] = the snapshot log starts inside the period ({p['first_snapshot']}), so it undercounts.")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', nargs='?', choices=['hook', 'now'],
                        help='hook: record a snapshot (stdin = hook JSON); now: print current usage '
                             '(last log row, else one logged API call)')
    parser.add_argument('--recent', type=int, metavar='N',
                        help='show the latest N user messages (default: every message since the current 5h '
                             'window opened; the latest 10 if none is open)')
    parser.add_argument('--since', type=parse_since, metavar='7d|36h|DATE',
                        help='every message from then on (replaces --recent)')
    totals = parser.add_mutually_exclusive_group()
    totals.add_argument('--summary', action='store_true',
                        help='totals instead of rows: +pp by project/session, costliest prompts, weighting '
                             'check (weekly review; default --since 7d)')
    totals.add_argument('--daily', action='store_true',
                        help='one row per local day: prompts, calls, tokens, 5h/Week +pp, Week %% at day end '
                             '(default: the last 14 days; --since aligns to midnight)')
    totals.add_argument('--weekly', action='store_true',
                        help='one row per weekly quota window (start to reset), same columns '
                             '(default: from the window open 21 days ago; --since aligns to its window)')
    parser.add_argument('--top', type=int, default=15, help='--summary: sessions/prompts listed (default 15)')
    parser.add_argument('--session', help='only this session id (prefix)')
    parser.add_argument('--timezone', default='UTC')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--live', action='store_true', help='allow the default report to refresh quota from the API')
    parser.add_argument('--include-prompts', action='store_true', help='show prompt excerpts if they were captured; output may be private')
    args = parser.parse_args()
    if args.command == 'hook':
        return hook()
    if args.command == 'now':
        usage, source = current_snapshot('now', live=True)
        print(json.dumps(dict({w: (usage or {}).get(w) for w, _ in WINDOWS},
                              time=(usage or {}).get('time'), source=source), indent=2))
        return
    if args.recent is not None and args.recent < 1:
        parser.error('--recent must be positive')
    try:
        tz = timezone.utc if args.timezone == 'UTC' else ZoneInfo(args.timezone)
    except KeyError:
        parser.error('unknown timezone')
    def private(rows):
        if args.include_prompts:
            return rows
        return [dict(r, user_message=r['user_message'] if r.get('user_message') in ('[between turns]', '[compact]', '[/compact]') else '') for r in rows]

    if args.summary:
        since = args.since or parse_since('7d')
        s = summarize(private(recent_messages(None, args.session, since)), since, tz, args.top)
        print(json.dumps(s, indent=2, default=lambda value: value.isoformat())) if args.json else print_summary(s, tz)
        return
    if args.daily or args.weekly:
        p = period_totals('day' if args.daily else 'week', args.since, args.session, tz)
        print(json.dumps(p, indent=2, default=lambda value: value.isoformat())) if args.json else print_periods(p, tz)
        return
    since = args.since
    if args.json and (since or args.recent):
        now_line = None
    else:   # first, so its snapshot is in the +pp split
        snapshot = current_snapshot('report', live=args.live)
        now_line = current_usage(tz, snapshot)
        if not since and not args.recent:
            since = window_start(snapshot[0])
    rows = private(recent_messages(args.recent or 10, args.session, since))
    if args.json:
        print(json.dumps(rows, indent=2, default=lambda value: value.isoformat()))
        return
    if not rows:
        print(f'No prompt snapshots in {LOG}. Are the UserPromptSubmit/Stop hooks installed?')
        return
    num = lambda v, w: f'{v:{w},}' if v is not None else f'{"?":>{w}}'
    pp = lambda v, approx: (f'{("~" if approx else "") + f"{v:.1f}".removesuffix(".0"):>8}'
                            if v is not None else f'{"?":>8}')
    print('Time                 Session  Model                Calls      Context        Input       Output'
          '   5h +pp  Week +pp  User message')
    for r in rows:
        date = stamp(r['timestamp']).astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')
        print(f"{date}  {(r['session_id'] or '?')[:8]:8} {r['model'] or '?':20} "
              f"{num(r['model_calls'], 5)} {num(r['context_tokens'], 12)} {num(r['weighted_input_tokens'], 12)} "
              f"{num(r['output_tokens'], 12)} {pp(r['five_hour_added_pp'], r['quota_approx'])}  {pp(r['weekly_added_pp'], r['quota_approx'])}"
              f"  {r['user_message']}" + ('  [pending]' if r['end_event'] == 'pending' else ''))
    print(f'\n{now_line}\n{window_ratio(tz)}\n')
    print('5h/Week +pp = account quota percentage points added while the row ran (a turn: prompt to Stop; with')
    print('no Stop, to its last transcript entry). Each rise between two consecutive snapshots (any session) is')
    print('split over the rows running then by time overlap, so parallel sessions are not counted twice and')
    print('the column adds up to Now since the window opened (rows shown cover that span). [between turns]')
    print('rows: quota spent while no turn ran (background agents of the session whose turn just ended, other')
    print('clients); their Calls/Input/Output are that session\'s transcript in the gap. The API reports whole')
    print('percents, so a step is shared out as fractions. ~ = the row shared a step with another row or a')
    print('gap (estimate by time). ? = no good snapshots around the row. [compact] = PreCompact to PostCompact')
    print('hooks with no compaction in the main transcript (a subagent compacting).')
    print(f'The hook copies a snapshot under {REUSE_SECONDS} s old instead of calling the API ("reused_from" in the log).')
    print('Now = the latest logged usage; --live allows a refresh from the API.')
    print('Input = prompt tokens priced as uncached input: cache reads x0.05 (Opus/Sonnet 5.5), cache writes')
    print('x2 (1-hour cache) or x1.25 (5-minute). Raw total: input_tokens in --json. Output = raw tokens')
    print('(each costs 5x an input token). Calls/Input/Output include subagents.')
    print('[/compact] rows: Context = what the summary call read (cache split not logged); output not logged. Without the')
    print('PreCompact/PostCompact hooks the +pp spans from the previous reply to the next message.')
    print(f'Snapshots: {LOG}')


if __name__ == '__main__':
    main()
