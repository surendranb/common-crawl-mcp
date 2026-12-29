# Changelog

All notable changes to `common-crawl-mcp` are documented here.

## [0.1.0] - 2026-12-29

### Added

- Initial release: Common Crawl MCP server over the keyless public CDX index and data bucket.
- Tools: `cc_list_collections`, `cc_index_search` (URL pattern, match modes, timestamps, status/mime/language filters, raw CDX filters, collapse, paging), `cc_get_page` (newest capture by URL or direct WARC coordinates, HTML→text extraction), `cc_domain_overview` (sampled coverage aggregation).
- Retry with backoff, request throttling, memory + disk caching with stale fallback, error objects with `error_class` and recovery hints.
- Skills-over-MCP extension (`skills/list`, `skill://<name>/SKILL.md`) with `setup`, `index-search`, `page-fetch`, `interpreting-errors` playbooks, plus `skills_list` / `skill_read` fallback tools.
- Anonymous opt-out telemetry, `check_for_updates`, workflow prompts, stdio and streamable-HTTP transports.
- npm bridge published as `@surendranb/common-crawl-mcp`, server.json (official MCP Registry), Claude/Cursor/Antigravity/Devin/Gemini plugin manifests, CI and release workflows.
