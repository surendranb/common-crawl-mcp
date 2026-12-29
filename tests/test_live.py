# SPDX-License-Identifier: Apache-2.0
"""Live Common Crawl smoke tests (require network; opt-in with `-m live`)."""

import pytest

from common_crawl_mcp import cdx

pytestmark = pytest.mark.live


def test_collinfo_is_live():
    collections = cdx.get_collections(force=True)
    assert collections and collections[0]["id"].startswith("CC-MAIN-")
    assert collections[0]["cdx_api"].startswith("https://index.commoncrawl.org/")


def test_cdx_exact_example_com():
    try:
        result = cdx.search_index("example.com", "CC-MAIN-2025-30", limit=1)
    except cdx.CcError as exc:
        pytest.skip(f"Common Crawl index unavailable: {exc}")
    assert result["collection"] == "CC-MAIN-2025-30"
    assert result["count"] >= 1
    hit = result["hits"][0]
    assert hit["filename"].startswith("crawl-data/")


def test_warc_range_fetch_is_live():
    try:
        result = cdx.search_index("example.com", "CC-MAIN-2025-30", limit=1)
    except cdx.CcError as exc:
        pytest.skip(f"Common Crawl index unavailable: {exc}")
    if not result["hits"]:
        pytest.skip("no capture returned")
    hit = result["hits"][0]
    raw = cdx.fetch_warc_record(hit["filename"], hit["offset"], hit["length"])
    record = cdx.parse_warc_record(raw)
    assert record["warc_type"] == "response"
