#!/usr/bin/env python3
"""Elasticsearch retention, shards and Kubernetes storage management.
Write operations require --apply and a deployment you are authorized to manage.
"""
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests
from _read_api import ApiError, base_url, env
from _service_support import FixedSiteSession, cache_path, save_cache
from search_query import auth

STORAGE_RATE = 0.0
NAMESPACE = STS = KCTX = STORAGE_CLASS = ""
ONE_NODE = "One node: shrinking needs another node to drain onto first."

def target_utilisation(n: int) -> float:
    # Several nodes: leave room for one node's shards to re-replicate onto the others. One node (0 replicas):
    # only ES's own watermarks matter, low 85% (no new shards there) and flood 95% (indices go read-only).
    return 0.6 if n > 1 else 0.75


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def client():
    base = base_url(os.environ.get("ELASTICSEARCH_URL") or env("ELASTIC_URL"), "ELASTICSEARCH_URL")
    session = FixedSiteSession(base, timeout=120)
    authorization = auth("ELASTICSEARCH") or auth("ELASTIC")
    if authorization:
        session.headers["Authorization"] = authorization
    session.headers["Content-Type"] = "application/json"
    return session, base


SESSION = BASE = None


def es(method: str, path: str, body=None):
    r = SESSION.request(method, BASE + path, data=None if body is None else json.dumps(body), timeout=120)
    if r.status_code >= 400:
        log(f"ES {r.status_code} on {method} {path}: {r.text[:500]}")
        sys.exit(1)
    if not r.text:
        return {}
    try:
        return r.json()
    except ValueError:
        return r.text   # _cat/* without format=json


def get(path: str):
    return es("GET", path)


def _emit(data, flat_rows=None, flat: bool = False) -> None:
    if flat and flat_rows is not None:
        for row in flat_rows:
            print(row)
        return
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def gb(n_bytes) -> float:
    return round((n_bytes or 0) / 1e9, 1)


def parse_age_ms(s: str) -> int:
    """ILM min_age ('30d', '12h', '0ms', '90m') -> milliseconds."""
    m = re.fullmatch(r"(\d+)(d|h|m|s|ms|micros|nanos)?", s or "0")
    if not m:
        raise ValueError(f"bad age {s!r}")
    unit = {"d": 86400000, "h": 3600000, "m": 60000, "s": 1000, "ms": 1, "micros": 0.001, "nanos": 0.000001}
    return int(int(m.group(1)) * unit[m.group(2) or "ms"])


def ms_to_iso(ms) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d") if ms else "-"


def family(index: str) -> str:
    return re.sub(r"-\d{4}\.\d{2}\.\d{2}(-\d+)?$|-\d{6}$", "", index.lstrip("."))


# ---------------------------------------------------------------- data collection

def collect():
    cat = get("/_cat/indices?format=json&bytes=b&expand_wildcards=all"
              "&h=index,health,status,pri,rep,docs.count,store.size,pri.store.size,creation.date")
    explain = get("/_all/_ilm/explain?expand_wildcards=all")["indices"]
    policies = {k: v["policy"] for k, v in get("/_ilm/policy").items()}
    aliases = get("/_alias?expand_wildcards=all")
    ds_backing = {i["index_name"] for d in get("/_data_stream?expand_wildcards=all").get("data_streams", [])
                  for i in d["indices"]}
    now = time.time() * 1000
    members = {}
    for v in aliases.values():
        for a in v.get("aliases", {}):
            members[a] = members.get(a, 0) + 1
    rows = []
    for c in cat:
        name = c["index"]
        e = explain.get(name, {})
        pol_name = e.get("policy")
        phases = policies.get(pol_name, {}).get("phases", {}) if pol_name else {}
        al = aliases.get(name, {}).get("aliases", {})
        # An alias over a single index with is_write_index unset still writes to that index.
        write_of = [a for a, v in al.items()
                    if v.get("is_write_index") or (v.get("is_write_index") is None and members[a] == 1)]
        delete_at = None
        if "delete" in phases:
            rolled = not (e.get("action") == "rollover" or e.get("step") == "check-rollover-ready")
            if rolled and e.get("lifecycle_date_millis"):
                delete_at = e["lifecycle_date_millis"] + parse_age_ms(phases["delete"].get("min_age", "0ms"))
        rows.append({
            "index": name,
            "family": family(name),
            "system": name.startswith("."),
            "health": c["health"], "status": c["status"],
            "rep": int(c["rep"] or 0),
            "docs": int(c["docs.count"] or 0),
            "store": int(c["store.size"] or 0),
            "pri_store": int(c["pri.store.size"] or 0),
            "created": ms_to_iso(int(c["creation.date"])),
            "policy": pol_name,
            "phase": e.get("phase"), "action": e.get("action"), "step": e.get("step"),
            "ilm_error": e.get("step") == "ERROR",
            "failed_step": e.get("failed_step"),
            "has_delete_phase": "delete" in phases,
            "aliases": sorted(al), "write_index_of": write_of,
            "data_stream": name in ds_backing,
            "delete_at": ms_to_iso(delete_at) if delete_at else None,
            "delete_in_days": round((delete_at - now) / 86400000, 1) if delete_at else None,
        })
    return rows, policies


def steady_state(rows, policies):
    """Per index family, the size it settles at once ILM retention is in steady state.

    Live families (a write index, a delete phase): recent ingest rate x (delete min_age +
    rollover interval), since an index lives from its creation through rollover plus min_age.
    Ingest is the store of the indices created in the last 14 days over the time since the
    oldest of them. Families with no write index whose indices are all scheduled for delete
    settle at 0. Everything else (unmanaged, no delete phase, system) is counted as it is now."""
    now_d = time.time() / 86400
    fams = {}
    for r in rows:
        fams.setdefault(r["family"], []).append(r)
    out = {}
    for f, idx in fams.items():
        cur = sum(r["store"] for r in idx)
        live = any(r["write_index_of"] or r["data_stream"] for r in idx)
        pol = next((r["policy"] for r in idx if r["write_index_of"] and r["policy"]), None) or idx[0]["policy"]
        phases = policies.get(pol, {}).get("phases", {}) if pol else {}
        if live and "delete" in phases:
            day = lambda r: datetime.strptime(r["created"], "%Y-%m-%d").timestamp() / 86400
            created = sorted(day(r) for r in idx)
            recent = [r for r in idx if now_d - day(r) <= 14]
            if recent:
                t0 = min(day(r) for r in recent)
                per_day = sum(r["store"] for r in recent) / max(now_d - t0, 1)
            else:
                per_day = cur / max(now_d - created[0], 1)
            # Rollover interval from the last 60 days only: a leftover index from long ago
            # (events-000001, 2025) would otherwise read as a 400-day interval.
            c60 = [c for c in created if now_d - c <= 60]
            gaps = [b - a for a, b in zip(c60, c60[1:]) if b > a]
            max_age = phases.get("hot", {}).get("actions", {}).get("rollover", {}).get("max_age")
            cap = parse_age_ms(max_age) / 86400000 if max_age else 30
            interval = min(sorted(gaps)[len(gaps) // 2], cap) if gaps else cap
            keep_days = parse_age_ms(phases["delete"].get("min_age", "0ms")) / 86400000 + interval
            out[f] = {"now": cur, "steady": per_day * keep_days, "basis": f"{gb(per_day)} GB/day x {keep_days:.0f}d"}
        elif not live and idx and all(r["delete_at"] for r in idx):
            out[f] = {"now": cur, "steady": 0, "basis": f"all scheduled for delete by {max(r['delete_at'] for r in idx)}"}
        else:
            reason = "unmanaged" if not pol else ("no delete phase" if "delete" not in phases else "kept as is")
            out[f] = {"now": cur, "steady": cur, "basis": reason}
    return out


def nodes_fs():
    out = []
    for n in get("/_nodes/stats/fs,jvm,indices")["nodes"].values():
        fs = n["fs"]["total"]
        out.append({
            "node": n["name"],
            "disk_total": fs["total_in_bytes"], "disk_free": fs["available_in_bytes"],
            "disk_used": fs["total_in_bytes"] - fs["available_in_bytes"],
            "store": n["indices"]["store"]["size_in_bytes"],
            "heap_max": n["jvm"]["mem"]["heap_max_in_bytes"], "heap_used_pct": n["jvm"]["mem"]["heap_used_percent"],
        })
    return sorted(out, key=lambda x: x["node"])


# ---------------------------------------------------------------- commands

def cmd_check(flat: bool, horizon_days: float = 31):
    health = get("/_cluster/health")
    nodes = nodes_fs()
    rows, policies = collect()
    user_rows = [r for r in rows if not r["system"]]
    total = sum(r["store"] for r in rows)

    scheduled = sorted([r for r in rows if r["delete_in_days"] is not None and r["delete_in_days"] <= horizon_days],
                       key=lambda r: r["delete_in_days"])
    freed = sum(r["store"] for r in scheduled)
    unmanaged = sorted([r for r in user_rows if not r["policy"]], key=lambda r: -r["store"])
    no_delete = {}
    for r in user_rows:
        if r["policy"] and not r["has_delete_phase"]:
            no_delete.setdefault(r["policy"], [0, 0])
            no_delete[r["policy"]][0] += 1
            no_delete[r["policy"]][1] += r["store"]
    errors = [r for r in rows if r["ilm_error"]]
    stuck = [r for r in rows if r["write_index_of"] and r["action"] == "complete" and r["phase"] == "hot"
             and policies.get(r["policy"], {}).get("phases", {}).get("hot", {}).get("actions", {}).get("rollover")]
    zero_rep = sorted([r for r in user_rows if r["rep"] == 0 and r["store"] > 1e9], key=lambda r: -r["store"])

    n = len(nodes) or 1
    # PVCs are sized and billed in GiB; the filesystem shows a little less than the PVC
    # (750Gi -> ~737 GiB), so round up to the next 50Gi.
    pvc_gib_now = math.ceil(max(x["disk_total"] for x in nodes) / 2**30 / 50) * 50 if nodes else 0
    steady = steady_state(rows, policies)
    projected = sum(v["steady"] for v in steady.values())
    projected_no_unmanaged = projected - sum(r["store"] for r in unmanaged)
    by_fam = {}
    for r in scheduled:
        a = by_fam.setdefault(r["family"], {"indices": 0, "bytes": 0, "first": r["delete_at"], "last": r["delete_at"]})
        a["indices"] += 1
        a["bytes"] += r["store"]
        a["last"] = r["delete_at"]

    target = target_utilisation(n)
    repos = sorted(get("/_snapshot"))

    def recommend(total_bytes):
        per_node = total_bytes / n / target
        size = max(50, math.ceil(per_node / 2**30 / 50) * 50)
        saving = max(0.0, (pvc_gib_now - size) * n * STORAGE_RATE)
        return {"pvc_gib_per_node": size, "usd_per_month_saved": round(saving)}

    data = {
        "cluster": {k: health[k] for k in ("status", "number_of_nodes", "active_primary_shards", "active_shards",
                                            "relocating_shards", "unassigned_shards")},
        "nodes": [{**x, **{k: gb(x[k]) for k in ("disk_total", "disk_free", "disk_used", "store", "heap_max")}} for x in nodes],
        "store_gb_total_incl_replicas": gb(total),
        "scheduled_deletes": {"within_days": horizon_days, "gb": gb(freed),
                              "indices": [{k: r[k] for k in ("index", "policy", "delete_at")} | {"gb": gb(r["store"])} for r in scheduled]},
        "steady_state_by_family": {f: {"now_gb": gb(v["now"]), "steady_gb": gb(v["steady"]), "basis": v["basis"]}
                                   for f, v in sorted(steady.items(), key=lambda x: -x[1]["now"]) if v["now"] > 1e9},
        "unmanaged": [{"index": r["index"], "gb": gb(r["store"]), "rep": r["rep"], "created": r["created"],
                       "aliases": r["aliases"]} for r in unmanaged],
        "policies_without_delete": {p: {"indices": v[0], "gb": gb(v[1])} for p, v in no_delete.items()},
        "ilm_errors": [{"index": r["index"], "policy": r["policy"], "failed_step": r["failed_step"]} for r in errors],
        "write_index_not_rolling": [r["index"] for r in stuck],
        "zero_replica_over_1gb": [{"index": r["index"], "gb": gb(r["store"])} for r in zero_rep] if n > 1 else [],
        "snapshot_repositories": repos,
        "sizing": {
            "pvc_gib_per_node_now": pvc_gib_now,
            "usd_per_month_now": round(pvc_gib_now * n * STORAGE_RATE),
            "steady_state": {"store_gb": gb(projected), **recommend(projected)},
            "steady_state_and_unmanaged_deleted": {"store_gb": gb(projected_no_unmanaged), **recommend(projected_no_unmanaged)},
            "rule": f"store / {n} nodes / {target} utilisation, rounded up to 50Gi; ${STORAGE_RATE}/GiB-month",
        },
    }
    if not flat:
        return _emit(data)
    c = data["cluster"]
    print(f"cluster {c['status']}  nodes={c['number_of_nodes']}  shards={c['active_shards']} "
          f"(pri {c['active_primary_shards']})  relocating={c['relocating_shards']}  unassigned={c['unassigned_shards']}")
    for x in data["nodes"]:
        print(f"  {x['node']}: disk {x['disk_used']:.0f}/{x['disk_total']:.0f} GB  store {x['store']:.0f} GB  "
              f"heap {x['heap_used_pct']}% of {x['heap_max']} GB")
    print(f"\nstored: {data['store_gb_total_incl_replicas']} GB incl. replicas")
    print(f"\nILM will delete within {horizon_days:g}d: {gb(freed)} GB (new writes replace part of it)")
    for f, a in sorted(by_fam.items(), key=lambda x: -x[1]["bytes"]):
        if a["bytes"] >= 1e9:
            print(f"  {gb(a['bytes']):7.1f} GB  {a['indices']:3d} indices  {a['first']}..{a['last']}  {f}")
    print("\nsteady state by family (GB now -> GB once retention settles):")
    for f, v in sorted(steady.items(), key=lambda x: -x[1]["now"]):
        if v["now"] > 1e9:
            print(f"  {gb(v['now']):7.1f} -> {gb(v['steady']):7.1f}  {f}  ({v['basis']})")
    print(f"\nunmanaged (no ILM, never deleted): {gb(sum(r['store'] for r in unmanaged))} GB")
    for r in unmanaged:
        print(f"  {gb(r['store']):7.1f} GB  rep={r['rep']}  created {r['created']}  {r['index']}"
              + (f"  aliases={','.join(r['aliases'])}" if r["aliases"] else ""))
    if no_delete:
        print("\npolicies with no delete phase (their indices grow forever):")
        for p, v in sorted(no_delete.items(), key=lambda x: -x[1][1]):
            print(f"  {gb(v[1]):7.1f} GB  {v[0]:3d} indices  {p}")
    if errors:
        print("\nILM errors:")
        for r in errors:
            print(f"  {r['index']}  policy={r['policy']}  failed_step={r['failed_step']}")
    if stuck:
        print("\nwrite index whose ILM finished hot without rolling over:", ", ".join(r["index"] for r in stuck))
    if n == 1:
        x = nodes[0]
        used = x["disk_used"] / x["disk_total"]
        print(f"\none node, 0 replicas: every shard has one copy on one volume. Disk {used:.0%}"
              + (" -- near the 85% low watermark; expand the PVC in place" if used > target else ""))
    elif data["zero_replica_over_1gb"]:
        print("\n0 replicas, > 1 GB (lost with its node's volume):")
        for r in zero_rep:
            print(f"  {gb(r['store']):7.1f} GB  {r['index']}")
    print(f"snapshot repositories: {', '.join(repos) if repos else 'none (the same logs are in OpenSearch)'}")
    s = data["sizing"]
    print(f"\nPVC now: {s['pvc_gib_per_node_now']}Gi x {n} = ${s['usd_per_month_now']}/month")
    for label, key in (("steady state", "steady_state"),
                       ("steady state, unmanaged deleted too", "steady_state_and_unmanaged_deleted")):
        v = s[key]
        print(f"  {label}: {v['store_gb']} GB stored -> {v['pvc_gib_per_node']}Gi/node, saves ~${v['usd_per_month_saved']}/month")
    print(f"  ({s['rule']})")


def cmd_indices(pattern: str, flat: bool):
    rows, _ = collect()
    rx = re.compile(pattern.replace("*", ".*")) if pattern else None
    rows = sorted([r for r in rows if not rx or rx.fullmatch(r["index"])], key=lambda r: -r["store"])
    _emit(rows, [f"{gb(r['store']):7.1f} GB  rep={r['rep']}  {r['created']}  "
                 f"{(r['policy'] or '-')}/{r['phase'] or '-'}/{r['step'] or '-'}  "
                 f"delete={r['delete_at'] or '-'}  {r['index']}"
                 + (f"  write-index-of={','.join(r['write_index_of'])}" if r["write_index_of"] else "")
                 for r in rows], flat)


def cmd_ilm(name: str, flat: bool):
    pols = get("/_ilm/policy" + (f"/{name}" if name else ""))
    rows = []
    for p, v in sorted(pols.items()):
        phases = v["policy"]["phases"]
        parts = []
        for ph in ("hot", "warm", "cold", "delete"):
            if ph in phases:
                acts = phases[ph].get("actions", {})
                ro = acts.get("rollover")
                parts.append(f"{ph}@{phases[ph].get('min_age', '0ms')}" + (f"(rollover {ro})" if ro else "")
                             + ("" if ro or not acts else f"[{','.join(acts)}]"))
        rows.append(f"{p}: " + " -> ".join(parts) + ("" if "delete" in phases else "   ** no delete **"))
    _emit(pols, rows, flat)


# ---------------------------------------------------------------- gated writes

def _refuse(msg: str):
    log(f"REFUSE: {msg}")
    sys.exit(2)


def _apply_or_show(apply: bool, method: str, path: str, body=None):
    log(f"{'APPLY' if apply else 'DRY-RUN (add --apply)'}: {method} {path}" + (f" {json.dumps(body)}" if body is not None else ""))
    if apply:
        _emit(es(method, path, body))


def cmd_set_delete(policy: str, min_age: str, apply: bool):
    """Add (or change) the delete phase of an existing ILM policy."""
    parse_age_ms(min_age)
    cur = get(f"/_ilm/policy/{policy}")
    if policy not in cur:
        _refuse(f"policy {policy} not found")
    pol = cur[policy]["policy"]
    phases = pol["phases"]
    for ph in ("warm", "cold"):
        if ph in phases and parse_age_ms(phases[ph].get("min_age", "0ms")) >= parse_age_ms(min_age):
            _refuse(f"{ph} phase starts at {phases[ph]['min_age']}, not before delete at {min_age}")
    rows, _ = collect()
    hit = [r for r in rows if r["policy"] == policy]
    now = time.time() * 1000
    gone = []
    for r in hit:
        if r["write_index_of"]:
            continue
        e_ms = get(f"/{r['index']}/_ilm/explain")["indices"][r["index"]].get("lifecycle_date_millis")
        if e_ms and e_ms + parse_age_ms(min_age) <= now:
            gone.append(r)
    log(f"{policy}: {len(hit)} indices, {gb(sum(r['store'] for r in hit))} GB. With delete@{min_age}, "
        f"{len(gone)} indices ({gb(sum(r['store'] for r in gone))} GB) are already past it and ILM deletes them "
        f"on its next run: " + ", ".join(r["index"] for r in gone[:20]) + (" ..." if len(gone) > 20 else ""))
    phases["delete"] = {"min_age": min_age, "actions": {"delete": {}}}
    body = {"policy": {k: v for k, v in pol.items() if k in ("phases", "_meta")}}
    _apply_or_show(apply, "PUT", f"/_ilm/policy/{policy}", body)


def cmd_apply_policy(index: str, policy: str, from_now: bool, apply: bool):
    """Put an unmanaged index under an ILM policy that only deletes (no rollover)."""
    rows, policies = collect()
    r = next((x for x in rows if x["index"] == index), None)
    if not r:
        _refuse(f"index {index} not found (exact name only)")
    if r["policy"]:
        _refuse(f"{index} already has policy {r['policy']}")
    if r["write_index_of"] or r["data_stream"]:
        _refuse(f"{index} is a write index ({r['write_index_of']}) or data stream backing index")
    pol = policies.get(policy)
    if not pol:
        _refuse(f"policy {policy} not found")
    if any("rollover" in ph.get("actions", {}) for ph in pol["phases"].values()):
        _refuse(f"{policy} has a rollover action; on a plain index that is an ILM error loop. "
                "Use a delete-only policy such as legacy-delete-30d")
    settings = {"index.lifecycle.name": policy}
    start = time.time() * 1000 if from_now else None
    if from_now:
        settings["index.lifecycle.origination_date"] = int(start)
    else:
        start = datetime.strptime(r["created"], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000
    d = pol["phases"].get("delete")
    if d:
        at = start + parse_age_ms(d.get("min_age", "0ms"))
        log(f"{index} ({gb(r['store'])} GB) would be deleted on {ms_to_iso(at)}")
        if at <= time.time() * 1000 and not from_now:
            _refuse(f"that date is already past, so ILM would delete it at once. Add --from-now to count from today")
    _apply_or_show(apply, "PUT", f"/{index}/_settings", settings)


def _index_total(index: str) -> int:
    return get(f"/{index}/_stats/indexing")["_all"]["total"]["indexing"]["index_total"]


def cmd_delete_index(index: str, apply: bool, wait_s: int = 30):
    if any(ch in index for ch in "*,?") or index.startswith(("_", "-", ".")):
        _refuse("exact, non-system index names only (no wildcards, commas or system indices)")
    rows, _ = collect()
    r = next((x for x in rows if x["index"] == index), None)
    if not r:
        _refuse(f"index {index} not found")
    if r["aliases"] or r["data_stream"]:
        _refuse(f"{index} is behind alias(es) {r['aliases']} or a data stream; something may read or write it")
    t0 = _index_total(index)
    log(f"{index}: {gb(r['store'])} GB ({gb(r['pri_store'])} primary), {r['docs']:,} docs, created {r['created']}, "
        f"policy {r['policy'] or '-'}. Watching {wait_s}s for writes...")
    time.sleep(wait_s)
    t1 = _index_total(index)
    if t1 != t0:
        _refuse(f"{index} took {t1 - t0} writes in {wait_s}s; something still writes to it")
    log("no writes. Note: this cluster has no snapshot repository, so a delete cannot be undone.")
    _apply_or_show(apply, "DELETE", f"/{index}")


def cmd_exclude_node(node: str, apply: bool):
    """Move every shard off one node (step 1 of a per-node volume swap), or off several
    (`a,b`: consolidating onto the rest before a scale-in)."""
    health = get("/_cluster/health")
    if health["status"] != "green" or health["relocating_shards"]:
        _refuse(f"cluster is {health['status']} with {health['relocating_shards']} relocating; wait for green")
    cur = get("/_cluster/settings?flat_settings=true")
    if cur["transient"].get("cluster.routing.allocation.exclude._name"):
        _refuse(f"a transient exclusion is set: {cur['transient']['cluster.routing.allocation.exclude._name']}")
    ex = cur["persistent"].get("cluster.routing.allocation.exclude._name")
    if ex:
        # Replacing it is fine once its nodes are empty and back in the cluster (e.g. a swapped node that
        # becomes the one that stays); lifting it first would start a rebalance onto them in between.
        joined = [n["name"] for n in get("/_cat/nodes?format=json&h=name")]
        for old in ex.split(","):
            on, _ = _shards_on(old)
            if on or old not in joined:
                _refuse(f"an exclusion is already set: {ex} ({old}: {on} shards, joined={old in joined})")
        log(f"replacing the exclusion {ex} (its nodes are empty and joined)")
    nodes = nodes_fs()
    names = node.split(",")
    leaving = [x for x in nodes if x["node"] in names]
    if len(leaving) != len(names):
        _refuse(f"node(s) {names} not all found: {[x['node'] for x in nodes]}")
    others = [x for x in nodes if x["node"] not in names]
    if not others:
        _refuse("that excludes every node")
    extra = sum(x["store"] for x in leaving) / len(others)
    for o in others:
        pct = (o["disk_used"] + extra) / o["disk_total"]
        log(f"  {o['node']}: {gb(o['disk_used'])} + {gb(extra)} GB -> {pct:.0%} of {gb(o['disk_total'])} GB")
        if pct > 0.80:
            _refuse(f"{o['node']} would reach {pct:.0%}, over 80% (the low watermark is 85%)")
    _apply_or_show(apply, "PUT", "/_cluster/settings",
                   {"persistent": {"cluster.routing.allocation.exclude._name": node}})


def cmd_include_nodes(apply: bool, cancel: bool = False):
    cur = get("/_cluster/settings?flat_settings=true")
    ex = cur["persistent"].get("cluster.routing.allocation.exclude._name")
    if ex and not cancel:
        # A drain whose PVC swap hasn't happened yet is still in progress. Lifting the exclusion
        # now just undoes it (seen 19/10, when a pasted runbook ran this right after shrink-node
        # refused). --cancel is for when that's the intent.
        sts = kjson("statefulset", STS)
        pvc = kjson("pvc", f"{STS}-{ex}")
        want = sts["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"] if sts else None
        have = (pvc or {}).get("status", {}).get("capacity", {}).get("storage")
        if want and have and _gi(have) > _gi(want):
            _refuse(f"{ex} is being drained for its PVC swap ({have} -> {want}) and the swap hasn't run; "
                    f"lifting the exclusion would undo the drain. Next: shrink-node {ex} {int(_gi(want))} --apply "
                    "once it holds 0 shards. To abort the drain on purpose: include-nodes --cancel --apply")
    if ex:
        joined = [n["name"] for n in get("/_cat/nodes?format=json&h=name")]
        if ex not in joined:
            _refuse(f"{ex} is excluded and hasn't rejoined the cluster yet (nodes: {joined}); "
                    "lifting the exclusion now would leave no target for its shards")
    _apply_or_show(apply, "PUT", "/_cluster/settings",
                   {"persistent": {"cluster.routing.allocation.exclude._name": None}})


SINGLE_NODE_TEMPLATE = "zz-single-node-replicas"


def cmd_set_replicas(apply: bool):
    """Replicas -> 0 on every index and every template that creates indices (going to one node).

    Legacy templates merge by `order`, so one catch-all at order 1000 covers them all. Composable
    templates win over legacy ones outright, so each user-defined one (not Fleet's `managed`) that
    sets replicas is rewritten. Indices with auto_expand_replicas (0-1) shrink on their own."""
    health = get("/_cluster/health")
    if health["status"] != "green" or health["relocating_shards"] or health["initializing_shards"]:
        _refuse(f"cluster is {health['status']} ({health['relocating_shards']} relocating, "
                f"{health['initializing_shards']} initializing); every primary must be started first")
    settings = get("/_all/_settings/index.number_of_replicas,index.auto_expand_replicas"
                   "?expand_wildcards=all&flat_settings=true")
    targets = sorted(i for i, v in settings.items()
                     if v["settings"].get("index.number_of_replicas", "1") != "0"
                     and v["settings"].get("index.auto_expand_replicas", "false") == "false")
    rows, _ = collect()
    size = {r["index"]: r for r in rows}
    freed = sum(size[i]["store"] - size[i]["pri_store"] for i in targets if i in size)
    log(f"{len(targets)} indices with replicas and no auto-expand: {gb(freed)} GB of replica copies to drop")
    log("With zero replicas each shard has only one copy. Verify a usable backup before proceeding.")
    composable = []
    for t in get("/_index_template")["index_templates"]:
        it = t["index_template"]
        rep = (((it.get("template") or {}).get("settings") or {}).get("index") or {}).get("number_of_replicas")
        if (it.get("_meta") or {}).get("managed") or rep in (None, "0", 0):
            continue
        it["template"]["settings"]["index"]["number_of_replicas"] = "0"
        composable.append((t["name"], it))
    log(f"composable templates to rewrite: {[n for n, _ in composable]}")
    legacy = get(f"/_template/{SINGLE_NODE_TEMPLATE}")   # {} when absent
    if legacy.get(SINGLE_NODE_TEMPLATE, {}).get("settings", {}).get("index", {}).get("number_of_replicas") == "0":
        log(f"{SINGLE_NODE_TEMPLATE} already in place")
    else:
        _put_verified(apply, f"/_template/{SINGLE_NODE_TEMPLATE}",
                      {"index_patterns": ["*"], "order": 1000, "settings": {"index.number_of_replicas": 0}},
                      lambda: SINGLE_NODE_TEMPLATE in get(f"/_template/{SINGLE_NODE_TEMPLATE}"))
    for name, body in composable:
        _put_verified(apply, f"/_index_template/{name}", body,
                      lambda n=name: get(f"/_index_template/{n}")["index_templates"][0]["index_template"]
                      ["template"]["settings"]["index"]["number_of_replicas"] == "0")
    for k in range(0, len(targets), 25):   # keep the request line under ES's 4kb limit
        batch = ",".join(targets[k:k + 25])
        _put_verified(apply, f"/{batch}/_settings", {"index.number_of_replicas": 0},
                      lambda b=batch: all(v["settings"]["index.number_of_replicas"] == "0" for v in
                                          get(f"/{b}/_settings/index.number_of_replicas?flat_settings=true").values()))


def _put_verified(apply: bool, path: str, body, done) -> None:
    """PUT that survives the ingress 502: ES answers these template/settings PUTs with a deprecation
    Warning header (overlapping legacy/composable patterns) too large for nginx, which then returns
    502 although ES applied the write. So on a 502, check the result with `done()` instead."""
    log(f"{'APPLY' if apply else 'DRY-RUN (add --apply)'}: PUT {path[:200]}")
    if not apply:
        return
    r = SESSION.put(BASE + path, data=json.dumps(body), timeout=120)
    if r.status_code == 502 and done():
        log("  ingress 502, but the GET shows it applied")
    elif r.status_code >= 400:
        log(f"ES {r.status_code} on PUT {path[:200]}: {r.text[:500]}")
        sys.exit(1)


def cmd_node_shards(flat: bool):
    shards = get("/_cat/shards?format=json&bytes=b&h=index,shard,prirep,state,store,node")
    # Start from every node, so a fully drained one shows as 0 shards instead of vanishing.
    agg = {n["name"]: {"shards": 0, "bytes": 0, "relocating": 0, "initializing": 0}
           for n in get("/_cat/nodes?format=json&h=name")}
    for s in shards:
        node = (s.get("node") or "UNASSIGNED").split(" -> ")[0]
        a = agg.setdefault(node, {"shards": 0, "bytes": 0, "relocating": 0, "initializing": 0})
        a["shards"] += 1
        a["bytes"] += int(s.get("store") or 0)
        a["relocating"] += s["state"] == "RELOCATING"
        a["initializing"] += s["state"] == "INITIALIZING"
    excl = get("/_cluster/settings?flat_settings=true")
    ex = excl["persistent"].get("cluster.routing.allocation.exclude._name") or excl["transient"].get("cluster.routing.allocation.exclude._name")
    data = {"excluded": ex, "nodes": agg}
    _emit(data, [f"excluded: {ex or '-'}"] + [f"  {k}: {v['shards']} shards, {gb(v['bytes'])} GB, "
                                               f"relocating {v['relocating']}, initializing {v['initializing']}"
                                               for k, v in sorted(agg.items())], flat)


# ---------------------------------------------------------------- volume shrink (kubectl side)
#
# Prepare from the live StatefulSet while keeping its pod template unchanged.

SHRINK_DIR = os.path.join(os.path.expanduser("~"), ".cache", "elasticsearch-shrink")


def kubectl(*args, check: bool = True):
    import subprocess
    r = subprocess.run(["kubectl", "--context", KCTX, "-n", NAMESPACE, *args], capture_output=True, text=True)
    if check and r.returncode:
        log(f"kubectl {' '.join(args)} failed: {r.stderr.strip()}")
        sys.exit(1)
    return r


def kjson(*args):
    r = kubectl("get", *args, "-o", "json", check=False)
    return json.loads(r.stdout) if r.returncode == 0 else None


def _gi(q: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(Gi|Ti|Mi)", q or "")
    if not m:
        raise ValueError(f"unexpected quantity {q!r}")
    return float(m.group(1)) * {"Mi": 1 / 1024, "Gi": 1, "Ti": 1024}[m.group(2)]


def _pod_core(spec):
    """The parts of a StatefulSet spec that decide its pods."""
    return json.dumps({k: spec.get(k) for k in ("replicas", "selector", "serviceName", "template",
                                                "podManagementPolicy", "updateStrategy")}, sort_keys=True)


def _manifest_path(size_gi: int) -> str:
    return os.path.join(SHRINK_DIR, f"sts-{size_gi}Gi.json")


def _shards_on(node: str):
    shards = get("/_cat/shards?format=json&h=state,node")
    on = sum(1 for s in shards if (s.get("node") or "").split(" -> ")[0] == node)
    moving = sum(1 for s in shards if s["state"] in ("RELOCATING", "INITIALIZING"))
    return on, moving


def cmd_shrink_prepare(size_gi: int):
    """Read-only: check the size fits, back up the live StatefulSet, write the new manifest."""
    nodes = nodes_fs()
    n = len(nodes)
    if n < 2:
        _refuse(ONE_NODE)
    total = sum(x["store"] for x in nodes)
    size_b = size_gi * 2**30
    # The last swap is the tightest: the other nodes, already at the new size, hold everything.
    last = total / (n - 1) / size_b
    log(f"stored now {gb(total)} GB; during the last node's swap each other node holds "
        f"{gb(total / (n - 1))} GB = {last:.0%} of {size_gi}Gi")
    if last > 0.80:
        need = math.ceil(total / (n - 1) / 0.80 / 2**30 / 50) * 50
        _refuse(f"{size_gi}Gi is too small to swap the last node now (over 80%); use >= {need}Gi or wait for ILM")
    rows, policies = collect()
    steady = sum(v["steady"] for v in steady_state(rows, policies).values())
    log(f"steady state ~{gb(steady)} GB = {steady / n / size_b:.0%} per node")
    sts = kjson("statefulset", STS)
    if not sts:
        _refuse(f"statefulset {STS} not found")
    os.makedirs(SHRINK_DIR, mode=0o700, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = os.path.join(SHRINK_DIR, f"sts-backup-{stamp}.json")
    save_cache(backup, sts)
    new = json.loads(json.dumps(sts))
    new.pop("status", None)
    for k in ("uid", "resourceVersion", "creationTimestamp", "generation", "managedFields", "selfLink"):
        new["metadata"].pop(k, None)
    new["metadata"].get("annotations", {}).pop("kubectl.kubernetes.io/last-applied-configuration", None)
    for v in new["spec"]["volumeClaimTemplates"]:
        v.pop("status", None)
        v["spec"]["resources"]["requests"]["storage"] = f"{size_gi}Gi"
        v["spec"]["storageClassName"] = STORAGE_CLASS
    save_cache(_manifest_path(size_gi), new)
    old_v = sts["spec"]["volumeClaimTemplates"][0]["spec"]
    print(f"backup:   {backup}\nmanifest: {_manifest_path(size_gi)}\n"
          f"volumeClaimTemplate: {old_v['resources']['requests']['storage']} {old_v.get('storageClassName', '(default)')}"
          f" -> {size_gi}Gi; pod template unchanged")


def cmd_shrink_sts(size_gi: int, apply: bool):
    """Re-create the StatefulSet with the new volumeClaimTemplate, keeping its pods."""
    path = _manifest_path(size_gi)
    if not os.path.exists(path):
        _refuse(f"{path} missing; run shrink-prepare {size_gi} first")
    new = json.load(open(path))
    live = kjson("statefulset", STS)
    if live and live["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"] == f"{size_gi}Gi":
        log("the live StatefulSet already has the new volumeClaimTemplate; nothing to do")
        return
    if not live:
        _refuse(f"statefulset {STS} is gone. Re-create it: kubectl --context {KCTX} -n {NAMESPACE} create -f {path}")
    if _pod_core(live["spec"]) != _pod_core(new["spec"]):
        _refuse("the live StatefulSet's pod spec changed since shrink-prepare; run shrink-prepare again")
    h = get("/_cluster/health")
    if h["status"] != "green":
        _refuse(f"cluster is {h['status']}")
    if live["status"].get("readyReplicas") != live["spec"]["replicas"]:
        _refuse(f"{live['status'].get('readyReplicas')}/{live['spec']['replicas']} pods ready")
    pods = {p["metadata"]["name"]: p["metadata"]["uid"]
            for p in kjson("pods", "-l", "app=" + STS)["items"]}
    k = f"kubectl --context {KCTX} -n {NAMESPACE}"
    log(f"{'APPLY' if apply else 'DRY-RUN (add --apply)'}:\n  {k} delete statefulset {STS} --cascade=orphan\n"
        f"  {k} create -f {path}")
    if not apply:
        return
    kubectl("delete", "statefulset", STS, "--cascade=orphan")
    r = kubectl("create", "-f", path, check=False)
    if r.returncode:
        log(f"create failed: {r.stderr.strip()}\nThe pods are still running. Restore the old StatefulSet with:\n"
            f"  {k} create -f <backup in {SHRINK_DIR}> (strip status/uid/resourceVersion first)")
        sys.exit(1)
    for _ in range(12):
        time.sleep(5)
        s = kjson("statefulset", STS)
        now = {p["metadata"]["name"]: p["metadata"]["uid"] for p in kjson("pods", "-l", "app=" + STS)["items"]}
        st = s.get("status", {})
        if st.get("readyReplicas") == s["spec"]["replicas"] and st.get("currentRevision") == st.get("updateRevision"):
            break
    restarted = [p for p in pods if now.get(p) != pods[p]]
    print(f"StatefulSet re-created: ready {st.get('readyReplicas')}/{s['spec']['replicas']}, "
          f"revision current={st.get('currentRevision')} update={st.get('updateRevision')}, "
          f"pods restarted: {restarted or 'none'}")


def cmd_shrink_node(pod: str, size_gi: int, apply: bool):
    """Swap one node's PVC for an empty one of the new size. The node must already hold no shards."""
    live = kjson("statefulset", STS)
    vct = live["spec"]["volumeClaimTemplates"][0]["spec"] if live else {}
    if vct.get("resources", {}).get("requests", {}).get("storage") != f"{size_gi}Gi":
        _refuse(f"the StatefulSet's volumeClaimTemplate isn't {size_gi}Gi yet; run shrink-sts {size_gi} first")
    pvc_name = f"{STS}-{pod}"
    pvc = kjson("pvc", pvc_name)
    if not pvc:
        _refuse(f"PVC {pvc_name} not found")
    cap = pvc["status"].get("capacity", {}).get("storage", "0Gi")
    if _gi(cap) <= size_gi:
        _refuse(f"{pvc_name} is already {cap}")
    ex = get("/_cluster/settings?flat_settings=true")["persistent"].get("cluster.routing.allocation.exclude._name")
    if ex != pod:
        _refuse(f"exclusion is {ex!r}, not {pod}; run exclude-node {pod} --apply and wait for it to empty")
    on, moving = _shards_on(pod)
    if on or moving:
        _refuse(f"{pod} still holds {on} shards ({moving} relocating/initializing cluster-wide); wait")
    h = get("/_cluster/health")
    if h["status"] != "green":
        _refuse(f"cluster is {h['status']}")
    k = f"kubectl --context {KCTX} -n {NAMESPACE}"
    log(f"{pod}: 0 shards, cluster green. {'APPLY' if apply else 'DRY-RUN (add --apply)'}:\n"
        f"  {k} delete pvc {pvc_name} --wait=false   # {cap}, its EBS volume is deleted (reclaim Delete)\n"
        f"  {k} delete pod {pod}")
    if not apply:
        return
    old_uid = pvc["metadata"]["uid"]
    kubectl("delete", "pvc", pvc_name, "--wait=false")
    kubectl("delete", "pod", pod, "--timeout=60s")
    redeleted = False
    new = None
    for i in range(12):
        time.sleep(5)
        new = kjson("pvc", pvc_name)
        if new and new["metadata"]["uid"] != old_uid and new["status"].get("phase") == "Bound":
            break
        # A pod re-created while the old PVC was still terminating stays Pending on it; the
        # StatefulSet only makes the new PVC when it creates the pod again.
        p = kjson("pod", pod)
        if i >= 4 and not redeleted and p and p["status"].get("phase") == "Pending" and \
                (not new or new["metadata"]["uid"] == old_uid):
            kubectl("delete", "pod", pod, "--wait=false")
            redeleted = True
    p = kjson("pod", pod)
    print(f"PVC {pvc_name}: {new['status'].get('phase') if new else 'missing'} "
          f"{(new or {}).get('status', {}).get('capacity', {}).get('storage', '?')} (new={bool(new and new['metadata']['uid'] != old_uid)}); "
          f"pod {pod}: {p['status'].get('phase') if p else 'missing'}. When the node has rejoined: "
          f"python elasticsearch_admin.py include-nodes --apply")


def cmd_scale_in(keep: int, apply: bool):
    """Scale the StatefulSet down to `keep` pods once the higher ordinals hold no shards.

    A StatefulSet removes the highest ordinals, so those must be the drained ones. They are taken out of
    the voting configuration first, so the remaining masters keep a quorum when they leave."""
    live = kjson("statefulset", STS)
    n = live["spec"]["replicas"]
    if keep < 1 or keep >= n:
        _refuse(f"keep must be 1..{n - 1} (now {n} replicas)" if n > 1 else "already at 1 replica")
    going = [f"{STS}-{i}" for i in range(keep, n)]
    ex = get("/_cluster/settings?flat_settings=true")["persistent"].get("cluster.routing.allocation.exclude._name")
    if set((ex or "").split(",")) != set(going):
        _refuse(f"exclusion is {ex!r}; run exclude-node {','.join(going)} --apply and wait for them to empty")
    for node in going:
        on, moving = _shards_on(node)
        if on or moving:
            _refuse(f"{node} still holds {on} shards ({moving} relocating/initializing cluster-wide); wait")
    h = get("/_cluster/health")
    if h["status"] != "green":
        _refuse(f"cluster is {h['status']}")
    pvcs = [f"{STS}-{p}" for p in going]
    k = f"kubectl --context {KCTX} -n {NAMESPACE}"
    log(f"{', '.join(going)}: 0 shards, cluster green. {'APPLY' if apply else 'DRY-RUN (add --apply)'}:\n"
        f"  POST /_cluster/voting_config_exclusions?node_names={','.join(going)}\n"
        f"  {k} scale statefulset {STS} --replicas={keep}\n"
        f"  DELETE /_cluster/voting_config_exclusions, clear the allocation exclusion\n"
        + "".join(f"  {k} delete pvc {p}   # its EBS volume is deleted (reclaim Delete)\n" for p in pvcs))
    if not apply:
        return
    es("POST", f"/_cluster/voting_config_exclusions?node_names={','.join(going)}&timeout=60s")
    kubectl("scale", "statefulset", STS, f"--replicas={keep}")
    joined = []
    for _ in range(12):
        time.sleep(5)
        joined = [x["name"] for x in get("/_cat/nodes?format=json&h=name")]
        if not set(going) & set(joined):
            break
    if set(going) & set(joined):
        _refuse(f"still in the cluster after 60s: {sorted(set(going) & set(joined))}. Re-run scale-in to finish "
                "(voting exclusions stay until then)")
    es("DELETE", "/_cluster/voting_config_exclusions")
    es("PUT", "/_cluster/settings", {"persistent": {"cluster.routing.allocation.exclude._name": None}})
    h = get("/_cluster/health")
    log(f"cluster {h['status']}, {h['number_of_nodes']} node(s): {joined}")
    if h["status"] != "green":
        _refuse(f"cluster is {h['status']}; PVCs kept: {pvcs}")
    for p in pvcs:
        kubectl("delete", "pvc", p, "--wait=false")
    print(f"scaled to {keep}; deleted PVCs {pvcs}")


def cmd_shrink_plan(size_gi: int):
    nodes = sorted((x["node"] for x in nodes_fs()), reverse=True)
    if len(nodes) < 2:
        _refuse(ONE_NODE)
    print(f"""Volume swap to {size_gi}Gi per node. EBS volumes can't shrink, so each node is emptied, its PVC
recreated empty, and Elasticsearch copies shards back. One node at a time; each step refuses
unless the previous one has finished. Run them one by one, not as a pasted block: draining and
refilling take ~1 h each, and the next step has to wait for them.

  python elasticsearch_admin.py shrink-prepare {size_gi}             # read-only: fit check, backup, new manifest
  python elasticsearch_admin.py shrink-sts {size_gi} --apply         # re-create the StatefulSet, pods untouched
""")
    for name in nodes:
        print(f"""  python elasticsearch_admin.py exclude-node {name} --apply
  python elasticsearch_admin.py node-shards --flat                   # until {name}: 0 shards, nothing relocating
  python elasticsearch_admin.py shrink-node {name} {size_gi} --apply
  python elasticsearch_admin.py include-nodes --apply                # once {name} has rejoined
  python elasticsearch_admin.py check --flat                         # until green, 0 relocating
""")
    print("PVC deletion may delete the backing volume, depending on its reclaim policy.")


USAGE = """Usage (add --flat to print one line per row instead of JSON):
  python elasticsearch_admin.py check [--days N] [--flat]       # disk, retention gaps, scheduled deletes, PVC sizing
  python elasticsearch_admin.py indices [pattern] [--flat]      # per index: size, ILM policy/phase, delete date
  python elasticsearch_admin.py ilm [policy] [--flat]
  python elasticsearch_admin.py node-shards [--flat]            # shards/GB per node, current exclusion
  python elasticsearch_admin.py get <path>                      # raw GET, e.g. _cat/allocation?v
  python elasticsearch_admin.py shrink-plan <size_gi>           # per-node volume swap runbook
  python elasticsearch_admin.py shrink-prepare <size_gi>        # read-only: fit check, sts backup + new manifest

Writes (dry-run unless --apply; each refuses when its preconditions fail):
  python elasticsearch_admin.py set-delete <policy> <min_age> [--apply]          # add/change a policy's delete phase
  python elasticsearch_admin.py apply-policy <index> <policy> [--from-now] [--apply]
  python elasticsearch_admin.py delete-index <index> [--apply]                   # exact name, no alias, no writes in 30s
  python elasticsearch_admin.py exclude-node <node> [--apply] | include-nodes [--apply]
  python elasticsearch_admin.py set-replicas-0 [--apply]                         # every index + template, for one node
  python elasticsearch_admin.py scale-in <keep> [--apply]                        # drop drained top ordinals + their PVCs
  python elasticsearch_admin.py shrink-sts <size_gi> [--apply]                   # StatefulSet with the new volume size
  python elasticsearch_admin.py shrink-node <pod> <size_gi> [--apply]            # swap an emptied node's PVC"""


def main():
    global SESSION, BASE, STORAGE_RATE, NAMESPACE, STS, KCTX, STORAGE_CLASS, SHRINK_DIR
    argv = sys.argv[1:]
    flat = "--flat" in argv
    apply = "--apply" in argv
    from_now = "--from-now" in argv
    cancel = "--cancel" in argv
    days = 31.0
    if "--days" in argv:
        i = argv.index("--days")
        days = float(argv[i + 1])
        del argv[i:i + 2]
    argv = [a for a in argv if a not in ("--flat", "--apply", "--from-now", "--cancel")]
    if not argv or argv[0] in ("--help", "-h"):
        print(USAGE)
        sys.exit(0 if argv else 1)
    cmd, args = argv[0], argv[1:]
    if cmd.startswith("shrink-") or cmd == "scale-in":
        KCTX = env("ELASTIC_KUBE_CONTEXT")
        NAMESPACE = env("ELASTIC_KUBE_NAMESPACE")
        STS = env("ELASTIC_KUBE_STATEFULSET")
        STORAGE_CLASS = env("ELASTIC_KUBE_STORAGE_CLASS") if cmd.startswith("shrink-") else ""
        if not all(re.fullmatch(r"[A-Za-z0-9_.:/@+-]+", x) and not x.startswith("-") for x in (KCTX, NAMESPACE, STS)):
            raise ApiError("Invalid Kubernetes target setting")
        SHRINK_DIR = str(cache_path("elasticsearch-shrink", KCTX, NAMESPACE, STS))
    if cmd == "check":
        STORAGE_RATE = float(os.environ.get("ELASTIC_STORAGE_USD_PER_GIB_MONTH", "0"))
        if not math.isfinite(STORAGE_RATE) or STORAGE_RATE < 0:
            raise ApiError("Storage price must be nonnegative and finite")
    SESSION, BASE = client()
    if cmd == "check":
        cmd_check(flat, days)
    elif cmd == "indices":
        cmd_indices(args[0] if args else "", flat)
    elif cmd == "ilm":
        cmd_ilm(args[0] if args else "", flat)
    elif cmd == "node-shards":
        cmd_node_shards(flat)
    elif cmd == "get" and args:
        out = get("/" + args[0].lstrip("/"))
        print(out, end="") if isinstance(out, str) else _emit(out)
    elif cmd == "shrink-plan" and args:
        cmd_shrink_plan(int(args[0]))
    elif cmd == "shrink-prepare" and args:
        cmd_shrink_prepare(int(args[0]))
    elif cmd == "shrink-sts" and args:
        cmd_shrink_sts(int(args[0]), apply)
    elif cmd == "shrink-node" and len(args) == 2:
        cmd_shrink_node(args[0], int(args[1]), apply)
    elif cmd == "set-delete" and len(args) == 2:
        cmd_set_delete(args[0], args[1], apply)
    elif cmd == "apply-policy" and len(args) == 2:
        cmd_apply_policy(args[0], args[1], from_now, apply)
    elif cmd == "delete-index" and len(args) == 1:
        cmd_delete_index(args[0], apply)
    elif cmd == "exclude-node" and len(args) == 1:
        cmd_exclude_node(args[0], apply)
    elif cmd == "include-nodes":
        cmd_include_nodes(apply, cancel)
    elif cmd == "set-replicas-0":
        cmd_set_replicas(apply)
    elif cmd == "scale-in" and len(args) == 1:
        cmd_scale_in(int(args[0]), apply)
    else:
        print(USAGE)
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except ApiError as error:
        sys.exit(str(error))
    except requests.RequestException:
        sys.exit("Elasticsearch request failed; check URL, credentials, TLS, and permissions")
    except (ValueError, IndexError):
        sys.exit("Invalid argument or configuration; see --help")
