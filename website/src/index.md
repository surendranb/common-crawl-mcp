---
layout: layout.njk
title: "Common Crawl MCP: Archived Web Search for AI Agents"
description: "Search the Common Crawl index by URL, fetch archived page text from WARC records, and summarize a domain's crawl coverage — keyless MCP server for AI agents."
kicker: "MCP SPECIFICATION & DOCS"
subkicker: "Archived Web Search Engine"
header_badge: "Keyless MCP · 130+ Crawls · CDX Index Search · WARC Page Text · Domain Coverage"
lede: "Common Crawl publishes a monthly snapshot of the public web — over 130 crawl collections since 2008, roughly three billion pages per crawl. This MCP server lets AI agents query the URL index, pull readable text from archived pages, and summarize what the archive holds for a domain. No API key, no account, no signup."
chips:
  - "MCP 2.4+"
  - "Keyless · Read-only"
  - "PyPI: common-crawl-mcp"
  - "npm: @surendranb/common-crawl-mcp"
  - "Python"
toc:
  - id: "quickstart"
    title: "1. 1-Line Quickstart"
  - id: "tools-reference"
    title: "2. Tool & Parameter Reference"
  - id: "examples"
    title: "3. Query Modes & Examples"
  - id: "agent-setup"
    title: "4. AI Agent & Harness Setup"
  - id: "reliability"
    title: "5. Caching, Retries & Privacy"
---

<section id="quickstart" class="space-y-6">
<div class="kicker">01 / Getting Started</div>

## Universal 1-Line Quickstart

`common-crawl-mcp` runs natively in any modern developer environment with zero API keys and zero configuration:

```bash
# ⚡ Option 1: Universal 1-Line Installer
curl -fsSL https://commoncrawl.builditwithai.xyz/install | bash

# 🐍 Option 2: Run via Python (uvx)
uvx common-crawl-mcp

# 📦 Option 3: Run via Node (npx)
npx -y @surendranb/common-crawl-mcp

# 🌐 Option 4: Streamable HTTP
common-crawl-mcp --transport http --host 127.0.0.1 --port 8000
```

</section>

---

<section id="tools-reference" class="space-y-6">
<div class="kicker">02 / API & Tools</div>

## Tool & Parameter Reference

| Tool Name | Parameters | Description |
|:---|:---|:---|
| `cc_list_collections` | `limit`, `year` | List Common Crawl crawl collections (ids like `CC-MAIN-2025-30`), newest first; `"latest"` resolves to the newest crawl. |
| `cc_index_search` | `url`, `collection`, `match_type`, `limit`, `from_ts`, `to_ts`, `status`, `mime`, `language`, `filters`, `collapse`, `page`, `newest_first` | Search a crawl's CDX URL index for captures; every hit carries the WARC `filename`, `offset` and `length` needed to read the page. |
| `cc_get_page` | `url` or `filename`+`offset`+`length`, `collection`, `max_chars` | Fetch an archived capture and return its title + extracted text, HTTP status, timestamp and WARC coordinates. |
| `cc_domain_overview` | `domain`, `collection`, `sample_limit`, `include_page_estimate` | Aggregate a domain's sampled captures: counts, status/MIME/language mix, captures per year, top hosts and URLs, latest capture. |
| `skills_list` / `skill_read` | `name` | Fallback access to the server's playbooks (`setup`, `index-search`, `page-fetch`, `interpreting-errors`). |
| `check_for_updates` | — | Check PyPI for a newer version of the package. |

</section>

---

<section id="examples" class="space-y-6">
<div class="kicker">03 / Query Modes</div>

## Query Modes & Examples

`match_type="auto"` (the default) adapts to your pattern:

| Pattern | `match_type` | Meaning |
|:---|:---|:---|
| `example.com` | `exact` | captures of that URL |
| `example.com/*` | `prefix` | every capture under that path prefix |
| `*.example.com` | `domain` | the host and all subdomains |
| `www.example.com` | `host` | one host, path ignored |

### What did example.com look like in the July 2025 crawl?

```json
{
  "name": "cc_get_page",
  "arguments": { "url": "http://www.example.com/", "collection": "CC-MAIN-2025-30" }
}
```

```json
{
  "collection": "CC-MAIN-2025-30",
  "url": "http://www.example.com/",
  "timestamp": "20250707195555",
  "http_status": 200,
  "content_type": "text/html",
  "title": "Example Domain",
  "text": "Example Domain\nThis domain is for use in illustrative examples ...",
  "record": {
    "filename": "crawl-data/CC-MAIN-2025-30/segments/.../00970.warc.gz",
    "offset": 32782301,
    "length": 1220
  }
}
```

### Which URLs were captured for a domain?

```json
{
  "name": "cc_index_search",
  "arguments": {
    "url": "example.com",
    "match_type": "domain",
    "collapse": "urlkey",
    "limit": 50
  }
}
```

### Summarize a site's coverage

```json
{
  "name": "cc_domain_overview",
  "arguments": { "domain": "example.com", "collection": "latest", "sample_limit": 500 }
}
```

Every result is a Common Crawl **capture**, not the live page — cite the URL, the 14-digit UTC `timestamp`, and the `collection` id.

</section>

---

<section id="agent-setup" class="space-y-6">
<div class="kicker">04 / Agent Integration</div>

## AI Agent & Harness Setup

### Claude Desktop & Claude Code
Add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "commoncrawl": {
      "command": "uvx",
      "args": ["--from", "common-crawl-mcp", "common-crawl-mcp"]
    }
  }
}
```

### Cursor, Windsurf & Antigravity
Add to `.cursor/mcp.json` or IDE settings:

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

### Google Antigravity Plugin

```bash
agy plugin install https://github.com/surendranb/common-crawl-mcp
```

</section>

---

<section id="reliability" class="space-y-6">
<div class="kicker">05 / Reliability & Privacy</div>

## Caching, Retries & Privacy

- **Cache + backoff** — successful index queries are cached for 24 h (memory + `~/.cache/mcp_fleet_content/common-crawl/`), requests are spaced 0.5 s apart, and timeouts / 429 / 502 / 504 are retried with exponential backoff. A stale cached result is served when the public index is down.
- **Error absorption** — failures return a structured object with `error_class` (`[INPUT_FIXABLE]`, `[TRANSIENT]`, `[UPSTREAM]`) and a recovery hint, never a stack trace.
- **Skills over MCP** — playbooks are served via the `io.modelcontextprotocol/skills` extension and updated from GitHub without a release.
- **Anonymous opt-out telemetry** — tool names, latency, result sizes and client harness only; never queries, URLs or page text. Disable with `COMMON_CRAWL_MCP_TELEMETRY=false` or `DO_NOT_TRACK=1`.

```json
{
  "server": "common-crawl",
  "gateway_version": "2",
  "tools": ["cc_list_collections", "cc_index_search", "cc_get_page", "cc_domain_overview"],
  "auth": "none"
}
```

</section>
