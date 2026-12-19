#!/usr/bin/env python3
"""Read-only local Codex usage and latest recorded context; Python 3.11+."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
from zoneinfo import ZoneInfo

FIELDS = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens',
          'reasoning_output_tokens', 'total_tokens')
REPORT_FIELDS = FIELDS + ('user_messages', 'model_calls', 'legacy_usage_events')


def weighted_input(input_tokens, cached_input_tokens, cache_write_input_tokens, model):
    """Input-price-equivalent tokens; cache writes assume the default 30-minute lifetime."""
    read_rate = 0.05 if model in ('gpt-6.1-sol', 'gpt-6.1-terra') else 0.1
    uncached = input_tokens - cached_input_tokens - cache_write_input_tokens
    if uncached < 0:
        return None
    return uncached + read_rate * cached_input_tokens + 1.25 * cache_write_input_tokens


def stamp(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.utcoffset() is None:
        raise ValueError('rollout timestamp must include a timezone')
    return result


def checked_usage(value):
    """Validate before changing counters or marking a response as seen."""
    if not isinstance(value, dict):
        raise ValueError('usage must be an object')
    for field in FIELDS:
        if field in value and (type(value[field]) is not int or value[field] < 0):
            raise ValueError('token counts must be nonnegative integers')
    return value


def checked_limits(value):
    """Keep valid windows independently; a bad window must not poison its peer."""
    result = {}
    if not isinstance(value, dict):
        return result
    for name in ('primary', 'secondary'):
        window = value.get(name)
        if not isinstance(window, dict):
            continue
        percent, reset = window.get('used_percent'), window.get('resets_at')
        if type(percent) not in (int, float) or not math.isfinite(percent) or not 0 <= percent <= 100:
            continue
        if reset is not None:
            try:
                if type(reset) not in (int, float) or not math.isfinite(reset):
                    raise ValueError('invalid reset timestamp')
                datetime.fromtimestamp(reset, ZoneInfo('UTC'))
            except (ValueError, OverflowError, OSError):
                reset = None
        result[name] = dict(used_percent=percent, resets_at=reset)
    return result


def rollout_records(path, warnings, now=None):
    """Skip broken/partial records before they can mutate aggregation state."""
    try:
        with path.open(encoding='utf-8', errors='replace') as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                    time = stamp(record['timestamp'])
                    if now is not None and time > now:
                        continue
                    payload = record.get('payload') or {}
                    if not isinstance(payload, dict):
                        raise ValueError('payload must be an object')
                    for field in ('id', 'session_id', 'turn_id', 'response_id'):
                        if payload.get(field) is not None and not isinstance(payload[field], str):
                            raise ValueError('IDs must be strings')
                    if record.get('type') == 'token_usage_record':
                        checked_usage(payload.get('usage'))
                    if record.get('type') == 'event_msg' and payload.get('type') == 'token_count':
                        payload['rate_limits'] = checked_limits(payload.get('rate_limits'))
                        info = payload.get('info')
                        if info is not None:
                            try:
                                if not isinstance(info, dict):
                                    raise ValueError('info must be an object')
                                for field in ('total_token_usage', 'last_token_usage'):
                                    if info.get(field) is not None:
                                        checked_usage(info[field])
                            except ValueError:
                                warnings['malformed_records'] += 1
                                payload['info'] = None
                    record['payload'] = payload
                    yield record
                except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                    warnings['malformed_records'] += 1
    except OSError:
        warnings['unreadable_files'] += 1


def same_reset(left, right):
    return left is not None and right is not None and abs(left - right) <= 60


def clean_rate_samples(samples):
    """Ignore delayed readings of windows already superseded by a reset."""
    states, result = {}, []
    for time, key, limits in sorted(samples, key=lambda sample: sample[0]):
        accepted = {}
        for name, window in limits.items():
            reset = window['resets_at']
            state = states.setdefault(name, dict(window=None, aliases=[], retired=[]))
            if reset is not None and any(same_reset(reset, old) for old in state['retired']):
                continue
            previous = state['window']
            if previous and reset is not None and previous['resets_at'] is not None:
                changed = not same_reset(reset, previous['resets_at'])
                if changed and (time.timestamp() >= previous['resets_at']
                                or window['used_percent'] < previous['used_percent']):
                    state['retired'].extend(state['aliases'])
                    state['aliases'] = []
            if reset is not None:
                if not any(same_reset(reset, old) for old in state['aliases']):
                    state['aliases'].append(reset)
                state['window'] = window
            accepted[name] = window
        if accepted:
            result.append((time, key, accepted))
    return result


def turn_key(session, turn):
    # Turn IDs survive copied fork history; the containing rollout ID does not.
    return (None, turn) if turn is not None else (session, None)


def response_key(payload, session, timestamp):
    if payload.get('response_id'):
        return ('response', payload['response_id'])
    return ('record', payload.get('turn_id') or payload.get('session_id') or session,
            timestamp, json.dumps(payload['usage'], sort_keys=True))


def empty_turn(model=None, reasoning_effort=None):
    return dict(model=model, reasoning_effort=reasoning_effort,
                context_tokens=None, input_tokens=None, cached_input_tokens=None,
                cache_write_input_tokens=None, weighted_input_tokens=None,
                weighted_input_complete=True, output_tokens=None,
                legacy_input=None, legacy_cached_input=None,
                legacy_cache_write_input=None, legacy_output=None, model_calls=None,
                context_recorded_at=None)


def update_context(turn, timestamp, tokens):
    if tokens is not None and (turn['context_recorded_at'] is None
                              or timestamp >= turn['context_recorded_at']):
        turn['context_tokens'] = tokens
        turn['context_recorded_at'] = timestamp


def user_message(payload, model, active):
    """Return real message text and turn ID, excluding injected/imported records."""
    if payload.get('role') != 'user' or model == 'codex-auto-review':
        return None
    text = ' '.join(c.get('text', '') for c in payload.get('content', [])
                    if isinstance(c, dict))
    if text.lstrip().startswith(('<environment_context>', '<recommended_plugins>',
                                '# AGENTS.md instructions', '<permissions instructions>',
                                '<task-notification>', '<subagent_notification>')):
        return None
    metadata = payload.get('internal_chat_message_metadata_passthrough') or {}
    turn = metadata.get('turn_id', active)
    if isinstance(turn, str) and turn.startswith('external-import-turn-'):
        return None
    return text, turn


def report(home, tz, days, now=None):
    now = (now or datetime.now(tz)).astimezone(tz)
    first = now.date() - timedelta(days=days - 1)
    daily = defaultdict(lambda: dict.fromkeys(REPORT_FIELDS, 0))
    token_events = []
    messages = {}
    seen = set()
    latest = None
    latest_limits = {}
    daily_limit_samples = {}
    weekly_limit_history = []
    rate_samples = []
    warnings = defaultdict(int)
    files = sorted(set(home.glob('sessions/**/*.jsonl')) |
                   set(home.glob('archived_sessions/**/*.jsonl')))
    for path in files:
        records, legacy = [], []
        context, session, active = {}, str(path), None
        for r in rollout_records(path, warnings, now):
            try:
                p = r.get('payload') or {}
                kind = r.get('type')
                if kind == 'session_meta':
                    session = p.get('id', session)
                elif kind == 'turn_context':
                    context = {k: p.get(k) for k in
                               ('model', 'effort')}
                    active = p.get('turn_id', active)
                elif kind == 'event_msg' and p.get('type') == 'task_started':
                    active = p.get('turn_id', active)
                elif kind == 'response_item':
                    message = user_message(p, context.get('model'), active)
                    if message is not None:
                        text, message_turn = message
                        key = p.get('id') or (message_turn or session, r['timestamp'], text)
                        messages.setdefault(key, r['timestamp'])
                elif kind == 'token_usage_record':
                    records.append((r['timestamp'], dict(p, turn_id=p.get('turn_id') or active)))
                elif kind == 'event_msg' and p.get('type') == 'token_count':
                    rate_samples.append((stamp(r['timestamp']), r['timestamp'], p['rate_limits']))
                    info = p.get('info')
                    if not info:
                        continue
                    t = stamp(r['timestamp'])
                    legacy.append((r['timestamp'], info, active))
                    if latest is None or t > stamp(latest['timestamp']):
                        latest = dict(timestamp=r['timestamp'], model=context.get('model'),
                                      model_context_window=info.get('model_context_window'),
                                      last_token_usage={k: info['last_token_usage'][k] for k in FIELDS
                                                        if isinstance(info.get('last_token_usage'), dict)
                                                        and k in info['last_token_usage']})
            except (ValueError, KeyError, TypeError, AttributeError):
                warnings['malformed_records'] += 1
        # Prefer individual requests for each turn. A rollout may contain older
        # legacy-only turns followed by modern ones after an app update.
        events = []
        modern_turns = {p.get('turn_id') for _, p in records}
        for timestamp, p in records:
            events.append((timestamp, p['usage'], response_key(p, session, timestamp), True))
        previous = dict.fromkeys(FIELDS, 0)
        estimated_legacy = False
        for timestamp, info, turn_id in legacy:
            total = info.get('total_token_usage')
            if not total:
                continue
            if total.get('total_tokens', 0) < previous['total_tokens']:
                usage = info.get('last_token_usage') or {}
                counter_reset = True
            else:
                usage = {k: max(0, total.get(k, 0) - previous[k]) for k in FIELDS}
                counter_reset = False
            previous = {k: total.get(k, 0) for k in FIELDS}
            # Without turn IDs we cannot safely distinguish legacy snapshots of
            # modern requests, so retain the conservative per-rollout fallback.
            if records and (turn_id is None or None in modern_turns or turn_id in modern_turns):
                continue
            if counter_reset:
                warnings['legacy_counter_resets'] += 1
            key = ('legacy', turn_key(session, turn_id), timestamp, tuple(previous.values()))
            events.append((timestamp, usage, key, False))
            estimated_legacy = True
        if estimated_legacy:
            warnings['legacy_files_estimated_from_counter_deltas'] += 1
        for timestamp, usage, key, modern in events:
            if key in seen:
                continue
            seen.add(key)
            try:
                day = stamp(timestamp).astimezone(tz).date()
                if not first <= day <= now.date():
                    continue
                values = {k: max(0, int(usage.get(k, 0))) for k in FIELDS}
                if 'total_tokens' not in usage:
                    values['total_tokens'] = values['input_tokens'] + values['output_tokens']
            except (ValueError, TypeError, AttributeError):
                warnings['invalid_usage_records'] += 1
                continue
            if values['total_tokens'] != values['input_tokens'] + values['output_tokens']:
                warnings['recorded_total_differs_from_input_plus_output'] += 1
            for k, value in values.items():
                daily[str(day)][k] += value
            values['model_calls'] = int(modern)
            values['legacy_usage_events'] = int(not modern and any(values.values()))
            daily[str(day)]['model_calls'] += values['model_calls']
            daily[str(day)]['legacy_usage_events'] += values['legacy_usage_events']
            token_events.append((stamp(timestamp), values))
    for timestamp in messages.values():
        event_at = stamp(timestamp)
        day = event_at.astimezone(tz).date()
        if first <= day <= now.date():
            daily[str(day)]['user_messages'] += 1
            token_events.append((event_at, dict(user_messages=1)))
    for time, recorded_at, limits in clean_rate_samples(rate_samples):
        for name, window in limits.items():
            sample = dict(timestamp=recorded_at, **window)
            latest_limits[name] = sample
            if name == 'secondary':
                weekly_limit_history.append(sample)
                if first <= time.astimezone(tz).date() <= now.date():
                    daily_limit_samples[str(time.astimezone(tz).date())] = sample
    # Keep reset boundaries separate from rounded percentage readings. A shifted
    # reset timestamp alone is not evidence that the quota was replenished.
    periods = []
    daily_added = defaultdict(float)
    daily_observed = set()
    samples = sorted(weekly_limit_history, key=lambda item: stamp(item['timestamp']))
    for sample in samples:
        observed_at = stamp(sample['timestamp'])
        reset_at = sample['resets_at']
        if not isinstance(reset_at, (int, float)) or observed_at > now:
            continue
        percent = sample['used_percent']
        previous = periods[-1] if periods else None
        changed = previous and abs(reset_at - previous['reset_at']) > 60
        reset = changed and (observed_at.timestamp() >= previous['reset_at']
                             or percent < previous['last_percent'])
        if previous is None or reset:
            start = datetime.fromtimestamp(reset_at, tz) - timedelta(days=7)
            # For an early reset, prefer its inferred time when it falls between
            # the last old reading and the first new one; otherwise use observation.
            if previous and not previous['latest_at'] < start <= observed_at:
                start = observed_at.astimezone(tz)
            periods.append(dict(start=start, reset_at=reset_at,
                                latest_at=observed_at, last_percent=percent,
                                added=0.0, observed=False))
            # First-ever reading has no baseline. A witnessed reset starts at zero.
            increase = percent if reset else None
        else:
            increase = percent - previous['last_percent']
        period = periods[-1]
        period.update(reset_at=reset_at, latest_at=observed_at, last_percent=percent)
        date = str(observed_at.astimezone(tz).date())
        if increase is not None:
            daily_observed.add(date)
            daily_added[date] += increase
            period['observed'] = True
            period['added'] += increase
        if first <= observed_at.astimezone(tz).date() <= now.date():
            daily[date]  # Include quota-only days, even without token records.
    starts = [period['start'] for period in periods]
    weekly_rows = {}
    for index, period in enumerate(periods):
        end = datetime.fromtimestamp(period['reset_at'], tz)
        if index + 1 < len(periods):
            end = min(end, periods[index + 1]['start'])
        period['end'] = end
        period['key'] = period['start'].isoformat()
        if first <= period['latest_at'].astimezone(tz).date() <= now.date():
            weekly_rows[period['key']] = dict.fromkeys(REPORT_FIELDS, 0)
    for event_at, values in token_events:
        index = bisect_right(starts, event_at) - 1
        if index < 0:
            continue
        period = periods[index]
        if event_at >= period['end']:
            continue
        row = weekly_rows.setdefault(period['key'], dict.fromkeys(REPORT_FIELDS, 0))
        for field, value in values.items():
            row[field] += value
    daily_rows = dict(sorted(daily.items()))
    for date, row in daily_rows.items():
        sample = daily_limit_samples.get(date)
        row['weekly_limit_added_pp'] = daily_added[date] if date in daily_observed else None
        row['weekly_limit_recorded_at'] = sample['timestamp'] if sample else None
    for period in periods:
        row = weekly_rows.get(period['key'])
        if row is None:
            continue
        row['start_time'] = period['start'].isoformat()
        row['end_time'] = period['end'].isoformat()
        row['start_date'] = str(period['start'].date())
        row['end_date'] = str(period['end'].date())
        row['weekly_limit_added_pp'] = period['added'] if period['observed'] else None
        row['weekly_limit_recorded_at'] = period['latest_at'].isoformat()
    weekly_rows = {period['key']: weekly_rows[period['key']]
                   for period in periods if period['key'] in weekly_rows}
    return dict(timezone=str(tz), start=str(first), end=str(now.date()),
                 files_scanned=len(files), daily=daily_rows,
                 weekly=weekly_rows, latest_context=latest,
                 latest_rate_limits=latest_limits,
                 warnings=dict(warnings))


def recent_usage(home, limit):
    """Latest user messages, recorded limits, and an observed quota ratio."""
    messages, turns, seen_responses, rate_samples = {}, {}, set(), []
    seen_legacy = set()
    files = sorted(set(home.glob('sessions/**/*.jsonl')) |
                   set(home.glob('archived_sessions/**/*.jsonl')))
    for path in files:
        session, active, previous = str(path), None, None
        for r in rollout_records(path, defaultdict(int)):
            try:
                p = r.get('payload') or {}
                kind = r.get('type')
                if kind == 'session_meta':
                    session = p.get('id', session)
                if kind == 'turn_context' or (kind == 'event_msg' and p.get('type') == 'task_started'):
                    active = p.get('turn_id', active)
                key = turn_key(session, active)
                turn = turns.setdefault(key, empty_turn())
                if kind == 'turn_context':
                    turn.update(model=p.get('model'), reasoning_effort=p.get('effort'))
                if kind == 'response_item' and p.get('role') == 'user':
                    message = user_message(p, turn.get('model'), active)
                    if message is None:
                        continue
                    text, message_turn = message
                    message_key = p.get('id') or (message_turn or session, r['timestamp'], text)
                    messages.setdefault(message_key, dict(timestamp=r['timestamp'],
                        key=turn_key(session, message_turn)))
                if kind == 'token_usage_record':
                    response = response_key(dict(p, turn_id=p.get('turn_id') or active),
                                            session, r['timestamp'])
                    if response in seen_responses:
                        continue
                    seen_responses.add(response)
                    target = turns.setdefault(turn_key(session, p.get('turn_id', active)),
                        empty_turn(turn.get('model'), turn.get('reasoning_effort')))
                    target['model_calls'] = (target['model_calls'] or 0) + 1
                    usage = p.get('usage') or {}
                    if all(field in usage for field in ('input_tokens', 'cached_input_tokens',
                                                        'cache_write_input_tokens')):
                        weighted = weighted_input(usage['input_tokens'], usage['cached_input_tokens'],
                                                  usage['cache_write_input_tokens'], target.get('model'))
                        if weighted is not None:
                            target['weighted_input_tokens'] = (target['weighted_input_tokens'] or 0) + weighted
                        else:
                            target['weighted_input_complete'] = False
                    else:
                        target['weighted_input_complete'] = False
                    for field in ('input_tokens', 'cached_input_tokens',
                                  'cache_write_input_tokens', 'output_tokens'):
                        if field in usage:
                            target[field] = (target[field] or 0) + int(usage[field])
                    update_context(target, stamp(r['timestamp']), usage.get('input_tokens'))
                if kind == 'event_msg' and p.get('type') == 'token_count':
                    info = p.get('info') or {}
                    limits = p.get('rate_limits') or {}
                    if limits.get('primary') or limits.get('secondary'):
                        rate_samples.append((stamp(r['timestamp']), key, limits))
                    total = info.get('total_token_usage')
                    if not total:
                        continue
                    snapshot = (key, r['timestamp'], tuple(total.get(field) for field in FIELDS))
                    if snapshot in seen_legacy:
                        previous = total
                        continue
                    seen_legacy.add(snapshot)
                    if previous is not None and total != previous:
                        for field, dest in [('input_tokens', 'legacy_input'),
                                            ('cached_input_tokens', 'legacy_cached_input'),
                                            ('cache_write_input_tokens', 'legacy_cache_write_input'),
                                            ('output_tokens', 'legacy_output')]:
                            if field not in total or field not in previous:
                                continue
                            delta = total.get(field, 0) - previous.get(field, 0)
                            if delta >= 0:
                                turn[dest] = (turn[dest] or 0) + delta
                    elif previous is None:
                        # First snapshot may include inherited history; don't attribute it.
                        pass
                    if total != previous:
                        update_context(turn, stamp(r['timestamp']),
                                       (info.get('last_token_usage') or {}).get('input_tokens'))
                    previous = total
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    rate_samples = clean_rate_samples(rate_samples)
    latest_limits = {}
    for time, _, limits in rate_samples:
        for name in ('primary', 'secondary'):
            window = limits.get(name)
            if isinstance(window, dict) and window.get('used_percent') is not None:
                latest_limits[name] = dict(timestamp=time.isoformat(),
                                           used_percent=window['used_percent'],
                                           resets_at=window.get('resets_at'))
    # Baselines and endings are per turn and per window. Partial snapshots must
    # not hide the other window, and steered messages share whole-turn totals.
    first_message = {}
    for message in messages.values():
        time = stamp(message['timestamp'])
        key = message['key']
        first_message[key] = min(first_message.get(key, time), time)
    window_samples = defaultdict(list)
    turn_endings = {}
    for time, key, limits in rate_samples:
        for name, window in limits.items():
            window_samples[name].append((time, window))
            turn_endings[(key, name)] = (time, window)
    window_times = {name: [time for time, _ in samples]
                    for name, samples in window_samples.items()}
    ratio_rows = {}
    result = []
    for message in sorted(messages.values(), key=lambda m: stamp(m['timestamp']), reverse=True)[:limit]:
        turn = turns.get(message['key'], {})
        row = {k: v for k, v in message.items() if k != 'key'}
        row.update({k: turn.get(k) for k in ('model', 'reasoning_effort', 'context_tokens')})
        row['model_calls'] = turn.get('model_calls')
        row['input_tokens'] = turn.get('input_tokens') if turn.get('input_tokens') is not None else turn.get('legacy_input')
        row['cached_input_tokens'] = (turn.get('cached_input_tokens') if turn.get('cached_input_tokens') is not None
                                      else turn.get('legacy_cached_input'))
        row['cache_write_input_tokens'] = (turn.get('cache_write_input_tokens') if turn.get('cache_write_input_tokens') is not None
                                           else turn.get('legacy_cache_write_input'))
        row['output_tokens'] = turn.get('output_tokens') if turn.get('output_tokens') is not None else turn.get('legacy_output')
        weighted = turn.get('weighted_input_tokens') if turn.get('weighted_input_complete') else None
        row['weighted_input_tokens'] = round(weighted) if weighted is not None else None
        row['usage_source'] = 'response_records' if turn.get('input_tokens') is not None else 'legacy_partial_or_unavailable'
        message_time = first_message[message['key']]
        for field, window in (('five_hour_limit_added_pp', 'primary'),
                              ('weekly_limit_added_pp', 'secondary')):
            samples = window_samples[window]
            # Strictly preceding: a reading at the message timestamp may already
            # include work from that turn.
            index = bisect_left(window_times.get(window, []), message_time) - 1
            start = samples[index][1] if index >= 0 else {}
            ending = turn_endings.get((message['key'], window))
            end = ending[1] if ending and ending[0] >= message_time else {}
            if same_reset(start.get('resets_at'), end.get('resets_at')):
                change = end['used_percent'] - start['used_percent']
                row[field] = round(change, 2) if change >= 0 else None
            else:
                row[field] = None
        ratio_rows[message['key']] = row
        result.append(row)
    paired = [row for row in ratio_rows.values() if row['five_hour_limit_added_pp'] is not None
              and row['weekly_limit_added_pp'] is not None]
    five_hour_pp = sum(row['five_hour_limit_added_pp'] for row in paired)
    weekly_pp = sum(row['weekly_limit_added_pp'] for row in paired)
    ratio = dict(five_hour_pp=round(five_hour_pp, 2), weekly_pp=round(weekly_pp, 2),
                 paired_turns=len(paired), five_hour_pp_per_weekly_pp=(five_hour_pp / weekly_pp
                 if weekly_pp > 0 else None))
    return dict(messages=result, latest_rate_limits=latest_limits, estimated_limit_ratio=ratio)


def recent_messages(home, limit):
    """Latest user messages; usage and quota changes are per turn."""
    return recent_usage(home, limit)['messages']


def print_latest_limits(limits, tz):
    print('\nLatest recorded account limits')
    for label, name in (('5-hour', 'primary'), ('Weekly', 'secondary')):
        sample = limits.get(name)
        if not sample:
            print(f'{label}: unavailable in local logs')
            continue
        used = sample['used_percent']
        observed = stamp(sample['timestamp']).astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')
        reset_at = sample['resets_at']
        reset = (datetime.fromtimestamp(reset_at, tz).strftime('%Y-%m-%d %H:%M:%S')
                 if isinstance(reset_at, (int, float)) else 'unknown')
        status = ' (reset time has passed; current usage unknown)' if isinstance(reset_at, (int, float)) and reset_at <= datetime.now(tz).timestamp() else ''
        print(f'{label}: {used:g}% used, {100 - used:g}% remaining; reset {reset}; recorded {observed}{status}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codex-home', type=Path,
                        default=Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')))
    parser.add_argument('--timezone', default='UTC')
    parser.add_argument('--days', type=int, default=14)
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--recent', nargs='?', type=int, const=10, metavar='N',
                         help='show latest N user messages (default 10), across all dates')
    parser.add_argument('--summary', action='store_true',
                        help='with --recent, show only account limits and the estimated ratio')
    args = parser.parse_args()
    if args.recent is not None and args.recent < 1:
        parser.error('--recent must be positive')
    if args.summary and args.recent is None:
        parser.error('--summary requires --recent')
    if args.days < 1:
        parser.error('--days must be positive')
    try:
        tz = timezone.utc if args.timezone == 'UTC' else ZoneInfo(args.timezone)
    except (KeyError, ValueError):
        parser.error('unknown timezone')
    args.codex_home = args.codex_home.expanduser()
    if not args.codex_home.is_dir():
        parser.error('Codex home directory does not exist')
    if args.recent is not None:
        recent = recent_usage(args.codex_home, args.recent)
        rows = recent['messages']
        if args.json:
            print(json.dumps({k: v for k, v in recent.items() if not args.summary or k != 'messages'},
                             indent=2))
        else:
            if not args.summary:
                print('Time                 Model                Effort    Calls      Context        Input       Output   5h +pp   Week +pp')
                for row in rows:
                    tokens = [f'{row[k]:12,}' if row[k] is not None else f'{"?":>12}'
                              for k in ('context_tokens', 'weighted_input_tokens', 'output_tokens')]
                    date = stamp(row['timestamp']).astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')
                    calls = str(row['model_calls']) if row['model_calls'] is not None else '?'
                    quota = [f"{row[k]:8.2f}" if row[k] is not None else f'{"?":>8}'
                             for k in ('five_hour_limit_added_pp', 'weekly_limit_added_pp')]
                    print(f"{date}  {row['model'] or '?':20} {row['reasoning_effort'] or '?':8} {calls:5} "
                          + ' '.join(tokens + quota))
                print('Context = last request input; Input = estimated uncached-input price equivalent; Output = raw tokens.')
                print('Input uses cache reads at 0.1x (0.05x for GPT-6.1 Sol/Terra) and writes at 1.25x.')
                print('Cache writes assume a 30-minute lifetime; JSON input_tokens is the raw total, including cache reads/writes.')
                print('Whole-turn totals for ongoing turns are partial.')
                print('Messages in the same turn share totals. ? = unavailable; legacy totals may be partial.')
                print('Calls = unique recorded model responses per turn; unavailable for legacy-only logs.')
                print('5h/Week +pp = added account quota percentage points from the preceding snapshot to this turn; rounded snapshots, concurrent work, or missing/reset windows can make these approximate or unavailable.')
            print_latest_limits(recent['latest_rate_limits'], tz)
            ratio = recent['estimated_limit_ratio']
            print('\nEstimated limit ratio (selected recent turns)')
            if ratio['five_hour_pp_per_weekly_pp'] is None:
                print('Unavailable: no measured weekly increase in turns with both limit readings.')
            else:
                print(f"1% weekly ≈ {ratio['five_hour_pp_per_weekly_pp']:.1f}% of 5-hour limit "
                      f"({ratio['five_hour_pp']:g} 5-hour pp / {ratio['weekly_pp']:g} weekly pp "
                      f"across {ratio['paired_turns']} paired turns).")
                print('Approximate: rounded snapshots, concurrent work, and missing/reset windows affect the ratio.')
            print('Local logs only; quota figures are last recorded snapshots, not a live account check.')
        return
    result = report(args.codex_home, tz, args.days)
    if args.json:
        print(json.dumps(result, indent=2))
        return
    print(f"Local Codex usage: {result['start']} to {result['end']} ({tz})")
    for title, rows in [('Daily', result['daily']), ('Weekly (quota periods; selected dates only)', result['weekly'])]:
        weekly_table = title.startswith('Weekly')
        header = (f"{'Start time':19}  {'End time':19}" if weekly_table else f"{'Date':10}")
        header += '  User messages    Calls        Input       Output        Total  Week used'
        print(f'\n{title}\n{header}')
        for date, row in rows.items():
            label = ('  '.join(stamp(row[k]).strftime('%Y-%m-%d %H:%M:%S')
                              for k in ('start_time', 'end_time')) if weekly_table else date)
            calls = f"{row['model_calls']:,}" + ('+' if row['legacy_usage_events'] else '')
            line = (f"{label}  {row['user_messages']:13,} {calls:>8} {row['input_tokens']:12,} {row['output_tokens']:12,} "
                     f"{row['total_tokens']:12,}")
            used = row['weekly_limit_added_pp']
            line += f"  {used:g}%" if used is not None else '  ?'
            print(line)
        if not rows:
            print('No recorded quota periods for selected usage.' if weekly_table else
                  'No recorded usage in this period.')
    print('User messages exclude injected context, notifications, imported history and auto-review prompts.')
    print('Calls = unique recorded model responses; + means legacy logs leave additional calls unknown.')
    print('Week used = end minus start weekly quota, adding the usage after each reset (percentage points).')
    print('Daily start uses the preceding recorded reading; the first-ever reading has no known baseline.')
    print('Weekly end time is exclusive; the current period uses its scheduled reset time.')
    print('Weekly tokens, messages and calls cover selected dates only; Week used covers the observed quota period.')
    print('Missing snapshots can undercount usage or shift its day. ? means no comparable readings or observed reset.')
    print('\nLatest recorded context')
    latest = result['latest_context']
    if latest:
        print(f"As of {latest['timestamp']} | {latest.get('model')}")
        used = (latest.get('last_token_usage') or {}).get('input_tokens')
        window = latest.get('model_context_window')
        print(f'Last request input: {used} tokens; recorded context window: {window}')
        if used is not None and window:
            print(f'Last request input/window: {used / window:.1%} (not live context occupancy)')
    else:
        print('Unavailable.')
    print_latest_limits(result['latest_rate_limits'], tz)
    print(f"\nScanned {result['files_scanned']} local rollouts. Warnings: {result['warnings']}")
    print('Local logs only; quota figures are last recorded snapshots, not a live account check.')
    print('Token totals are not billing or account quota. Cache reads/writes are included in input;')
    print('reasoning is included in output. Legacy deltas are estimates; missing logs undercount.')


if __name__ == '__main__':
    main()
