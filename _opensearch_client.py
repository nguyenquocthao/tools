"""Portable parts of the OpenSearch client, without an embedded deployment schema."""
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Sequence

import requests

from _read_api import ApiError, base_url, env
from _service_support import FixedSiteSession
from search_query import auth

logger = logging.getLogger(__name__)
MAX_CLAUSE_COUNT = 1024
FULL_TEXT_QUERIES = ("query_string", "multi_match", "simple_query_string")
_TIME_FIELD_CANDIDATES = ("@timestamp", "timestamp", "time", "logtime", "start_time")
TIME_FIELDS = ()


def index_path(value):
    if not re.fullmatch(r"[a-zA-Z0-9_.+*,:-]+", value) or value in (".", ".."):
        raise SearchError("Expected an index name or pattern, not a URL or path")
    return value

PACKED_LOG_FIELDS = "log.attributes.fields"


def _unpack_log_fields(source: Any) -> None:
    if not isinstance(source, dict) or not isinstance(source.get(PACKED_LOG_FIELDS), str):
        return
    try:
        packed = json.loads(source[PACKED_LOG_FIELDS])
    except ValueError:
        return
    if isinstance(packed, dict):
        for k, v in packed.items():
            source.setdefault(f"log.attributes.{k}", v)

# Fields whose full `_source` is worth suppressing by default in flattened output:
# SDP blobs and base64 audio routinely run to tens of KB per hit and have blown the
# output limit on otherwise reasonable queries.
NOISY_FIELDS = (
    "log.attributes.payload",
    "log.attributes.sdp",
    "sdp_data",
    "data.audio",
    "audio_data",
)


class SearchError(RuntimeError):
    """An OpenSearch request that came back non-2xx, with the reason attached."""


def _explain_error(response: requests.Response, index: str, query: Dict[str, Any]) -> str:
    """Turn an OpenSearch error response into something worth reading.

    OpenSearch explains its own 400s well — "No mapping found for [@timestamp] in
    order to sort on" names both the problem and the fix — but that text lives in the
    response body, which `raise_for_status()` never looks at. Pull it out, and append
    the hint for the mapping mistakes that are hard to recognise from the raw reason.
    """
    try:
        err = response.json().get("error", {})
    except ValueError:
        err = {}
    reason = err.get("reason") or response.text[:400] or response.reason
    root = err.get("root_cause") or []
    if root and (root[0].get("reason") or "") != reason:
        reason = f"{reason} ({root[0].get('reason')})"

    lines = [f"OpenSearch {response.status_code} on {index}: {reason}"]
    if "No mapping found" in str(reason) and "sort" in str(reason):
        lines.append(
            f"  hint: this index sorts on '{_guess_time_field(index)}' — see TIME_FIELDS."
        )
    elif err.get("type") == "illegal_argument_exception" and "fielddata" in str(reason):
        lines.append("  hint: aggregate on the '.keyword' sub-field, not the analyzed text field.")
    elif err.get("type") == "parsing_exception":
        lines.append(f"  hint: check the query body — {list(query)[:6]}")
    return "\n".join(lines)


def _guess_time_field(index: str) -> str:
    """TIME_FIELDS lookup that needs no client — used when building error hints."""
    bare = index.lstrip("*").lower()
    for prefix, field in TIME_FIELDS:
        if bare.startswith(prefix):
            return field
    return "@timestamp"


class OpenSearchClient:
    def __init__(self):
        endpoint = os.environ.get("OPENSEARCH_URL") or env("OPENSEARCH_ENDPOINT")
        self.endpoint = base_url(endpoint, "OPENSEARCH_URL")
        self.session = FixedSiteSession(self.endpoint)
        authorization = auth("OPENSEARCH")
        if authorization:
            self.session.headers["Authorization"] = authorization
        self._query_string_fields = {}

    def query_events(self, index, start, end, fields=None):
        return self.timeline(index, start=start, end=end, size=30, fields=fields)

    def correlate(self, key, schema):
        from concurrent.futures import ThreadPoolExecutor
        if not isinstance(schema, dict) or not 1 <= len(schema) <= 25:
            raise SearchError("Schema must specify 1–25 named sources")
        def search_source(item):
            name, spec = item
            if not isinstance(spec, dict) or not isinstance(spec.get("index"), str) or not isinstance(spec.get("field"), str):
                raise SearchError("Each named source needs string index and field settings")
            return name, self.timeline(spec["index"], {spec["field"]: key}, size=100, fields=spec.get("fields"))
        with ThreadPoolExecutor(max_workers=5) as pool:
            return dict(pool.map(search_source, schema.items()))

    def _scope_query_strings(self, index: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """Give every bare (no `fields`/`default_field`) query_string / multi_match /
        simple_query_string an explicit field list when the bare clauses together would
        expand past MAX_CLAUSE_COUNT (each one costs a clause per field of `index`, so two
        bare multi_match on a 700-field index fail with "too many nested clauses").

        Dynamic mapping makes each string attribute `text` + a `.keyword` copy, so the
        text fields alone see every string value (also the ones over `ignore_above`,
        which `*.keyword` misses) at about a third of the field count. Fields with no
        text parent (plain keyword, numbers) are kept, so nothing searchable is lost.
        """
        def _bare(node: Any) -> List[Dict[str, Any]]:
            if isinstance(node, dict):
                found = [node[k] for k in FULL_TEXT_QUERIES if isinstance(node.get(k), dict)
                         and "fields" not in node[k] and "default_field" not in node[k]]
                return found + [b for v in node.values() for b in _bare(v)]
            if isinstance(node, list):
                return [b for v in node for b in _bare(v)]
            return []

        bare = len(_bare(query))
        if not bare:
            return query
        if index not in self._query_string_fields:
            try:
                caps = self.field_caps(index)
            except SearchError:
                caps = {}
            scoped = sorted(
                f for f in caps
                if not f.startswith("_")
                and not (f.endswith(".keyword") and "text" in caps.get(f[:-8], {}))
            )
            self._query_string_fields[index] = (len(caps), scoped)
        total, fields = self._query_string_fields[index]
        if not fields or bare * total <= MAX_CLAUSE_COUNT:
            return query

        def _walk(node: Any) -> Any:
            if isinstance(node, dict):
                out = {k: _walk(v) for k, v in node.items()}
                for k in FULL_TEXT_QUERIES:
                    qs = out.get(k)
                    if isinstance(qs, dict) and "fields" not in qs and "default_field" not in qs:
                        out[k] = {**qs, "fields": fields, "lenient": qs.get("lenient", True)}
                return out
            if isinstance(node, list):
                return [_walk(v) for v in node]
            return node

        logger.warning(
            f"{bare} full-text clause(s) with no fields x {total} fields of {index} > "
            f"{MAX_CLAUSE_COUNT}: searching its {len(fields)} text/non-.keyword fields"
        )
        return _walk(query)

    def search(self, index: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute search query on OpenSearch index.

        Args:
            index: Index name (e.g., 'events-2026' )
            query: Query JSON body

        Returns:
            Search results

        Raises:
            SearchError: for any non-2xx response, carrying OpenSearch's own
                explanation. A bare `raise_for_status()` here used to discard the
                response body, so the most common failure in practice — sorting on a
                field the index has no mapping for — surfaced only as "400 Client
                Error: Bad Request" with the actual reason thrown away.
        """
        index = index_path(index)
        url = f"{self.endpoint}/{index}/_search"
        logger.info(f"Querying OpenSearch: {url}")
        query = self._scope_query_strings(index, query)
        source = query.get("_source")
        if isinstance(source, list) and PACKED_LOG_FIELDS not in source and any(
            str(s).startswith("log.attributes") for s in source
        ):
            query = {**query, "_source": [*source, PACKED_LOG_FIELDS]}

        try:
            response = self.session.post(url, json=query, timeout=30)
        except requests.exceptions.RequestException as e:
            logger.error(f"OpenSearch query failed: {e}")
            raise

        if not response.ok:
            raise SearchError(_explain_error(response, index, query))

        result = response.json()

        # A query can succeed overall while individual shards fail — old indices that
        # predate a field are the usual cause. The hits that survive look like a
        # complete answer unless the shard count is checked, so say so out loud.
        shards = result.get("_shards", {})
        if shards.get("failed"):
            reasons = {
                (f.get("reason") or {}).get("reason", "?")
                for f in shards.get("failures", [])
            }
            logger.warning(
                f"{shards['failed']}/{shards.get('total', '?')} shards failed "
                f"(results are partial): {'; '.join(sorted(reasons))[:300]}"
            )
            if any("field expansion" in r or "too many nested clauses" in r for r in reasons):
                logger.warning(
                    "  hint: give query_string/multi_match/simple_query_string explicit "
                    "fields (e.g. \"default_field\": \"log.attributes.<name>\") — bare "
                    f"queries search every field, and these indices have > {MAX_CLAUSE_COUNT}."
                )
        for hit in result.get("hits", {}).get("hits", []):
            _unpack_log_fields(hit.get("_source"))
        return result

    def get(self, path: str) -> Any:
        """GET any endpoint path on the domain — `_cat/indices`, `_cluster/health`,
        `_plugins/_ism/explain/<index>`, `<index>/_mapping`.

        GET-only on purpose: it covers the read-only probing that otherwise gets
        written as a throwaway `python3 -c` against `client.session`, without opening
        a hole that could mutate the cluster.
        """
        response = self.session.get(f"{self.endpoint}/{path.lstrip('/')}", timeout=30)
        if not response.ok:
            raise SearchError(_explain_error(response, path, {}))
        try:
            return response.json()
        except ValueError:
            return response.text

    def indices(self, pattern: str = "*") -> List[Dict[str, Any]]:
        """Indices matching `pattern` with doc count and size, largest first.

        "Which index holds this / how big is it" is the most common thing asked of
        this cluster outside of _search itself.
        """
        rows = self.get(
            f"_cat/indices/{index_path(pattern)}?format=json&h=index,docs.count,store.size&bytes=b"
        )
        out = [
            {
                "index": r.get("index"),
                "docs": int(r.get("docs.count") or 0),
                "bytes": int(r.get("store.size") or 0),
            }
            for r in rows
        ]
        return sorted(out, key=lambda r: r["bytes"], reverse=True)

    def field_caps(self, index: str, fields: str = "*") -> Dict[str, Any]:
        """Field name -> type for `index`, straight from _field_caps.

        The cheapest way to answer "is this field text or keyword" without guessing
        at a `.keyword` suffix and getting silent zero hits.
        """
        response = self.session.get(
            f"{self.endpoint}/{index_path(index)}/_field_caps", params={"fields": fields}, timeout=30
        )
        if not response.ok:
            raise SearchError(_explain_error(response, index, {"fields": fields}))
        return response.json().get("fields", {})

    def time_field(self, index: str) -> str:
        """The field `index` stores event time in.

        Uses TIME_FIELDS where the index is known, otherwise sniffs the mapping. See
        TIME_FIELDS for why guessing this wrong is worth avoiding.
        """
        bare = index.lstrip("*").lower()
        for prefix, field in TIME_FIELDS:
            if bare.startswith(prefix):
                return field
        try:
            caps = self.field_caps(index, ",".join(_TIME_FIELD_CANDIDATES))
        except SearchError:
            return "@timestamp"
        for candidate in _TIME_FIELD_CANDIDATES:
            if candidate in caps:
                return candidate
        return "@timestamp"

    def match_clause(self, index: str, field: str, value: Any) -> Dict[str, Any]:
        """A clause that matches `field == value` whatever the field's mapping is.

        `term` against an analyzed `text` field matches nothing — silently, which is
        worse than an error, and it is why several past investigations concluded "no
        logs exist" for a session that had hundreds. Resolve the mapping and pick the
        clause that actually works: `term` on the keyword form, `match_phrase` on text.
        """
        try:
            caps = self.field_caps(index, f"{field},{field}.keyword")
        except SearchError:
            return {"match_phrase": {field: value}}
        if f"{field}.keyword" in caps:
            return {"term": {f"{field}.keyword": value}}
        types = set(caps.get(field, {}))
        if types and "text" not in types:
            return {"term": {field: value}}
        return {"match_phrase": {field: value}}

    def hits(self, index: str, query: Dict[str, Any]) -> List[Dict[str, Any]]:
        """`search()` reduced to the list of `_source` dicts callers actually want."""
        return [h.get("_source", {}) for h in self.search(index, query).get("hits", {}).get("hits", [])]

    def timeline(
        self,
        index: str,
        filters: Optional[Dict[str, Any]] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
        size: int = 200,
        fields: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Events matching `filters`, oldest first — the shape most triage needs.

        `filters` is plain {field: value}; each pair is resolved through
        `match_clause` so text-vs-keyword mappings stop being the caller's problem.
        `start`/`end` accept anything OpenSearch does, including "now-24h".

        Returns dicts of the requested `fields` (default: time, service, body and the
        correlation ids), time-sorted, so the result prints as a timeline directly.
        """
        tfield = self.time_field(index)
        must: List[Dict[str, Any]] = [
            self.match_clause(index, field, value)
            for field, value in (filters or {}).items()
        ]
        if start or end:
            bounds = {}
            if start:
                bounds["gte"] = start
            if end:
                bounds["lte"] = end
            must.append({"range": {tfield: bounds}})

        default_fields = [tfield, "serviceName", "body", "traceId", "message", "action"]
        source = list(fields) if fields else default_fields
        query = {
            "size": size,
            "query": {"bool": {"must": must}} if must else {"match_all": {}},
            "sort": [{tfield: "asc"}],
            "_source": source,
        }
        return self.hits(index, query)

    def distinct(
        self,
        index: str,
        field: str,
        filters: Optional[Dict[str, Any]] = None,
        size: int = 50,
    ) -> List[Dict[str, Any]]:
        """Distinct values of `field` with doc counts (a terms agg, minus the boilerplate).

        Aggregating on an analyzed `text` field is an error in OpenSearch, so the
        `.keyword` form is substituted automatically when the mapping has one.
        """
        agg_field = field
        try:
            caps = self.field_caps(index, f"{field},{field}.keyword")
            if f"{field}.keyword" in caps:
                agg_field = f"{field}.keyword"
        except SearchError:
            pass
        must = [self.match_clause(index, f, v) for f, v in (filters or {}).items()]
        query = {
            "size": 0,
            "query": {"bool": {"must": must}} if must else {"match_all": {}},
            "aggs": {"values": {"terms": {"field": agg_field, "size": size}}},
        }
        buckets = self.search(index, query).get("aggregations", {}).get("values", {}).get("buckets", [])
        return [{"value": b["key"], "count": b["doc_count"]} for b in buckets]

    def numeric_stats(
        self,
        index: str,
        field: str,
        filters: Optional[Dict[str, Any]] = None,
        percentiles: Sequence[float] = (50, 75, 90, 95, 99),
    ) -> Dict[str, Any]:
        """min/max/avg/count plus percentiles for a numeric `field`.

        Also reports how many matching docs actually carry the field: a stats agg
        counts only the docs that have it, so a small `count` next to a large
        `matched` is the difference between "this metric is fine" and "this metric is
        mostly missing".
        """
        must = [self.match_clause(index, f, v) for f, v in (filters or {}).items()]
        query = {
            "size": 0,
            "query": {"bool": {"must": must}} if must else {"match_all": {}},
            "aggs": {
                "stats": {"stats": {"field": field}},
                "pct": {"percentiles": {"field": field, "percents": list(percentiles)}},
            },
        }
        result = self.search(index, query)
        aggs = result.get("aggregations", {})
        return {
            "field": field,
            "matched_docs": result.get("hits", {}).get("total", {}).get("value", 0),
            **aggs.get("stats", {}),
            "percentiles": aggs.get("pct", {}).get("values", {}),
        }
