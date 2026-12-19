#!/usr/bin/env python3
import json
import os
import sys

import requests
from _read_api import ApiError, base_url, env
from _opensearch_client import NOISY_FIELDS, OpenSearchClient, SearchError, index_path

TYPE_MAP = {
    "text": "string", "keyword": "string", "long": "number", "integer": "number",
    "short": "number", "byte": "number", "float": "number", "double": "number",
    "half_float": "number", "scaled_float": "number", "date": "date",
    "boolean": "boolean", "ip": "ip", "object": "object", "nested": "nested",
    "geo_point": "geo_point",
}

def cmd_reindex(pattern_query: str, apply: bool = False):
    """Refresh an OpenSearch Dashboards index pattern's field list.

    - Adds missing fields from live index field caps
    - Fixes "Unindexed fields cannot be searched"
    - Removes object-type parent entries so subfields show as individual rows
      in Discover instead of a collapsed JSON blob
    - Adds subType.multi.parent to .keyword sub-fields for correct display
    """
    client = OpenSearchClient()
    base = client.endpoint.rstrip("/")
    dash = base_url(os.environ.get("OPENSEARCH_DASHBOARDS_URL", f"{base}/_dashboards"), "OPENSEARCH_DASHBOARDS_URL")
    sess = client.session
    hdr = {"osd-xsrf": "true", "Content-Type": "application/json"}

    r = sess.get(f"{dash}/api/saved_objects/_find",
        params={"type": "index-pattern", "search": pattern_query, "fields": "title"},
        headers=hdr)
    r.raise_for_status()
    matches = [p for p in r.json().get("saved_objects", [])
               if pattern_query.rstrip("*") in p["attributes"]["title"]]

    if not matches:
        print(f"  No index patterns found matching '{pattern_query}'")
        sys.exit(1)

    for obj in matches:
        pid   = obj["id"]
        title = index_path(obj["attributes"]["title"])
        from urllib.parse import quote
        pid = quote(str(pid), safe="")

        saved = sess.get(f"{dash}/api/saved_objects/index-pattern/{pid}", headers=hdr).json()
        attrs = saved["attributes"]
        existing = {f["name"]: f for f in json.loads(attrs.get("fields", "[]"))}
        before = len(existing)

        caps_r = sess.post(f"{base}/{title}/_field_caps?fields=*")
        caps_r.raise_for_status()
        field_caps = caps_r.json().get("fields", {})

        added = 0
        for fname, caps in field_caps.items():
            ftype     = next(iter(caps))
            type_info = caps[ftype]
            entry = {
                "name": fname,
                "type": TYPE_MAP.get(ftype, ftype),
                "esTypes": [ftype],
                "count": 0,
                "scripted": False,
                "searchable": type_info.get("searchable", False),
                "aggregatable": type_info.get("aggregatable", False),
                "readFromDocValues": type_info.get("aggregatable", False),
            }
            if fname not in existing:
                existing[fname] = entry
                added += 1
            else:
                existing[fname]["searchable"] = type_info.get("searchable", False)

        # Remove object-type parent entries — they cause subfields to render as a
        # collapsed JSON blob in Discover instead of individual rows.
        removed_obj = [n for n, f in existing.items() if f.get("type") == "object"]
        for name in removed_obj:
            del existing[name]

        # Add subType.multi.parent to .keyword sub-fields so Dashboards links them
        # to their parent text field.
        for name, f in existing.items():
            if name.endswith(".keyword"):
                f["subType"] = {"multi": {"parent": name[:-len(".keyword")]}}

        attrs["fields"] = json.dumps(list(existing.values()))
        if not apply:
            print(f"Would refresh {title}: {before} → {len(existing)} fields (use --apply to write)")
            continue
        put = sess.put(f"{dash}/api/saved_objects/index-pattern/{pid}",
            headers=hdr, json={"attributes": attrs})
        put.raise_for_status()
        print(f"  ✓ {title}  fields: {before} → {len(existing)}  (+{added} new, -{len(removed_obj)} object parents removed)")

def _parse_kv(args):
    """field=value pairs into a filter dict; anything else is returned separately."""
    filters, rest = {}, []
    for arg in args:
        if "=" in arg and not arg.startswith("-"):
            key, _, value = arg.partition("=")
            filters[key] = value
        else:
            rest.append(arg)
    return filters, rest


def _flatten(source, prefix=""):
    """Nested _source into dotted keys, so a row prints as one flat line."""
    out = {}
    for key, value in source.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            out.update(_flatten(value, f"{path}."))
        else:
            out[path] = value
    return out


def print_rows(rows, drop_noisy=True):
    """Print hits one per line as `key=value` pairs — the shape every past
    investigation hand-rolled a `python3 -c` snippet to produce.

    Values are truncated and the known blob fields (SDP, base64 audio) dropped, which
    is what kept those queries under the output limit.
    """
    for row in rows:
        flat = _flatten(row)
        parts = []
        for key, value in flat.items():
            if drop_noisy and any(key.startswith(n) for n in NOISY_FIELDS):
                continue
            text = str(value)
            if len(text) > 120:
                text = text[:117] + "..."
            parts.append(f"{key}={text}")
        print("  ".join(parts))


def print_query_all(result, keys=None, width=200):
    """Print correlated results by source, clipping long values."""
    def keep(k):
        return not keys or any(s in k for s in keys)

    def clip(text):
        return text if len(text) <= width else text[:width - 3] + "..."

    rows_keys, logg = [], None
    for k, v in result.items():
        if not keep(k):
            continue
        if k.endswith("logg"):
            logg = (k, v)
        elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            if k.endswith("input_messages"):
                print(f"{k} = <{len(v)} messages; drop --flat for the text>")
            else:
                rows_keys.append(k)
        elif isinstance(v, list):
            print(f"{k} = " + (clip(" | ".join(str(x) for x in v)) if v else "[]"))
        else:
            print(f"{k} = {clip(str(v))}")
    for k in rows_keys:
        print(f"\n{k}: {len(result[k])} rows")
        print_rows(result[k])
    if logg:
        print(f"\n{logg[0]} (ms from start, service, event, ...): {len(logg[1])} lines")
        for line in logg[1]:
            print("  " + clip(str(line)))


_BUCKET_META = {"key", "key_as_string", "doc_count", "from", "to", "from_as_string",
                "to_as_string", "doc_count_error_upper_bound", "sum_other_doc_count"}


def _metric_text(agg):
    """A metric aggregation's result as one short string, or None if `agg` isn't one."""
    if "value" in agg:
        return str(agg.get("value_as_string", agg["value"]))
    if "values" in agg:  # percentiles
        vals = agg["values"]
        items = vals.items() if isinstance(vals, dict) else ((v["key"], v["value"]) for v in vals)
        return " ".join(f"p{k}={v}" for k, v in items)
    if "count" in agg and "avg" in agg:  # stats / extended_stats
        return " ".join(f"{k}={agg[k]}" for k in ("count", "min", "max", "avg", "sum") if k in agg)
    if "hits" in agg:  # top_hits
        return f"{agg['hits'].get('total', {}).get('value')} hits"
    return None


def print_aggs(aggs, depth=0):
    """Aggregations as an indented tree: one line per bucket with its count and any
    metric sub-aggregations inline, nested bucket aggregations indented below it.

    `--flat` used to print hits only, so every size:0 aggregation query came out
    empty and got piped through a hand-written `python3 -c` walker instead.
    """
    pad = "  " * depth
    for name, agg in aggs.items():
        if not isinstance(agg, dict):
            continue
        metric = _metric_text(agg)
        if metric is not None:
            print(f"{pad}{name}: {metric}")
            continue
        buckets = agg.get("buckets")
        if buckets is None and "doc_count" in agg:  # filter / missing / nested: one bucket
            buckets = [dict(agg, key=name)]
            name = ""
        if isinstance(buckets, dict):  # keyed `filters` agg
            buckets = [dict(b, key=k) for k, b in buckets.items()]
        for b in buckets or []:
            subs = {k: v for k, v in b.items() if k not in _BUCKET_META and isinstance(v, dict)}
            inline = [f"{k}={_metric_text(v)}" for k, v in subs.items() if _metric_text(v) is not None]
            label = b.get("key_as_string", b.get("key"))
            print(f"{pad}{name + ': ' if name else ''}{label}  {b.get('doc_count')}"
                  + (f"  {' '.join(inline)}" if inline else ""))
            nested = {k: v for k, v in subs.items() if _metric_text(v) is None}
            if nested:
                print_aggs(nested, depth + 1)
        if agg.get("sum_other_doc_count"):
            print(f"{pad}{name}: (other)  {agg['sum_other_doc_count']}")


USAGE = """Usage:
  python opensearch_query.py search <index> '<query-json>'    raw _search; '-' or omit reads stdin
                        [--flat]               hits as flat key=value lines, then any
                                               aggregations as an indented bucket tree
  python opensearch_query.py timeline <index> [field=value ...] [--start T] [--end T] [--size N] [--fields a,b]
                                               time-ordered events; text/keyword handled for you
  python opensearch_query.py distinct <index> <field> [field=value ...] [--size N]
                                               distinct values + counts (terms agg)
  python opensearch_query.py stats <index> <field> [field=value ...]
                                               min/max/avg/percentiles for a numeric field
  python opensearch_query.py fields <index> [substring]       field names + types (find the right .keyword)
  python opensearch_query.py indices [pattern]                indices + doc count + size, largest first
  python opensearch_query.py get <path>                       GET any endpoint: _cluster/health,
                                               <index>/_mapping, _plugins/_ism/explain/<i>
  python opensearch_query.py query-all <message_id> [--flat] [--keys name,...]
                                               requires an explicit schema; --flat is
                                               key = value lines, row lists, then the timeline
  python opensearch_query.py query-k8s-event [start_time end_time]  # set OPENSEARCH_EVENTS_INDEX
  python opensearch_query.py reindex <index-pattern> [--apply]
  Set OPENSEARCH_CORRELATION_SCHEMA to the JSON schema file for query-all.

Times accept anything OpenSearch does, including now-24h and 2026-09-08T02:00:00Z."""

def main():
    if len(sys.argv) == 2 and sys.argv[1] in ("--help", "-h"):
        print(USAGE)
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "reindex":
        if len(sys.argv) < 3:
            print(f"Usage: python opensearch_query.py reindex <index-pattern>")
            sys.exit(1)
        cmd_reindex(sys.argv[2], "--apply" in sys.argv[3:])
    elif len(sys.argv) >= 2 and sys.argv[1] == "query-all":
        if len(sys.argv) < 3:
            sys.exit("query-all requires a correlation ID")
        with open(env("OPENSEARCH_CORRELATION_SCHEMA"), encoding="utf-8") as stream:
            schema = json.load(stream)
        result = OpenSearchClient().correlate(sys.argv[2], schema)
        if "--flat" in sys.argv:
            keys = None
            if "--keys" in sys.argv[:-1]:
                keys = sys.argv[sys.argv.index("--keys") + 1].split(",")
            print_query_all(result, keys)
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
    elif len(sys.argv) >= 2 and sys.argv[1] == "query-k8s-event":
        # Args: [start_time] [end_time]  — defaults to last 60 minutes
        from datetime import timedelta
        client = OpenSearchClient()
        if len(sys.argv) >= 4:
            start_time, end_time = sys.argv[2], sys.argv[3]
        else:
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc)
            end_time = now.strftime("%Y-%m-%dT%H:%M:%SZ")
            start_time = (now - timedelta(minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
        result = client.query_events(env("OPENSEARCH_EVENTS_INDEX"), start_time, end_time)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    elif len(sys.argv) >= 2 and sys.argv[1] == "search":
        if len(sys.argv) < 3:
            print(USAGE, file=sys.stderr)
            sys.exit(1)
        args = [a for a in sys.argv[2:] if a != "--flat"]
        flat = "--flat" in sys.argv
        index = args[0]
        raw = args[1] if len(args) >= 2 and args[1] != "-" else sys.stdin.read()
        try:
            query = json.loads(raw)
        except json.JSONDecodeError as e:
            print(f"Invalid query JSON: {e}", file=sys.stderr)
            sys.exit(1)
        client = OpenSearchClient()
        try:
            result = client.search(index, query)
        except SearchError as e:
            print(e, file=sys.stderr)
            sys.exit(1)
        if flat:
            print_rows([h.get("_source", {}) for h in result.get("hits", {}).get("hits", [])])
            if result.get("aggregations"):
                print_aggs(result["aggregations"])
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
    elif len(sys.argv) >= 2 and sys.argv[1] == "indices":
        pattern = sys.argv[2] if len(sys.argv) >= 3 else "*"
        try:
            rows = OpenSearchClient().indices(pattern)
        except SearchError as e:
            print(e, file=sys.stderr)
            sys.exit(1)
        for row in rows:
            print(f"{row['bytes'] / 1e9:8.2f} GB  {row['docs']:>12,}  {row['index']}")
    elif len(sys.argv) >= 2 and sys.argv[1] == "get":
        if len(sys.argv) < 3:
            print(USAGE, file=sys.stderr)
            sys.exit(1)
        try:
            result = OpenSearchClient().get(sys.argv[2])
        except SearchError as e:
            print(e, file=sys.stderr)
            sys.exit(1)
        print(result if isinstance(result, str)
              else json.dumps(result, indent=2, ensure_ascii=False))
    elif len(sys.argv) >= 2 and sys.argv[1] in ("timeline", "distinct", "stats", "fields"):
        cmd = sys.argv[1]
        opts = {}
        argv = sys.argv[2:]
        for flag in ("--start", "--end", "--size", "--fields"):
            if flag in argv:
                i = argv.index(flag)
                opts[flag.lstrip("-")] = argv[i + 1]
                del argv[i:i + 2]
        filters, positional = _parse_kv(argv)
        if not positional:
            print(USAGE, file=sys.stderr)
            sys.exit(1)
        index = positional[0]
        client = OpenSearchClient()
        try:
            if cmd == "timeline":
                rows = client.timeline(
                    index, filters,
                    start=opts.get("start"), end=opts.get("end"),
                    size=int(opts.get("size", 200)),
                    fields=opts["fields"].split(",") if opts.get("fields") else None,
                )
                print(f"{len(rows)} events from {index}", file=sys.stderr)
                print_rows(rows)
            elif cmd == "distinct":
                if len(positional) < 2:
                    print(USAGE, file=sys.stderr)
                    sys.exit(1)
                for row in client.distinct(index, positional[1], filters, int(opts.get("size", 50))):
                    print(f"{row['count']:8d}  {row['value']}")
            elif cmd == "stats":
                if len(positional) < 2:
                    print(USAGE, file=sys.stderr)
                    sys.exit(1)
                print(json.dumps(client.numeric_stats(index, positional[1], filters), indent=2))
            else:  # fields
                needle = positional[1].lower() if len(positional) > 1 else ""
                caps = client.field_caps(index)
                for name in sorted(caps):
                    if needle and needle not in name.lower():
                        continue
                    print(f"{name}\t{','.join(sorted(caps[name]))}")
        except SearchError as e:
            print(e, file=sys.stderr)
            sys.exit(1)
    else:
        print(USAGE, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (ApiError, SearchError) as error:
        sys.exit(str(error))
    except requests.RequestException:
        sys.exit("OpenSearch request failed; check the service URL, permissions and TLS certificate")
    except (OSError, ValueError, IndexError):
        sys.exit("Invalid arguments or unreadable configuration; see --help")
