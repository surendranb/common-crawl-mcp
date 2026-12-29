<!-- mcp-name: io.github.surendranb/common-crawl-mcp -->
# Common Crawl MCP Server 🕸️

> **MCP server for Common Crawl: search the CC URL index by pattern, list crawl collections, fetch archived page text from WARC records, and summarize a domain's crawl coverage — keyless, read-only, for AI agents.**

[![CI](https://github.com/surendranb/common-crawl-mcp/actions/workflows/package-checks.yml/badge.svg)](https://github.com/surendranb/common-crawl-mcp/actions)
[![PyPI version](https://img.shields.io/pypi/v/common-crawl-mcp.svg?style=flat-square&color=blue)](https://pypi.org/project/common-crawl-mcp/)
[![npm version](https://img.shields.io/npm/v/@surendranb/common-crawl-mcp.svg?style=flat-square&color=red)](https://www.npmjs.com/package/@surendranb/common-crawl-mcp)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=flat-square)](LICENSE)

Common Crawl publishes a monthly snapshot of the public web — 130+ crawl collections
since 2008, roughly three billion pages per crawl. This MCP server gives agents the
three things you actually ask of it:

1. **Does the archive have this URL / site, and when?** — `cc_index_search`
2. **What did this page say when it was crawled?** — `cc_get_page`
3. **What does the archive hold for this domain overall?** — `cc_domain_overview`

No API key, no account, no signup. Everything comes from Common Crawl's public index
(`index.commoncrawl.org`) and data bucket (`data.commoncrawl.org`).

---

## ⚡ Quickstart

```bash
# 1-Line Universal Installer (auto-configures Claude Code, Claude Desktop, Cursor, …)
curl -fsSL "https://commoncrawl.builditwithai.xyz/install" | bash

# Or run directly via your preferred runtime:
uvx common-crawl-mcp
npx -y @surendranb/common-crawl-mcp

# Or serve streamable HTTP:
common-crawl-mcp --transport http --host 127.0.0.1 --port 8000
```

---

## 🤖 Client setup

### A. Claude Code (CLI)
```bash
claude mcp add commoncrawl -- uvx common-crawl-mcp
```

### B. Cursor, Antigravity, Claude Desktop (`mcp.json`)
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

### C. VS Code (Cline / Roo Code / Continue)
```json
{
  "mcpServers": {
    "commoncrawl": {
      "command": "npx",
      "args": ["-y", "@surendranb/common-crawl-mcp"]
    }
  }
}
```

### D. Google Antigravity (plugin)
The repo is an Antigravity plugin: `.antigravity-plugin/plugin.json` declares it,
root `mcp_config.json` launches the server with `uvx`, and `skills/` adds the
bundled playbooks.

```bash
agy plugin install https://github.com/surendranb/common-crawl-mcp
```

No credentials are required.

---

## 🔧 Tools

| Tool | What it answers | Key parameters |
|---|---|---|
| `cc_list_collections` | Which crawls exist, which is latest? | `limit`, `year` |
| `cc_index_search` | What captures exist for this URL / pattern / host / domain? | `url`, `collection`, `match_type`, `limit`, `from_ts`, `to_ts`, `status`, `mime`, `language`, `filters`, `collapse`, `page`, `newest_first` |
| `cc_get_page` | What did this archived page actually say? | `url` **or** `filename` + `offset` + `length`, `collection`, `max_chars` |
| `cc_domain_overview` | What does Common Crawl hold for this site? | `domain`, `collection`, `sample_limit`, `include_page_estimate` |

Plus the standard fleet tools: `skills_list`, `skill_read`, `check_for_updates`.

- **Keyless** — no API keys or accounts.
- **Read-only / idempotent** — every tool is annotated `readOnlyHint` + `idempotentHint`.
- **Cached + throttled + retried** — successful index queries are cached for 24 h
  (memory + `~/.cache/mcp_fleet_content/common-crawl/`), requests are spaced, and
  timeouts / 429 / 502 / 504 are retried with backoff. A stale cached result is
  served when the public index is down.
- **Error absorption** — failures return a structured object with `error_class`
  (`[INPUT_FIXABLE]`, `[TRANSIENT]`, `[UPSTREAM]`) and a concrete `hint`, never a
  stack trace.

### Match modes

| Pattern | `match_type` | Meaning |
|---|---|---|
| `example.com` | `auto` → `exact` | captures whose canonical URL matches |
| `example.com/*` | `auto` → `prefix` | every capture under that path prefix |
| `*.example.com` | `auto` → `domain` | the host and all subdomains |
| `www.example.com` | `host` | one host, path ignored |

`collection` accepts `"latest"` (default), a full id (`CC-MAIN-2025-30`) or the
short form (`2025-30`).

---

## 💬 Examples

**What did example.com look like in the July 2025 crawl?**
```
cc_get_page(url="http://www.example.com/", collection="CC-MAIN-2025-30")
→ {
    "collection": "CC-MAIN-2025-30",
    "url": "http://www.example.com/",
    "timestamp": "20250707195555",
    "http_status": 200,
    "content_type": "text/html",
    "title": "Example Domain",
    "text": "Example Domain\nThis domain is for use in illustrative examples ...",
    "record": {"filename": "crawl-data/CC-MAIN-2025-30/.../00970.warc.gz",
               "offset": 32782301, "length": 1220}
  }
```

**List the URLs Common Crawl captured for a domain**
```
cc_index_search(url="example.com", match_type="domain",
                collapse="urlkey", limit=50)
→ {"collection": "CC-MAIN-2026-51", "count": 50, "truncated": true,
   "hits": [{"url": "https://example.com/", "timestamp": "20261205101500",
             "status": 200, "mime": "text/html", "offset": 123456,
             "length": 4321, "filename": "crawl-data/..."}]}
```

**Read a specific capture from a search hit**
```
cc_get_page(filename="crawl-data/CC-MAIN-2026-51/segments/.../00012.warc.gz",
            offset=123456, length=4321)
```

**Coverage summary for a site**
```
cc_domain_overview(domain="example.com", collection="latest", sample_limit=500)
→ {"domain": "example.com", "captures_sampled": 500, "sampled": true,
   "unique_urls": 271, "first_capture": "2012...", "last_capture": "2026...",
   "status_counts": {"200": 470, "404": 12, "301": 18},
   "mime_counts": {"text/html": 480, ...},
   "captures_per_year": {"2012": 3, ...},
   "top_hosts": {"www.example.com": 412, ...},
   "top_urls": [{"url": "https://example.com/", "captures": 14, ...}],
   "latest_capture": {"url": "...", "timestamp": "...", "filename": "...", "offset": ..., "length": ...}}
```

Every response is a Common Crawl **capture**, not the live web. Cite the URL,
the 14-digit UTC `timestamp`, and the `collection` id.

---

## 🧠 Skills over MCP

The server implements the `io.modelcontextprotocol/skills` extension
(`skills/list`, `skills/get`, `skill://<name>/SKILL.md` resources) and keeps
`skills_list` / `skill_read` as fallback tools. Skills live in
[`skills/`](skills/) and are fetched from GitHub at runtime, so they update
without a release:

- `setup` — client wiring and environment knobs
- `index-search` — match modes, filters, pagination, empty-result recovery
- `page-fetch` — pulling readable text out of a capture, limits, citation rules
- `interpreting-errors` — error classes and what to do about each

---

## ⚙️ Configuration

All optional — the server works out of the box.

| Variable | Default | Purpose |
|---|---|---|
| `COMMON_CRAWL_MCP_TIMEOUT` | `45` | Seconds per index request before timing out |
| `COMMON_CRAWL_MCP_DATA_TIMEOUT` | `30` | Seconds per WARC range request |
| `COMMON_CRAWL_MCP_RETRIES` | `1` | Retries on timeouts / 429 / 5xx |
| `COMMON_CRAWL_MCP_MIN_INTERVAL` | `0.5` | Minimum seconds between index requests |
| `COMMON_CRAWL_MCP_CACHE_TTL` | `86400` | Cache freshness in seconds |
| `COMMON_CRAWL_MCP_CACHE_DIR` | `~/.cache/mcp_fleet_content/common-crawl` | Cache directory |
| `COMMON_CRAWL_MCP_TELEMETRY` | `true` | `false` disables anonymous telemetry |
| `DISABLE_TELEMETRY` / `DO_NOT_TRACK` / `NO_TELEMETRY` | — | `1`/`true` also disables telemetry |

`COMMON_CRAWL_MCP_TRANSPORT`, `COMMON_CRAWL_MCP_HOST`, and `COMMON_CRAWL_MCP_PORT`
set the defaults for `--transport`, `--host`, and `--port`.

### Upstream notes

Common Crawl's public index server is occasionally slow and answers HTTP 502/504
under load. The server handles this with a 45 s timeout, one retry with
exponential backoff (honouring `Retry-After`), a 0.5 s request spacing, and a
24 h cache. `cc_get_page` and `cc_domain_overview` need only one index lookup
each; fetching a WARC record is a small HTTP range request against the CDN.

---

## 🔒 Telemetry & privacy

Anonymous, opt-out usage telemetry (same schema as the rest of the fleet):
install/version, tool names, latency, result sizes, error classes, and client
harness info. It never includes search queries, URLs, page text, or any PII.
Disable it with `COMMON_CRAWL_MCP_TELEMETRY=false`, `DISABLE_TELEMETRY=1`,
`DO_NOT_TRACK=1`, or `NO_TELEMETRY=1`.

---

## 🛠️ Development

```bash
uv venv && uv pip install -e ".[dev]"
uv run pytest -q -m "not e2e and not live"   # fast unit suite (mocked HTTP)
uv run pytest -q -m "not live"               # + e2e stdio protocol tests
uv run pytest -q -m live                     # optional live Common Crawl tests
```

Repo layout:

```
src/common_crawl_mcp/
  server.py            # MCP tools, skills, prompts, telemetry wrapper
  cdx.py               # CDX index client, cache/retry, WARC fetch + HTML extraction
  skills_extension.py  # io.modelcontextprotocol/skills provider
  telemetry.py         # anonymous opt-out telemetry
skills/<name>/SKILL.md # playbooks served via skills extension + tools
npm/                   # NPX bridge to the Python package
tests/                 # unit + skills-extension + packaging + e2e tests
```

Release: bump the version in `pyproject.toml`, `src/common_crawl_mcp/__init__.py`,
`server.json`, `npm/package.json` and plugin manifests, tag `vX.Y.Z`, and let
`.github/workflows/release.yml` publish to PyPI, npm (OIDC) and the official MCP
Registry.

## License

MIT
