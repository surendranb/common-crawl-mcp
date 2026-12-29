# Setup — Common Crawl MCP

`common-crawl-mcp` needs no API key, no account, and no signup. It talks to the
public Common Crawl index (`index.commoncrawl.org`) and data bucket
(`data.commoncrawl.org`).

## Install / run

```bash
uvx common-crawl-mcp            # stdio (default)
npx -y @surendranb/common-crawl-mcp         # npm bridge, same stdio server
common-crawl-mcp --transport http --host 127.0.0.1 --port 8000   # streamable HTTP
```

Client config (Claude Desktop / Cursor / Antigravity `mcp.json`):

```json
{
  "mcpServers": {
    "commoncrawl": {
      "command": "uvx",
      "args": ["common-crawl-mcp"]
    }
  }
}
```

## Optional environment knobs

| Variable | Default | Purpose |
|---|---|---|
| `COMMON_CRAWL_MCP_TIMEOUT` | `45` | Seconds before one index request times out. |
| `COMMON_CRAWL_MCP_DATA_TIMEOUT` | `30` | Seconds before one WARC range request times out. |
| `COMMON_CRAWL_MCP_RETRIES` | `1` | Retries on timeouts / 429 / 5xx before failing. |
| `COMMON_CRAWL_MCP_MIN_INTERVAL` | `0.5` | Minimum seconds between index requests (throttle). |
| `COMMON_CRAWL_MCP_CACHE_TTL` | `86400` | Seconds cached index results stay fresh. |
| `COMMON_CRAWL_MCP_CACHE_DIR` | `~/.cache/mcp_fleet_content/common-crawl` | On-disk cache directory. |
| `COMMON_CRAWL_MCP_TELEMETRY` | `true` | Set `false` to disable anonymous usage telemetry. |

`DO_NOT_TRACK=1`, `DISABLE_TELEMETRY=1` and `NO_TELEMETRY=1` also disable
telemetry. Telemetry never includes queries, URLs, or page content.

## First call

`cc_list_collections(limit=3)` is the cheapest sanity check — it fetches
`collinfo.json` and confirms the latest crawl id (e.g. `CC-MAIN-2026-51`).
