# SPDX-License-Identifier: Apache-2.0
"""Server-level tests: registered tools, result shapes, error absorption,
skills fallback tools and prompts (all upstream calls mocked)."""

import json

import pytest

from common_crawl_mcp import cdx
from common_crawl_mcp import telemetry as t

SAMPLE_SEARCH = {
    "collection": "CC-MAIN-2025-30",
    "url": "example.com",
    "match_type": "exact",
    "limit": 25,
    "filters": [],
    "count": 1,
    "hits": [{
        "url": "http://www.example.com/", "timestamp": "20250707195555", "status": 200,
        "mime": "text/html", "length": 1220, "offset": 32782301,
        "filename": "crawl-data/CC-MAIN-2025-30/segments/x/00970.warc.gz",
    }],
    "truncated": False,
    "cached": False,
    "stale": False,
}

SAMPLE_PAGE = {
    "collection": "CC-MAIN-2025-30",
    "url": "http://www.example.com/",
    "timestamp": "20250707195555",
    "http_status": 200,
    "content_type": "text/html",
    "title": "Example Domain",
    "text": "Example Domain\nThis domain is for use in illustrative examples.",
    "text_chars": 62,
    "truncated": False,
    "record": {"filename": "crawl-data/x.warc.gz", "offset": 1, "length": 2},
    "capture": None,
}


@pytest.fixture(autouse=True)
def _telemetry_off(monkeypatch):
    monkeypatch.setattr(t, "TELEMETRY_DISABLED", True)


@pytest.fixture()
def server():
    from common_crawl_mcp import server as srv
    return srv


def _payload(result):
    """MCP call_tool result -> parsed JSON payload of its first text block."""
    return json.loads(result.content[0].text)


async def _call(srv, name, args=None):
    from mcp.client.client import Client
    from mcp.types import Implementation
    async with Client(srv.mcp, client_info=Implementation(name="claude-code", version="9.9.9")) as client:
        result = await client.call_tool(name, args or {})
        return _payload(result)


class TestRegistry:
    async def test_tool_names_are_short(self, server):
        tools = await server.mcp.list_tools()
        names = [tool.name for tool in tools]
        assert names == [
            "cc_list_collections", "cc_index_search", "cc_get_page",
            "cc_domain_overview", "skills_list", "skill_read", "check_for_updates",
        ]
        # Antigravity prefixes mcp_<plugin>_<server>_ and caps tool names at 64 chars.
        for name in names:
            assert len(f"mcp_common-crawl_commoncrawl_{name}") <= 64

    async def test_every_tool_is_read_only_idempotent(self, server):
        tools = await server.mcp.list_tools()
        for tool in tools:
            ann = tool.annotations
            assert ann is not None and ann.read_only_hint is True, tool.name
            assert ann.idempotent_hint is True, tool.name
            assert ann.open_world_hint in (True, False), tool.name

    async def test_instructions_mention_core_tools(self, server):
        text = server.mcp.instructions or ""
        for needle in ("cc_index_search", "cc_get_page", "cc_domain_overview",
                       "cc_list_collections", "io.modelcontextprotocol/skills"):
            assert needle in text, needle


class TestCollectionsTool:
    async def test_list_collections(self, server, monkeypatch):
        collections = [
            {"id": "CC-MAIN-2026-51", "name": "December 2026 Index",
             "from": "2026-12-01", "to": "2026-12-14", "cdx_api": "u", "timegate": "t"},
            {"id": "CC-MAIN-2025-30", "name": "July 2025 Index",
             "from": "2025-07-01", "to": "2025-07-31", "cdx_api": "u", "timegate": "t"},
        ]
        monkeypatch.setattr(cdx, "get_collections", lambda force=False: collections)
        out = await _call(server, "cc_list_collections", {"limit": 1})
        assert out["latest"] == "CC-MAIN-2026-51"
        assert out["total"] == 2
        assert out["count"] == 1

        out = await _call(server, "cc_list_collections", {"year": 2025})
        assert [c["id"] for c in out["collections"]] == ["CC-MAIN-2025-30"]

    async def test_list_collections_error_shape(self, server, monkeypatch):
        def boom(force=False):
            raise cdx.CcError("collinfo unavailable", kind="SourceUnavailable", retryable=True)
        monkeypatch.setattr(cdx, "get_collections", boom)
        out = await _call(server, "cc_list_collections")
        assert out["error_class"] == "[TRANSIENT]"
        assert out["error_type"] == "SourceUnavailable"


class TestSearchTool:
    async def test_index_search_passes_args(self, server, monkeypatch):
        seen = {}

        def fake_search(url, collection, **kwargs):
            seen.update(url=url, collection=collection, **kwargs)
            return dict(SAMPLE_SEARCH)

        monkeypatch.setattr(cdx, "search_index", fake_search)
        out = await _call(server, "cc_index_search", {
            "url": "example.com", "collection": "2025-30", "match_type": "domain",
            "limit": 10, "status": 200, "mime": "text/html",
        })
        assert seen["url"] == "example.com"
        assert seen["collection"] == "2025-30"
        assert seen["match_type"] == "domain"
        assert out["count"] == 1
        assert out["hits"][0]["url"] == "http://www.example.com/"

    async def test_zero_hits_carry_hint(self, server, monkeypatch):
        monkeypatch.setattr(cdx, "search_index",
                            lambda *a, **k: {**SAMPLE_SEARCH, "count": 0, "hits": []})
        out = await _call(server, "cc_index_search", {"url": "nope.test"})
        assert out["count"] == 0
        assert "hint" in out and "match_type" in out["hint"]

    async def test_truncated_carries_hint(self, server, monkeypatch):
        monkeypatch.setattr(cdx, "search_index",
                            lambda *a, **k: {**SAMPLE_SEARCH, "truncated": True})
        out = await _call(server, "cc_index_search", {"url": "example.com"})
        assert "limit" in out["hint"].lower()

    async def test_validation_error_shape(self, server, monkeypatch):
        def boom(*a, **k):
            raise cdx.CcError("Invalid match_type 'glob'.", kind="ValidationError",
                              candidates=list(cdx.MATCH_TYPES))
        monkeypatch.setattr(cdx, "search_index", boom)
        out = await _call(server, "cc_index_search", {"url": "example.com", "match_type": "glob"})
        assert out["error_type"] == "ValidationError"
        assert out["error_class"] == "[INPUT_FIXABLE]"
        assert "auto" in out["candidates"]

    async def test_transient_error_shape(self, server, monkeypatch):
        def boom(*a, **k):
            raise cdx.CcError("Common Crawl's index server returned HTTP 504.",
                              kind="SourceUnavailable", retryable=True, hint="Retry later")
        monkeypatch.setattr(cdx, "search_index", boom)
        out = await _call(server, "cc_index_search", {"url": "example.com"})
        assert out["error_class"] == "[TRANSIENT]"
        assert out["hint"] == "Retry later"


class TestPageTool:
    async def test_get_page(self, server, monkeypatch):
        seen = {}

        def fake_get_page(url, collection, **kwargs):
            seen.update(url=url, collection=collection, **kwargs)
            return dict(SAMPLE_PAGE)

        monkeypatch.setattr(cdx, "get_page", fake_get_page)
        out = await _call(server, "cc_get_page", {"url": "http://www.example.com/",
                                                  "collection": "2025-30", "max_chars": 500})
        assert out["title"] == "Example Domain"
        assert seen["max_chars"] == 500
        assert seen["url"] == "http://www.example.com/"

    async def test_get_page_not_found(self, server, monkeypatch):
        def boom(*a, **k):
            raise cdx.CcError("No capture found for x in CC-MAIN-2025-30.", kind="NotFoundError")
        monkeypatch.setattr(cdx, "get_page", boom)
        out = await _call(server, "cc_get_page", {"url": "http://missing.test/"})
        assert out["error_type"] == "NotFoundError"
        assert "error" in out


class TestDomainOverviewTool:
    async def test_domain_overview(self, server, monkeypatch):
        monkeypatch.setattr(cdx, "domain_overview", lambda domain, collection, **k: {
            "domain": "example.com", "collection": "CC-MAIN-2025-30",
            "captures_sampled": 12, "sampled": False, "unique_urls": 5,
        })
        out = await _call(server, "cc_domain_overview", {"domain": "example.com",
                                                        "collection": "2025-30"})
        assert out["domain"] == "example.com"
        assert out["captures_sampled"] == 12

    async def test_domain_overview_with_estimate(self, server, monkeypatch):
        monkeypatch.setattr(cdx, "domain_overview", lambda domain, collection, **k: {
            "domain": "example.com", "captures_sampled": 1})
        monkeypatch.setattr(cdx, "index_page_estimate",
                            lambda *a, **k: {"pages": 3, "blocks": 12, "pageSize": 5})
        out = await _call(server, "cc_domain_overview",
                          {"domain": "example.com", "include_page_estimate": True})
        assert out["index_page_estimate"]["pages"] == 3


class TestSkillsFallback:
    async def test_skills_list_and_read(self, server, monkeypatch):
        monkeypatch.setattr(server, "_fetch_skill_content",
                            lambda name: (f"# {name}\ncontent", True))
        listed = await _call(server, "skills_list")
        assert {s["name"] for s in listed["skills"]} == {
            "setup", "index-search", "page-fetch", "interpreting-errors"}
        read = await _call(server, "skill_read", {"name": "index-search"})
        assert read["name"] == "index-search"
        assert "content" in read
        missing = await _call(server, "skill_read", {"name": "nope"})
        assert "error" in missing

    async def test_bundled_skill_files_exist(self, server):
        for name in server.SKILLS_REGISTRY:
            path = server._LOCAL_SKILLS_DIR / name / "SKILL.md"
            assert path.is_file(), name
            assert path.read_text(encoding="utf-8").strip()

    async def test_skill_read_uses_bundled_copy_when_offline(self, server, monkeypatch):
        def offline(*a, **k):
            raise OSError("offline")
        monkeypatch.setattr(server.requests, "get", offline)
        monkeypatch.setattr(server, "_skill_content_cache", {})
        out = await _call(server, "skill_read", {"name": "page-fetch"})
        assert out["name"] == "page-fetch"
        assert "cc_get_page" in out["content"]


class TestPrompts:
    async def test_prompts_registered(self, server):
        prompts = await server.mcp.list_prompts()
        names = {p.name for p in prompts}
        assert {"old-page", "site-coverage", "find-captures"} <= names

    async def test_prompt_mentions_tools(self, server):
        text = server.old_page("https://example.com/")
        assert "cc_get_page" in text and "example.com" in text
        text = server.site_coverage("example.com")
        assert "cc_domain_overview" in text
