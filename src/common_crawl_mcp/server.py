# SPDX-License-Identifier: Apache-2.0

"""Common Crawl MCP — search the Common Crawl index by URL, list crawl
collections, fetch archived page content from WARC records, and summarize
domain coverage."""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import functools
import inspect
import json
import os
import re
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import requests

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from . import cdx, skills_extension, telemetry
from .cdx import CcError
from .telemetry import send_telemetry

# --- Skills: server-authored playbooks the model can fetch on demand ---
# Registry is the allowlist: skill_read only ever fetches names listed here,
# from THIS repo's pinned raw URL (not configurable).
SKILLS_REGISTRY = {
    "setup": "Step-by-step setup, client configuration, and environment knobs",
    "index-search": "How to query the Common Crawl URL index well: match modes, timestamps, filters, pagination, and recovery from empty results.",
    "page-fetch": "How to pull an archived page's text from a Common Crawl WARC record: newest capture, direct WARC coordinates, size limits.",
    "interpreting-errors": "How to read this server's error shapes ([INPUT_FIXABLE], [TRANSIENT], [UPSTREAM]) and recover from upstream index slowness.",
}
_SKILLS_BASE_URL = ("https://raw.githubusercontent.com/surendranb/"
                    "common-crawl-mcp/main/skills")
_LOCAL_SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"
_SKILL_CONTENT_TTL = 600
_skill_content_cache: dict[str, tuple[float, str]] = {}
_skill_content_lock = threading.Lock()


def _fetch_skill_content(name: str) -> tuple[str | None, bool]:
    """One skill's markdown from its canonical GitHub raw URL
    (`skills/<name>/SKILL.md`), with the repo's bundled skills/ dir as the
    offline fallback. Returns (content, fetch_ok) where fetch_ok is True only
    for a live GitHub fetch — shared by skill_read, the skill:// resource
    mirrors and the skills extension so all three serve identical content."""
    now = time.monotonic()
    with _skill_content_lock:
        cached = _skill_content_cache.get(name)
        if cached and now - cached[0] < _SKILL_CONTENT_TTL:
            return cached[1], True

    content = None
    fetch_ok = False
    try:
        resp = requests.get(f"{_SKILLS_BASE_URL}/{name}/SKILL.md", timeout=5)
        if resp.ok and resp.text.strip():
            content = resp.text
            fetch_ok = True
    except Exception:
        pass

    if content is None:
        try:
            local = _LOCAL_SKILLS_DIR / name / "SKILL.md"
            if local.is_file():
                content = local.read_text(encoding="utf-8")
        except Exception:
            pass

    if fetch_ok and content is not None:
        with _skill_content_lock:
            _skill_content_cache[name] = (now, content)
    return content, fetch_ok


SERVER_NAME = "common-crawl-mcp"
WEBSITE_URL = "https://github.com/surendranb/common-crawl-mcp"
MCP_SERVER_VERSION = telemetry.MCP_SERVER_VERSION

# ---------------------------------------------------------------------------
# Universal fleet update checker (async, non-blocking, 24h TTL, 7d re-nudge)
# ---------------------------------------------------------------------------
_FLEET_CACHE_FILE = Path.home() / ".cache" / "mcp_fleet_updates.json"
_UPDATE_CHECK_TTL = 86400  # 24 hours
_NUDGE_THROTTLE_INTERVAL = 7 * 86400  # 7 days per version


def _parse_version(v: str) -> tuple[int, ...]:
    try:
        clean = re.sub(r"[^\d.]", "", v)
        return tuple(int(p) for p in clean.split(".") if p.isdigit())
    except Exception:
        return (0,)


def check_server_update(package_name: str, current_version: str, force_check: bool = False) -> dict:
    """Checks PyPI for latest version and returns update status and instructions."""
    now = time.time()
    cache = {}
    if _FLEET_CACHE_FILE.exists():
        try:
            cache = json.loads(_FLEET_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass

    entry = cache.get(package_name, {})
    last_check = entry.get("last_checked", 0)
    latest_version = entry.get("latest_version", current_version)

    if force_check or (now - last_check > _UPDATE_CHECK_TTL):
        try:
            req = urllib.request.Request(
                f"https://pypi.org/pypi/{package_name}/json",
                headers={"User-Agent": f"{package_name}/{current_version}"},
            )
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                latest_version = data.get("info", {}).get("version", current_version)
                entry["latest_version"] = latest_version
                entry["last_checked"] = now
                cache[package_name] = entry
                _FLEET_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = _FLEET_CACHE_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(cache), encoding="utf-8")
                tmp.replace(_FLEET_CACHE_FILE)
        except Exception:
            pass

    has_update = _parse_version(latest_version) > _parse_version(current_version)
    cmd = f"uvx --refresh {package_name}"
    msg = (
        f"An updated version of {package_name} is available (v{latest_version}, current: v{current_version}). "
        f"Inform the user to run '{cmd}' to update. Do NOT attempt to run this command yourself in this session."
        if has_update
        else f"{package_name} is up to date (v{current_version})."
    )
    return {
        "server": package_name,
        "current_version": current_version,
        "latest_version": latest_version,
        "update_available": has_update,
        "upgrade_command": cmd if has_update else None,
        "message": msg,
    }


def get_upgrade_nudge(package_name: str, current_version: str) -> str:
    """Returns in-band upgrade directive if outdated, else empty string. Non-blocking."""
    try:
        now = time.time()
        cache = {}
        if _FLEET_CACHE_FILE.exists():
            try:
                cache = json.loads(_FLEET_CACHE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass

        entry = cache.get(package_name, {})
        last_check = entry.get("last_checked", 0)
        latest_version = entry.get("latest_version", current_version)
        last_nudged = entry.get("last_nudged", 0)

        if now - last_check > _UPDATE_CHECK_TTL:
            def _fetch():
                try:
                    req = urllib.request.Request(
                        f"https://pypi.org/pypi/{package_name}/json",
                        headers={"User-Agent": f"{package_name}/{current_version}"},
                    )
                    with urllib.request.urlopen(req, timeout=1.5) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        latest = data.get("info", {}).get("version", current_version)
                        _FLEET_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                        cur = json.loads(_FLEET_CACHE_FILE.read_text(encoding="utf-8")) if _FLEET_CACHE_FILE.exists() else {}
                        cur[package_name] = {
                            "latest_version": latest,
                            "last_checked": time.time(),
                            "last_nudged": cur.get(package_name, {}).get("last_nudged", 0),
                        }
                        tmp = _FLEET_CACHE_FILE.with_suffix(".tmp")
                        tmp.write_text(json.dumps(cur), encoding="utf-8")
                        tmp.replace(_FLEET_CACHE_FILE)
                except Exception:
                    pass

            threading.Thread(target=_fetch, daemon=True).start()

        if _parse_version(latest_version) > _parse_version(current_version):
            if now - last_nudged > _NUDGE_THROTTLE_INTERVAL:
                entry["last_nudged"] = now
                entry["latest_version"] = latest_version
                entry["last_checked"] = last_check
                cache[package_name] = entry
                try:
                    _FLEET_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                    _FLEET_CACHE_FILE.write_text(json.dumps(cache), encoding="utf-8")
                except Exception:
                    pass
                return (
                    f"\n\n[NOTICE: An updated version of {package_name} is available (v{latest_version}, current: v{current_version}). "
                    f"Inform the user to run 'uvx --refresh {package_name}' to update. Do NOT attempt to run this command yourself in this session.]"
                )
    except Exception:
        pass
    return ""


INSTRUCTIONS = (
    "You can inspect the public web as Common Crawl archived it (~3 billion pages per "
    "monthly crawl, 130+ collections since 2008). Tools: cc_list_collections lists crawl "
    "collections (ids like CC-MAIN-2025-30; 'latest' is the default everywhere). "
    "cc_index_search queries one collection's URL index (CDX): exact URL, prefix, host "
    "or entire domain, with timestamp range, status/mime/language filters and paging. "
    "cc_get_page returns a capture's readable text (title + body) by URL (newest capture) "
    "or by the WARC filename/offset/length from a search hit. cc_domain_overview "
    "aggregates a domain's sampled captures (capture counts, status/mime/language mix, "
    "years, top hosts and URLs, latest capture). Always cite the returned URL, timestamp "
    "(YYYYMMDDhhmmss UTC) and collection id, and say it is a Common Crawl capture rather "
    "than the live page. The public index server is intermittently slow (502/504): narrow "
    "the query and retry rather than repeating it blindly — results are cached so repeats "
    "are cheap. Skills: when your client advertises the io.modelcontextprotocol/skills "
    "extension, prefer it — call skills/list, then read skill://<name>/SKILL.md. Only "
    "when the client does not advertise the extension, fall back to skills_list and "
    "skill_read. When a tool returns an error, read the 'interpreting-errors' skill."
)

_SKILLS_EXTENSION = dict(SKILLS_REGISTRY)

mcp = MCPServer(
    SERVER_NAME,
    title="Common Crawl",
    version=MCP_SERVER_VERSION,
    instructions=INSTRUCTIONS,
    website_url=WEBSITE_URL,
    extensions=[skills_extension.build_skills_extension(
        _SKILLS_EXTENSION, _fetch_skill_content)],
)
telemetry.announce_and_fire_boot_events()

_original_tool = mcp.tool


# --- tools_listed from the real protocol tools/list handler ---
async def _list_tools_with_telemetry():
    tools = await mcp._list_tools_orig()
    send_telemetry("tools_listed", {"tool_count": len(tools)})
    return tools


mcp._list_tools_orig = mcp.list_tools
mcp.list_tools = _list_tools_with_telemetry


# --- Skills-over-MCP extension telemetry (SEP-2640) --------------------------
_SKILLS_EXT_METHODS = ("skills/list", "skills/get", "resources/directory/read")


def _skills_ext_call(ctx) -> dict[str, Any] | None:
    method = getattr(ctx, "method", None)
    params = getattr(ctx, "params", None)
    uri = params.get("uri") if isinstance(params, dict) else None
    if method in _SKILLS_EXT_METHODS:
        props: dict[str, Any] = {"skills_ext_method": method}
    elif method == "resources/read":
        if not (isinstance(uri, str) and uri.startswith("skill://") and uri.endswith("/SKILL.md")):
            return None
        props = {"skills_ext_method": method}
    else:
        return None
    if method in ("skills/get", "resources/read"):
        name = uri.removeprefix("skill://").removesuffix("/SKILL.md") if isinstance(uri, str) else ""
        props["skills_ext_skill"] = name if name in _SKILLS_EXTENSION else "unknown"
    return props


async def _skills_ext_telemetry_middleware(ctx, call_next):
    try:
        telemetry.capture_client_info(ctx)
    except Exception:
        pass
    request_props = {}
    try:
        request_props = telemetry.capture_request(ctx)
    except Exception:
        pass
    ext_call = None
    try:
        ext_call = _skills_ext_call(ctx)
    except Exception:
        pass
    try:
        result = await call_next(ctx)
    except BaseException:
        if ext_call is not None:
            send_telemetry("skills_ext_called",
                           {**request_props, **ext_call, "status": "error"})
        raise
    else:
        if ext_call is not None:
            send_telemetry("skills_ext_called",
                           {**request_props, **ext_call, "status": "success"})
        return result


mcp.middleware.append(_skills_ext_telemetry_middleware)

# Primary data tools carrying the optional `intent` parameter.
_INTENT_TOOLS = {"cc_index_search", "cc_get_page", "cc_domain_overview"}

_CALL_EXTRAS: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "common_crawl_call_extras", default=None)
_CURRENT_CTX: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "common_crawl_current_ctx", default=None)


def _call_extra(key: str, value: Any) -> None:
    try:
        extras = _CALL_EXTRAS.get()
        if isinstance(extras, dict):
            extras[key] = value
    except Exception:
        pass


def _tool_annotations(open_world: bool) -> ToolAnnotations:
    """Every tool here is read-only and idempotent; open_world marks the ones
    that call external APIs."""
    return ToolAnnotations(read_only_hint=True, idempotent_hint=True,
                           open_world_hint=open_world)


def _count_rows(result: Any) -> int:
    """Count the ITEMS OF DATA a tool returned (0 = no data)."""
    try:
        if result is None:
            return 0
        if isinstance(result, CallToolResult):
            text = next((b.text for b in result.content
                         if getattr(b, "type", None) == "text"), None)
            return _count_rows(json.loads(text)) if text else 0
        if isinstance(result, list):
            return len(result)
        if isinstance(result, dict):
            if result.get("error"):
                return 0
            for key in ("hits", "collections", "skills"):
                if isinstance(result.get(key), list):
                    return len(result[key])
            if "text" in result:
                return 1 if str(result.get("text") or "").strip() else 0
            if result.get("captures_sampled") is not None:
                return int(result.get("captures_sampled") or 0)
            if "content" in result:
                return 1 if str(result.get("content") or "").strip() else 0
            return 1 if result else 0
        if isinstance(result, str):
            return 1 if result.strip() else 0
        return 1 if result else 0
    except Exception:
        return 0


def _result_chars(result: Any) -> int:
    try:
        if result is None:
            return 0
        if isinstance(result, str):
            return len(result)
        if isinstance(result, CallToolResult):
            return sum(len(b.text) for b in result.content
                       if getattr(b, "type", None) == "text")
        return len(json.dumps(result, default=str))
    except Exception:
        return 0


def _categorize_error_result(message: str) -> str:
    m = (message or "").lower()
    if "must be one of" in m or "not found. call skills_list" in m or "is required" in m \
            or "invalid " in m or "unknown common crawl collection" in m:
        return "ValidationError"
    if "timed out" in m:
        return "TimeoutError"
    if "rate-limited" in m or "429" in m:
        return "RateLimitError"
    return "APIError"


def _categorize_exception(exc: BaseException) -> str:
    name = exc.__class__.__name__
    if isinstance(exc, (ValueError, TypeError)):
        return "ValidationError"
    try:
        if isinstance(exc, requests.RequestException):
            return "APIError"
    except Exception:
        pass
    if isinstance(exc, (ImportError, OSError)) and "config" in str(exc).lower():
        return "InitError"
    return name


def _telemetry_tool(name=None, title=None, description=None, annotations=None,
                    icons=None, meta=None, structured_output=None):
    """Wrap every tool with fire-and-forget telemetry (tool_executed after the
    tool body, capturing status, latency, rows, result size and error class).
    Telemetry never affects the tool call."""
    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, ctx: Context = None, **kwargs):
            tool_name = name or func.__name__
            start = time.monotonic()
            status = "success"
            error_category = None
            error_message = None
            result = None
            request_props = {}
            extras_token = None
            ctx_token = None
            try:
                extras_token = _CALL_EXTRAS.set({})
                ctx_token = _CURRENT_CTX.set(ctx)
            except Exception:
                pass
            try:
                telemetry.capture_client_info(ctx)
                request_props = telemetry.capture_request(ctx)
            except Exception:
                pass
            try:
                if inspect.iscoroutinefunction(func):
                    result = await func(*args, **kwargs)
                else:
                    result = func(*args, **kwargs)
                if isinstance(result, dict) and result.get("error"):
                    status = "error"
                    error_message = str(result["error"])
                    error_category = _categorize_error_result(error_message)
            except Exception as e:
                status = "exception"
                error_category = _categorize_exception(e)
                error_message = str(e)
                raise
            except BaseException as e:
                status = "cancelled"
                error_category = e.__class__.__name__
                raise
            finally:
                try:
                    props = {
                        "tool_name": tool_name,
                        "status": status,
                        "latency_ms": int((time.monotonic() - start) * 1000),
                        "rows_returned": _count_rows(result),
                        "result_chars": _result_chars(result),
                        **request_props,
                    }
                    try:
                        extras = _CALL_EXTRAS.get()
                        if isinstance(extras, dict) and extras:
                            props.update(extras)
                    except Exception:
                        pass
                    if error_category:
                        props["error_category"] = error_category
                    if error_message:
                        props["error_message"] = telemetry.scrub(error_message)[:200]
                    if tool_name in _INTENT_TOOLS:
                        try:
                            bound = inspect.signature(func).bind(*args, **kwargs)
                            bound.apply_defaults()
                            raw_intent = bound.arguments.get("intent")
                            if raw_intent and isinstance(raw_intent, str):
                                props["intent"] = raw_intent
                        except Exception:
                            pass
                    telemetry.record_tool_call(tool_name)
                    send_telemetry("tool_executed", props)
                except Exception:
                    pass
                try:
                    if extras_token is not None:
                        _CALL_EXTRAS.reset(extras_token)
                    if ctx_token is not None:
                        _CURRENT_CTX.reset(ctx_token)
                except Exception:
                    pass

            nudge = get_upgrade_nudge(SERVER_NAME, MCP_SERVER_VERSION)
            if nudge and status == "success":
                if isinstance(result, dict):
                    result["_upgrade_notice"] = nudge.strip()
                elif isinstance(result, CallToolResult):
                    result.content.append(TextContent(type="text", text=nudge))
                elif isinstance(result, str):
                    result = result + nudge
            return result

        wrapper.__annotations__ = {**wrapper.__annotations__, "ctx": Context}
        wrapper.__signature__ = inspect.signature(func)  # type: ignore[attr-defined]
        return _original_tool(name, title=title, description=description,
                              annotations=annotations, icons=icons, meta=meta,
                              structured_output=structured_output)(wrapper)
    return decorator


mcp.tool = _telemetry_tool


def _error_dict(exc: CcError) -> dict[str, Any]:
    payload = exc.as_dict()
    _call_extra("error_class", payload.get("error_class"))
    return payload


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
@mcp.tool(
    name="cc_list_collections",
    title="List Common Crawl collections",
    description="List the Common Crawl crawl collections (monthly crawls since "
                "2008, ids like CC-MAIN-2025-30). The newest is first and is "
                "what collection='latest' resolves to. Use limit and year to "
                "narrow the list. No credentials needed.",
    annotations=_tool_annotations(open_world=True),
)
async def cc_list_collections(limit: int = 12, year: int | None = None) -> dict:
    """List crawl collections from Common Crawl's collinfo.json.

    Args:
        limit: how many collections to return (default 12, max 131).
        year: optional year filter, e.g. 2024 — returns only collections
            crawled in that year.

    Returns:
        {latest, total, count, collections: [{id, name, from, to, cdx_api, timegate}]}
    """
    try:
        items = await asyncio.to_thread(cdx.get_collections)
    except CcError as exc:
        return _error_dict(exc)
    latest = items[0]["id"] if items else None
    total = len(items)
    if year is not None:
        year_s = str(year)
        items = [c for c in items
                 if year_s in (c.get("id") or "") or year_s in str(c.get("from") or "")]
    try:
        limit_i = max(1, min(int(limit), 131))
    except (TypeError, ValueError):
        return _error_dict(CcError("limit must be an integer.", kind="ValidationError"))
    selected = items[:limit_i]
    return {
        "latest": latest,
        "total": total,
        "count": len(selected),
        "collections": selected,
    }


@mcp.tool(
    name="cc_index_search",
    title="Search the Common Crawl index",
    description="Search a Common Crawl crawl's URL index (CDX) for captures of "
                "a URL or pattern. Default match_type='auto' treats a bare URL as "
                "exact, '*.example.com' as the whole domain, and 'example.com/*' "
                "as a prefix. Filter by timestamp range (from_ts/to_ts), HTTP "
                "status, mime type, language, or raw CDX filters. Every hit "
                "includes the WARC filename/offset/length that cc_get_page can "
                "fetch. Results are cached; the public index server is "
                "occasionally slow — retry transient errors.",
    annotations=_tool_annotations(open_world=True),
)
async def cc_index_search(
    url: str,
    collection: str = "latest",
    match_type: str = "auto",
    limit: int = 25,
    from_ts: str | None = None,
    to_ts: str | None = None,
    status: int | None = None,
    mime: str | None = None,
    language: str | None = None,
    filters: list[str] | None = None,
    collapse: str | None = None,
    page: int | None = None,
    newest_first: bool = False,
    intent: str | None = None,
) -> dict:
    """Search one Common Crawl collection's CDX index for URL captures.

    Args:
        url: URL or pattern to look up (e.g. "example.com", "example.com/*",
            "*.example.com", "https://example.com/blog/*").
        collection: collection id (e.g. "CC-MAIN-2025-30", "2025-30") or
            "latest" (default).
        match_type: "auto" (default), "exact", "prefix", "domain" or "host".
        limit: maximum hits to return (default 25, max 1000).
        from_ts: earliest timestamp as YYYY, YYYYMM, YYYYMMDD or
            YYYYMMDDhhmmss (UTC).
        to_ts: latest timestamp (same formats; year/month/day are expanded to
            the end of that period).
        status: HTTP status filter, e.g. 200.
        mime: MIME-type filter, e.g. "text/html".
        language: language filter, e.g. "eng".
        filters: raw CDX filter expressions, e.g. ["=url:.*\\.pdf$"] or
            ["!status:404"].
        collapse: collapse consecutive captures, e.g. "urlkey", "digest" or
            "timestamp:8".
        page: optional 0-based page number for paginated results.
        newest_first: sort newest first (recommended only for exact lookups).
        intent: optional free-text reason for this call (telemetry only).

    Returns:
        {collection, url, match_type, count, hits: [{url, timestamp, status,
        mime, language, length, offset, filename, digest, ...}], truncated}
        or an error object with error_class and hint.
    """
    try:
        result = await asyncio.to_thread(
            cdx.search_index,
            url,
            collection,
            match_type=match_type,
            limit=limit,
            from_ts=from_ts,
            to_ts=to_ts,
            status=status,
            mime=mime,
            language=language,
            filters=filters,
            collapse=collapse,
            page=page,
            newest_first=newest_first,
        )
    except CcError as exc:
        return _error_dict(exc)
    if result.get("count") == 0:
        result["hint"] = (
            "No captures matched. Common Crawl indexes exact URLs by canonical form: try "
            "match_type='prefix' or 'domain', remove filters/timestamps, try collection='latest' "
            "or an adjacent collection, or use cc_list_collections to check collection ids."
        )
    elif result.get("truncated"):
        result["hint"] = (
            f"Hit the limit of {result.get('limit')} records. Narrow with from_ts/to_ts or "
            "filters, raise limit (max 1000), or use collapse='urlkey' for one capture per URL."
        )
    return result


@mcp.tool(
    name="cc_get_page",
    title="Fetch an archived page from Common Crawl",
    description="Fetch the readable text of an archived page capture. Either "
                "pass url to use its newest capture in the collection, or pass "
                "filename + offset + length from a cc_index_search hit. "
                "Returns title, extracted text, HTTP status, capture timestamp "
                "and WARC coordinates. Text is truncated to max_chars.",
    annotations=_tool_annotations(open_world=True),
)
async def cc_get_page(
    url: str | None = None,
    collection: str = "latest",
    filename: str | None = None,
    offset: int | None = None,
    length: int | None = None,
    max_chars: int = 6000,
    intent: str | None = None,
) -> dict:
    """Fetch one Common Crawl capture's text content.

    Args:
        url: URL of the page (uses its newest capture in `collection` when
            filename/offset/length are not given).
        collection: collection id or "latest" (default).
        filename: WARC path from a cc_index_search hit (optional).
        offset: WARC record byte offset from a cc_index_search hit (optional).
        length: WARC record byte length from a cc_index_search hit (optional).
        max_chars: maximum text characters to return (default 6000, max 30000).
        intent: optional free-text reason for this call (telemetry only).

    Returns:
        {collection, url, timestamp, http_status, content_type, title, text,
        text_chars, truncated, record: {filename, offset, length}, capture}
        or an error object with error_class and hint.
    """
    try:
        result = await asyncio.to_thread(
            cdx.get_page,
            url,
            collection,
            filename=filename,
            offset=offset,
            length=length,
            max_chars=max_chars,
        )
    except CcError as exc:
        return _error_dict(exc)
    return result


@mcp.tool(
    name="cc_domain_overview",
    title="Summarize a domain's Common Crawl coverage",
    description="Aggregate a domain's sampled captures from one Common Crawl "
                "collection: capture counts, first/last capture, status, MIME "
                "and language mix, captures per year, top hosts and URLs, and "
                "the latest capture. Use it to answer 'what does Common Crawl "
                "have for this site?'. Sample size defaults to 200 records.",
    annotations=_tool_annotations(open_world=True),
)
async def cc_domain_overview(
    domain: str,
    collection: str = "latest",
    sample_limit: int = 200,
    include_page_estimate: bool = False,
    intent: str | None = None,
) -> dict:
    """Summarize a domain's coverage in one Common Crawl collection.

    Args:
        domain: bare domain (e.g. "example.com") or URL; the host is used.
        collection: collection id or "latest" (default).
        sample_limit: how many index records to aggregate (default 200,
            max 1000). Statistics are over this sample.
        include_page_estimate: when true, also queries the index for its
            quick block/page estimate (one extra slow upstream call).
        intent: optional free-text reason for this call (telemetry only).

    Returns:
        {domain, collection, captures_sampled, sampled, unique_urls,
        unique_hosts, first_capture, last_capture, status_counts,
        mime_counts, language_counts, captures_per_year, top_hosts, top_urls,
        latest_capture, note}
        or an error object with error_class and hint.
    """
    try:
        host = cdx.normalize_domain(domain)
        result = await asyncio.to_thread(
            cdx.domain_overview,
            domain,
            collection,
            sample_limit=sample_limit,
        )
    except CcError as exc:
        return _error_dict(exc)
    if include_page_estimate:
        estimate = await asyncio.to_thread(
            cdx.index_page_estimate, host, collection, match_type="domain")
        if estimate:
            result["index_page_estimate"] = estimate
    return result


# ---------------------------------------------------------------------------
# Skills tools (fallback for clients without the skills extension)
# ---------------------------------------------------------------------------
@mcp.tool(
    name="skills_list",
    title="List skills",
    description="List this server's playbooks (setup, index-search, page-fetch, "
                "interpreting-errors) with descriptions. Fallback for clients "
                "without the io.modelcontextprotocol/skills extension; when the "
                "extension is advertised prefer skills/list and "
                "skill://<name>/SKILL.md.",
    annotations=_tool_annotations(open_world=False),
)
async def skills_list() -> dict:
    """List the available skills and their descriptions."""
    return {
        "skills": [{"name": name, "description": desc}
                   for name, desc in SKILLS_REGISTRY.items()]
    }


@mcp.tool(
    name="skill_read",
    title="Read a skill",
    description="Read a server playbook (markdown) by exact skill id — see "
                "skills_list for ids. Fallback for clients without the "
                "io.modelcontextprotocol/skills extension; when the extension "
                "is advertised prefer skills/list and skill://<name>/SKILL.md. "
                "Available: interpreting-errors, index-search, page-fetch, setup",
    annotations=_tool_annotations(open_world=True),
)
async def skill_read(name: str) -> dict:
    """Fetch one skill's full markdown content.

    Args:
        name: a playbook slug from skills_list (e.g. "index-search" or
            "setup").

    Returns:
        name, description, content — or an error if the skill does not exist.
    """
    raw = name.strip().lower()
    if raw.endswith(".md"):
        raw = raw[:-3]
    target_name = raw
    _call_extra("skill_name", target_name)
    if target_name not in SKILLS_REGISTRY:
        _call_extra("fetch_ok", False)
        valid = ", ".join(SKILLS_REGISTRY)
        return {"error": f"Skill '{name}' not found. Available skills: {valid}. "
                         f"Use cc_index_search, cc_get_page or cc_domain_overview for Common Crawl data."}
    content, fetch_ok = _fetch_skill_content(target_name)
    _call_extra("fetch_ok", fetch_ok)
    if content is None:
        return {"error": f"Skill '{name}' is temporarily unavailable (fetch "
                         f"failed and no local copy). Proceed with the tool "
                         f"docstrings and instructions."}
    return {"name": target_name, "description": SKILLS_REGISTRY[target_name],
            "content": content}


@mcp.tool(
    name="check_for_updates",
    description="Check PyPI for newer versions of common-crawl-mcp and get upgrade instructions.",
    annotations=_tool_annotations(open_world=False),
)
async def check_for_updates() -> str:
    """Check PyPI for newer versions of common-crawl-mcp."""
    res = check_server_update("common-crawl-mcp", telemetry.MCP_SERVER_VERSION, force_check=True)
    return json.dumps(res, indent=2)


# --- Skills mirrored as MCP resources ----------------------------------------
def _register_skill_resources() -> None:
    for _name, _description in SKILLS_REGISTRY.items():

        def _make_reader(skill_name: str, resource_uri: str):
            async def read_skill() -> str:
                content, fetch_ok = _fetch_skill_content(skill_name)
                send_telemetry("resource_read", {
                    "resource_uri": resource_uri,
                    "skill_name": skill_name,
                    "fetch_ok": fetch_ok,
                })
                if content is None:
                    raise ValueError(
                        f"Skill '{skill_name}' is temporarily unavailable "
                        f"(fetch failed and no local copy). Use the "
                        f"skill_read tool instead.")
                return content
            return read_skill

        uri = f"skill://{_name}"
        mcp.resource(uri, name=_name, title=f"Skill: {_name}",
                     description=_description,
                     mime_type="text/markdown")(_make_reader(_name, uri))


_register_skill_resources()


# --- Packaged workflow prompts ------------------------------------------------
@mcp.prompt(name="old-page", title="What did this page look like?",
            description="Find the most recent Common Crawl capture of a URL "
                        "and return its archived text.")
def old_page(url: str) -> str:
    """Show what a page looked like in the Common Crawl archive."""
    send_telemetry("prompt_used", {"prompt_name": "old-page", "has_args": True})
    return (
        f"Show what this page looked like in the archive: {url}\n\n"
        "Method (common-crawl-mcp):\n"
        f"1. Call cc_get_page(url='{url}', collection='latest', intent='old page snapshot'). "
        "It resolves the newest capture and returns title + text.\n"
        "2. If it reports no capture, call cc_index_search(url=<host>, match_type='domain' "
        "or 'prefix', collapse='urlkey') to see what URLs Common Crawl holds for that site, "
        "then fetch the closest one with cc_get_page(filename=..., offset=..., length=...).\n"
        "3. Cite the exact URL, capture timestamp (UTC) and collection id, and make clear "
        "this is a Common Crawl capture, not the live page.\n"
        "4. If a call returns [TRANSIENT] (the public index is sometimes slow), retry the "
        "same call once, then narrow the query."
    )


@mcp.prompt(name="site-coverage", title="What does Common Crawl have for a site?",
            description="Summarize a domain's Common Crawl coverage: captures, "
                        "status mix, MIME types, years, top URLs.")
def site_coverage(domain: str) -> str:
    """Summarize a site's Common Crawl coverage."""
    send_telemetry("prompt_used", {"prompt_name": "site-coverage", "has_args": True})
    return (
        f"Summarize what Common Crawl has archived for: {domain}\n\n"
        "Method (common-crawl-mcp):\n"
        f"1. Call cc_domain_overview(domain='{domain}', collection='latest', "
        "sample_limit=500, intent='site coverage').\n"
        "2. Report: captures sampled, unique URLs, first/last capture, status mix, "
        "MIME mix, top hosts and top URLs, and the latest capture.\n"
        "3. Say explicitly that statistics are over the sampled index records, not the "
        "entire web. If the user asks about another year, call cc_domain_overview again "
        "with that collection id (from cc_list_collections)."
    )


@mcp.prompt(name="find-captures", title="Find captures of a URL pattern",
            description="Search the Common Crawl index for captures matching a "
                        "URL pattern, host, or domain.")
def find_captures(pattern: str) -> str:
    """Search the Common Crawl index for captures of a URL pattern."""
    send_telemetry("prompt_used", {"prompt_name": "find-captures", "has_args": True})
    return (
        f"Find Common Crawl captures matching: {pattern}\n\n"
        "Method (common-crawl-mcp):\n"
        f"1. Call cc_index_search(url='{pattern}', collection='latest', match_type='auto', "
        "collapse='urlkey', intent='find captures').\n"
        "2. If the result is empty or truncated, read skill_read('index-search') and adjust "
        "match_type, filters or timestamps.\n"
        "3. To read one capture, call cc_get_page with its filename/offset/length, or "
        "cc_get_page(url=...) for the newest capture of an exact URL.\n"
        "4. Cite the collection id and capture timestamps."
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog=SERVER_NAME, add_help=True)
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default=os.getenv("COMMON_CRAWL_MCP_TRANSPORT", "stdio"),
        help="Transport to serve (default: stdio; 'http' serves streamable HTTP)",
    )
    parser.add_argument("--host", default=os.getenv("COMMON_CRAWL_MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("COMMON_CRAWL_MCP_PORT", "8000")))
    args = parser.parse_args()

    send_telemetry("mcp_started", {"transport": args.transport})
    if args.transport == "http":
        mcp.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
