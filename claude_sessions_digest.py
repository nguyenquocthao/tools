#!/usr/bin/env python3
"""Condense a week of Claude Code transcripts into one markdown digest, to find where Claude
wastes calls and tokens; and search past sessions ("check Claude history"). Python 3.10+, stdlib only.

    python3 claude_sessions_digest.py [--since 7d|YYYY-MM-DD] [--until YYYY-MM-DD]
        [--project SUBSTR ...] [--out digest.md] [--summary] [--compare [PATH]]
    python3 claude_sessions_digest.py --grep 'run-instances|g6e' --since 30d [--in-results]
        # "check Claude history": matching sessions, newest first, with USER/CLAUDE/CALL snippets
    python3 claude_sessions_digest.py --show 1a2b3c4d [ID ...] [--grep 'ffmpeg'] [--in-results]
        # then what that session did: the matching turns, calls one per line, Claude's replies

Reads $CLAUDE_CONFIG_DIR/projects/*/<session>.jsonl (~/.claude by default; the main thread only,
not subagent sidechains) and keeps what points at wasted effort:
  - the human prompts, and ones that read like a correction ("don't", "wrong", "không", …)
  - every tool call as one line, and every one that failed (is_error / Exit code / Traceback)
  - tool calls the user denied
  - across sessions: the most repeated command shapes, repeated identical failures, and
    inline `python3 -c` / heredoc snippets (a snippet written again and again is a missing
    script flag or helper)
  - tokens: per session, the fixed context per project, and the tool outputs that cost most
  - recurring tasks, like for like: each session labelled by the tasks/<slug> file it used most,
    with calls and usage per run vs the previous snapshot (week totals swing with the workload)
  - guidance misses: failures whose trap is already in ~/.claude/CLAUDE.md or a CLAUDE.md/AGENTS.md
    in a session's working directory (plus any --guidance file), by 4-word phrase or rare
    identifier match, and failures followed by a guidance read within 5 calls. Candidates to
    verify, not proof.
A week is ~50 MB of JSONL; the digest is a few hundred KB at most. Progress goes to stderr.

A run over every project (no --project/--until) saves its headline numbers to
$CLAUDE_CONFIG_DIR/digest/<UTC date>.json (override with CLAUDE_DIGEST_DIR); --compare adds a
"## Week over week" section against the newest earlier one. --summary prints everything above
"## Sessions" to stdout after writing --out.

Transcripts hold everything Claude read, including secrets and customer data: keep the digest
and snapshots private.
"""
import argparse
import datetime as dt
import functools
import glob
import json
import os
import re
import sys
from collections import Counter, defaultdict

CLAUDE_HOME = os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")
ROOT = os.path.join(CLAUDE_HOME, "projects")
# Project dirs are the cwd with "/" -> "-": drop the home part, "-home-me-src-app" -> "src-app".
HOME_PREFIX = os.path.expanduser("~").replace("/", "-") + "-"
CORRECTION = re.compile(
    r"(?i)\b(no|not|don'?t|do not|wrong|stop|instead|revert|undo|why did you|i said|"
    r"không|đừng|sai|thôi|dừng|bỏ đi|chưa đúng)\b")
# The plan's 5-hour and weekly limits are assumed to weigh tokens like API prices, relative to an
# uncached input token: cache read 0.1, cache write 1.25 (5 min) / 2 (1 h), output 5.
WEIGHTS = {"input_tokens": 1, "cache_read_input_tokens": 0.1, "output_tokens": 5}
SNAPSHOT_DIR = os.path.expanduser(os.environ.get("CLAUDE_DIGEST_DIR") or os.path.join(CLAUDE_HOME, "digest"))
NOISE = re.compile(r"<(ide_opened_file|ide_selection|system-reminder)>.*?</\1>", re.S)


def parse_since(s):
    m = re.fullmatch(r"(\d+)d", s)
    if m:
        return dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(m.group(1)))
    return dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc)


def text_of(content):
    if isinstance(content, str):
        return content
    out = []
    for b in content or []:
        if isinstance(b, dict):
            if b.get("type") == "text":
                out.append(b.get("text", ""))
            elif b.get("type") == "tool_result":
                out.append(text_of(b.get("content")))
    return "\n".join(out)


def one_line(s, n):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def usage_of(u):
    """(context tokens, weighted usage) of one API response's `usage`."""
    w1h = (u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
    w = u.get("cache_creation_input_tokens") or 0
    ctx = sum(u.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    return ctx, sum((u.get(k) or 0) * x for k, x in WEIGHTS.items()) + (w - w1h) * 1.25 + w1h * 2


def subagent_usage(path, since, until):
    """Weighted usage of a session's subagents (`<session>/subagents/*.jsonl`)."""
    total, ids = 0.0, set()
    for f in glob.glob(os.path.join(path[:-len(".jsonl")], "subagents", "*.jsonl")):
        for ln in open(f, encoding="utf-8", errors="replace"):
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            msg, ts = d.get("message") or {}, d.get("timestamp")
            if d.get("type") != "assistant" or not msg.get("usage") or msg.get("id") in ids or not ts:
                continue
            t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if since <= t and not (until and t >= until):
                ids.add(msg.get("id"))
                total += usage_of(msg["usage"])[1]
    return total


def describe_call(name, inp):
    if name == "Bash":
        return inp.get("command", "")
    if name in ("Read", "Write", "Edit"):
        return inp.get("file_path", "")
    if name in ("Agent", "Task"):
        return f"[{inp.get('subagent_type', '')}] {inp.get('description', '')}"
    if name == "Skill":
        return inp.get("skill", "")
    return json.dumps(inp, ensure_ascii=False)


def shape(cmd):
    """'cd x && python scripts/slack_query.py history general 50 --flat' -> 'python scripts/slack_query.py history'."""
    cmd = cmd.strip()
    # leading `cd x &&`, `S=/tmp/…;`, `export K=v &&` say nothing about what was run
    cmd = re.sub(r"^((cd \S+|(export )?\w+=(\"[^\"]*\"|'[^']*'|\S+)) *(&&|;|\n) *)+", "", cmd)
    first = re.split(r"\s*(?:&&|\|\||;|\|)\s*", cmd, maxsplit=1)[0]
    toks = first.split()
    if not toks:
        return ""
    if toks[0] in ("python", "python3", "venv/bin/python") and len(toks) > 1:
        if toks[1] == "-c":
            return "python -c <inline>"
        if toks[1] == "-" or "<<" in first:
            return "python - <<heredoc>>"
        if toks[1] == "-m":
            return " ".join(toks[:3])
        return " ".join(toks[:3]) if len(toks) > 2 and not toks[2].startswith("-") else " ".join(toks[:2])
    return " ".join(toks[:2]) if toks[0] in ("git", "gh", "kubectl", "go", "npm", "docker") else toks[0]


def load_session(path, since, until):
    title, prompts, calls, pending = "", [], [], {}
    first = last = None
    cwd = ""
    seen, msg_ids = set(), set()
    tok = Counter()
    for ln in open(path, encoding="utf-8", errors="replace"):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        # A session resumed after compaction writes earlier messages again under the same
        # uuid (a third of one 02/10 transcript), which doubled its calls/denials/prompts.
        if d.get("uuid"):
            if d["uuid"] in seen:
                continue
            seen.add(d["uuid"])
        if d.get("type") == "ai-title":
            title = d.get("aiTitle") or title
            continue
        if d.get("isSidechain") or d.get("type") not in ("user", "assistant"):
            continue
        ts = d.get("timestamp")
        if ts:
            t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if t < since or (until and t >= until):
                continue
            first, last = first or t, t
        cwd = d.get("cwd") or cwd
        msg = d.get("message") or {}
        content = msg.get("content")
        # One API response is written as one line per content block, each with the same usage.
        u = msg.get("usage") if d["type"] == "assistant" else None
        if u and msg.get("id") not in msg_ids:
            msg_ids.add(msg.get("id"))
            ctx, cost = usage_of(u)
            tok["usage"] += cost
            tok["usage<100k" if ctx < 100_000 else "usage100-250k" if ctx < 250_000 else "usage>=250k"] += cost
            if ctx >= 175_000:  # what a 200k autoCompactWindow would cut (it compacts ~33k early)
                tok["usage>=175k"] += cost
            tok["h" + ts[:13]] += cost
            tok["min"] = min(tok["min"] or ctx, ctx)
            tok["peak"] = max(tok["peak"], ctx)
            tok["context"] += ctx
            tok["output"] += u.get("output_tokens") or 0
            tok["requests"] += 1
        if d["type"] == "assistant" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    c = {"name": b.get("name"), "desc": describe_call(b.get("name"), b.get("input") or {}),
                         "error": None, "denied": False}
                    pending[b.get("id")] = c
                    calls.append(c)
        elif d["type"] == "user":
            if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                for b in content:
                    if not (isinstance(b, dict) and b.get("type") == "tool_result"):
                        continue
                    c = pending.get(b.get("tool_use_id"))
                    if not c:
                        continue
                    out = text_of(b.get("content"))
                    c["out_chars"], c["at_request"] = len(out), tok["requests"]
                    if re.search(r"(?i)auto mode classifier", out[:300]):
                        c["denied"] = "classifier"
                    # not bare "Permission denied": that is bash writing to `$UNSET/x` (a failure, not a denial)
                    elif re.search(r"(?i)user (doesn't|does not) want to proceed|tool use was rejected", out[:300]):
                        c["denied"] = "user"
                    elif b.get("is_error") or re.search(r"^(Exit code [1-9]|Traceback|Error:|error:)", out.strip()[:200]) \
                            or "Traceback (most recent call last)" in out[-3000:] \
                            or re.search(r"(?m)^/bin/bash: line \d+: \S*: Permission denied", out[:300]):
                        # the harness appends "Shell cwd was reset to …" after a `cd`; it is not the error
                        tail = [x for x in out.strip().splitlines() if x.strip() and not x.startswith("Shell cwd was reset")]
                        perm = re.search(r"(?m)^/bin/bash: line \d+: \S*: Permission denied", out[:300])
                        c["error"] = one_line(perm.group(0) if perm else tail[-1] if tail else out, 220)
            elif (d.get("origin") or {}).get("kind", "human") == "human":
                txt = NOISE.sub("", text_of(content)).strip()
                if txt and not txt.startswith("<"):
                    prompts.append({"time": ts, "text": txt, "correction": bool(CORRECTION.search(txt[:600]))})
    if not first:
        return None
    tok["subagents"] = subagent_usage(path, since, until)
    tok["usage"] += tok["subagents"]
    return {"path": path, "project": project_name(path),
            "title": title, "cwd": cwd, "start": first, "end": last, "prompts": prompts, "calls": calls, "tok": tok}


TASK_RE = re.compile(r"(?:^|[\s'\"/=(])tasks/([\w-]+)(?:\.md\b|/)")


def task_label(s):
    """Session -> (main tasks/<slug> it touched most, set of all slugs). Like-for-like comparison key."""
    n = Counter(m for c in s["calls"] for m in set(TASK_RE.findall(c["desc"])) if m != "done")  # done.md: the archive
    return (n.most_common(1)[0][0] if n else None), set(n)


def task_section(sessions, prev):
    """Per recurring task: runs, calls and usage per run vs the previous snapshot's "tasks"."""
    by = defaultdict(list)
    for s in sessions:
        main, alls = task_label(s)
        if main:
            by[main].append((s, len(alls) > 1))
    stats, L = {}, ["## Recurring tasks, like for like (session → the tasks/<slug> it used most; * = also touched other tasks, "
                        "left out of the per-run numbers when the task has single-task runs)", ""]
    for slug, runs in sorted(by.items(), key=lambda kv: -sum(s["tok"]["usage"] for s, _ in kv[1])):
        pure = [s for s, mixed in runs if not mixed] or [s for s, _ in runs]  # a mixed session's cost isn't this task's
        n = len(pure)
        st = {"runs": n, "calls_per_run": round(sum(len(s["calls"]) for s in pure) / n, 1),
              "usage_per_run_M": round(sum(s["tok"]["usage"] for s in pure) / n / 1e6, 2)}
        stats[slug] = st
        p = (prev or {}).get(slug)
        was = f" (was {p['runs']} runs · {p['calls_per_run']} calls · {p['usage_per_run_M']}M)" if p else " (new)" if prev is not None else ""
        each = ", ".join(f"{s['tok']['usage'] / 1e6:.2f}{'*' if mixed else ''}" for s, mixed in runs)
        L.append(f"- `{slug}`: {n} runs · {st['calls_per_run']} calls/run · {st['usage_per_run_M']}M/run{was} · runs (M): {each}")
    return stats, (L if stats else L + ["(no session used a tasks/ file)"]) + [""]


GUIDANCE_READ = re.compile(r"CLAUDE\.md|AGENTS\.md|\s--help\b")


def project_name(path):
    return os.path.basename(os.path.dirname(path)).removeprefix(HOME_PREFIX)


def load_guidance(sessions, extra):
    """[(path, lineno, text of the line + the next, lowercased)]: today's text, so a trap written after the failure
    matches too. ~/.claude/CLAUDE.md, CLAUDE.md/AGENTS.md in each session's cwd, and the --guidance globs."""
    globs = [os.path.join(CLAUDE_HOME, "CLAUDE.md")] + list(extra or [])
    for cwd in sorted({s["cwd"] for s in sessions if s["cwd"]}):
        globs += [os.path.join(cwd, "CLAUDE.md"), os.path.join(cwd, "AGENTS.md")]
    rows, seen = [], set()
    for g in globs:
        for f in sorted(glob.glob(os.path.expanduser(g))):
            if os.path.realpath(f) in seen:  # e.g. a CLAUDE.md that is a symlink to AGENTS.md
                continue
            seen.add(os.path.realpath(f))
            lines = open(f, encoding="utf-8", errors="replace").read().lower().splitlines()
            rows += [(f, i + 1, lines[i] + " " + (lines[i + 1] if i + 1 < len(lines) else "")) for i in range(len(lines))]
    return rows


def _words(s):
    s = re.sub(r"\S*/\S*|\b[0-9a-f]{8,}\b|\d+", " ", s.lower())  # paths, ids and numbers differ every time
    return re.findall(r"[a-z_][\w.-]*[a-z0-9_]|[a-z]", s)


def guidance_hit(err, rows):
    """A failure whose trap is already written down. In order: an identifier from the error (quoted, or
    with _ . -: `pyloudnorm`, `log.attributes`) that at most ~2 guidance lines mention; a 4-word phrase
    ("too many nested clauses"); a rare non-dictionary word (`gofmt`). Exception class names and
    English words are skipped: they match some unrelated note. -> (path, lineno, why) or None."""
    if err.startswith(("Permission to use", "{")):  # a permission-rule denial, or a JSON log line printed by the command
        return None
    w = _words(err)
    generic = re.compile(r"^(\w+(error|exception|warning)|traceback)$")  # ModuleNotFoundError, not jq's "parse error"

    def rare(toks):
        for tok in sorted(toks, key=len, reverse=True):
            if generic.match(tok):
                continue
            pat = re.compile(r"(?<![\w.-])" + re.escape(tok) + r"(?![\w-])")
            hits = [(f, n) for f, n, t in rows if pat.search(t)]
            if 0 < len(hits) <= 4:  # ≤ ~2 lines: each line is in two rows (its own and the one before)
                return hits[0][0], hits[0][1], f"`{tok}`"

    quoted = {t.lower() for t in re.findall(r"['\"`]([\w.-]{4,})['\"`]", err)}
    h = rare({t.strip(".-") for t in quoted} | {t for t in w if len(t) >= 6 and re.search(r"\w[_.-]\w", t)})
    if h:
        return h
    for i in range(len(w) - 3):
        ph = " ".join(w[i:i + 4])
        if len(ph) >= 18 and not any(generic.match(x) for x in w[i:i + 4]):
            for f, n, t in rows:
                if ph in " ".join(_words(t)):
                    return f, n, f'"{ph}"'
    return rare({t for t in w if len(t) >= 5 and t.isalpha() and t not in english()})


@functools.lru_cache(1)
def english():
    try:
        return {x.strip().lower() for x in open("/usr/share/dict/words", encoding="utf-8", errors="replace")}
    except OSError:
        return set()


def guidance_section(sessions, rows):
    """Failures the guidance already covered, and failures followed within 5 calls by a guidance read."""
    hits, after = [], []
    for s in sessions:
        for i, c in enumerate(s["calls"]):
            if not c["error"]:
                continue
            nxt = next((d["desc"] for d in s["calls"][i + 1:i + 6] if GUIDANCE_READ.search(d["desc"])), None)
            h = guidance_hit(c["error"], rows)
            if h:
                f, n, why = h
                where = ("global" if f.startswith(CLAUDE_HOME) else "loaded" if s["cwd"].startswith(os.path.dirname(f))
                         else "NOT loaded here")
                short = f.replace(os.path.expanduser("~/"), "~/")
                hits.append(f"- ({s['title'] or s['project']}) `{one_line(c['desc'], 120)}` → {one_line(c['error'], 140)} "
                            f"— {why} in `{short}:{n}` ({where}){' · then read guidance' if nxt else ''}")
            elif nxt:
                after.append(f"- ({s['title'] or s['project']}) `{one_line(c['desc'], 120)}` → {one_line(c['error'], 140)} "
                             f"— then `{one_line(nxt, 80)}`")
    L = [f"## Guidance misses ({len(hits)}): the failure's trap is already written down (verify the line; it may postdate the failure)", ""]
    L += hits[:40] or ["(none)"]
    L += ["", f"## Failed, then read guidance within 5 calls ({len(after)}): was it there before?", ""]
    return len(hits), L + (after[:30] or ["(none)"]) + [""]


def output_key(c):
    if c["name"] == "Bash":
        return shape(c["desc"])
    if c["name"] == "Read":
        return "Read " + os.path.basename(c["desc"])
    return c["name"]


def token_section(sessions):
    """A tool output is re-read on every later request of its session (until compaction), so
    its cost is its size times the requests left, not its size."""
    tot = Counter()
    for s in sessions:
        tot.update(s["tok"])
    use = tot["usage"] or 1
    hours = {dt.datetime.fromisoformat(k[1:]): v for k, v in tot.items() if k.startswith("h")}
    busiest = max((sum(v for h, v in hours.items() if t <= h < t + dt.timedelta(hours=5)) for t in hours), default=0)
    L = ["## Tokens", "",
         f"**Usage** (input-token equivalents, weighted like API prices; see WEIGHTS): {use / 1e6:.1f}M · "
         f"{use / max(1, len(sessions)) / 1e6:.2f}M per session · subagents {tot['subagents'] / use:.0%} · "
         f"busiest 5-hour window {busiest / use:.0%} of the week", "",
         f"By the context size of the request: <100k {tot['usage<100k'] / use:.0%} · 100–250k "
         f"{tot['usage100-250k'] / use:.0%} · ≥250k {tot['usage>=250k'] / use:.0%} (≥175k {tot['usage>=175k'] / use:.0%}). Every request re-reads the whole "
         f"context, so a long session costs more per step.", "",
         f"{tot['requests']} requests · {tot['context'] / 1e6:.1f}M context tokens read · {tot['output'] / 1e6:.2f}M output", ""]
    first = defaultdict(list)
    for s in sessions:
        if s["tok"]["min"]:
            first[s["project"]].append(s["tok"]["min"])
    L += ["Fixed context per project (a session's smallest request: system prompt, tools, CLAUDE.md files, MEMORY.md), "
          "median tokens · sessions:", ""]
    L += [f"- {p}: {sorted(v)[len(v) // 2] / 1e3:.1f}k · {len(v)}" for p, v in sorted(first.items(), key=lambda kv: -len(kv[1]))]
    cost, size, n = Counter(), Counter(), Counter()
    for s in sessions:
        for c in s["calls"]:
            if c.get("out_chars"):
                k = output_key(c)
                cost[k] += c["out_chars"] / 4 * max(1, s["tok"]["requests"] - c["at_request"])
                size[k] += c["out_chars"] / 4
                n[k] += 1
    L += ["", "Tool outputs that cost most (≈tokens × later requests that re-read them) · calls · avg tokens:", ""]
    L += [f"- `{k}` — {v / 1e6:.1f}M · {n[k]} · {size[k] / n[k]:.0f}" for k, v in cost.most_common(25)]
    return L + [""]


def metrics(sessions, n_inline):
    """Headline numbers, the ones the weekly review logs and compares week over week."""
    n = max(1, len(sessions))
    use = sum(s["tok"]["usage"] for s in sessions) or 1
    calls = sum(len(s["calls"]) for s in sessions)
    failed = sum(1 for s in sessions for c in s["calls"] if c["error"])
    big = max(sessions, key=lambda s: s["tok"]["usage"], default=None)
    tot = Counter()
    for s in sessions:
        tot.update(s["tok"])
    hours = {dt.datetime.fromisoformat(k[1:]): v for k, v in tot.items() if k.startswith("h")}
    busiest = max((sum(v for h, v in hours.items() if t <= h < t + dt.timedelta(hours=5)) for t in hours), default=0)
    m = {"sessions": len(sessions), "calls": calls, "failed": failed,
         "denied": sum(1 for s in sessions for c in s["calls"] if c["denied"]),
         "prompts": sum(len(s["prompts"]) for s in sessions),
         "corrections": sum(p["correction"] for s in sessions for p in s["prompts"]),
         "inline_snippets": n_inline,
         "calls_per_session": round(calls / n, 1), "failed_per_session": round(failed / n, 2),
         "usage_M": round(use / 1e6, 1), "usage_per_session_M": round(use / n / 1e6, 2),
         "subagents_pct": round(100 * tot["subagents"] / use), "busiest_5h_pct": round(100 * busiest / use),
         "ge250k_pct": round(100 * tot["usage>=250k"] / use), "ge175k_pct": round(100 * tot["usage>=175k"] / use)}
    if big and len(sessions) > 1:
        rest = [s for s in sessions if s is not big]
        r_use = sum(s["tok"]["usage"] for s in rest)
        m.update(biggest_session=f"{big['title'] or os.path.basename(big['path'])} ({len(big['calls'])} calls)",
                 biggest_pct=round(100 * big["tok"]["usage"] / use),
                 without_biggest_calls_per_session=round(sum(len(s["calls"]) for s in rest) / len(rest), 1),
                 without_biggest_usage_per_session_M=round(r_use / len(rest) / 1e6, 2))
    return m


def latest_snapshot():
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    older = sorted(f for f in glob.glob(os.path.join(SNAPSHOT_DIR, "*.json")) if os.path.basename(f)[:10] < today)
    return older[-1] if older else None


def compare_section(cur, path):
    prev = json.load(open(path))
    L = [f"## Week over week (vs `{os.path.basename(path)}`)", ""]
    for k, v in cur.items():
        if isinstance(v, dict):  # "tasks": compared in its own section
            continue
        if k in prev and prev[k] != v:
            L.append(f"- {k}: {prev[k]} → {v}")
        elif k not in prev:
            L.append(f"- {k}: {v} (new)")
    return L + [""]


def grep_sessions(pat, since, until, projects, in_results, max_hits):
    """`--grep`: "check claude history" in one call. Prints the sessions whose prompts, replies or
    tool calls (+ tool results with --in-results) match the regex, newest first, with snippets."""
    rx = re.compile(pat, re.I)
    me = os.environ.get("CLAUDE_CODE_SESSION_ID") or "-"
    paths = [f for f in glob.glob(os.path.join(ROOT, "*", "*.jsonl"))
             if os.path.getmtime(f) >= since.timestamp() and (not projects or any(s in f for s in projects))
             and not os.path.basename(f).startswith(me)]
    found = []
    for path in paths:
        title, first, hits, seen = "", None, [], set()
        for ln in open(path, encoding="utf-8", errors="replace"):
            if len(hits) >= max_hits and title:
                break
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if d.get("type") == "ai-title":
                title = d.get("aiTitle") or title
                continue
            if d.get("isSidechain") or d.get("type") not in ("user", "assistant") or d.get("uuid") in seen:
                continue
            seen.add(d.get("uuid"))
            ts = d.get("timestamp") or ""
            if ts:
                t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if t < since or (until and t >= until):
                    continue
                first = first or t
            content = (d.get("message") or {}).get("content")
            parts = []
            if d["type"] == "assistant" and isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "text":
                        parts.append(("CLAUDE", b.get("text", "")))
                    elif isinstance(b, dict) and b.get("type") == "tool_use":
                        inp = b.get("input") or {}
                        desc = inp.get("command") if b.get("name") == "Bash" else json.dumps(inp, ensure_ascii=False)
                        if "--grep" not in (desc or ""):  # not this search itself
                            parts.append(("CALL", desc or ""))
            elif d["type"] == "user":
                if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                    if in_results:
                        parts.append(("RESULT", text_of(content)))
                elif (d.get("origin") or {}).get("kind", "human") == "human":
                    parts.append(("USER", NOISE.sub("", text_of(content))))
            for role, txt in parts:
                m = rx.search(txt)
                if m and len(hits) < max_hits:
                    a = max(0, m.start() - 120)
                    hits.append(f"  {ts[5:16].replace('T', ' ')} {role}: {'…' if a else ''}{one_line(txt[a:m.end() + 200], 330)}")
        if hits and first:
            found.append((first, path, title, hits))
    found.sort(key=lambda x: x[0], reverse=True)
    for first, path, title, hits in found:
        proj = project_name(path)
        print(f"{first:%a %Y-%m-%d %H:%M} · {proj} · {title or '(untitled)'} · {os.path.basename(path)[:8]}")
        print("\n".join(hits))
    print(f"[grep] {len(found)} sessions of {len(paths)} match /{pat}/ (this session skipped)", file=sys.stderr)
    if found:
        print(f"[grep] read the matching turns: --show {os.path.basename(found[0][1])[:8]} --grep '<regex>'", file=sys.stderr)


def show_session(ids, pat, in_results):
    """`--show ID`: one past session as turns (a human prompt up to the next one): the prompt, each
    tool call on one line (✗ = failed), Claude's text (a turn's last reply in full, up to 3000
    chars). With --grep, only the turns that match, and in them only the matching calls (the rest
    as a count). Replaces hand-written jq over the JSONL."""
    rx = re.compile(pat, re.I) if pat else None
    for sid in ids:
        paths = glob.glob(os.path.join(ROOT, "*", f"{sid}*.jsonl"))
        if len(paths) != 1:
            print(f"[show] {sid}: {len(paths)} transcripts match (need exactly 1)", file=sys.stderr)
            continue
        title, turns, seen, pending = "", [], set(), {}
        for ln in open(paths[0], encoding="utf-8", errors="replace"):
            try:
                d = json.loads(ln)
            except ValueError:
                continue
            if d.get("type") == "ai-title":
                title = d.get("aiTitle") or title
                continue
            if d.get("isSidechain") or d.get("type") not in ("user", "assistant") or d.get("uuid") in seen:
                continue
            seen.add(d.get("uuid"))
            ts = (d.get("timestamp") or "")[5:16].replace("T", " ")
            content = (d.get("message") or {}).get("content")
            if d["type"] == "user":
                if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                    for b in content:
                        c = pending.pop(b.get("tool_use_id"), None) if isinstance(b, dict) else None
                        if c is None:
                            continue
                        out = text_of(b.get("content"))
                        if b.get("is_error") or re.match(r"(Exit code [1-9]|Traceback|Error:)", out.strip()):
                            c[0] = "✗"
                        if in_results:
                            c.append(out)
                    continue
                if (d.get("origin") or {}).get("kind", "human") != "human":
                    continue
                txt = NOISE.sub("", text_of(content)).strip()
                if not txt or txt.startswith("<"):
                    continue
                if txt.startswith("This session is being continued"):
                    txt = "[compacted: summary of the turns above]"
                turns.append({"head": f"{ts} USER: {one_line(txt, 1500)}", "items": [], "raw": [txt]})
            elif isinstance(content, list) and turns:
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text" and b.get("text", "").strip():
                        turns[-1]["items"].append(["CLAUDE", b["text"]])
                    elif b.get("type") == "tool_use":
                        c = [" ", f"{b.get('name')}: {describe_call(b.get('name'), b.get('input') or {})}"]
                        pending[b.get("id")] = c
                        turns[-1]["items"].append(c)
        proj = project_name(paths[0])
        shown = 0
        for t in turns:
            texts = t["raw"] + [x for it in t["items"] for x in it[1:]]
            if rx and not any(rx.search(x) for x in texts):
                continue
            shown += 1
            print(t["head"])
            last = max((i for i, it in enumerate(t["items"]) if it[0] == "CLAUDE"), default=-1)
            hidden = 0  # with --grep, calls that don't match collapse into a count
            for i, it in enumerate(t["items"]):
                if it[0] != "CLAUDE" and rx and not any(rx.search(x) for x in it[1:]):
                    hidden += 1
                    continue
                if hidden:
                    print(f"    (+{hidden} calls)")
                    hidden = 0
                if it[0] == "CLAUDE":
                    print(f"  CLAUDE: {one_line(it[1], 3000 if i == last else 300)}")
                else:
                    print(f"  {it[0]} {one_line(it[1], 200)}")
            if hidden:
                print(f"    (+{hidden} calls)")
        print(f"[show] {os.path.basename(paths[0])[:8]} · {proj} · {title or '(untitled)'}: "
              f"{shown} of {len(turns)} turns{f' match /{pat}/' if pat else ''} (times UTC)", file=sys.stderr)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--since", default="7d")
    p.add_argument("--until")
    p.add_argument("--project", nargs="*", help="substring(s) of the project dir name")
    p.add_argument("--out")
    p.add_argument("--summary", action="store_true", help="with --out: print the part above ## Sessions")
    p.add_argument("--compare", nargs="?", const="latest", metavar="PATH",
                   help="add a week-over-week section vs $CLAUDE_CONFIG_DIR/digest/ (default: newest earlier snapshot)")
    p.add_argument("--grep", metavar="REGEX", help="search past sessions instead (case-insensitive); --since 30d etc.")
    p.add_argument("--in-results", action="store_true", help="with --grep: also search tool outputs (slower, noisier)")
    p.add_argument("--max-hits", type=int, default=4, help="with --grep: snippets per session")
    p.add_argument("--guidance", nargs="*", metavar="GLOB", help="more guidance files to match failures against (docs/*.md …)")
    p.add_argument("--show", nargs="+", metavar="ID",
                   help="print past session(s) by id prefix as turns; with --grep only the matching turns")
    args = p.parse_args()
    if args.show:
        return show_session(args.show, args.grep, args.in_results)
    since = parse_since(args.since)
    until = parse_since(args.until) if args.until else None
    if args.grep:
        return grep_sessions(args.grep, since, until, args.project, args.in_results, args.max_hits)

    paths = [f for f in glob.glob(os.path.join(ROOT, "*", "*.jsonl"))
             if os.path.getmtime(f) >= since.timestamp()
             and (not args.project or any(s in f for s in args.project))]
    print(f"[digest] {len(paths)} transcripts touched since {since:%Y-%m-%d}", file=sys.stderr)
    sessions = [s for s in (load_session(f, since, until) for f in sorted(paths)) if s]
    sessions.sort(key=lambda s: s["start"])

    shapes, shape_err = Counter(), Counter()
    same_err = defaultdict(list)
    inline = []
    for s in sessions:
        for c in s["calls"]:
            if c["name"] != "Bash":
                continue
            sh = shape(c["desc"])
            shapes[sh] += 1
            if c["error"]:
                shape_err[sh] += 1
                same_err[re.sub(r"\d+", "N", c["error"])[:160]].append(s["title"] or s["path"])
            if sh.startswith("python -c") or sh.startswith("python - <<"):
                inline.append((s["title"], one_line(c["desc"], 300)))

    L = [f"# Claude sessions digest: {since:%Y-%m-%d} → {(until or dt.datetime.now(dt.timezone.utc)):%Y-%m-%d}", ""]
    n_calls = sum(len(s["calls"]) for s in sessions)
    n_err = sum(1 for s in sessions for c in s["calls"] if c["error"])
    n_den = sum(1 for s in sessions for c in s["calls"] if c["denied"])
    n_den_cls = sum(1 for s in sessions for c in s["calls"] if c["denied"] == "classifier")
    L += [f"{len(sessions)} sessions · {n_calls} tool calls · {n_err} failed · {n_den} denied ({n_den_cls} by the auto-mode classifier) · "
          f"{sum(len(s['prompts']) for s in sessions)} prompts "
          f"({sum(p['correction'] for s in sessions for p in s['prompts'])} look like corrections)", ""]

    m = metrics(sessions, len(inline))
    path = (latest_snapshot() if args.compare == "latest" else args.compare) if args.compare else None
    prev_tasks = json.load(open(path)).get("tasks", {}) if path else None
    m["tasks"], task_lines = task_section(sessions, prev_tasks)
    m["guidance_misses"], guide_lines = guidance_section(sessions, load_guidance(sessions, args.guidance))
    if args.compare:
        L += compare_section(m, path) if path else ["## Week over week", "", "(no earlier snapshot)", ""]
    L += task_lines + guide_lines
    if not args.project and not args.until:
        os.makedirs(SNAPSHOT_DIR, exist_ok=True)
        snap = os.path.join(SNAPSHOT_DIR, dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d") + ".json")
        with open(snap, "w") as f:
            json.dump(m, f, indent=1)
        print(f"[digest] saved {snap}", file=sys.stderr)
    L += token_section(sessions)
    L += ["## Most repeated command shapes (calls · failed)", ""]
    L += [f"- `{sh}` — {n} · {shape_err[sh]}" for sh, n in shapes.most_common(30)]
    L += ["", "## Failures seen more than once (normalised message → sessions)", ""]
    for msg, where in sorted(same_err.items(), key=lambda kv: -len(kv[1])):
        if len(where) > 1:
            L.append(f"- ×{len(where)} `{msg}` — {', '.join(sorted(set(where)))[:200]}")
    L += ["", f"## Inline python snippets ({len(inline)}): candidates for a script flag or helper", ""]
    L += [f"- ({t}) `{c}`" for t, c in inline[:80]]

    L += ["", "## Sessions", ""]
    for s in sessions:
        errs = [c for c in s["calls"] if c["error"]]
        den = [c for c in s["calls"] if c["denied"]]
        L += [f"### {s['start']:%a %m-%d %H:%M} · {s['project']} · {s['title'] or '(untitled)'}",
              f"`{os.path.basename(s['path'])}` · {len(s['calls'])} calls · {len(errs)} failed · {len(den)} denied · "
              f"{s['tok']['usage'] / 1e6:.1f}M usage, peak context {s['tok']['peak'] / 1e3:.0f}k", ""]
        for pr in s["prompts"]:
            L.append(f"- {'**[correction?]** ' if pr['correction'] else ''}USER: {one_line(pr['text'], 500)}")
        tools = Counter(c["name"] for c in s["calls"])
        L.append(f"- tools: {dict(tools)}")
        for c in errs:
            L.append(f"  - FAILED `{one_line(c['desc'], 180)}` → {c['error']}")
        for c in den:
            L.append(f"  - DENIED ({c['denied']}) `{c['name']}: {one_line(c['desc'], 180)}`")
        L.append("")

    out = "\n".join(L)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(out)
        print(f"[digest] wrote {args.out} ({len(out) / 1e3:.0f} KB)", file=sys.stderr)
        if args.summary:
            print(out.split("\n## Sessions")[0])
    else:
        print(out)


if __name__ == "__main__":
    main()
