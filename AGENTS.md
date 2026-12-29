# AGENTS.md — Agent Operating Manual

> **For AI Agents (Claude Code, Cursor, Codex, Gemini, Antigravity, OpenCode, Aider) connecting to or executing `common-crawl-mcp`.**

---

## ⚡ 1. Fast Install & Client Wiring (Start Here)

```bash
# 1-Line Universal Auto-Installer (claude code, cursor, claude desktop, windsurf, vscode, opencode)
curl -fsSL "https://commoncrawl.builditwithai.xyz/install" | bash

# Or launch directly via stdio:
uvx common-crawl-mcp
npx -y @surendranb/common-crawl-mcp

# Or serve streamable HTTP:
common-crawl-mcp --transport http --host 127.0.0.1 --port 8000
```

### Client Config Snippet (`mcp.json` / `claude_desktop_config.json`)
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

---

## 📖 2. What This Repo Is

An MCP server over **Common Crawl** — the public web archive of ~3 billion pages per
monthly crawl, 130+ crawl collections since 2008.

### Primary Tools Available:
- `cc_list_collections`: List crawls (newest first), optionally by `year`; resolves the `latest` id.
- `cc_index_search`: Search one crawl's CDX URL index by exact URL, prefix, host or domain, with timestamp range, `status`, `mime`, `language`, raw CDX `filters`, `collapse`, paging and `limit`.
- `cc_get_page`: Fetch an archived capture's readable text (title + body) by `url` (newest capture) or by the WARC `filename` + `offset` + `length` from a search hit.
- `cc_domain_overview`: Aggregate a domain's sampled captures — status/MIME/language mix, years, top hosts and URLs, latest capture.

---

## 👤 3. How to Handle the Human

- **Zero Credentials Needed**: The public index (`index.commoncrawl.org`) and data bucket (`data.commoncrawl.org`) are keyless and open.
- **Cite captures accurately**: always give the capture URL, the 14-digit UTC `timestamp`, and the `collection` id — and say it is a Common Crawl capture, not the live page.
- **Empty results are answers**: a site with no captures in a collection is a coverage fact, not an error. Try another collection or match mode before concluding.

---

## ⚠️ 4. Quirks & API Landmines (Zero-Hallucination Rules)

1. **The index server is flaky under load** — HTTP 502/504 is normal. The server retries with backoff and caches results; `[TRANSIENT]` errors should be retried once with a narrower query.
2. **Exact matching uses Common Crawl's canonical URL form** — `http://example.com/`, `https://www.example.com/` and `example.com/page` are different patterns. Use `match_type="domain"`, `"host"` or `"prefix"` when unsure.
3. **`collection="latest"` defaults everywhere** — pass an older `CC-MAIN-YYYY-WW` id for historical questions (`cc_list_collections(year=...)`).
4. **`cc_get_page` text is truncated at `max_chars`** — the response says `truncated` and `text_chars` gives the full length.
5. **Binary captures (PDF, images)** return metadata and WARC coordinates with a `note`; no text extraction is attempted.
6. **Skills first**: when the client advertises `io.modelcontextprotocol/skills`, use `skills/list` + `skill://<name>/SKILL.md`; otherwise use `skills_list` / `skill_read`.
