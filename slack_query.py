"""Read-only Slack CLI, mirroring opensearch_query.py's style: JSON on stdout, progress on stderr.

Set SLACK_USER_TOKEN (or SLACK_TOKEN) in your environment
(xoxp-...) with scopes: channels:read, channels:history, groups:read,
groups:history, im:read, im:history, users:read, search:read, files:read. Using the user token
(not a bot token) means every command sees exactly what that Slack user can see,
including private channels the bot was never invited to.

The full user list, channel list and DM list barely change day to day but were being
re-fetched (and re-paginated, and occasionally rate-limited) on nearly every call,
including once per history/channel-info/replies invocation just to resolve a
#name to an ID. All three are cached to disk under the user cache directory for 24h;
pass --refresh to force a re-fetch.

`--flat` prints one readable line per message instead of JSON, and is the reason
most lookups are now a single command: the raw payload needs the epoch `ts`
converted to a date, the `user` field resolved from a U0... id to a name, and a
shape check (`messages` list vs `{"matches": [...]}` dict) before it can be read
at all — which previously meant piping every call through a hand-written
`python3 -c` formatter that had to re-derive all three.
"""
import json
from _service_support import cache_path, save_cache
import os
import re
import sys
import time
import unicodedata
import urllib.request
from urllib.parse import urlsplit
from _read_api import NoRedirect
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler

CHANNEL_ID_RE = re.compile(r"^[CGD][A-Z0-9]{8,}$")
USER_ID_RE = re.compile(r"^[UW][A-Z0-9]{6,}$")
TZ_NAME = os.environ.get("SLACK_TIMEZONE", "UTC")
LOCAL_TZ = timezone.utc if TZ_NAME == "UTC" else ZoneInfo(TZ_NAME)

TOKEN = os.environ.get("SLACK_USER_TOKEN") or os.environ.get("SLACK_TOKEN")
CACHE_DIR = cache_path("slack", TOKEN or "")
USERS_CACHE = os.path.join(CACHE_DIR, "users.json")
CHANNELS_CACHE = os.path.join(CACHE_DIR, "channels.json")
DMS_CACHE = os.path.join(CACHE_DIR, "dms.json")
CACHE_MAX_AGE_SECS = 24 * 3600

# conversations.list/users.list are throttled hard (as low as ~1 req/min for
# non-Marketplace apps) — sleep for the server's Retry-After instead of failing.
_RETRY_HANDLER = RateLimitErrorRetryHandler(max_retry_count=5)


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def client() -> WebClient:
    token = TOKEN
    if not token:
        print("Set SLACK_USER_TOKEN or SLACK_TOKEN in your environment", file=sys.stderr)
        sys.exit(1)
    c = WebClient(token=token)
    c.retry_handlers.append(_RETRY_HANDLER)
    return c


def _load_cache(path: str, max_age_secs: float):
    try:
        with open(path) as f:
            payload = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    if time.time() - payload.get("fetched_at", 0) > max_age_secs:
        return None
    return payload["data"]


def _save_cache(path: str, data) -> None:
    save_cache(path, {"fetched_at": time.time(), "data": data})


def fetch_all_channels(c: WebClient, types: str = "public_channel,private_channel"):
    channels = []
    cursor = None
    while True:
        resp = c.conversations_list(types=types, limit=200, cursor=cursor)
        channels.extend(resp["channels"])
        cursor = resp.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break
    return channels


def get_channels(c: WebClient, refresh: bool = False):
    """Full public+private channel list, cached — this is the default `types`
    every caller actually uses, so it's the only combination worth caching."""
    if not refresh:
        cached = _load_cache(CHANNELS_CACHE, CACHE_MAX_AGE_SECS)
        if cached is not None:
            return cached
    channels = fetch_all_channels(c)
    _save_cache(CHANNELS_CACHE, channels)
    return channels


def get_dms(c: WebClient, refresh: bool = False):
    """im/mpim conversations, cached alongside the other two lists.

    Cached for the same reason and additionally so `history <user>` can map a
    person to their DM channel without a lookup: a DM's channel id (D...) is
    not derivable from the user id, and passing a U... id straight to
    conversations.history is a `channel_not_found`.
    """
    if not refresh:
        cached = _load_cache(DMS_CACHE, CACHE_MAX_AGE_SECS)
        if cached is not None:
            return cached
    dms = fetch_all_channels(c, types="im,mpim")
    _save_cache(DMS_CACHE, dms)
    return dms


def fetch_all_users(c: WebClient):
    members = []
    cursor = None
    while True:
        resp = c.users_list(limit=200, cursor=cursor)
        members.extend(resp["members"])
        cursor = resp.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break
    return members


def get_users(c: WebClient, refresh: bool = False):
    if not refresh:
        cached = _load_cache(USERS_CACHE, CACHE_MAX_AGE_SECS)
        if cached is not None:
            return cached
    members = fetch_all_users(c)
    _save_cache(USERS_CACHE, members)
    return members


# ---------------------------------------------------------------------------
# Formatting helpers — what --flat exists to stop every caller re-implementing
# ---------------------------------------------------------------------------


def _norm(text: str) -> str:
    """Casefold and strip diacritics, so an ASCII query finds a Vietnamese name.

    Searching the workspace for "Nhu Tinh" or "Quang Luu" otherwise misses
    "Như Tình" / "Lưu Minh Quang" entirely, and the usual recovery — retrying
    with single words until something hits — costs several lookups to find one
    person.
    """
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    # đ/Đ carry no combining mark, so NFKD leaves them untouched.
    return stripped.replace("đ", "d").replace("Đ", "D").casefold()


def _display_name(user: dict) -> str:
    profile = user.get("profile", {})
    return (
        profile.get("display_name")
        or profile.get("real_name")
        or user.get("name")
        or user.get("id", "")
    )


def user_map(c: WebClient) -> dict:
    """id -> display name, straight off the cache (no extra API call)."""
    return {u["id"]: _display_name(u) for u in get_users(c)}


def fmt_ts(ts) -> str:
    """Slack's epoch-seconds string -> local 'YYYY-MM-DD HH:MM'."""
    try:
        return datetime.fromtimestamp(float(ts), LOCAL_TZ).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return str(ts or "")


def msg_text(m: dict, users: dict) -> str:
    """One-line message text with <@U0...> mentions rendered as names — those are
    as opaque as the author id, and appear in search hits as often as in history."""
    text = re.sub(r"\s+", " ", m.get("text") or "").strip()
    text = re.sub(
        r"<@([UW][A-Z0-9]+)>", lambda x: "@" + users.get(x.group(1), x.group(1)), text
    )
    # Attachments: the id is what `download` takes.
    files = [f"[file {f['id']}: {f.get('name') or f.get('title') or '?'}]"
             for f in m.get("files") or [] if f.get("id")]
    return " ".join([text, *files]).strip()


def msg_row(m: dict, users: dict, indent: str = "") -> str:
    who = users.get(m.get("user") or "", m.get("username") or m.get("user") or "?")
    row = f"{indent}{fmt_ts(m.get('ts'))} | {who} | {msg_text(m, users)}"
    replies = m.get("reply_count") or 0
    if replies and not indent:
        row += f"   [thread: {replies} replies, ts={m.get('thread_ts') or m.get('ts')}]"
    return row


def _emit(data, flat_rows=None, flat: bool = False) -> None:
    if flat and flat_rows is not None:
        for row in flat_rows:
            print(row)
        return
    print(json.dumps(data, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


def resolve_channel_id(c: WebClient, channel: str) -> str:
    """Accept a channel ID (C.../G.../D...), a #name / bare name (group DMs'
    mpdm-… names too), a user ID, or
    @person — the last two resolving to that person's DM channel."""
    if CHANNEL_ID_RE.match(channel):
        return channel
    if USER_ID_RE.match(channel) or channel.startswith("@"):
        uid = resolve_user_id(c, channel.lstrip("@"))
        for dm in get_dms(c):
            if dm.get("user") == uid:
                return dm["id"]
        for dm in get_dms(c, refresh=True):
            if dm.get("user") == uid:
                return dm["id"]
        log(f"No open DM with {uid} — Slack only lists DMs that already exist.")
        sys.exit(1)
    name = channel.lstrip("#")
    # Group DMs (mpdm-a--b--c-1) live in the DM cache, not the channel one.
    for refresh in (False, True):
        # A miss may just be a brand-new channel: retry once, fresh.
        for ch in [*get_channels(c, refresh=refresh), *get_dms(c, refresh=refresh)]:
            if ch.get("name") == name:
                return ch["id"]
    print(f"No channel found matching '{channel}'", file=sys.stderr)
    sys.exit(1)


def _user_haystack(m: dict) -> str:
    profile = m.get("profile", {})
    return _norm(
        " ".join(
            filter(
                None,
                [
                    m.get("name"),
                    profile.get("real_name"),
                    profile.get("display_name"),
                    profile.get("email"),
                ],
            )
        )
    )


def _user_matches(c: WebClient, query: str) -> list:
    """All-tokens-in-any-order, diacritic-insensitive match.

    Any-order matters because "Quang Luu" and "Luu Minh Quang" are the same
    person written two ways, and a plain substring test finds neither from the
    other.
    """
    tokens = [t for t in _norm(query).split() if t]
    if not tokens:
        return []
    return [m for m in get_users(c) if all(t in _user_haystack(m) for t in tokens)]


def resolve_user_id(c: WebClient, query: str) -> str:
    """Accept a Slack user ID, 'me' (the token owner), or a name/email that
    matches exactly one cached user."""
    if not query or query == "me":
        return c.auth_test()["user_id"]
    if USER_ID_RE.match(query):
        return query
    matches = _user_matches(c, query)
    if len(matches) == 1:
        return matches[0]["id"]
    if not matches:
        print(f"No user matching '{query}'", file=sys.stderr)
    else:
        ids = ", ".join(f"{m['id']} ({m.get('name')})" for m in matches)
        print(f"Ambiguous user '{query}', matches: {ids}", file=sys.stderr)
    sys.exit(1)


def parse_ts_bound(value: str, end_of_day: bool = False) -> str:
    """Accept a raw Slack ts/epoch, 'today', 'yesterday', 'Nd' (N days ago),
    'YYYY-MM-DD', or 'YYYY-MM-DD[T ]HH:MM[:SS]' (local time) and return epoch
    seconds — conversations.history needs epoch, not a keyword, so this is what
    used to require a manual `TZ=... date -d @...` round trip. A date-time is
    exact; end_of_day only widens a bare date."""
    if not value:
        return value
    if re.match(r"^\d+(\.\d+)?$", value):
        return value
    m = re.match(r"^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d(:\d\d)?)$", value)
    if m:
        fmt = "%Y-%m-%d %H:%M:%S" if m.group(3) else "%Y-%m-%d %H:%M"
        t = datetime.strptime(f"{m.group(1)} {m.group(2)}", fmt).replace(tzinfo=LOCAL_TZ)
        return str(t.timestamp())
    today = datetime.now(LOCAL_TZ).date()
    if value == "today":
        d = today
    elif value == "yesterday":
        d = today - timedelta(days=1)
    elif re.match(r"^\d+d$", value):
        d = today - timedelta(days=int(value[:-1]))
    else:
        d = datetime.strptime(value, "%Y-%m-%d").date()
    if end_of_day:
        d = d + timedelta(days=1)
    return str(datetime.combine(d, datetime.min.time(), tzinfo=LOCAL_TZ).timestamp())


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_list_channels(types: str, refresh: bool, flat: bool):
    c = client()
    if types == "public_channel,private_channel":
        channels = get_channels(c, refresh=refresh)
    else:
        channels = fetch_all_channels(c, types)
    _emit(
        channels,
        [
            f"{ch.get('id')} | {'priv' if ch.get('is_private') else 'pub '} | "
            f"{ch.get('num_members', '?'):>4} | #{ch.get('name')}"
            for ch in channels
        ],
        flat,
    )


def cmd_channel_info(channel: str):
    c = client()
    cid = resolve_channel_id(c, channel)
    resp = c.conversations_info(channel=cid)
    print(json.dumps(resp["channel"], indent=2, ensure_ascii=False))


def cmd_history(channel: str, limit: int, oldest: str, latest: str, flat: bool, threads: bool):
    c = client()
    cid = resolve_channel_id(c, channel)
    kwargs = {"channel": cid, "limit": limit}
    if oldest:
        kwargs["oldest"] = parse_ts_bound(oldest)
    if latest:
        kwargs["latest"] = parse_ts_bound(latest, end_of_day=True)
    resp = c.conversations_history(**kwargs)
    messages = resp["messages"]
    users = user_map(c)

    # Oldest-first reads like the channel does; the API returns newest-first.
    ordered = sorted(messages, key=lambda m: float(m.get("ts", 0)))

    if threads:
        # One tool call instead of history + one `replies` per thread.
        for m in ordered:
            if m.get("reply_count"):
                try:
                    r = c.conversations_replies(
                        channel=cid, ts=m.get("thread_ts") or m["ts"], limit=200
                    )
                    m["_replies"] = r["messages"][1:]
                except SlackApiError as e:
                    log(f"  thread {m.get('ts')}: {e.response['error']}")

    rows = []
    for m in ordered:
        rows.append(msg_row(m, users))
        for r in m.get("_replies", []):
            rows.append(msg_row(r, users, indent="    ↳ "))
    _emit(ordered, rows, flat)


def cmd_replies(channel: str, thread_ts: str, limit: int, flat: bool):
    c = client()
    cid = resolve_channel_id(c, channel)
    resp = c.conversations_replies(channel=cid, ts=thread_ts, limit=limit)
    users = user_map(c)
    _emit(resp["messages"], [msg_row(m, users) for m in resp["messages"]], flat)


def cmd_users(limit: int, refresh: bool, flat: bool):
    c = client()
    members = get_users(c, refresh=refresh)[:limit]
    _emit(
        members,
        [
            f"{m.get('id')} | {m.get('name')} | {m.get('profile', {}).get('real_name', '')}"
            for m in members
        ],
        flat,
    )


def cmd_user_info(user_id: str):
    c = client()
    resp = c.users_info(user=resolve_user_id(c, user_id))
    print(json.dumps(resp["user"], indent=2, ensure_ascii=False))


def cmd_search(queries: list, count: int, flat: bool):
    """Several queries in one invocation — probing a topic from a few angles was
    a shell `for` loop over this command."""
    c = client()
    users = user_map(c)
    out, rows = {}, []
    for query in queries:
        resp = c.search_messages(
            query=query, count=count, sort="timestamp", sort_dir="desc"
        )
        matches = resp["messages"].get("matches", [])
        out[query] = resp["messages"]
        if len(queries) > 1:
            rows.append(f"===== {query}  ({len(matches)} matches)")
        if not matches:
            log(f"0 matches for: {query}")
        for m in matches:
            who = m.get("username") or users.get(m.get("user") or "", m.get("user") or "?")
            rows.append(
                f"{fmt_ts(m.get('ts'))} | #{(m.get('channel') or {}).get('name','?')} "
                f"| {who} | {msg_text(m, users)}"
            )
    _emit(out if len(queries) > 1 else out[queries[0]], rows, flat)


def cmd_download(file_id: str, out_path: str):
    """Save a shared file (the F... id `--flat` prints as `[file F...: name]`).
    url_private needs the token in an Authorization header; without it Slack
    answers 200 with its HTML login page, so an HTML reply is an error here."""
    c = client()
    f = c.files_info(file=file_id)["file"]
    url = f.get("url_private_download") or f.get("url_private")
    if not url:
        print(f"File {file_id} has no downloadable content ({f.get('mode')})", file=sys.stderr)
        sys.exit(1)
    out = out_path or os.path.basename(f.get("name") or file_id)
    if out != "-" and os.path.exists(out):
        print(f"{out} already exists; pass an output path", file=sys.stderr)
        sys.exit(1)
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname not in {"files.slack.com", "slack-files.com"}
            or parsed.username is not None or parsed.password is not None):
        sys.exit("Slack did not return a supported HTTPS file URL")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {c.token}"})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=60) as resp:
        if "text/html" in resp.headers.get("Content-Type", "") and f.get("filetype") != "html":
            print("Slack returned a login page instead of the file", file=sys.stderr)
            sys.exit(1)
        data = resp.read()
    if out == "-":
        sys.stdout.buffer.write(data)
    else:
        with open(out, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as fh:
            fh.write(data)
        log(f"{out}: {len(data)} bytes ({f.get('name')}, {f.get('pretty_type') or f.get('filetype')})")


def cmd_whoami():
    c = client()
    resp = c.auth_test()
    print(json.dumps(resp.data, indent=2, ensure_ascii=False))


def cmd_find_user(query: str, flat: bool):
    c = client()
    matches = [
        {
            "id": m.get("id"),
            "name": m.get("name"),
            "real_name": m.get("profile", {}).get("real_name"),
            "display_name": m.get("profile", {}).get("display_name"),
            "email": m.get("profile", {}).get("email"),
            "deleted": m.get("deleted", False),
        }
        for m in _user_matches(c, query)
    ]
    if not matches:
        log(f"No user matching '{query}' (diacritics and word order are ignored).")
    _emit(
        matches,
        [
            f"{m['id']} | {m['name']} | {m['real_name'] or ''} | {m['email'] or ''}"
            + ("  [deactivated]" if m["deleted"] else "")
            for m in matches
        ],
        flat,
    )


def cmd_list_dms(limit: int, flat: bool):
    """Approximates the client's DM sidebar: DM/group-DM conversations, each
    with its single latest message, sorted by recency.

    conversations.list has no last-message field for im/mpim, so the text costs
    one conversations.history(limit=1) call per conversation. It does return
    `updated` (ms) though, so only the most recently touched candidates are
    probed rather than all of them — with 241 conversations in this workspace,
    probing every one took ~100s to answer a question about the top 20.
    `updated` tracks conversation metadata rather than strictly the last
    message, so a margin above `limit` is probed and the result re-sorted by
    the real message timestamp.
    """
    c = client()
    convos = sorted(get_dms(c), key=lambda x: x.get("updated") or 0, reverse=True)
    convos = convos[: max(limit * 3, limit + 10)]
    users = {u["id"]: u for u in get_users(c)}
    names = user_map(c)
    results = []
    for conv in convos:
        try:
            resp = c.conversations_history(channel=conv["id"], limit=1)
        except SlackApiError:
            continue
        msgs = resp.get("messages", [])
        if not msgs:
            continue
        last = msgs[0]
        if conv.get("is_im"):
            other = users.get(conv.get("user"), {})
            name = other.get("real_name") or other.get("name") or conv.get("user")
        else:
            name = conv.get("name") or conv.get("id")
        results.append(
            {
                "channel_id": conv["id"],
                "type": "mpim" if conv.get("is_mpim") else "im",
                "name": name,
                "last_ts": last.get("ts"),
                "last_user": last.get("user"),
                "last_text": last.get("text"),
            }
        )
    results.sort(key=lambda r: float(r["last_ts"]), reverse=True)
    results = results[:limit]
    _emit(
        results,
        [
            f"{r['channel_id']} | {fmt_ts(r['last_ts'])} | {r['name']} | "
            f"{names.get(r['last_user'] or '', r['last_user'] or '?')}: "
            f"{msg_text({'text': r['last_text']}, names)[:110]}"
            for r in results
        ],
        flat,
    )


def cmd_mentions(channel: str, user: str, count: int, flat: bool):
    c = client()
    user_id = resolve_user_id(c, user)
    ch = channel if channel.startswith("#") else f"#{channel}"
    cmd_search([f"in:{ch} <@{user_id}>"], count, flat)


def cmd_refresh_cache():
    """Re-fetch all three cached lists in one command."""
    c = client()
    for name, fn in (
        ("users", lambda: get_users(c, refresh=True)),
        ("channels", lambda: get_channels(c, refresh=True)),
        ("dms", lambda: get_dms(c, refresh=True)),
    ):
        data = fn()
        log(f"  {name}: {len(data)}")
    print(json.dumps(cache_status(), indent=2, ensure_ascii=False))


def cache_status() -> list:
    out = []
    for name, path in (
        ("users", USERS_CACHE),
        ("channels", CHANNELS_CACHE),
        ("dms", DMS_CACHE),
    ):
        try:
            with open(path) as f:
                payload = json.load(f)
            age = time.time() - payload.get("fetched_at", 0)
            out.append(
                {
                    "name": name,
                    "entries": len(payload.get("data") or []),
                    "age_hours": round(age / 3600, 1),
                    "stale": age > CACHE_MAX_AGE_SECS,
                }
            )
        except (FileNotFoundError, json.JSONDecodeError):
            out.append({"name": name, "entries": 0, "age_hours": None, "stale": True})
    return out


USAGE = """Usage (add --flat for one readable line per row instead of JSON):
  python slack_query.py list-channels [types] [--flat] [--refresh]
  python slack_query.py channel-info <channel>                channel: ID, #name, @user or user ID
  python slack_query.py history <channel> [limit] [oldest] [latest] [--flat] [--threads]
                                                                      oldest/latest: epoch, YYYY-MM-DD, today, yesterday, 7d
  python slack_query.py replies <channel> <thread_ts> [limit] [--flat]
  python slack_query.py users [limit] [--flat] [--refresh]
  python slack_query.py user-info <user_id_or_name>
  python slack_query.py search <query> [query ...] [count] [--flat]
  python slack_query.py whoami                                the token owner's own user id/name
  python slack_query.py find-user <query>  [--flat]           diacritic- and word-order-insensitive
  python slack_query.py mentions <channel> [user] [count] [--flat]
  python slack_query.py list-dms [limit] [--flat]
  python slack_query.py download <file_id> [out_path|-]       a shared file (id from --flat's [file F...]); default: its name in cwd
  python slack_query.py cache-status                          entries + age of each cached list
  python slack_query.py refresh-cache                         re-fetch users, channels and DMs

users, channels and DMs cache to the user cache directory for 24h (name resolution
elsewhere reads that cache too); pass --refresh, or run refresh-cache."""

if __name__ == "__main__":
    args = sys.argv[1:]
    flat = "--flat" in args
    refresh = "--refresh" in args
    threads = "--threads" in args
    args = [a for a in args if a not in ("--flat", "--refresh", "--threads")]
    if not args or args[0] in ("--help", "-h"):
        print(USAGE)
        sys.exit(0 if args else 1)
    cmd, args = args[0], args[1:]

    def need(n: int):
        if len(args) < n:
            print(USAGE, file=sys.stderr)
            sys.exit(1)

    try:
        if cmd in ("list-channels", "channels"):
            cmd_list_channels(
                args[0] if args else "public_channel,private_channel", refresh, flat
            )
        elif cmd == "channel-info":
            need(1)
            cmd_channel_info(args[0])
        elif cmd == "history":
            need(1)
            # `history general today` / `history general 2025-01-01T16:40`: a bound where the
            # limit goes means "no limit given", not a ValueError from int().
            rest = args[1:]
            limit = int(rest.pop(0)) if rest and rest[0].isdigit() else 50
            cmd_history(
                args[0],
                limit,
                rest[0] if len(rest) >= 1 else "",
                rest[1] if len(rest) >= 2 else "",
                flat,
                threads,
            )
        elif cmd == "replies":
            need(2)
            cmd_replies(args[0], args[1], int(args[2]) if len(args) >= 3 else 50, flat)
        elif cmd == "users":
            cmd_users(int(args[0]) if args else 200, refresh, flat)
        elif cmd == "user-info":
            need(1)
            cmd_user_info(args[0])
        elif cmd == "search":
            need(1)
            # A trailing all-digits argument is the count, not another query.
            count = 20
            if len(args) >= 2 and args[-1].isdigit():
                count, args = int(args[-1]), args[:-1]
            cmd_search(args, count, flat)
        elif cmd == "whoami":
            cmd_whoami()
        elif cmd == "find-user":
            need(1)
            cmd_find_user(" ".join(args), flat)
        elif cmd == "mentions":
            need(1)
            cmd_mentions(
                args[0],
                args[1] if len(args) >= 2 else "me",
                int(args[2]) if len(args) >= 3 else 20,
                flat,
            )
        elif cmd == "list-dms":
            cmd_list_dms(int(args[0]) if args else 20, flat)
        elif cmd == "download":
            need(1)
            cmd_download(args[0], args[1] if len(args) > 1 else "")
        elif cmd == "cache-status":
            print(json.dumps(cache_status(), indent=2, ensure_ascii=False))
        elif cmd == "refresh-cache":
            cmd_refresh_cache()
        else:
            print(USAGE, file=sys.stderr)
            sys.exit(1)
    except SlackApiError as e:
        print(f"Slack API error: {e.response['error']}", file=sys.stderr)
        sys.exit(1)

    except OSError:
        sys.exit("Slack download or local file operation failed")
