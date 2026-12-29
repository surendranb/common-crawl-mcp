# Fetching an archived page

`cc_get_page` pulls one capture's actual content from Common Crawl's WARC
files and extracts readable text.

## Two ways to call it

1. **By URL** — `cc_get_page(url="https://example.com/", collection="latest")`
   looks up the newest capture of that exact URL in the collection, then reads
   its WARC record. One index request + one small range download.
2. **By capture coordinates** — from any `cc_index_search` hit:
   `cc_get_page(filename="crawl-data/CC-MAIN-2025-30/.../00970.warc.gz", offset=32782301, length=1220)`
   skips the lookup entirely and is the fastest path when you already searched.

## What you get back

```json
{
  "collection": "CC-MAIN-2025-30",
  "url": "http://www.example.com/",
  "timestamp": "20250707195555",
  "http_status": 200,
  "content_type": "text/html",
  "title": "Example Domain",
  "text": "Example Domain\nThis domain is for use in illustrative examples ...",
  "text_chars": 800,
  "truncated": false,
  "record": {"filename": "...", "offset": 32782301, "length": 1220},
  "capture": {"url": "...", "status": 200, "mime": "text/html", "digest": "..."}
}
```

- `text` is HTML stripped of scripts/styles, whitespace-normalised and
  truncated to `max_chars` (default 6000, max 30000). `text_chars` is the
  untruncated length.
- Binary captures (PDF, images, archives) return metadata and WARC coordinates
  with an explanatory `note`; text extraction is not attempted.
- Captures are immutable: the same coordinates always return the same content.

## Cite it correctly

A capture is a snapshot, not the live page. Report the `url`, the `timestamp`
(UTC), the `collection`, and the fact that it is from Common Crawl. If the
capture's `http_status` is not 2xx, say so.

## Fetching a page that is not in the collection

If `cc_get_page(url=...)` reports no capture, run `cc_index_search` with
`match_type="domain"` or `"prefix"` and `collapse="urlkey"` to see which URLs
and captures exist, then call `cc_get_page` with the chosen hit's
`filename`/`offset`/`length`. Very old or never-crawled pages may simply not
be in Common Crawl; that is a coverage answer, not an error.
