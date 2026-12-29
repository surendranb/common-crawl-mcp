# Searching the Common Crawl index

`cc_index_search` queries one crawl collection's CDXJ index: the list of every
URL capture Common Crawl recorded in that monthly crawl (~3 billion pages per
crawl).

## Choose a match mode

| You have | Pass | Meaning |
|---|---|---|
| A full URL / host you want exactly | `match_type="auto"` (default) on `example.com` | exact lookup |
| A wildcard pattern | `url="example.com/*"` | prefix match on that path |
| A whole domain (all subdomains) | `url="example.com", match_type="domain"` or `url="*.example.com"` | every capture under the domain |
| One host only | `url="www.example.com", match_type="host"` | ignores the path |

`match_type="auto"` treats `*.example.com` as `domain`, any other `*` as
`prefix`, and a bare URL as `exact`.

## Narrow before you widen

- **Time**: `from_ts` / `to_ts` accept `YYYY`, `YYYYMM`, `YYYYMMDD` or 14-digit
  UTC timestamps. `to_ts="2024"` means the end of 2024.
- **Status / type / language**: `status=200`, `mime="text/html"`,
  `language="eng"`.
- **Raw CDX filters**: `filters=["=url:.*\\.pdf$"]`, `filters=["!status:404"]`.
  Syntax is `[!][=|~]<field>:<expression>`.
- **Dedupe**: `collapse="urlkey"` returns roughly one capture per URL;
  `collapse="digest"` drops identical content.
- **Size**: `limit` defaults to 25 (max 1000). If `truncated` is true, narrow
  the query rather than asking for thousands of rows at once.

## Collections

Default is `collection="latest"`. Other ids look like `CC-MAIN-2025-30`
(short form `2025-30` works). `cc_list_collections(year=2024)` lists older
crawls. Common Crawl runs monthly crawls back to 2008; each collection is
immutable once published.

## Reading the results

Each hit is a capture, not a page version:

```json
{"url": "https://example.com/", "timestamp": "20250707195555", "status": 200,
 "mime": "text/html", "length": 1220, "offset": 32782301,
 "filename": "crawl-data/CC-MAIN-2025-30/segments/.../00970.warc.gz"}
```

- `timestamp` is UTC `YYYYMMDDhhmmss`.
- `filename` + `offset` + `length` is the exact pointer to the WARC record for
  `cc_get_page`.
- `status` is the HTTP status at capture time; `status` may be absent for some
  records.

## When results are empty

1. Try `match_type="domain"` (captures may sit on `www.` or another subdomain).
2. Drop `from_ts`/`to_ts`, `status`, `mime`, `language` filters.
3. Try an adjacent collection or `collection="latest"`.
4. Remember exact matching is against Common Crawl's canonical URL form —
   `https://www.example.com/page/` and `http://example.com/page` are different.

## Notes on latency

The public index server is intermittently slow and answers HTTP 502/504 under
load. The server retries automatically with backoff and caches every successful
query (24h by default), so repeating the same call is cheap. If a call still
returns `[TRANSIENT]`, pause and retry with a narrower query.
