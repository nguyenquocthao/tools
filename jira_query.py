"""Jira + Confluence CLI, mirroring slack_query.py's style: JSON on
stdout, progress on stderr. Read-only except six writes: `create`,
`add-comment`, `edit-comment`, `attach`, `transition` and `assign` (`--dry-run`
shows what would be sent; --apply is required to write).

Set JIRA_URL, JIRA_EMAIL and JIRA_API_TOKEN in the environment (Jira Cloud).

The same token reaches Confluence on the same site: Atlassian API tokens are
account-scoped, not product-scoped, so the Jira credentials above also authorize
`/wiki/...`. That is why the Confluence commands live here rather than in a
separate script with a duplicate copy of the auth.

Two things exist to keep a lookup down to ONE command:

- `--flat` prints one line per row instead of JSON, so a result does not have to
  be piped through a hand-written `python -c` formatter to be readable (and the
  formatter cannot guess the payload shape wrong).
- `get` is a raw authenticated GET against any Jira or Confluence path, so an
  endpoint without a dedicated command here does not need an ad-hoc script.
  Same role as `opensearch_query.py get`.
"""
import html
import json
from _service_support import cache_path, save_cache
import mimetypes
import os
import re
import subprocess
import sys
import time

import requests
from _read_api import ApiError, base_url as checked_base_url
from _service_support import FixedSiteSession

CACHE_DIR = cache_path("jira", *(os.environ.get(key, "") for key in ("JIRA_URL", "JIRA_EMAIL", "JIRA_API_TOKEN")))
PROJECTS_CACHE = os.path.join(CACHE_DIR, "projects.json")
SPACES_CACHE = os.path.join(CACHE_DIR, "spaces.json")
CACHE_MAX_AGE_SECS = 24 * 3600


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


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


def client():
    base_url = os.environ.get("JIRA_URL")
    email = os.environ.get("JIRA_EMAIL")
    token = os.environ.get("JIRA_API_TOKEN")
    if not base_url or not email or not token:
        print("JIRA_URL, JIRA_EMAIL, and JIRA_API_TOKEN must be set in the environment", file=sys.stderr)
        sys.exit(1)
    base_url = checked_base_url(base_url, "JIRA_URL")
    session = FixedSiteSession(base_url)
    session.auth = (email, token)
    session.headers.update({"Accept": "application/json"})
    return session, base_url.rstrip("/")


def _emit(data, flat_rows=None, flat: bool = False) -> None:
    """JSON by default; one line per row under --flat."""
    if flat and flat_rows is not None:
        for row in flat_rows:
            print(row)
        return
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _field(issue: dict, name: str) -> str:
    """Pull a search/issue field, flattening the {name: ...} objects Jira nests."""
    value = (issue.get("fields") or {}).get(name)
    if isinstance(value, dict):
        return str(value.get("name") or value.get("displayName") or "")
    return "" if value is None else str(value)


def _issue_row(issue: dict) -> str:
    return " | ".join(
        (
            issue.get("key", ""),
            _field(issue, "status"),
            _field(issue, "issuetype"),
            _field(issue, "assignee") or "-",
            _field(issue, "summary"),
        )
    )


# ---------------------------------------------------------------------------
# Jira
# ---------------------------------------------------------------------------


def cmd_list_projects(flat: bool, refresh: bool):
    """Cached for 24h: the project list barely changes day to day."""
    projects = None if refresh else _load_cache(PROJECTS_CACHE, CACHE_MAX_AGE_SECS)
    if projects is None:
        session, base_url = client()
        projects = []
        start_at = 0
        while True:
            resp = session.get(
                f"{base_url}/rest/api/3/project/search",
                params={"startAt": start_at, "maxResults": 50},
            )
            resp.raise_for_status()
            data = resp.json()
            projects.extend(data["values"])
            if data.get("isLast", True):
                break
            start_at += len(data["values"])
        _save_cache(PROJECTS_CACHE, projects)
    _emit(
        projects,
        [f"{p.get('key','')} | {p.get('id','')} | {p.get('name','')}" for p in projects],
        flat,
    )


def cmd_project_info(project: str):
    session, base_url = client()
    resp = session.get(f"{base_url}/rest/api/3/project/{project}")
    resp.raise_for_status()
    print(json.dumps(resp.json(), indent=2, ensure_ascii=False))


# Trimmed field set for search results — get-issue shows the rest (--raw: the full payload).
SEARCH_FIELDS = "summary,issuetype,status,priority,assignee,reporter,created,updated"


def _search(session, base_url: str, jql: str, max_results: int, fields: str = SEARCH_FIELDS) -> list:
    issues = []
    next_page_token = None
    while len(issues) < max_results:
        params = {
            "jql": jql,
            "maxResults": min(max_results - len(issues), 100),
            "fields": fields,
        }
        if next_page_token:
            params["nextPageToken"] = next_page_token
        resp = session.get(f"{base_url}/rest/api/3/search/jql", params=params)
        resp.raise_for_status()
        data = resp.json()
        issues.extend(data["issues"])
        next_page_token = data.get("nextPageToken")
        if data.get("isLast", True) or not next_page_token:
            break
    return issues[:max_results]


def cmd_search(jql: str, max_results: int, flat: bool):
    session, base_url = client()
    issues = _search(session, base_url, jql, max_results)
    if not issues:
        # A bare `[]` reads the same whether the query is wrong, the project is
        # empty, or the token cannot see it — say which on stderr so the next
        # step isn't three more probes.
        log(f"0 issues for JQL: {jql}")
        log("  The query ran without error, so this is a genuine empty result for")
        log("  this token. Check the project really has issues (`search 'project = X'`)")
        log("  and that the fixVersion/filter names match (`release <project>`).")
    _emit(issues, [_issue_row(i) for i in issues], flat)


FIELDS_CACHE = os.path.join(CACHE_DIR, "fields.json")
ISSUE_COMMENTS_SHOWN = 5
NOISE_FIELDS = {"Rank"}   # board ordering string, never useful to read


def _field_names(session, base_url: str) -> dict:
    """customfield id -> display name ("customfield_10699" -> "Sub-Project"), cached 24h."""
    names = _load_cache(FIELDS_CACHE, CACHE_MAX_AGE_SECS)
    if names is None:
        resp = session.get(f"{base_url}/rest/api/3/field")
        resp.raise_for_status()
        names = {f["id"]: f["name"] for f in resp.json()}
        _save_cache(FIELDS_CACHE, names)
    return names


def _plain(value):
    """A Jira field value as a short scalar/list, or None when it is noise (rank, SLA blobs)."""
    if value is None or value == [] or value == "":
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        items = [_plain(v) for v in value]
        items = [i for i in items if i is not None and not isinstance(i, (dict, list))]
        return items or None
    if isinstance(value, dict):
        if value.get("type") == "doc":
            return adf_to_text(value).strip() or None
        for key in ("value", "displayName", "name", "key"):
            if value.get(key):
                return value[key]
    return None


def _issue_summary(issue: dict, names: dict) -> dict:
    """The fields a reader wants, with ADF bodies as text and custom fields by name.
    `get-issue --raw` still prints Jira's full payload."""
    f = issue.get("fields") or {}
    comments = (f.get("comment") or {}).get("comments") or []
    out = {
        "key": issue.get("key"),
        "summary": f.get("summary"),
        "type": _plain(f.get("issuetype")),
        "status": _plain(f.get("status")),
        "priority": _plain(f.get("priority")),
        "assignee": _plain(f.get("assignee")),
        "reporter": _plain(f.get("reporter")),
        "created": (f.get("created") or "")[:16],
        "updated": (f.get("updated") or "")[:16],
        "parent": (f.get("parent") or {}).get("key"),
        "labels": f.get("labels") or None,
        "components": _plain(f.get("components")),
        "fix_versions": _plain(f.get("fixVersions")),
        "description": adf_to_text(f.get("description")).strip() or None,
        "custom": {
            names.get(k, k): p for k, v in sorted(f.items())
            if k.startswith("customfield_") and names.get(k) not in NOISE_FIELDS
            and (p := _plain(v)) is not None
        } or None,
        "subtasks": [f"{s['key']} [{_plain(s['fields'].get('status'))}] {s['fields'].get('summary')}"
                     for s in f.get("subtasks") or []] or None,
        "links": [
            f"{(l.get('type') or {}).get('outward' if 'outwardIssue' in l else 'inward', '')} "
            f"{o['key']} [{_plain(o['fields'].get('status'))}] {o['fields'].get('summary')}"
            for l in f.get("issuelinks") or []
            if (o := l.get("outwardIssue") or l.get("inwardIssue"))
        ] or None,
        "attachments": [f"{a.get('filename')} ({a.get('size', 0) // 1024} KB, {a.get('created', '')[:10]}, id {a.get('id')})"
                        for a in f.get("attachment") or []] or None,
        "comments_total": len(comments),
        "comments": [
            {"id": c.get("id"), "created": c.get("created", "")[:16],
             "author": (c.get("author") or {}).get("displayName"),
             "text": adf_to_text(c.get("body")).strip()}
            for c in comments[-ISSUE_COMMENTS_SHOWN:]
        ] or None,
    }
    if len(comments) > ISSUE_COMMENTS_SHOWN:
        out["comments_note"] = (f"last {ISSUE_COMMENTS_SHOWN} of {len(comments)}; "
                                f"all: comments {issue.get('key')} --flat")
    return {k: v for k, v in out.items() if v is not None}


def cmd_get_issue(issue_keys: list, flat: bool, raw: bool = False):
    """One HTTP call for N keys — a shell `for` loop over single lookups was the
    old way and cost one round-trip per issue. Default JSON is `_issue_summary`
    (description and last comments as text); `--raw` prints Jira's payload."""
    session, base_url = client()
    if len(issue_keys) == 1:
        resp = session.get(f"{base_url}/rest/api/3/issue/{issue_keys[0]}")
        resp.raise_for_status()
        issues = [resp.json()]
    else:
        keys = ",".join(f'"{k}"' for k in issue_keys)
        issues = _search(session, base_url, f"key in ({keys})", len(issue_keys),
                         fields="*all" if not flat else SEARCH_FIELDS)
    if not raw and not flat:
        names = _field_names(session, base_url)
        issues = [_issue_summary(i, names) for i in issues]
    _emit(
        issues if len(issues) > 1 else issues[0],
        [_issue_row(i) for i in issues] if flat else None,
        flat,
    )


def cmd_comments(issue_key: str, max_results: int, flat: bool):
    session, base_url = client()
    resp = session.get(
        f"{base_url}/rest/api/3/issue/{issue_key}/comment",
        params={"maxResults": max_results},
    )
    resp.raise_for_status()
    comments = resp.json()["comments"]
    rows = []
    for c in comments:
        author = (c.get("author") or {}).get("displayName", "?")
        rows.append(f"{c.get('created','')[:16]} | {c.get('id')} | {author} | "
                    f"{adf_to_text(c.get('body'))[:160]}")
    _emit(comments, rows, flat)


def text_to_adf(text: str) -> dict:
    """Plain text -> the ADF document the v3 comment API requires.

    Blank lines separate paragraphs, single newlines become hard breaks,
    `backticks` become inline code and ```lang fenced blocks``` become code
    blocks, so a pasted Slack-style note keeps its shape. `[~accountid:ID]`
    becomes an @mention (look the id up with `get /rest/api/3/user/search?query=`).
    """
    def node(p: str) -> dict:
        if p.startswith("`") and p.endswith("`") and len(p) > 1:
            return {"type": "text", "text": p[1:-1], "marks": [{"type": "code"}]}
        m = re.fullmatch(r"\[~accountid:([^\]]+)\]", p)
        if m:  # Jira wiki-markup mention -> a real @mention (notifies the user)
            return {"type": "mention", "attrs": {"id": m.group(1)}}
        return {"type": "text", "text": p}

    def inline(line: str) -> list:
        parts = re.split(r"(`[^`]+`|\[~accountid:[^\]]+\])", line)
        return [node(p) for p in parts if p]

    paragraphs = []
    for i, chunk in enumerate(re.split(r"^```(\w*)\n(.*?)^```[ \t]*$", text.strip(), flags=re.M | re.S)):
        # re.split with two groups yields [text, lang, code, text, lang, code, ..., text]
        if i % 3 == 1:
            lang = chunk
            continue
        if i % 3 == 2:
            block = {"type": "codeBlock", "content": [{"type": "text", "text": chunk.rstrip("\n")}]}
            if lang:
                block["attrs"] = {"language": lang}
            paragraphs.append(block)
            continue
        for para in re.split(r"\n\s*\n", chunk.strip()):
            if not para.strip():
                continue
            content = []
            for j, line in enumerate(para.split("\n")):
                if j:
                    content.append({"type": "hardBreak"})
                content.extend(inline(line))
            paragraphs.append({"type": "paragraph", "content": content})
    return {"type": "doc", "version": 1, "content": paragraphs}


def media_single(session, base_url: str, attachment: dict, path: str) -> dict:
    """ADF node that shows an uploaded attachment inline, as the Jira editor
    does when a file is pasted into a comment. ADF wants the media-store file
    id, not the attachment id; the attachment's content URL redirects to
    api.media.atlassian.com/file/<that id>/binary."""
    resp = session.get(f"{base_url}/rest/api/3/attachment/content/{attachment['id']}",
                       allow_redirects=False)
    m = re.search(r"/file/([0-9a-f-]{36})/", resp.headers.get("Location", ""))
    if not m:
        raise RuntimeError(f"No media id for attachment {attachment['id']} (HTTP {resp.status_code})")
    attrs = {"type": "file", "id": m.group(1), "collection": "", "alt": attachment.get("filename")}
    size = media_size(path)
    if size:
        attrs["width"], attrs["height"] = size
    return {"type": "mediaSingle", "attrs": {"layout": "align-start"},
            "content": [{"type": "media", "attrs": attrs}]}


def media_size(path: str):
    """(width, height) of an image or video via ffprobe, else None (Jira then
    lays the preview out from the file once it is processed)."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                              "-show_entries", "stream=width,height", "-of", "csv=p=0", path],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        w, h = out.split(",")[:2]
        return int(w), int(h)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def cmd_add_comment(issue_key: str, text: str, embeds: list, dry_run: bool):
    """Post `text` as a comment on `issue_key`. `text` of `-` reads stdin.
    Each file in `embeds` is uploaded as an attachment and shown inline after
    the text (a video plays in the comment, like one pasted in the editor)."""
    if text == "-":
        text = sys.stdin.read()
    if not text.strip():
        log("Empty comment; nothing posted.")
        sys.exit(1)
    missing = [p for p in embeds if not os.path.isfile(p)]
    if missing:
        log(f"Not a file: {', '.join(missing)}")
        sys.exit(1)
    body = {"body": text_to_adf(text)}
    if dry_run:
        for p in embeds:
            log(f"--dry-run: would attach {p} ({os.path.getsize(p)} bytes, {media_size(p)}) "
                f"and show it inline")
        log(f"--dry-run: would POST to /rest/api/3/issue/{issue_key}/comment")
        print(json.dumps(body, indent=2, ensure_ascii=False))
        return
    session, base_url = client()
    for p in embeds:
        for a in upload_attachments(session, base_url, issue_key, [p]):
            body["body"]["content"].append(media_single(session, base_url, a, p))
    resp = session.post(f"{base_url}/rest/api/3/issue/{issue_key}/comment", json=body)
    resp.raise_for_status()
    c = resp.json()
    log(f"Posted comment {c.get('id')} on {issue_key}: "
        f"{base_url}/browse/{issue_key}?focusedCommentId={c.get('id')}")
    print(json.dumps({"id": c.get("id"), "issue": issue_key, "created": c.get("created"),
                      "author": (c.get("author") or {}).get("displayName")}, ensure_ascii=False))


MEDIA_NODES = ("mediaSingle", "mediaGroup")


def cmd_edit_comment(issue_key: str, comment_id: str, text: str, embeds: list,
                     drop_media: bool, dry_run: bool):
    """Replace the text of comment `comment_id` on `issue_key` (ids: `comments
    --flat`). `text` of `-` reads stdin, formatted like `add-comment`.

    The comment's embedded images/videos are kept after the new text (a REST
    edit replaces the whole body, so they would otherwise vanish), unless
    `drop_media`. Each file in `embeds` is uploaded and shown after them."""
    if text == "-":
        text = sys.stdin.read()
    if not text.strip():
        log("Empty comment; nothing changed.")
        sys.exit(1)
    missing = [p for p in embeds if not os.path.isfile(p)]
    if missing:
        log(f"Not a file: {', '.join(missing)}")
        sys.exit(1)
    session, base_url = client()
    url = f"{base_url}/rest/api/3/issue/{issue_key}/comment/{comment_id}"
    resp = session.get(url)
    resp.raise_for_status()
    old = (resp.json().get("body") or {}).get("content") or []
    kept = [] if drop_media else [b for b in old if b.get("type") in MEDIA_NODES]
    dropped = sum(b.get("type") in MEDIA_NODES for b in old) - len(kept)
    body = {"body": text_to_adf(text)}
    body["body"]["content"].extend(kept)
    if dry_run:
        log(f"--dry-run: keeps {len(kept)} embedded media, drops {dropped}")
        for p in embeds:
            log(f"--dry-run: would attach {p} ({os.path.getsize(p)} bytes, {media_size(p)}) "
                f"and show it inline")
        log(f"--dry-run: would PUT to /rest/api/3/issue/{issue_key}/comment/{comment_id}")
        print(json.dumps(body, indent=2, ensure_ascii=False))
        return
    for p in embeds:
        for a in upload_attachments(session, base_url, issue_key, [p]):
            body["body"]["content"].append(media_single(session, base_url, a, p))
    resp = session.put(url, json=body)
    resp.raise_for_status()
    c = resp.json()
    log(f"Edited comment {c.get('id')} on {issue_key} (kept {len(kept)} embedded media): "
        f"{base_url}/browse/{issue_key}?focusedCommentId={c.get('id')}")
    print(json.dumps({"id": c.get("id"), "issue": issue_key, "updated": c.get("updated"),
                      "author": (c.get("author") or {}).get("displayName")}, ensure_ascii=False))


def cmd_attach(issue_key: str, paths: list, dry_run: bool):
    """Upload each file in `paths` as an attachment on `issue_key` (one POST
    per file, so a failure names the file). Jira refuses the multipart upload
    without `X-Atlassian-Token: no-check` (its XSRF guard)."""
    missing = [p for p in paths if not os.path.isfile(p)]
    if missing:
        log(f"Not a file: {', '.join(missing)}")
        sys.exit(1)
    if dry_run:
        for p in paths:
            log(f"--dry-run: would POST {p} ({os.path.getsize(p)} bytes, "
                f"{mimetypes.guess_type(p)[0] or 'application/octet-stream'}) "
                f"to /rest/api/3/issue/{issue_key}/attachments")
        return
    session, base_url = client()
    out = [{"id": a.get("id"), "issue": issue_key, "filename": a.get("filename"),
            "size": a.get("size"), "mimeType": a.get("mimeType")}
           for a in upload_attachments(session, base_url, issue_key, paths)]
    print(json.dumps(out, ensure_ascii=False))


def upload_attachments(session, base_url: str, issue_key: str, paths: list) -> list:
    """POST each file to `issue_key`; return Jira's attachment objects."""
    out = []
    for p in paths:
        with open(p, "rb") as f:
            resp = session.post(
                f"{base_url}/rest/api/3/issue/{issue_key}/attachments",
                headers={"X-Atlassian-Token": "no-check"},
                files={"file": (os.path.basename(p),
                                f, mimetypes.guess_type(p)[0] or "application/octet-stream")},
                timeout=300,
            )
        resp.raise_for_status()
        for a in resp.json():
            log(f"Attached {a.get('filename')} ({a.get('size')} bytes) to {issue_key}: "
                f"{base_url}/browse/{issue_key}")
            out.append(a)
    return out


def _fold(text: str) -> set:
    """Lower-cased words with diacritics removed: 'Sơn Lê Minh' -> {'son', 'le', 'minh'}.
    Split on any non-word character, so the display name 'dat.ly' is {'dat', 'ly'}."""
    import unicodedata
    text = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    return set(re.findall(r"\w+", "".join(c for c in text if not unicodedata.combining(c)).lower()))


def cmd_transition(issue_key: str, status: str, dry_run: bool):
    """Move an issue to `status` (a target status name, case-insensitive, or a transition id)."""
    session, base_url = client()
    resp = session.get(f"{base_url}/rest/api/3/issue/{issue_key}/transitions")
    resp.raise_for_status()
    options = resp.json()["transitions"]
    match = [t for t in options if t["id"] == status
             or t["to"]["name"].lower() == status.lower() or t["name"].lower() == status.lower()]
    if len(match) != 1:
        log(f"No single transition matches {status!r}. Available: "
            + ", ".join(f"{t['id']}={t['to']['name']}" for t in options))
        sys.exit(1)
    t = match[0]
    if dry_run:
        log(f"--dry-run: would move {issue_key} via transition {t['id']} to {t['to']['name']}")
        return
    resp = session.post(f"{base_url}/rest/api/3/issue/{issue_key}/transitions",
                        json={"transition": {"id": t["id"]}})
    resp.raise_for_status()
    log(f"{issue_key} -> {t['to']['name']}")
    print(json.dumps({"issue": issue_key, "status": t["to"]["name"]}, ensure_ascii=False))


def _assignable_user(session, base_url: str, who: str, scope: dict) -> dict:
    """The one assignable user matching `who`, ignoring diacritics and word order
    ('Le Minh Son' finds 'Sơn Lê Minh'). `scope` is {"issueKey": ...} or
    {"project": ...}; exits listing the candidates unless exactly one matches."""
    users = {}
    for q in [who] + who.split():  # Jira's own search doesn't fold diacritics
        r = session.get(f"{base_url}/rest/api/3/user/assignable/search",
                        params={**scope, "query": q, "maxResults": 50})
        r.raise_for_status()
        users.update({u["accountId"]: u for u in r.json()})
    want = _fold(who)
    hits_ = [u for u in users.values()
             if want <= _fold(u.get("displayName", "")) or who == u["accountId"]
             or who.lower() == (u.get("emailAddress") or "").lower()]
    if len(hits_) != 1:
        log(f"{len(hits_)} assignable users match {who!r}: "
            + (", ".join(u["displayName"] for u in hits_) or "none"))
        sys.exit(1)
    return hits_[0]


def cmd_assign(issue_key: str, who: str, dry_run: bool):
    """Assign to an assignable user, matched ignoring diacritics and word order
    ('Le Minh Son' finds 'Sơn Lê Minh'). `-` or `none` unassigns."""
    session, base_url = client()
    account = None
    if who.lower() not in ("-", "none"):
        account = _assignable_user(session, base_url, who, {"issueKey": issue_key})
    name = account["displayName"] if account else "Unassigned"
    if dry_run:
        log(f"--dry-run: would assign {issue_key} to {name}")
        return
    resp = session.put(f"{base_url}/rest/api/3/issue/{issue_key}/assignee",
                       json={"accountId": account["accountId"] if account else None})
    resp.raise_for_status()
    log(f"{issue_key} assigned to {name}")
    print(json.dumps({"issue": issue_key, "assignee": name}, ensure_ascii=False))


def _field_value(field: dict, value: str):
    """`value` in the shape `field` takes: a select option by its name, a list
    of them for a multi-select, else the plain string (or number)."""
    schema = field.get("schema", {})
    allowed = field.get("allowedValues") or []
    if allowed:
        names = [v.strip() for v in value.split(",")] if schema.get("type") == "array" else [value]
        picked = []
        for n in names:
            match = [a for a in allowed
                     if n.lower() in ((a.get("value") or "").lower(), (a.get("name") or "").lower())
                     or n == a.get("id")]
            if len(match) != 1:
                log(f"{field['name']}: {n!r} is not one of: "
                    + ", ".join(a.get("value") or a.get("name") or a["id"] for a in allowed))
                sys.exit(1)
            picked.append({"id": match[0]["id"]})
        return picked if schema.get("type") == "array" else picked[0]
    if schema.get("type") == "number":
        return float(value)
    if schema.get("type") == "array":
        return [v.strip() for v in value.split(",")]
    return value


def cmd_create(project: str, summary: str, description: str, issue_type: str,
               assignee: str | None, fields: list, parent: str | None, dry_run: bool):
    """Create an issue. `description` of `-` reads stdin (plain text -> ADF, as
    add-comment). `fields` are "Name=Value" strings for the project's other
    fields, matched by name or id: select options by their name, comma-separated
    for multi-selects. Required fields left unset are listed with their allowed
    values before anything is sent, instead of Jira's bare 400."""
    if description == "-":
        description = sys.stdin.read()
    session, base_url = client()
    meta = f"{base_url}/rest/api/3/issue/createmeta/{project}/issuetypes"
    r = session.get(meta)
    r.raise_for_status()
    types = r.json().get("issueTypes") or r.json().get("values") or []
    itype = [t for t in types if t["name"].lower() == issue_type.lower() or t["id"] == issue_type]
    if len(itype) != 1:
        log(f"No issue type {issue_type!r} in {project}. Available: "
            + ", ".join(t["name"] for t in types))
        sys.exit(1)
    itype = itype[0]
    r = session.get(f"{meta}/{itype['id']}", params={"maxResults": 200})
    r.raise_for_status()
    meta_fields = r.json().get("fields") or r.json().get("values") or []

    body = {
        "project": {"key": project},
        "issuetype": {"id": itype["id"]},
        "summary": summary,
    }
    if description.strip():
        body["description"] = text_to_adf(description)
    if parent:
        body["parent"] = {"key": parent}
    if assignee:
        body["assignee"] = {"accountId": _assignable_user(
            session, base_url, assignee, {"project": project})["accountId"]}
    for spec in fields:
        name, sep, value = spec.partition("=")
        match = [f for f in meta_fields
                 if name.strip().lower() in (f["name"].lower(), f["fieldId"].lower())]
        if not sep or len(match) != 1:
            log(f"No field {name!r} in {project} {itype['name']}. Fields: "
                + ", ".join(f["name"] for f in meta_fields))
            sys.exit(1)
        body[match[0]["fieldId"]] = _field_value(match[0], value.strip())

    missing = [f for f in meta_fields
               if f.get("required") and not f.get("hasDefaultValue")
               and f["fieldId"] not in body and f["fieldId"] != "reporter"]
    if missing:
        for f in missing:
            allowed = f.get("allowedValues") or []
            log(f"Required: --field \"{f['name']}=...\""
                + (" (one of: " + ", ".join(a.get("value") or a.get("name") or a["id"]
                                            for a in allowed) + ")" if allowed else ""))
        sys.exit(1)

    if dry_run:
        log(f"--dry-run: would POST to /rest/api/3/issue")
        print(json.dumps({"fields": body}, indent=2, ensure_ascii=False))
        return
    resp = session.post(f"{base_url}/rest/api/3/issue", json={"fields": body})
    resp.raise_for_status()
    key = resp.json()["key"]
    log(f"Created {key}: {base_url}/browse/{key}")
    print(json.dumps({"key": key, "url": f"{base_url}/browse/{key}", "type": itype["name"],
                      "summary": summary}, ensure_ascii=False))


def cmd_release(project: str, version: str | None, flat: bool):
    """Version metadata + its issues in one command.

    The release-report tab is a version plus the issues whose fixVersion points
    at it; assembling that by hand took a version lookup, a project lookup, a
    relatedIssueCounts call and a search.
    """
    session, base_url = client()
    resp = session.get(
        f"{base_url}/rest/api/3/project/{project}/version",
        params={"maxResults": 100, "orderBy": "-releaseDate", "expand": "issuesstatus"},
    )
    resp.raise_for_status()
    versions = resp.json().get("values", [])

    if version is None:
        rows = []
        for v in versions:
            st = v.get("issuesStatusForFixVersion") or {}
            total = sum(st.get(k, 0) for k in ("unmapped", "toDo", "inProgress", "done"))
            rows.append(
                f"{v.get('id','')} | {v.get('releaseDate','-')} | "
                f"released={v.get('released')} | issues={total} | {v.get('name','')}"
            )
        _emit(versions, rows, flat)
        return

    match = next(
        (v for v in versions if version in (v.get("id"), v.get("name"))), None
    )
    if match is None:
        log(f"No version {version!r} in project {project}. Known versions:")
        for v in versions:
            log(f"  {v.get('id')}  {v.get('name')}")
        sys.exit(1)

    counts = session.get(
        f"{base_url}/rest/api/3/version/{match['id']}/relatedIssueCounts"
    )
    counts.raise_for_status()
    issues = _search(
        session, base_url, f"project = {project} AND fixVersion = {match['id']}", 200
    )
    report = {"version": match, "counts": counts.json(), "issues": issues}
    if not issues:
        log(
            f"Version {match['name']!r} ({match['id']}) has no issues assigned "
            "— the release report is empty, not unreadable."
        )
    _emit(
        report,
        [
            f"# {match.get('name')} ({match.get('id')}) "
            f"due={match.get('releaseDate','-')} released={match.get('released')}",
            *[_issue_row(i) for i in issues],
        ],
        flat,
    )


# ---------------------------------------------------------------------------
# Confluence
# ---------------------------------------------------------------------------


def page_id_from(ref: str) -> str:
    """Accept a bare id or any Confluence URL and return the page id.

    Page URLs are /wiki/spaces/<KEY>/pages/<id>/<slug>, often with a #anchor;
    the anchor is browser-side only, so the API always returns the whole page.
    """
    if ref.isdigit():
        return ref
    m = re.search(r"/pages/(\d+)", ref)
    if m:
        return m.group(1)
    m = re.search(r"(?:pageId=)(\d+)", ref)
    if m:
        return m.group(1)
    log(f"Could not find a page id in {ref!r} — pass the numeric id or a /pages/<id>/ URL.")
    sys.exit(1)


def adf_to_text(node) -> str:
    """Flatten Atlassian Document Format (comments, issue descriptions) to text."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(n) for n in node)
    kind, attrs = node.get("type"), node.get("attrs") or {}
    if kind == "text":
        return node.get("text", "")
    if kind == "hardBreak":
        return "\n"
    if kind == "mention":
        return attrs.get("text", "@?")
    if kind in ("inlineCard", "blockCard", "embedCard"):
        return attrs.get("url", "")
    if kind == "media":
        return f"[media: {attrs.get('alt') or attrs.get('id', '?')}]"
    inner = adf_to_text(node.get("content"))
    if node.get("type") in ("paragraph", "heading", "listItem", "tableRow"):
        return inner + "\n"
    return inner


def storage_to_text(value: str) -> str:
    """Confluence storage XHTML -> readable text.

    Code macros are pulled out first: their content sits in CDATA inside
    <ac:structured-macro>, so stripping tags naively drops exactly the worked
    examples a PRD page is usually consulted for, leaving the macro's parameter
    values ("textwide760true") behind as noise.
    """

    def code_macro(m):
        bodies = re.findall(r"<!\[CDATA\[(.*?)\]\]>", m.group(0), re.S)
        text = "\n".join(b for b in bodies if b.strip() and not b.strip().isdigit())
        return "\n```\n" + text.strip() + "\n```\n"

    v = re.sub(r"<ac:structured-macro[^>]*>.*?</ac:structured-macro>", code_macro, value, flags=re.S)
    for level in range(1, 7):
        v = re.sub(rf"<h{level}[^>]*>", "\n\n" + "#" * level + " ", v)
    v = re.sub(r"</h[1-6]>", "\n", v)
    v = re.sub(r"<li[^>]*>", "\n- ", v)
    v = re.sub(r"<p[^>]*>", "\n", v)
    v = re.sub(r"<br\s*/?>", "\n", v)
    v = re.sub(r"<tr[^>]*>", "\n| ", v)
    v = re.sub(r"</t[dh]>", " | ", v)
    v = re.sub(r"<strong>|</strong>", "**", v)
    v = re.sub(r"<code>|</code>", "`", v)
    v = re.sub(r"<[^>]+>", "", v)
    v = html.unescape(v)
    v = re.sub(r"[ \t]+\n", "\n", v)
    return re.sub(r"\n{3,}", "\n\n", v).strip()


def cmd_page(ref: str, fmt: str):
    session, base_url = client()
    page_id = page_id_from(ref)
    resp = session.get(
        f"{base_url}/wiki/api/v2/pages/{page_id}", params={"body-format": "storage"}
    )
    resp.raise_for_status()
    data = resp.json()
    value = ((data.get("body") or {}).get("storage") or {}).get("value", "")
    meta = {
        "id": data.get("id"),
        "title": data.get("title"),
        "spaceId": data.get("spaceId"),
        "version": (data.get("version") or {}).get("number"),
        "updated": (data.get("version") or {}).get("createdAt"),
        "url": f"{base_url}/wiki/spaces/~/pages/{data.get('id')}",
    }
    if fmt == "raw":
        print(json.dumps(data, indent=2, ensure_ascii=False))
    elif fmt == "storage":
        print(json.dumps({**meta, "content": value}, indent=2, ensure_ascii=False))
    elif fmt == "text":
        log(f"  {meta['title']!r} v{meta['version']} ({meta['updated']})")
        print(json.dumps({**meta, "content": storage_to_text(value)}, indent=2, ensure_ascii=False))
    else:
        log(f"Unknown format {fmt!r} — use text, storage or raw.")
        sys.exit(1)


def cmd_cql(cql: str, limit: int, flat: bool):
    session, base_url = client()
    resp = session.get(
        f"{base_url}/wiki/rest/api/search", params={"cql": cql, "limit": limit}
    )
    resp.raise_for_status()
    results = resp.json().get("results", [])
    rows = []
    for r in results:
        c = r.get("content") or {}
        rows.append(
            f"{c.get('id','')} | {c.get('type','')} | "
            f"{(r.get('resultGlobalContainer') or {}).get('title','')} | {r.get('title','')}"
        )
    if not results:
        log(f"0 results for CQL: {cql}")
    _emit(results, rows, flat)


def cmd_spaces(flat: bool, refresh: bool):
    spaces = None if refresh else _load_cache(SPACES_CACHE, CACHE_MAX_AGE_SECS)
    if spaces is None:
        session, base_url = client()
        spaces = []
        cursor = None
        while True:
            params = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            resp = session.get(f"{base_url}/wiki/api/v2/spaces", params=params)
            resp.raise_for_status()
            data = resp.json()
            spaces.extend(data.get("results", []))
            nxt = ((data.get("_links") or {}).get("next") or "")
            m = re.search(r"cursor=([^&]+)", nxt)
            if not m:
                break
            cursor = requests.utils.unquote(m.group(1))
        _save_cache(SPACES_CACHE, spaces)
    _emit(
        spaces,
        [f"{s.get('key','')} | {s.get('id','')} | {s.get('name','')}" for s in spaces],
        flat,
    )


# ---------------------------------------------------------------------------
# Raw passthrough
# ---------------------------------------------------------------------------


def cmd_get(path: str):
    """Authenticated GET of any Jira or Confluence path.

    For the endpoints without a command here — /rest/api/3/version/<id>,
    /rest/api/3/mypermissions, /wiki/api/v2/pages/<id>/children — so they don't
    each need a throwaway script that re-implements auth.
    """
    session, base_url = client()
    if not path.startswith("/"):
        path = "/" + path
    resp = session.get(base_url + path)
    if resp.status_code >= 400:
        log(f"HTTP {resp.status_code} for {path}")
        print(resp.text)
        sys.exit(1)
    try:
        print(json.dumps(resp.json(), indent=2, ensure_ascii=False))
    except ValueError:
        print(resp.text)


USAGE = """Usage (add --flat to print one line per row instead of JSON):
  Jira (writes require --apply; otherwise dry-run)
    python jira_query.py list-projects [--flat] [--refresh]
    python jira_query.py project-info <project_key_or_id>
    python jira_query.py search <jql> [max_results] [--flat]
    python jira_query.py get-issue <issue_key> [issue_key ...] [--flat|--raw]   (JSON: description + last 5 comments as text, custom fields by name; --raw: Jira payload)
    python jira_query.py comments <issue_key> [max_results] [--flat]
    python jira_query.py release <project> [version_id_or_name] [--flat]
    python jira_query.py create <project> <summary> <description|-> [--type Bug]   (writes)
        [--assignee name|email] [--field "Name=Value" ...] [--parent KEY] [--dry-run]
    python jira_query.py add-comment <issue_key> <text|-> [--embed FILE ...] [--dry-run]
    python jira_query.py edit-comment <issue_key> <comment_id> <text|-> [--embed FILE ...]
        [--drop-media] [--dry-run]       (ids: comments --flat; keeps embedded media unless --drop-media)
    python jira_query.py attach <issue_key> <file> [file ...] [--dry-run]
    python jira_query.py transition <issue_key> <status_or_id> [--dry-run]
    python jira_query.py assign <issue_key> <name|email|accountId|none> [--dry-run]
  Confluence
    python jira_query.py page <page_id_or_url> [text|storage|raw]
    python jira_query.py cql <cql> [limit] [--flat]
    python jira_query.py spaces [--flat] [--refresh]
  Any endpoint
    python jira_query.py get <path>        e.g. /rest/api/3/version/11067"""

if __name__ == "__main__":
    argv = sys.argv[1:]
    flat = "--flat" in argv
    refresh = "--refresh" in argv
    dry_run = "--dry-run" in argv
    drop_media = "--drop-media" in argv
    raw = "--raw" in argv
    apply = "--apply" in argv
    argv = [a for a in argv if a not in ("--flat", "--refresh", "--dry-run", "--drop-media", "--raw", "--apply")]
    if not argv or argv[0] in ("--help", "-h"):
        print(USAGE)
        sys.exit(0 if argv else 1)
    cmd, args = argv[0], argv[1:]
    if cmd in {"create", "add-comment", "edit-comment", "attach", "transition", "assign"}:
        if apply and dry_run:
            sys.exit("Use --apply or --dry-run, not both")
        dry_run = not apply

    def take(flag: str) -> list:
        """Remove every `flag VALUE` pair from args; return the values."""
        values = []
        while flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                print(f"{flag} needs a value", file=sys.stderr)
                sys.exit(1)
            values.append(args[i + 1])
            del args[i:i + 2]
        return values

    def need(n: int):
        if len(args) < n:
            print(USAGE, file=sys.stderr)
            sys.exit(1)

    try:
        if cmd == "list-projects":
            cmd_list_projects(flat, refresh)
        elif cmd == "project-info":
            need(1)
            cmd_project_info(args[0])
        elif cmd == "search":
            need(1)
            cmd_search(args[0], int(args[1]) if len(args) >= 2 else 50, flat)
        elif cmd in ("get-issue", "issue"):
            need(1)
            cmd_get_issue(args, flat, raw)
        elif cmd == "comments":
            need(1)
            cmd_comments(args[0], int(args[1]) if len(args) >= 2 else 50, flat)
        elif cmd == "release":
            need(1)
            cmd_release(args[0], args[1] if len(args) >= 2 else None, flat)
        elif cmd == "create":
            issue_type = (take("--type") or ["Task"])[-1]
            assignee = (take("--assignee") or [None])[-1]
            parent = (take("--parent") or [None])[-1]
            fields = take("--field")
            need(2)
            cmd_create(args[0], args[1], args[2] if len(args) >= 3 else "",
                       issue_type, assignee, fields, parent, dry_run)
        elif cmd == "add-comment":
            embeds = take("--embed")
            need(2)
            cmd_add_comment(args[0], args[1], embeds, dry_run)
        elif cmd == "edit-comment":
            embeds = take("--embed")
            need(3)
            cmd_edit_comment(args[0], args[1], args[2], embeds, drop_media, dry_run)
        elif cmd == "attach":
            need(2)
            cmd_attach(args[0], args[1:], dry_run)
        elif cmd == "transition":
            need(2)
            cmd_transition(args[0], args[1], dry_run)
        elif cmd == "assign":
            need(2)
            cmd_assign(args[0], args[1], dry_run)
        elif cmd == "page":
            need(1)
            cmd_page(args[0], args[1] if len(args) >= 2 else "text")
        elif cmd == "cql":
            need(1)
            cmd_cql(args[0], int(args[1]) if len(args) >= 2 else 25, flat)
        elif cmd == "spaces":
            cmd_spaces(flat, refresh)
        elif cmd == "get":
            need(1)
            cmd_get(args[0])
        else:
            print(USAGE, file=sys.stderr)
            sys.exit(1)
    except requests.HTTPError as e:
        sys.exit(f"Atlassian API error: HTTP {e.response.status_code}")
    except (requests.RequestException, ApiError, ValueError) as e:
        sys.exit(str(e) if isinstance(e, ApiError) else "Atlassian request failed; verify site URL and arguments")
