# Interpreting this server's errors

Errors come back as a JSON object, never as an exception trace:

```json
{"error": "...", "error_type": "...", "error_class": "[TRANSIENT]", "hint": "...", "candidates": ["..."]}
```

`error_class` tells you how to react:

| error_class | When | What to do |
|---|---|---|
| `[INPUT_FIXABLE]` | Bad arguments: unknown `match_type`, unknown collection id, invalid timestamp, missing url/filename, out-of-range limit | Fix the argument using `candidates` / `hint` and retry once. Do not retry unchanged. |
| `[TRANSIENT]` | Timeout, HTTP 429, or HTTP 502/504 from the public index server | Wait briefly and retry the same call once. If it persists, narrow the query (exact URL, single collection, fewer filters, smaller limit) or try a different collection. |
| `[UPSTREAM]` | Unexpected upstream failure or an empty/unreadable response | Read the hint; if the query is unusual, simplify it. Do not invent results. |

## Common situations

- **`Unknown Common Crawl collection`** — `candidates` lists recent valid ids.
  Use `latest` or call `cc_list_collections`.
- **`No captures found`** (a normal result, not an error) — the response
  carries a `hint`. Try `match_type="domain"`/`"prefix"`, drop filters or
  timestamps, or try another collection.
- **`Common Crawl's index server returned HTTP 504`** — the public index is
  under load. Retry with backoff; cached queries succeed instantly.
- **`No capture found for <url>`** — the page is not in that collection.
  Search the domain to find nearby URLs, or try another collection.
- **`Capture is binary (...)`** — the capture is not text; metadata and WARC
  coordinates are still returned.
- **`Common Crawl rejected the query (HTTP 400)`** — malformed filter syntax
  or pattern; check the `hint` and simplify.

Never fabricate a capture, URL, timestamp, or page text when a tool errors.
Report what failed and what you tried.
