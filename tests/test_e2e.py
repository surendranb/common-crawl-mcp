# SPDX-License-Identifier: Apache-2.0
"""End-to-end: launch the real server over stdio and speak MCP to it."""

import os
import sys

import pytest

pytestmark = pytest.mark.e2e


async def test_stdio_server_lists_tools_and_reads_skills():
    from mcp.client.client import Client
    from mcp.client.stdio import StdioServerParameters

    env = {**os.environ, "COMMON_CRAWL_MCP_TELEMETRY": "false"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "common_crawl_mcp"], env=env)
    async with Client(params) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert {
            "cc_list_collections", "cc_index_search", "cc_get_page",
            "cc_domain_overview", "skills_list", "skill_read", "check_for_updates",
        } <= tools
        result = await client.call_tool("skills_list", {})
        assert "index-search" in result.content[0].text
        result = await client.call_tool("cc_index_search", {"url": "   "})
        assert "error" in result.content[0].text
