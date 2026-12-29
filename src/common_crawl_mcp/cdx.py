# SPDX-License-Identifier: Apache-2.0

"""Common Crawl index (CDXJ) and WARC record client.

All upstream access is keyless. Requests to the index server are throttled,
retried with backoff on transient failures (the public index server regularly
answers 502/504 under load), and results are cached in memory and on disk so
repeat calls are instant and the upstream is not hammered.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import threading
import time
import zlib
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

COLLINFO_URL = "https://index.commoncrawl.org/collinfo.json"
INDEX_BASE_URL = "https://index.commoncrawl.org/"
DATA_BASE_URL = "https://data.commoncrawl.org/"
USER_AGENT = "common-crawl-mcp (+https://github.com/surendranb/common-crawl-mcp)"

INDEX_TIMEOUT = float(os.getenv("COMMON_CRAWL_MCP_TIMEOUT", "45"))
DATA_TIMEOUT = float(os.getenv("COMMON_CRAWL_MCP_DATA_TIMEOUT", "30"))
INDEX_RETRIES = int(os.getenv("COMMON_CRAWL_MCP_RETRIES", "1"))
MIN_INDEX_INTERVAL = float(os.getenv("COMMON_CRAWL_MCP_MIN_INTERVAL", "0.5"))
CACHE_DIR = Path(
    os.getenv("COMMON_CRAWL_MCP_CACHE_DIR")
    or (Path.home() / ".cache" / "mcp_fleet_content" / "common-crawl")
)
CACHE_TTL = int(os.getenv("COMMON_CRAWL_MCP_CACHE_TTL", str(24 * 3600)))
COLLINFO_TTL = 6 * 3600

MAX_SEARCH_LIMIT = 1000
MAX_WARC_BYTES = 5 * 1024 * 1024
MAX_PAGE_CHARS = 30000

MATCH_TYPES = ("auto", "exact", "prefix", "domain", "host")
_COLLECTION_ID_RE = re.compile(r"^(?:CC-MAIN-)?(\d{4})-(\d{2})$", re.IGNORECASE)
_COLLECTION_ID_FULL_RE = re.compile(r"^CC-MAIN-\d{4}-\d{2}$", re.IGNORECASE)


class CcError(Exception):
    """An input or upstream failure, tagged so tools can absorb it cleanly."""

    def __init__(
        self,
        message: str,
        *,
        kind: str = "APIError",
        retryable: bool = False,
        candidates: list[str] | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.candidates = candidates or []
        self.hint = hint

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"error": str(self), "error_type": self.kind}
        if self.kind == "ValidationError":
            out["error_class"] = "[INPUT_FIXABLE]"
        elif self.retryable or self.kind in {"TimeoutError", "RateLimitError", "SourceUnavailable"}:
            out["error_class"] = "[TRANSIENT]"
        else:
            out["error_class"] = "[UPSTREAM]"
        if self.candidates:
            out["candidates"] = self.candidates
        if self.hint:
            out["hint"] = self.hint
        return out


# ---------------------------------------------------------------------------
# Cache (TTL-based memory + on-disk; stale disk copies are an offline fallback)
# ---------------------------------------------------------------------------
_cache_lock = threading.Lock()
_mem_cache: dict[str, tuple[float, Any]] = {}


def _cache_path(key: str) -> Path:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return CACHE_DIR / f"{digest}.json"


def _cache_get(key: str, ttl: int) -> Any | None:
    now = time.time()
    with _cache_lock:
        hit = _mem_cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    try:
        path = _cache_path(key)
        if path.exists() and now - path.stat().st_mtime < ttl:
            value = json.loads(path.read_text(encoding="utf-8"))
            with _cache_lock:
                _mem_cache[key] = (now, value)
            return value
    except Exception:
        pass
    return None


def _cache_get_stale(key: str) -> Any | None:
    try:
        path = _cache_path(key)
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None


def _cache_set(key: str, value: Any) -> None:
    now = time.time()
    with _cache_lock:
        _mem_cache[key] = (now, value)
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = _cache_path(key)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def clear_cache() -> None:
    with _cache_lock:
        _mem_cache.clear()


# ---------------------------------------------------------------------------
# Throttling + retrying HTTP
# ---------------------------------------------------------------------------
_throttle_lock = threading.Lock()
_last_index_request = 0.0


def _throttle_index() -> None:
    global _last_index_request
    with _throttle_lock:
        now = time.monotonic()
        wait = MIN_INDEX_INTERVAL - (now - _last_index_request)
        if wait > 0:
            time.sleep(wait)
        _last_index_request = time.monotonic()


def _http_get(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = INDEX_TIMEOUT,
    retries: int = INDEX_RETRIES,
    throttle: bool = False,
) -> requests.Response:
    """GET with bounded retries and exponential backoff.

    Retries timeouts, connection errors, 429 and 5xx; raises CcError
    immediately on 4xx validation failures.
    """
    attempts = max(1, int(retries) + 1)
    last_error: CcError | None = None
    merged_headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        merged_headers.update(headers)

    for attempt in range(attempts):
        if throttle:
            _throttle_index()
        delay = min(1.0 * (2 ** attempt), 8.0)
        try:
            resp = requests.get(url, params=params, headers=merged_headers, timeout=timeout)
        except requests.exceptions.Timeout:
            last_error = CcError(
                f"Common Crawl did not answer within {timeout:.0f}s.",
                kind="TimeoutError",
                retryable=True,
                hint="The public index server is slow under load. Retry the same call, or narrow "
                     "the query (exact URL, one collection, fewer filters).",
            )
        except requests.RequestException as exc:
            last_error = CcError(
                f"Could not reach Common Crawl: {exc.__class__.__name__}: {exc}",
                kind="APIError",
                retryable=True,
                hint="Check network connectivity, then retry the same call.",
            )
        else:
            status = resp.status_code
            if status in (200, 206):
                return resp
            body = (resp.text or "")[:200].replace("\n", " ").strip()
            if status in (400, 422):
                raise CcError(
                    f"Common Crawl rejected the query (HTTP {status}): {body}",
                    kind="ValidationError",
                    hint="Check the url pattern, match_type, timestamps and filter expressions.",
                )
            if status == 404:
                raise CcError(
                    "Common Crawl returned HTTP 404 for that collection or resource.",
                    kind="NotFoundError",
                    hint="Call cc_list_collections to see valid collection ids.",
                )
            if status == 429:
                last_error = CcError(
                    "Common Crawl rate-limited the request (HTTP 429).",
                    kind="RateLimitError",
                    retryable=True,
                    hint="Wait a few seconds and retry; results are cached so repeats are cheap.",
                )
                retry_after = resp.headers.get("Retry-After")
                if retry_after:
                    try:
                        delay = min(float(retry_after), 10.0)
                    except ValueError:
                        pass
            elif status >= 500:
                last_error = CcError(
                    f"Common Crawl's index server returned HTTP {status} (upstream overload).",
                    kind="SourceUnavailable",
                    retryable=True,
                    hint="The public index server regularly answers 502/504 under load. Retry after "
                         "a short pause, or narrow the query (exact URL, single collection, fewer filters).",
                )
            else:
                raise CcError(f"Unexpected HTTP {status} from Common Crawl: {body}", kind="APIError")
        if attempt < attempts - 1:
            time.sleep(delay)
    assert last_error is not None
    raise last_error


# ---------------------------------------------------------------------------
# Collections
# ---------------------------------------------------------------------------
def _normalize_collection(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(raw.get("id", "")),
        "name": raw.get("name") or raw.get("id"),
        "from": raw.get("from"),
        "to": raw.get("to"),
        "cdx_api": raw.get("cdx-api"),
        "timegate": raw.get("timegate"),
    }


def get_collections(force: bool = False) -> list[dict[str, Any]]:
    """The Common Crawl crawl collections from collinfo.json (cached 6h)."""
    if not force:
        cached = _cache_get("collinfo", COLLINFO_TTL)
        if cached is not None:
            return cached
    try:
        resp = _http_get(COLLINFO_URL, timeout=min(INDEX_TIMEOUT, 30.0), retries=1)
        raw = resp.json()
        items = [_normalize_collection(c) for c in raw if isinstance(c, dict) and c.get("id")]
        if not items:
            raise CcError("collinfo.json returned no collections.", kind="SourceUnavailable", retryable=True)
    except (CcError, ValueError) as exc:
        stale = _cache_get_stale("collinfo")
        if stale:
            return stale
        if isinstance(exc, CcError):
            raise
        raise CcError(f"Could not parse collinfo.json: {exc}", kind="APIError", retryable=True)
    _cache_set("collinfo", items)
    return items


def resolve_collection(collection: str | None) -> dict[str, Any]:
    """Resolve a collection alias ("latest", "2025-30", full id) to its record."""
    try:
        collections = get_collections()
    except CcError:
        collections = []
    raw = (collection or "").strip()
    if not raw or raw.lower() in {"latest", "current", "newest"}:
        if collections:
            return collections[0]
        raise CcError(
            "Could not resolve the latest Common Crawl collection (collinfo unavailable).",
            kind="SourceUnavailable",
            retryable=True,
        )
    match = _COLLECTION_ID_RE.match(raw)
    candidate = f"CC-MAIN-{match.group(1)}-{match.group(2)}" if match else raw
    for item in collections:
        if item["id"].lower() == candidate.lower():
            return item
        if str(item.get("name") or "").lower() == raw.lower():
            return item
    if _COLLECTION_ID_FULL_RE.match(candidate):
        return {
            "id": candidate.upper(),
            "name": candidate.upper(),
            "from": None,
            "to": None,
            "cdx_api": f"{INDEX_BASE_URL}{candidate.upper()}-index",
            "timegate": f"{INDEX_BASE_URL}{candidate.upper()}/",
        }
    recent = [c["id"] for c in collections[:8]]
    raise CcError(
        f"Unknown Common Crawl collection '{raw}'.",
        kind="ValidationError",
        candidates=recent,
        hint="Use 'latest' or a collection id such as CC-MAIN-2025-30; call cc_list_collections for the list.",
    )


# ---------------------------------------------------------------------------
# CDX index search
# ---------------------------------------------------------------------------
def _clean_timestamp(value: str | int | None, *, end: bool = False) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    digits = re.sub(r"\D", "", str(value))
    if not 4 <= len(digits) <= 14:
        raise CcError(
            f"Invalid timestamp '{value}'. Use YYYY, YYYYMM, YYYYMMDD or YYYYMMDDhhmmss.",
            kind="ValidationError",
        )
    if len(digits) == 4 and end:
        return digits + "1231235959"
    if len(digits) == 6 and end:
        return digits + "31235959"
    if len(digits) == 8 and end:
        return digits + "235959"
    return digits


def _effective_match_type(url: str, match_type: str | None) -> tuple[str, str]:
    mt = (match_type or "auto").strip().lower()
    if mt not in MATCH_TYPES:
        raise CcError(
            f"Invalid match_type '{match_type}'. Must be one of: {', '.join(MATCH_TYPES)}.",
            kind="ValidationError",
            candidates=list(MATCH_TYPES),
        )
    if mt == "auto":
        if url.startswith("*."):
            return "domain", url[2:]
        if "*" in url:
            return "prefix", url
        return "exact", url
    if mt == "domain" and url.startswith("*."):
        url = url[2:]
    return mt, url


def build_search_params(
    url: str,
    *,
    match_type: str = "auto",
    limit: int = 25,
    from_ts: str | int | None = None,
    to_ts: str | int | None = None,
    status: str | int | None = None,
    mime: str | None = None,
    language: str | None = None,
    filters: list[str] | None = None,
    collapse: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
    newest_first: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (cdx_query_params, request_summary)."""
    url = (url or "").strip()
    if not url:
        raise CcError("url is required — pass a URL or pattern such as 'example.com' or 'example.com/*'.",
                      kind="ValidationError")
    mt, effective_url = _effective_match_type(url, match_type)
    try:
        limit_i = int(limit)
    except (TypeError, ValueError):
        raise CcError("limit must be an integer.", kind="ValidationError")
    if limit_i < 1:
        raise CcError("limit must be >= 1.", kind="ValidationError")
    if limit_i > MAX_SEARCH_LIMIT:
        limit_i = MAX_SEARCH_LIMIT

    params: dict[str, Any] = {"url": effective_url, "output": "json", "limit": limit_i}
    if mt != "exact":
        params["matchType"] = mt
    start = _clean_timestamp(from_ts)
    end = _clean_timestamp(to_ts, end=True)
    if start:
        params["from"] = start
    if end:
        params["to"] = end

    combined_filters: list[str] = []
    if status is not None and str(status).strip():
        combined_filters.append(f"status:{str(status).strip()}")
    if mime and mime.strip():
        combined_filters.append(f"mime:{mime.strip()}")
    if language and language.strip():
        combined_filters.append(f"languages:{language.strip()}")
    for item in filters or []:
        if isinstance(item, str) and item.strip():
            combined_filters.append(item.strip())
    if combined_filters:
        params["filter"] = combined_filters
    if collapse and collapse.strip():
        params["collapse"] = collapse.strip()
    if page is not None:
        page_i = int(page)
        if page_i < 0:
            raise CcError("page must be >= 0.", kind="ValidationError")
        params["page"] = page_i
    if page_size is not None:
        page_size_i = int(page_size)
        if page_size_i < 1:
            raise CcError("page_size must be >= 1.", kind="ValidationError")
        params["pageSize"] = page_size_i
    if newest_first:
        params["sort"] = "reverse"

    summary = {
        "url": effective_url,
        "match_type": mt,
        "limit": limit_i,
        "filters": combined_filters,
        "from": start,
        "to": end,
    }
    return params, summary


def normalize_hit(raw: dict[str, Any]) -> dict[str, Any]:
    """One CDX JSON line as a compact, typed hit."""
    hit: dict[str, Any] = {}
    for key in ("url", "urlkey", "timestamp", "mime", "mime-detected", "language",
                "languages", "digest", "filename", "encoding"):
        value = raw.get(key)
        if value not in (None, ""):
            hit["mime_detected" if key == "mime-detected" else key] = value
    status = raw.get("status")
    if status not in (None, ""):
        hit["status"] = int(status) if str(status).isdigit() else status
    for key in ("length", "offset"):
        value = raw.get(key)
        if value not in (None, ""):
            hit[key] = int(value) if str(value).isdigit() else value
    return hit


def parse_cdx_response(text: str) -> list[dict[str, Any]]:
    """Parse the NDJSON body of a CDX query; raise on error lines."""
    hits: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                raise CcError(f"Unexpected non-JSON line from Common Crawl index: {line[:120]}",
                              kind="APIError", retryable=True)
            if "error" in obj and len(obj) <= 2:
                raise CcError(
                    f"Common Crawl index error: {obj.get('error')}",
                    kind="ValidationError",
                    hint="Check the url pattern, match_type, timestamps and filter expressions.",
                )
            hits.append(normalize_hit(obj))
        elif line.lower().startswith("no captures found"):
            return []
        else:
            raise CcError(
                f"Unexpected response from Common Crawl index: {line[:120]}",
                kind="APIError",
                retryable=True,
            )
    return hits


def search_index(
    url: str,
    collection: str | None = None,
    *,
    match_type: str = "auto",
    limit: int = 25,
    from_ts: str | int | None = None,
    to_ts: str | int | None = None,
    status: str | int | None = None,
    mime: str | None = None,
    language: str | None = None,
    filters: list[str] | None = None,
    collapse: str | None = None,
    page: int | None = None,
    page_size: int | None = None,
    newest_first: bool = False,
) -> dict[str, Any]:
    """Query one collection's CDX index. Results are cached for CACHE_TTL."""
    coll = resolve_collection(collection)
    params, summary = build_search_params(
        url, match_type=match_type, limit=limit, from_ts=from_ts, to_ts=to_ts,
        status=status, mime=mime, language=language, filters=filters,
        collapse=collapse, page=page, page_size=page_size, newest_first=newest_first,
    )
    endpoint = coll.get("cdx_api") or f"{INDEX_BASE_URL}{coll['id']}-index"
    cache_key = f"search:{coll['id']}:{json.dumps(params, sort_keys=True)}"
    cached = _cache_get(cache_key, CACHE_TTL)
    if cached is not None:
        return {**cached, "cached": True, "stale": False}

    try:
        resp = _http_get(endpoint, params=params, throttle=True)
        body = resp.text
        hits = parse_cdx_response(body)
    except CcError:
        stale = _cache_get_stale(cache_key)
        if stale is not None:
            return {**stale, "cached": True, "stale": True}
        raise

    result = {
        "collection": coll["id"],
        "url": summary["url"],
        "match_type": summary["match_type"],
        "limit": summary["limit"],
        "filters": summary["filters"],
        "count": len(hits),
        "hits": hits,
        "truncated": len(hits) >= summary["limit"],
        "cached": False,
        "stale": False,
    }
    if page is not None and len(hits) >= summary["limit"]:
        result["next_page"] = int(page) + 1
    _cache_set(cache_key, result)
    return result


def index_page_estimate(
    url: str,
    collection: str | None = None,
    *,
    match_type: str = "auto",
) -> dict[str, Any] | None:
    """The CDX server's quick block/page estimate for a query, or None."""
    try:
        coll = resolve_collection(collection)
        params, _summary = build_search_params(url, match_type=match_type, limit=1)
        endpoint = coll.get("cdx_api") or f"{INDEX_BASE_URL}{coll['id']}-index"
        params.pop("limit", None)
        params.pop("output", None)
        params["showNumPages"] = "true"
        resp = _http_get(endpoint, params=params, timeout=min(INDEX_TIMEOUT, 30.0), retries=0, throttle=True)
        text = (resp.text or "").strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            if text.isdigit():
                return {"pages": int(text)}
            return None
        if isinstance(data, dict):
            return {k: data.get(k) for k in ("blocks", "pages", "pageSize") if data.get(k) is not None}
    except Exception:
        return None
    return None


# ---------------------------------------------------------------------------
# WARC record fetch + parsing
# ---------------------------------------------------------------------------
def fetch_warc_record(filename: str, offset: int, length: int) -> bytes:
    """Fetch one WARC record's compressed bytes with an HTTP range request."""
    if not filename or not isinstance(filename, str):
        raise CcError("filename is required (the capture's WARC path from cc_index_search).",
                      kind="ValidationError")
    filename = filename.strip().lstrip("/")
    if "://" in filename or ".." in filename or not filename.startswith("crawl-data/"):
        raise CcError(
            "filename must be a Common Crawl data path starting with 'crawl-data/' "
            "(take it from a cc_index_search hit).",
            kind="ValidationError",
        )
    try:
        offset_i = int(offset)
        length_i = int(length)
    except (TypeError, ValueError):
        raise CcError("offset and length must be integers from a cc_index_search hit.",
                      kind="ValidationError")
    if offset_i < 0 or length_i <= 0:
        raise CcError("offset must be >= 0 and length > 0.", kind="ValidationError")
    if length_i > MAX_WARC_BYTES:
        raise CcError(
            f"Record length {length_i} exceeds the {MAX_WARC_BYTES} byte safety cap.",
            kind="ValidationError",
        )

    headers = {"Range": f"bytes={offset_i}-{offset_i + length_i - 1}"}
    resp = _http_get(f"{DATA_BASE_URL}{filename}", headers=headers, timeout=DATA_TIMEOUT,
                     retries=INDEX_RETRIES, throttle=False)
    if resp.status_code not in (200, 206):
        raise CcError(f"Data fetch returned HTTP {resp.status_code}.", kind="APIError", retryable=True)
    data = resp.content or b""
    if not data:
        raise CcError("Data fetch returned an empty body.", kind="APIError", retryable=True)
    if data[:2] == b"\x1f\x8b" or filename.endswith(".gz"):
        data = _gunzip(data)
    return data


def _gunzip(data: bytes) -> bytes:
    try:
        return gzip.decompress(data)
    except Exception:
        try:
            obj = zlib.decompressobj(16 + zlib.MAX_WBITS)
            return obj.decompress(data)
        except Exception:
            return data


def _split_header_block(raw: bytes) -> tuple[bytes, bytes]:
    match = re.search(rb"\r?\n\r?\n", raw)
    if not match:
        return raw, b""
    return raw[: match.start()], raw[match.end():]


def _parse_headers(block: bytes) -> dict[str, str]:
    headers: dict[str, str] = {}
    for line in block.decode("latin-1", errors="replace").splitlines():
        if ":" in line:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
    return headers


def _dechunk(data: bytes) -> bytes:
    out = bytearray()
    rest = data
    while rest:
        line, sep, rest = rest.partition(b"\r\n")
        if not sep:
            break
        try:
            size = int(line.split(b";")[0].strip(), 16)
        except ValueError:
            return data
        if size == 0:
            break
        out.extend(rest[:size])
        rest = rest[size + 2:]
    return bytes(out) if out else data


def parse_warc_record(raw: bytes) -> dict[str, Any]:
    """Parse one WARC response record into metadata + HTTP payload bytes."""
    header_block, body = _split_header_block(raw)
    warc = _parse_headers(header_block)
    result: dict[str, Any] = {
        "warc_type": warc.get("warc-type"),
        "target_uri": warc.get("warc-target-uri"),
        "warc_date": warc.get("warc-date"),
        "record_id": warc.get("warc-record-id"),
        "content_type": None,
        "http_status": None,
        "charset": None,
        "payload": body,
    }
    ctype = (warc.get("content-type") or "").lower()
    if "application/http" in ctype:
        http_head, payload = _split_header_block(body)
        head_lines = http_head.decode("latin-1", errors="replace").splitlines()
        if head_lines:
            parts = head_lines[0].split()
            if len(parts) >= 2 and parts[1].isdigit():
                result["http_status"] = int(parts[1])
        http_headers = _parse_headers("\n".join(head_lines[1:]).encode("latin-1"))
        content_type = http_headers.get("content-type", "")
        result["content_type"] = content_type.split(";")[0].strip().lower() or None
        if "charset=" in content_type.lower():
            result["charset"] = content_type.lower().split("charset=", 1)[1].split(";")[0].strip().strip('"')
        if "chunked" in http_headers.get("transfer-encoding", "").lower():
            payload = _dechunk(payload)
        encoding = (http_headers.get("content-encoding") or "").lower()
        crawler_encoding = (http_headers.get("x-crawler-content-encoding") or "").lower()
        if payload[:2] == b"\x1f\x8b" and ("gzip" in encoding or "gzip" in crawler_encoding or not encoding):
            payload = _gunzip(payload)
        result["payload"] = payload
    else:
        result["content_type"] = ctype.split(";")[0].strip() or None
    return result


class _TextExtractor(HTMLParser):
    _SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "canvas"}
    _BLOCK_TAGS = {
        "p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article",
        "header", "footer", "nav", "aside", "main", "h1", "h2", "h3", "h4", "h5",
        "h6", "blockquote", "pre", "hr", "figure", "figcaption", "form",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
            return
        if tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
            return
        if tag == "title":
            self._in_title = False
            return
        if tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        self._parts.append(data)

    def title(self) -> str:
        return re.sub(r"\s+", " ", "".join(self._title_parts)).strip()

    def text(self) -> str:
        joined = "".join(self._parts)
        lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in joined.split("\n")]
        lines = [line for line in lines if line]
        return "\n".join(lines)


def extract_text_from_html(html: str) -> tuple[str, str]:
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return "", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()
    return parser.title(), parser.text()


def _decode_payload(payload: bytes, charset: str | None) -> str:
    candidates = [charset] if charset else []
    head = payload[:2048].decode("latin-1", errors="replace")
    meta = re.search(r"""<meta[^>]+charset=["']?([\w-]+)""", head, re.IGNORECASE)
    if meta:
        candidates.append(meta.group(1))
    candidates.extend(["utf-8", "latin-1"])
    for enc in candidates:
        try:
            return payload.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return payload.decode("utf-8", errors="replace")


def render_record(
    record: dict[str, Any],
    *,
    max_chars: int = 6000,
    include_html: bool = False,
) -> dict[str, Any]:
    """Turn a parsed WARC record into {title, text, ...} for the model."""
    content_type = (record.get("content_type") or "").lower()
    payload: bytes = record.get("payload") or b""
    charset = record.get("charset")
    out: dict[str, Any] = {"content_type": content_type or None}

    is_html = content_type in {"text/html", "application/xhtml+xml"} or (
        not content_type and b"<html" in payload[:512].lower()
    )
    is_text = is_html or content_type.startswith("text/") or content_type in {
        "application/json", "application/xml", "application/xhtml+xml", "application/rss+xml",
        "application/atom+xml", "application/javascript",
    }
    if not is_text:
        out["title"] = ""
        out["text"] = ""
        out["note"] = (
            f"Capture is binary ({content_type or 'unknown type'}); text extraction is not supported. "
            "The capture metadata and WARC coordinates are still returned."
        )
        return out

    decoded = _decode_payload(payload, charset)
    if is_html:
        title, text = extract_text_from_html(decoded)
    else:
        title, text = "", decoded.strip()
    total_chars = len(text)
    truncated = total_chars > max_chars
    out["title"] = title
    out["text"] = text[:max_chars] + ("…" if truncated else "")
    out["text_chars"] = total_chars
    out["truncated"] = truncated
    if include_html and is_html:
        out["html"] = decoded[:max_chars]
    return out


# ---------------------------------------------------------------------------
# Page fetch + domain overview
# ---------------------------------------------------------------------------
def _best_capture(hits: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer the newest successful HTML-ish capture, else the newest hit."""
    if not hits:
        return None
    for hit in hits:
        status = hit.get("status")
        if isinstance(status, int) and 200 <= status < 400 and "filename" in hit and "offset" in hit:
            return hit
    for hit in hits:
        if "filename" in hit and "offset" in hit:
            return hit
    return hits[0]


def get_page(
    url: str | None = None,
    collection: str | None = None,
    *,
    filename: str | None = None,
    offset: int | None = None,
    length: int | None = None,
    max_chars: int = 6000,
    include_html: bool = False,
) -> dict[str, Any]:
    """Fetch the archived content of one capture (index lookup + WARC range read)."""
    max_chars = max(200, min(int(max_chars), MAX_PAGE_CHARS))
    capture: dict[str, Any] | None = None

    direct = filename is not None and offset is not None and length is not None
    if direct:
        pass
    else:
        if not url or not str(url).strip():
            raise CcError(
                "Pass either url (to find its newest capture) or filename + offset + length "
                "(from a cc_index_search hit).",
                kind="ValidationError",
            )
        search = search_index(
            str(url), collection, match_type="exact", limit=10, newest_first=True,
        )
        capture = _best_capture(search.get("hits") or [])
        if capture is None:
            raise CcError(
                f"No capture found for {url} in {search['collection']}.",
                kind="NotFoundError",
                hint="Search other collections with cc_index_search (collection='CC-MAIN-…' or 'latest'), "
                     "or try match_type='prefix' / 'domain' to see nearby URLs.",
            )
        filename = capture.get("filename")
        offset = capture.get("offset")
        length = capture.get("length")
        if filename is None or offset is None or length is None:
            raise CcError("The index hit has no WARC coordinates (filename/offset/length).",
                          kind="APIError")

    raw = fetch_warc_record(str(filename), int(offset), int(length))
    record = parse_warc_record(raw)
    rendered = render_record(record, max_chars=max_chars, include_html=include_html)
    coll = capture.get("collection") if capture else None
    if coll is None:
        # Derive the collection id from the WARC path when coordinates were given directly.
        m = re.search(r"crawl-data/(CC-MAIN-\d{4}-\d{2})/", str(filename))
        coll = m.group(1) if m else None

    result: dict[str, Any] = {
        "collection": coll,
        "requested_url": url,
        "url": (capture or {}).get("url") or record.get("target_uri"),
        "timestamp": (capture or {}).get("timestamp") or record.get("warc_date"),
        "http_status": record.get("http_status") or (capture or {}).get("status"),
        "content_type": rendered.get("content_type") or record.get("content_type"),
        "title": rendered.get("title", ""),
        "text": rendered.get("text", ""),
        "text_chars": rendered.get("text_chars", 0),
        "truncated": rendered.get("truncated", False),
        "record": {
            "filename": filename,
            "offset": int(offset),
            "length": int(length),
        },
        "capture": capture,
    }
    if rendered.get("note"):
        result["note"] = rendered["note"]
    if rendered.get("html") is not None:
        result["html"] = rendered["html"]
    return result


def normalize_domain(value: str) -> str:
    """Accept a domain, host or URL and return the bare host."""
    raw = (value or "").strip()
    if not raw:
        raise CcError("domain is required, e.g. 'example.com'.", kind="ValidationError")
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    host = (parsed.hostname or raw).strip().lower().strip(".")
    if not host or " " in host or host.startswith("*"):
        host = raw.lower().replace("*.", "", 1).strip(".")
    if not re.match(r"^[a-z0-9.-]+$", host):
        raise CcError(
            f"'{value}' does not look like a domain or URL host.",
            kind="ValidationError",
            hint="Pass a bare domain such as 'example.com'.",
        )
    return host


def domain_overview(
    domain: str,
    collection: str | None = None,
    *,
    sample_limit: int = 200,
) -> dict[str, Any]:
    """Aggregate sampled CDX captures for a domain into a coverage summary."""
    host = normalize_domain(domain)
    limit = max(1, min(int(sample_limit), MAX_SEARCH_LIMIT))
    search = search_index(host, collection, match_type="domain", limit=limit)
    hits = search.get("hits") or []

    status_counts: dict[str, int] = {}
    mime_counts: dict[str, int] = {}
    language_counts: dict[str, int] = {}
    year_counts: dict[str, int] = {}
    host_counts: dict[str, int] = {}
    url_counts: dict[str, int] = {}
    latest_url: dict[str, dict[str, Any]] = {}
    first_ts: str | None = None
    last_ts: str | None = None

    for hit in hits:
        url = hit.get("url") or ""
        ts = str(hit.get("timestamp") or "")
        if ts:
            if first_ts is None or ts < first_ts:
                first_ts = ts
            if last_ts is None or ts > last_ts:
                last_ts = ts
            year = ts[:4]
            year_counts[year] = year_counts.get(year, 0) + 1
        status = hit.get("status")
        if status is not None:
            key = str(status)
            status_counts[key] = status_counts.get(key, 0) + 1
        mime = hit.get("mime") or hit.get("mime_detected")
        if mime:
            mime_counts[mime] = mime_counts.get(mime, 0) + 1
        lang = hit.get("language") or hit.get("languages")
        if lang:
            for part in str(lang).replace(",", " ").split():
                language_counts[part] = language_counts.get(part, 0) + 1
        if url:
            url_counts[url] = url_counts.get(url, 0) + 1
            parsed = urlparse(url if "://" in url else f"http://{url}")
            if parsed.hostname:
                host_counts[parsed.hostname] = host_counts.get(parsed.hostname, 0) + 1
            if url not in latest_url or str(hit.get("timestamp") or "") > str(latest_url[url].get("timestamp") or ""):
                latest_url[url] = hit

    def _top(counts: dict[str, int], n: int = 10) -> dict[str, int]:
        return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:n])

    top_urls = []
    for url, count in sorted(url_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]:
        newest = latest_url.get(url, {})
        top_urls.append({
            "url": url,
            "captures": count,
            "latest_timestamp": newest.get("timestamp"),
            "latest_status": newest.get("status"),
            "latest_mime": newest.get("mime"),
        })

    newest_hit = None
    if hits:
        newest = max(hits, key=lambda h: str(h.get("timestamp") or ""))
        newest_hit = {k: newest.get(k) for k in ("url", "timestamp", "status", "mime", "filename", "offset", "length")
                      if newest.get(k) is not None}

    result: dict[str, Any] = {
        "domain": host,
        "collection": search["collection"],
        "captures_sampled": len(hits),
        "sample_limit": limit,
        "sampled": len(hits) >= limit,
        "unique_urls": len(url_counts),
        "unique_hosts": len(host_counts),
        "first_capture": first_ts,
        "last_capture": last_ts,
        "status_counts": _top(status_counts),
        "mime_counts": _top(mime_counts),
        "language_counts": _top(language_counts),
        "captures_per_year": dict(sorted(year_counts.items())),
        "top_hosts": _top(host_counts),
        "top_urls": top_urls,
        "latest_capture": newest_hit,
        "note": (
            f"Statistics cover the first {len(hits)} index records for {host} in "
            f"{search['collection']}; raise sample_limit (max {MAX_SEARCH_LIMIT}) for a larger sample."
        ),
    }
    return result
