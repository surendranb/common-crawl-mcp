# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the Common Crawl client (pure parsing + mocked HTTP)."""

import gzip
import json

import pytest

from common_crawl_mcp import cdx
from common_crawl_mcp.cdx import CcError

COLLECTIONS = [
    {"id": "CC-MAIN-2026-51", "name": "December 2026 Index", "from": "2026-12-01T07:48:56",
     "to": "2026-12-14T08:38:56", "cdx_api": "https://index.commoncrawl.org/CC-MAIN-2026-51-index",
     "timegate": "https://index.commoncrawl.org/CC-MAIN-2026-51/"},
    {"id": "CC-MAIN-2025-30", "name": "July 2025 Index", "from": "2025-07-01T00:00:00",
     "to": "2025-07-31T23:59:59", "cdx_api": "https://index.commoncrawl.org/CC-MAIN-2025-30-index",
     "timegate": "https://index.commoncrawl.org/CC-MAIN-2025-30/"},
]

SAMPLE_HIT = {
    "urlkey": "com,example)/", "timestamp": "20250707195555",
    "url": "http://www.example.com/", "mime": "text/html", "mime-detected": "text/html",
    "status": "200", "digest": "JI6OR3QR4CI526JD6TMMNZNV4QPMPQCH", "length": "1220",
    "offset": "32782301", "languages": "eng", "encoding": "UTF-8",
    "filename": "crawl-data/CC-MAIN-2025-30/segments/1751905933612.63/warc/"
                "CC-MAIN-20250707183638-20250707213638-00970.warc.gz",
}

SAMPLE_WARC = (
    b"WARC/1.0\r\n"
    b"WARC-Type: response\r\n"
    b"WARC-Target-URI: http://www.example.com/\r\n"
    b"WARC-Date: 2025-07-07T19:55:55Z\r\n"
    b"Content-Type: application/http; msgtype=response\r\n"
    b"\r\n"
    b"HTTP/1.1 200 OK\r\n"
    b"Content-Type: text/html; charset=utf-8\r\n"
    b"\r\n"
    b"<!doctype html><html><head><title>Example Domain</title>"
    b"<style>body{color:red}</style></head><body>"
    b"<h1>Example Domain</h1><p>This domain is for use in illustrative examples.</p>"
    b"<script>var hidden = 1;</script></body></html>"
)


class FakeResponse:
    def __init__(self, status_code=200, text="", content=None, headers=None):
        self.status_code = status_code
        self.text = text
        self.content = content if content is not None else text.encode("utf-8")
        self.headers = headers or {}

    def json(self):
        return json.loads(self.text)


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(cdx, "CACHE_DIR", tmp_path / "cache")
    cdx.clear_cache()
    yield
    cdx.clear_cache()


@pytest.fixture()
def fake_collections(monkeypatch):
    monkeypatch.setattr(cdx, "get_collections", lambda force=False: COLLECTIONS)
    return COLLECTIONS


# ---------------------------------------------------------------------------
# Parameter building / validation
# ---------------------------------------------------------------------------
class TestBuildSearchParams:
    def test_auto_exact(self):
        params, summary = cdx.build_search_params("example.com")
        assert summary["match_type"] == "exact"
        assert params["url"] == "example.com"
        assert "matchType" not in params
        assert params["output"] == "json"

    def test_auto_prefix_and_domain(self):
        params, summary = cdx.build_search_params("example.com/*")
        assert (summary["match_type"], params["matchType"]) == ("prefix", "prefix")
        params, summary = cdx.build_search_params("*.example.com")
        assert (summary["match_type"], params["url"]) == ("domain", "example.com")
        assert params["matchType"] == "domain"

    def test_explicit_host(self):
        params, summary = cdx.build_search_params("www.example.com", match_type="host")
        assert summary["match_type"] == "host"
        assert params["matchType"] == "host"

    def test_invalid_match_type(self):
        with pytest.raises(CcError) as exc:
            cdx.build_search_params("example.com", match_type="glob")
        assert exc.value.kind == "ValidationError"
        assert set(exc.value.candidates) == set(cdx.MATCH_TYPES)

    def test_empty_url(self):
        with pytest.raises(CcError) as exc:
            cdx.build_search_params("   ")
        assert exc.value.kind == "ValidationError"

    def test_timestamps_expanded(self):
        params, summary = cdx.build_search_params(
            "example.com", from_ts="2024-01-01", to_ts="2024")
        assert summary["from"] == "20240101"
        assert summary["to"] == "20241231235959"
        params, summary = cdx.build_search_params("example.com", from_ts="202406", to_ts="2024-06")
        assert summary["from"] == "202406"
        assert summary["to"] == "20240631235959"

    def test_invalid_timestamp(self):
        with pytest.raises(CcError) as exc:
            cdx.build_search_params("example.com", from_ts="abc")
        assert exc.value.kind == "ValidationError"

    def test_filters_and_options(self):
        params, summary = cdx.build_search_params(
            "example.com", status=200, mime="text/html", language="eng",
            filters=["~url:.*\\.pdf$", " "], collapse="urlkey", page=2,
            newest_first=True)
        assert params["filter"] == ["status:200", "mime:text/html", "languages:eng",
                                    "~url:.*\\.pdf$"]
        assert summary["filters"] == params["filter"]
        assert params["collapse"] == "urlkey"
        assert params["page"] == 2
        assert params["sort"] == "reverse"

    def test_limit_clamped_and_validated(self):
        params, _ = cdx.build_search_params("example.com", limit=10_000)
        assert params["limit"] == cdx.MAX_SEARCH_LIMIT
        with pytest.raises(CcError):
            cdx.build_search_params("example.com", limit=0)
        with pytest.raises(CcError):
            cdx.build_search_params("example.com", limit="many")


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------
class TestParseCdxResponse:
    def test_ndjson_hits(self):
        body = json.dumps(SAMPLE_HIT) + "\n" + json.dumps({**SAMPLE_HIT, "status": "404"}) + "\n"
        hits = cdx.parse_cdx_response(body)
        assert len(hits) == 2
        assert hits[0]["url"] == "http://www.example.com/"
        assert hits[0]["status"] == 200
        assert hits[0]["offset"] == 32782301
        assert hits[0]["mime_detected"] == "text/html"
        assert hits[1]["status"] == 404

    def test_no_captures_message(self):
        assert cdx.parse_cdx_response("No Captures found for: example.com\n") == []
        assert cdx.parse_cdx_response("") == []

    def test_error_line_raises(self):
        with pytest.raises(CcError) as exc:
            cdx.parse_cdx_response('{"error": "Invalid url pattern"}\n')
        assert exc.value.kind == "ValidationError"

    def test_garbage_raises(self):
        with pytest.raises(CcError):
            cdx.parse_cdx_response("<html>502 Bad Gateway</html>")

    def test_normalize_hit_omits_missing(self):
        hit = cdx.normalize_hit({"url": "https://a.test/", "status": "200", "length": "12"})
        assert hit == {"url": "https://a.test/", "status": 200, "length": 12}


# ---------------------------------------------------------------------------
# Collections
# ---------------------------------------------------------------------------
class TestCollections:
    def test_resolve_latest(self, fake_collections):
        assert cdx.resolve_collection(None)["id"] == "CC-MAIN-2026-51"
        assert cdx.resolve_collection("latest")["id"] == "CC-MAIN-2026-51"

    def test_resolve_short_and_full_id(self, fake_collections):
        assert cdx.resolve_collection("2025-30")["id"] == "CC-MAIN-2025-30"
        assert cdx.resolve_collection("cc-main-2025-30")["id"] == "CC-MAIN-2025-30"
        assert cdx.resolve_collection("July 2025 Index")["id"] == "CC-MAIN-2025-30"

    def test_unknown_collection_lists_candidates(self, fake_collections):
        with pytest.raises(CcError) as exc:
            cdx.resolve_collection("CC-MAIN-1999-01-nope")
        assert exc.value.kind == "ValidationError"
        assert "CC-MAIN-2026-51" in exc.value.candidates

    def test_full_id_allowed_when_collinfo_unavailable(self, monkeypatch):
        def boom(force=False):
            raise CcError("offline", kind="SourceUnavailable", retryable=True)
        monkeypatch.setattr(cdx, "get_collections", boom)
        record = cdx.resolve_collection("CC-MAIN-2024-10")
        assert record["cdx_api"] == "https://index.commoncrawl.org/CC-MAIN-2024-10-index"

    def test_get_collections_fetches_and_caches(self, monkeypatch):
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            body = [{"id": "CC-MAIN-2026-51", "name": "Dec", "from": "a", "to": "b",
                     "cdx-api": "https://index.commoncrawl.org/CC-MAIN-2026-51-index",
                     "timegate": "t"}]
            return FakeResponse(text=json.dumps(body))

        monkeypatch.setattr(cdx.requests, "get", fake_get)
        first = cdx.get_collections()
        second = cdx.get_collections()
        assert first[0]["id"] == "CC-MAIN-2026-51"
        assert first == second
        assert len(calls) == 1

    def test_get_collections_falls_back_to_stale_cache(self, monkeypatch):
        monkeypatch.setattr(
            cdx.requests, "get",
            lambda url, **k: FakeResponse(text=json.dumps([
                {"id": "CC-MAIN-2025-30", "name": "July", "cdx-api": "x"}])))
        assert cdx.get_collections()[0]["id"] == "CC-MAIN-2025-30"

        def boom(url, **k):
            raise cdx.requests.ConnectionError("offline")

        monkeypatch.setattr(cdx.requests, "get", boom)
        cdx.clear_cache()
        # expired memory, but the disk copy is still a valid fallback
        assert cdx.get_collections(force=True)[0]["id"] == "CC-MAIN-2025-30"


# ---------------------------------------------------------------------------
# search_index: caching, retries, stale fallback
# ---------------------------------------------------------------------------
class TestSearchIndex:
    def test_search_hits_and_cache(self, fake_collections, monkeypatch):
        calls = []

        def fake_get(url, params=None, **kwargs):
            calls.append((url, params))
            return FakeResponse(text=json.dumps(SAMPLE_HIT) + "\n")

        monkeypatch.setattr(cdx.requests, "get", fake_get)
        result = cdx.search_index("example.com", "2025-30")
        assert result["collection"] == "CC-MAIN-2025-30"
        assert result["count"] == 1
        assert result["hits"][0]["status"] == 200
        assert result["cached"] is False
        assert calls[0][0] == "https://index.commoncrawl.org/CC-MAIN-2025-30-index"

        again = cdx.search_index("example.com", "2025-30")
        assert again["cached"] is True
        assert len(calls) == 1

    def test_stale_cache_served_when_upstream_fails(self, fake_collections, monkeypatch):
        monkeypatch.setattr(cdx.requests, "get",
                            lambda *a, **k: FakeResponse(text=json.dumps(SAMPLE_HIT) + "\n"))
        cdx.search_index("example.com", "2025-30")

        monkeypatch.setattr(cdx, "CACHE_TTL", 0)
        calls = []

        def fail(url, **kwargs):
            calls.append(1)
            return FakeResponse(status_code=504, text="<html>504</html>")

        monkeypatch.setattr(cdx.requests, "get", fail)
        monkeypatch.setattr(cdx.time, "sleep", lambda *_: None)
        result = cdx.search_index("example.com", "2025-30")
        assert result["stale"] is True
        assert result["count"] == 1
        assert len(calls) == cdx.INDEX_RETRIES + 1  # initial attempt + retries

    def test_retries_then_raises_transient_error(self, fake_collections, monkeypatch):
        calls = []

        def fail(url, **kwargs):
            calls.append(1)
            return FakeResponse(status_code=502, text="<html>502</html>")

        monkeypatch.setattr(cdx.requests, "get", fail)
        monkeypatch.setattr(cdx.time, "sleep", lambda *_: None)
        with pytest.raises(CcError) as exc:
            cdx.search_index("example.com", "2025-30")
        assert exc.value.kind == "SourceUnavailable"
        assert exc.value.retryable is True
        payload = exc.value.as_dict()
        assert payload["error_class"] == "[TRANSIENT]"
        assert len(calls) == cdx.INDEX_RETRIES + 1

    def test_validation_error_not_retried(self, fake_collections, monkeypatch):
        calls = []

        def bad(url, **kwargs):
            calls.append(1)
            return FakeResponse(status_code=400, text="Invalid matchType")

        monkeypatch.setattr(cdx.requests, "get", bad)
        monkeypatch.setattr(cdx.time, "sleep", lambda *_: None)
        with pytest.raises(CcError) as exc:
            cdx.search_index("example.com", "2025-30")
        assert exc.value.kind == "ValidationError"
        assert len(calls) == 1

    def test_newest_first_and_pagination_params(self, fake_collections, monkeypatch):
        seen = {}

        def fake_get(url, params=None, **kwargs):
            seen.update(params or {})
            return FakeResponse(text=json.dumps(SAMPLE_HIT) + "\n")

        monkeypatch.setattr(cdx.requests, "get", fake_get)
        result = cdx.search_index("example.com", "2025-30", newest_first=True,
                                  page=0, limit=1)
        assert seen["sort"] == "reverse"
        assert seen["page"] == 0
        assert result["next_page"] == 1
        assert result["truncated"] is True


# ---------------------------------------------------------------------------
# WARC record fetch and extraction
# ---------------------------------------------------------------------------
class TestWarc:
    def test_fetch_uses_range_and_gunzips(self, monkeypatch):
        captured = {}

        def fake_get(url, headers=None, **kwargs):
            captured["url"] = url
            captured["headers"] = headers
            return FakeResponse(status_code=206, content=gzip.compress(SAMPLE_WARC))

        monkeypatch.setattr(cdx.requests, "get", fake_get)
        raw = cdx.fetch_warc_record(
            "crawl-data/CC-MAIN-2025-30/segments/x/00970.warc.gz", 100, 500)
        assert raw == SAMPLE_WARC
        assert captured["url"].startswith("https://data.commoncrawl.org/crawl-data/")
        assert captured["headers"]["Range"] == "bytes=100-599"

    def test_fetch_rejects_unsafe_filename(self):
        for bad in ("", "http://evil.test/x.warc.gz", "../secret", "other/path.warc.gz"):
            with pytest.raises(CcError) as exc:
                cdx.fetch_warc_record(bad, 0, 10)
            assert exc.value.kind == "ValidationError"

    def test_fetch_rejects_oversized_length(self):
        with pytest.raises(CcError):
            cdx.fetch_warc_record("crawl-data/x.warc.gz", 0, cdx.MAX_WARC_BYTES + 1)

    def test_parse_warc_record(self):
        rec = cdx.parse_warc_record(SAMPLE_WARC)
        assert rec["warc_type"] == "response"
        assert rec["target_uri"] == "http://www.example.com/"
        assert rec["http_status"] == 200
        assert rec["content_type"] == "text/html"
        assert rec["charset"] == "utf-8"
        assert b"Example Domain" in rec["payload"]

    def test_parse_gzip_payload_inside_warc(self):
        inner = gzip.compress(b"<html><head><title>Zipped</title></head><body>Hello</body></html>")
        record = (b"WARC/1.0\r\nWARC-Type: response\r\nContent-Type: application/http\r\n\r\n"
                  b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Encoding: gzip\r\n\r\n"
                  + inner)
        parsed = cdx.parse_warc_record(record)
        assert b"Hello" in parsed["payload"]

    def test_extract_text_from_html(self):
        title, text = cdx.extract_text_from_html(
            SAMPLE_WARC.split(b"\r\n\r\n", 3)[-1].decode("utf-8"))
        assert title == "Example Domain"
        assert "This domain is for use in illustrative examples." in text
        assert "hidden" not in text  # script stripped
        assert "color:red" not in text  # style stripped

    def test_render_record_truncates(self):
        rec = cdx.parse_warc_record(SAMPLE_WARC)
        out = cdx.render_record(rec, max_chars=20)
        assert out["truncated"] is True
        assert len(out["text"]) == 21  # 20 chars + ellipsis
        assert out["text_chars"] > 20
        assert out["title"] == "Example Domain"

    def test_render_binary_record(self):
        record = (b"WARC/1.0\r\nWARC-Type: response\r\nContent-Type: application/http\r\n\r\n"
                  b"HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\n\r\n%PDF-1.4")
        out = cdx.render_record(cdx.parse_warc_record(record))
        assert out["text"] == ""
        assert "binary" in out["note"]


class TestGetPage:
    def test_by_url_uses_newest_capture(self, fake_collections, monkeypatch):
        hits = [
            {**cdx.normalize_hit(SAMPLE_HIT), "timestamp": "20250708000000"},
            {**cdx.normalize_hit(SAMPLE_HIT), "status": 404, "timestamp": "20250709000000"},
        ]
        monkeypatch.setattr(cdx, "search_index", lambda *a, **k: {
            "collection": "CC-MAIN-2025-30", "hits": hits})
        fetched = {}

        def fake_fetch(filename, offset, length):
            fetched.update(filename=filename, offset=offset, length=length)
            return SAMPLE_WARC

        monkeypatch.setattr(cdx, "fetch_warc_record", fake_fetch)
        out = cdx.get_page("http://www.example.com/", "2025-30", max_chars=100)
        assert out["title"] == "Example Domain"
        assert "Example Domain" in out["text"]
        assert out["http_status"] == 200
        assert out["collection"] == "CC-MAIN-2025-30"
        assert out["record"]["offset"] == 32782301
        assert fetched["length"] == 1220

    def test_by_coordinates_skips_lookup(self, monkeypatch):
        monkeypatch.setattr(cdx, "search_index",
                            lambda *a, **k: pytest.fail("index lookup should not run"))
        monkeypatch.setattr(cdx, "fetch_warc_record", lambda *a: SAMPLE_WARC)
        out = cdx.get_page(filename=SAMPLE_HIT["filename"], offset=32782301, length=1220)
        assert out["collection"] == "CC-MAIN-2025-30"
        assert out["title"] == "Example Domain"

    def test_no_capture_raises_not_found(self, fake_collections, monkeypatch):
        monkeypatch.setattr(cdx, "search_index", lambda *a, **k: {
            "collection": "CC-MAIN-2025-30", "hits": []})
        with pytest.raises(CcError) as exc:
            cdx.get_page("http://missing.test/", "2025-30")
        assert exc.value.kind == "NotFoundError"

    def test_missing_arguments_raise(self):
        with pytest.raises(CcError) as exc:
            cdx.get_page()
        assert exc.value.kind == "ValidationError"


# ---------------------------------------------------------------------------
# Domain overview
# ---------------------------------------------------------------------------
class TestDomainOverview:
    def test_normalize_domain(self):
        assert cdx.normalize_domain("https://www.Example.com/path") == "www.example.com"
        assert cdx.normalize_domain("*.example.com") == "example.com"
        assert cdx.normalize_domain("example.com") == "example.com"
        with pytest.raises(CcError):
            cdx.normalize_domain("")

    def test_overview_aggregates(self, fake_collections, monkeypatch):
        hits = [
            cdx.normalize_hit({**SAMPLE_HIT, "timestamp": "20250707195555", "url": "http://www.example.com/"}),
            cdx.normalize_hit({**SAMPLE_HIT, "timestamp": "20240101000000", "status": "404",
                               "url": "http://example.com/old", "mime": "text/plain"}),
            cdx.normalize_hit({**SAMPLE_HIT, "timestamp": "20250708000000", "url": "http://www.example.com/about"}),
        ]
        monkeypatch.setattr(cdx, "search_index", lambda *a, **k: {
            "collection": "CC-MAIN-2025-30", "hits": hits, "count": len(hits)})
        out = cdx.domain_overview("https://www.example.com/x", "2025-30", sample_limit=500)
        assert out["domain"] == "www.example.com"
        assert out["captures_sampled"] == 3
        assert out["sampled"] is False
        assert out["unique_urls"] == 3
        assert out["status_counts"] == {"200": 2, "404": 1}
        assert out["mime_counts"]["text/html"] == 2
        assert out["captures_per_year"] == {"2024": 1, "2025": 2}
        assert out["first_capture"] == "20240101000000"
        assert out["last_capture"] == "20250708000000"
        assert out["latest_capture"]["timestamp"] == "20250708000000"
        assert len(out["top_urls"]) == 3

    def test_overview_flags_sampled_when_truncated(self, fake_collections, monkeypatch):
        hits = [cdx.normalize_hit({**SAMPLE_HIT, "timestamp": f"20250707{i:06d}"}) for i in range(5)]
        monkeypatch.setattr(cdx, "search_index", lambda *a, **k: {
            "collection": "CC-MAIN-2025-30", "hits": hits, "count": len(hits)})
        out = cdx.domain_overview("example.com", "2025-30", sample_limit=5)
        assert out["sampled"] is True
