# Phase 5: RSS crawl pipeline

_Moved verbatim from the former CLAUDE.md. Read only when working on this area._


Collects and normalizes articles from the **active `rss` sources** of the registry. Articles are
inputs for future discovery/signal phases. **Not** in this phase: AI/LLMs, classification, brand
extraction, full-page scraping, embeddings, matching. No paid or cloud services.

### Architecture

```
rss-worker container (python -m app.workers.rss_worker)      same image as backend, no ports
  └─ every RSS_CRAWL_INTERVAL_SECONDS: run_cycle()
       ├─ pg_try_advisory_lock(CRAWLER_LOCK_KEY)  ── held? skip cycle (no overlap, any process/host)
       ├─ close runs left 'running' by a killed worker  → failed "interrupted"
       ├─ sources: source_type='rss' AND is_active ORDER BY priority DESC, name
       └─ per due source (failures isolated; one source never stops the cycle):
            robots.txt ─► fetch (SSRF-pinned httpx, conditional GET) ─► parse (feedparser on bytes)
            ─► normalize (bs4 text, URL identity, UTC dates, hash) ─► persist (ON CONFLICT DO NOTHING)
            ─► crawl_runs + source_crawl_state
```

| Module (`backend/app/crawler/`) | Responsibility |
|---|---|
| `config.py` | `CrawlerSettings` (env only; does not need `JWT_SECRET`) |
| `netsafe.py` | SSRF policy, public-address DNS validation, pinned network backend/transport |
| `fetch.py` | `FeedFetcher`: timeouts, retries/backoff, 429/Retry-After, redirects, size/time limits, politeness |
| `robots.py` | robots.txt (RFC 9309) per origin per cycle, Crawl-delay |
| `parse.py` | feedparser over `BytesIO` (never fetches), entity-declaration rejection, entry cap |
| `normalize.py` | text cleaning, article URL normalization, dates, content hash |
| `store.py` | idempotent inserts with per-row savepoints |
| `service.py` | `RssCrawler`: cycle lock, due-ness/backoff, per-source lifecycle, run history |
| `app/workers/rss_worker.py` | CLI/daemon: readiness wait, schedule, signals, `--once`, `--force` |

The crawler never imports FastAPI and shares only `app.models`, `app.db.normalize_database_url`
and `app.normalization` with the API.

### Schema (migration `0004`)

**`articles`** (shared platform data, no `user_id`)

| Column | Notes |
|---|---|
| `id` UUID PK | |
| `source_id` → `sources.id` | NOT NULL, `ON DELETE RESTRICT` (sources are disabled, not deleted) |
| `title` | NOT NULL, plain text, ≤ 500 chars (CHECK) |
| `summary` | nullable plain text, ≤ 2000 chars written (CHECK allows 4000) |
| `url` | original absolute link as published (tracking params and fragment kept) |
| `normalized_url` | NOT NULL, **`UNIQUE` (`uq_articles_normalized_url`)** = article identity |
| `external_id` | RSS `guid` / Atom `id`, ≤ 1024 chars |
| `published_at` | timestamptz UTC, **NULL when the feed has no valid date** (never invented) |
| `content_hash` | SHA-256 hex of normalized `title + \x1f + summary`; indexed, **not unique** |
| `fetched_at` | timestamptz of the crawl that first stored the article |
| `created_at` | timestamptz, DB default `now()` |

Indexes: `ix_articles_source_id_published_at (source_id, published_at)` (also serves plain
`source_id` lookups, so there is no separate `source_id` index), `ix_articles_published_at`,
`ix_articles_fetched_at`, `ix_articles_content_hash`. The unique constraint provides the
`normalized_url` index.

**`source_crawl_state`**: one row per crawled source, separate from source configuration:
`source_id` (PK, FK, CASCADE), `etag`, `last_modified` (raw HTTP-date, echoed verbatim),
`last_attempted_at`, `last_successful_at`, `consecutive_failures` (≥ 0), `updated_at`.

**`crawl_runs`**: append-only history, one row per attempt: `id`, `source_id` (FK, RESTRICT),
`started_at`, `finished_at`, `status` (`running|success|not_modified|partial_failure|failed`, CHECK;
`finished_at IS NULL` exactly while running), `http_status`, `entries_found`, `articles_inserted`,
`duplicates_skipped`, `invalid_entries` (all ≥ 0), `error_message` (sanitized: no query strings, no
control characters, ≤ 500 chars). Indexes on `(source_id, started_at)`, `started_at`, `status`.

Run status meanings:

| Status | When |
|---|---|
| `success` | Feed fetched and parsed; every entry stored or recognised as duplicate (empty feeds too) |
| `not_modified` | HTTP 304: nothing parsed |
| `partial_failure` | At least one entry stored/duplicate, and some entries invalid (or over `RSS_MAX_ENTRIES_PER_FEED`) |
| `failed` | Fetch error, robots.txt disallow, malformed feed, no usable entries, or DB failure |

### Per-source lifecycle and transactions

1. **Begin** (own transaction): insert `crawl_runs(status='running')`, set `last_attempted_at`.
2. **robots.txt**, then **fetch** with the stored validators. No DB transaction is open during HTTP.
3. **Parse + normalize** in memory. Invalid entries are counted and skipped.
4. **Persist** (one transaction): every article `INSERT … ON CONFLICT (normalized_url) DO NOTHING`
   inside its own SAVEPOINT. Then, **in the same transaction**, run counts/status and the new
   `etag` / `last_modified` / `last_successful_at`, `consecutive_failures = 0`. One commit.
   If anything fails, everything rolls back: **validators never advance past unsaved articles**, so
   the next run re-fetches the full feed.
5. **Failure** (own transaction): run → `failed` + sanitized message, `consecutive_failures + 1`.
   Sources are **never auto-disabled**.

Scheduling: a source is due when `now - last_attempted_at ≥ RSS_MIN_SOURCE_INTERVAL_SECONDS ×
2^consecutive_failures` (capped at 6 h). `--force` ignores this. One cycle runs at worker start, then
one every `RSS_CRAWL_INTERVAL_SECONDS` after the previous cycle ends.

### HTTP fetching and retries (`fetch.py`)

- httpx, HTTP/1.1, **TLS verification always on** (certifi CA bundle + hostname check),
  `trust_env=False` (environment proxies ignored), descriptive `RSS_USER_AGENT`.
- Timeouts: connect `RSS_CONNECT_TIMEOUT_SECONDS`, read/write `RSS_REQUEST_TIMEOUT_SECONDS`, plus a
  hard per-attempt deadline (connect + 3 × read) against slow-drip bodies.
- **Retried** (≤ `RSS_MAX_RETRIES`, delay `RSS_RETRY_BACKOFF_SECONDS × 2^(n-1)` + ≤ 25 % jitter, max 60 s):
  timeouts, connection errors, DNS failures, 408, 500, 502, 503, 504.
- **429**: waits `Retry-After` (seconds or HTTP-date) if ≤ `RSS_MAX_RETRY_AFTER_SECONDS`; longer → the run
  fails now and the source backs off (no hammering, no bypass).
- **Not retried**: other 4xx (401/403/404/410/451…), TLS certificate failures, unsafe destinations,
  oversized responses, malformed encodings, too many redirects.
- **Size**: `Content-Length` > `RSS_MAX_RESPONSE_BYTES` is refused up front; streamed bodies are cut off
  at the limit (counted after decompression, so gzip bombs are bounded).
- **Politeness**: ≥ `RSS_PER_HOST_DELAY_SECONDS` between requests to one host (robots Crawl-delay may
  raise it, ≤ 60 s); sources are processed sequentially.
- **Conditional GET**: sends `If-None-Match` / `If-Modified-Since` from `source_crawl_state`; **304 → no
  parsing**, run `not_modified`. Validators are stored only after a successful persist (see above).
- **robots.txt** (`RSS_RESPECT_ROBOTS_TXT=true`): fetched once per origin per cycle; 4xx = no
  restrictions, 5xx/unreachable = skip the source this cycle (RFC 9309).
- Log lines never contain query strings, credentials or bodies (`logfmt.safe_url`); the `httpx` and
  `httpcore` loggers are set to WARNING because they would log full URLs.

### SSRF protection (`netsafe.py`)

Registered URLs are admin-controlled but still treated as untrusted:

1. **URL policy on every request and every redirect hop**: `http`/`https` only; no credentials; no IP
   literals; no `localhost`, `.local`, `.internal`, `.localhost`, `.lan`, single-label names (so Docker
   service names such as `backend` or `postgres` are rejected); ports 80/443/8080/8443 only;
   https→http downgrade redirects refused; ≤ `RSS_MAX_REDIRECTS` hops.
2. **DNS validation**: the host must resolve, and **every** address must be public. Loopback, RFC 1918,
   CGNAT, link-local (incl. `169.254.169.254` metadata), multicast, reserved, unspecified, documentation
   ranges, IPv6 ULA/link-local, and IPv4 embedded in IPv6 (mapped, 6to4, NAT64; Teredo blocked) all fail.
3. **Pinning against DNS rebinding**: `PinnedTransport` swaps httpx's connection pool for one whose
   `PinnedNetworkBackend` resolves + validates again **at connect time** and opens the socket to the
   validated IP. TLS SNI and certificate verification still use the hostname.
4. **Content safety**: feeds are parsed from bytes only; `<!ENTITY` declarations are rejected and
   feedparser disables external entities; nothing from feeds is executed; HTML is reduced to text.
   Limits on bytes, entries per feed (`RSS_MAX_ENTRIES_PER_FEED`) and field lengths.

Remaining network limitations (before production): see "Known limitations" below. In particular,
egress is not restricted at the network layer.

### URL normalization and deduplication

- Article links are resolved against the feed's **final** URL (after redirects); feed `xml:base` is honoured.
- `normalized_url` = registry `normalize_url` (lowercase scheme/host, IDNA, default port and fragment
  dropped, public host only) + removal of tracking parameters (`utm_*`, `fbclid`, `gclid`, `dclid`,
  `gbraid`, `wbraid`, `msclkid`, `yclid`, `twclid`, `ttclid`, `li_fat_id`, `igshid`, `mc_cid`, `mc_eid`,
  `_hsenc`, `_hsmi`, `mkt_tok`, `oly_*`, `vero_id`, `_ga`, `_gl`, `s_cid`). Every other parameter is kept
  byte-for-byte and in order; path case and trailing slashes are kept. `http` and `https` stay distinct.
- **Dedup = the unique constraint**: `INSERT … ON CONFLICT DO NOTHING`; there's no read-then-write. Concurrent
  writers block on the unique index and the loser inserts nothing. First writer wins; later entries never
  overwrite title/summary/dates.
- `content_hash` is for future near-duplicate work; identical titles across unrelated articles are allowed.
- **Deferred**: cross-domain syndicated copies (same story on two domains), canonical-link resolution,
  and semantic duplicates are later-phase work. Today they become separate rows.

Text normalization: BeautifulSoup (`html.parser`) strips markup and drops `script/style/noscript/
template/iframe/object/svg`. Entities are decoded, with one extra pass for double-escaped feeds
(`&amp;amp;`). Control and zero-width characters are removed. The text is NFC-normalized, whitespace
is collapsed, and long fields are truncated at a word boundary with `…`. Dates come from
feedparser's `published_parsed` only, converted to UTC. Atom `<updated>` is **not** used as a
publication date. Dates before 1995 or more than 2 days in the future become NULL.

### Worker (Docker Compose service `rss-worker`)

- Built from `./backend` (`dev` target, same dependencies as the API), `command: python -m app.workers.rss_worker`,
  `RUN_MIGRATIONS=false`, depends on healthy `postgres` and `backend`; then **waits until
  `alembic_version` equals the code's head** (bounded by `RSS_STARTUP_TIMEOUT_SECONDS`).
- **Overlap prevention**: in-process the loop is sequential; across processes `pg_try_advisory_lock`
  on a dedicated connection. A manual `--once` while a cycle runs exits with code **75** and touches nothing.
- **SIGTERM/SIGINT**: stop flag set; sleeps and retry waits wake immediately; the source in progress
  finishes (bounded by HTTP timeouts); the engine and HTTP client are closed. `stop_grace_period: 60s`.
- Recoverable errors (a source failing, the DB briefly unavailable during a cycle) are logged and the
  schedule continues.

```bash
docker compose logs -f rss-worker                                         # scheduled crawler output
docker compose exec rss-worker python -m app.workers.rss_worker --once    # one cycle now (due sources)
docker compose exec rss-worker python -m app.workers.rss_worker --once --force   # all active RSS sources now
docker compose restart rss-worker                                         # after code changes (no auto-reload)
docker compose stop rss-worker                                            # pause crawling
```

### Inspecting articles and crawl history

```bash
docker compose exec postgres psql -U sponsorship -d sponsorship_intel
```
```sql
-- Latest articles with source
SELECT s.name, a.published_at, a.title, a.normalized_url
FROM articles a JOIN sources s ON s.id = a.source_id
ORDER BY a.published_at DESC NULLS LAST LIMIT 20;

-- Articles per source
SELECT s.name, count(*), count(a.published_at) AS dated, max(a.fetched_at) AS last_fetched
FROM articles a JOIN sources s ON s.id = a.source_id GROUP BY s.name;

-- Recent crawl runs
SELECT s.name, r.started_at, r.status, r.http_status, r.entries_found, r.articles_inserted,
       r.duplicates_skipped, r.invalid_entries, r.error_message, r.finished_at - r.started_at AS took
FROM crawl_runs r JOIN sources s ON s.id = r.source_id ORDER BY r.started_at DESC LIMIT 20;

-- Source health
SELECT s.name, s.is_active, st.consecutive_failures, st.last_attempted_at, st.last_successful_at,
       st.etag IS NOT NULL AS has_etag, st.last_modified
FROM sources s LEFT JOIN source_crawl_state st ON st.source_id = s.id
WHERE s.source_type = 'rss' ORDER BY s.priority DESC;

-- Possible duplicate content across URLs (input for future dedup work)
SELECT content_hash, count(*) FROM articles GROUP BY 1 HAVING count(*) > 1;
```

### Live verification (2026-12-17)

Sources: **Social Samosa** (`https://www.socialsamosa.com/rss`) and **The Hindu: Business**
(`https://www.thehindu.com/business/feeder/default.rss`), both registered and verified in Phase 4,
both allowed by their robots.txt. Financial Express has no verified feed and is a `news_website`, so
it was not crawled.

| Run | Social Samosa | The Hindu: Business |
|---|---|---|
| 1 (scheduled at worker start) | 200, 50 found, **50 inserted** | 200, 60 found, **60 inserted** |
| 2 (`--once`, not forced) | not due, no request | not due, no request |
| 3 (`--once --force`) | **304 Not Modified** (`If-Modified-Since`) | 200 (ignores conditional headers), **60 duplicates, 0 inserted** |

Neither feed sends an `ETag`; both send `Last-Modified`. Only Social Samosa answers 304. Result:
110 articles, 110 distinct `normalized_url`s, all with `published_at`, no HTML, entities or
whitespace runs left.

### Future: distributed scheduling

The worker is one synchronous process, which is enough for tens to hundreds of feeds. When scale
requires more, the existing seams make it possible to move without changing the data model:
- `crawl_source()` becomes the task body;
- the advisory lock becomes per-source locks or `SELECT … FOR UPDATE SKIP LOCKED` over a
  `source_crawl_state.next_due_at` column;
- the schedule loop becomes a queue or scheduler. A Postgres-backed queue is enough before reaching
  for Redis or Celery.

Per-host rate limits would then need shared state (a DB table or token bucket), because
today's are in process memory.

