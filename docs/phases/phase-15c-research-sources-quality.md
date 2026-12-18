# Phase 15C: research tasks, sources, full text, identity, recommendation quality

Status: done (2026-12-19). Migration `0016`. Plan: [../PHASE_15_PLAN.md](../PHASE_15_PLAN.md) section 15C.
Code: `app/agents/search/`, `app/crawler/{pages,content}.py`, `app/processing/content_stage.py`, `app/research/`,
`app/identity.py`, `app/signals/{rules,eligibility}.py`, `app/matching/{scoring,facts}.py`, `app/evaluation/`,
`app/workers/research_worker.py`, admin pages `/admin/{signals,research,health}`.

## Search (₹0, optional)
- Private SearXNG in Compose (`--profile search`, image pinned by `SEARXNG_IMAGE_TAG`, no published port, secret
  `SEARXNG_SECRET`), used with `SEARCH_PROVIDER=searxng`, `SEARXNG_BASE_URL=http://searxng:8080`.
- `ResilientSearchProvider`: bounded retries for transient errors only (HTTP 429 is never retried), minimum interval
  between queries. `CachedSearchProvider`: results cached in `inference_cache` (`web_search`), errors never cached.
  Unresponsive upstream engines are reported as errors, never as "no results".
- Search results are leads only: a page is used only after it is fetched through the SSRF-safe fetcher and passes the
  ingest checks below. With search disabled, search-based tasks end `skipped` ("search provider unavailable").

## Sources
- New source types `sitemap` (Google News sitemap, as declared in the publisher's robots.txt) and opt-in listing pages
  (`news_website` / `press_release` / `brand_website` only with `crawl_config.crawl_listing = true`).
- Financial Express: the retired RSS/homepage entry now uses `https://www.financialexpress.com/news-sitemap.xml`
  (robots.txt-declared). Seeded additionally: afaqs! and exchange4media (sitemaps), ET BrandEquity, Mint Companies,
  Inc42, YourStory, MediaNama (RSS). All are fetched with robots.txt respected, per-host delays, conditional requests;
  `429`/`Retry-After` sets `rate_limited_until`. No CAPTCHA, login or paywall handling.
- Per-source health (`source_crawl_state.last_error`, `last_http_status`, `rate_limited_until`) in `/admin/health`.

## Full article text
- `ContentService` (rss-worker, after each crawl, and the `content_fetch` admin job): recent articles (≤
  `CONTENT_MAX_AGE_DAYS`) from sources with `fetch_full_text`, HTTPS, robots.txt, size/time limits, pinned IP.
  Extraction: JSON-LD `articleBody`, then `<article>` paragraphs. Pages marked paywalled
  (`isAccessibleForFree=false`) are stored as `unavailable` without text. Bounded attempts with backoff.
- `article_contents` stores text + hash; `content_stage` (article-processor, under the processing lock) extracts
  `source_field='content'` entities, relinks brands, joins/creates events and re-queues the article's signals.
  Re-runs are incremental by content hash.

## Signals and eligibility (ruleset `signals-rules-4`, policy `sp2-…`)
- Classification also reads up to 40 content sentences (first 6000 chars; never lead-sentence strength).
- `assess()` derives, from generic cue lexicons, the activity's **audience** (`consumer` / `business` / `mixed` /
  `unknown`, from the title / quote, not from incidental words elsewhere) and its **marketing relevance**
  (`direct` creator cues, `plausible`, `unlikely` for operational (repair, parental controls, recalls, outages) and
  industrial activities). Stored on events with `relevance_reasons`.
- Policy `reject_unlikely_marketing`: events whose evidence is only `unlikely` are rejected
  (`not_creator_marketing_activity` + cues). Manual decisions stay sticky.

## Matching (`m15.2`)
- A lead needs an evidence-backed rationale (`has_rationale`): semantic fit ≥ `rationale_min_semantic`, or a curated
  brand industry mapped with weight ≥ `rationale_min_category_weight`, or an inferred brand industry that the event
  text independently agrees with (`corroborated_industry_fit`). Otherwise `broad_category_only`.
- Event-text industries are used when brand industries are only inferred/empty (stops "Google = education").
- Business-audience events need a creator whose own profile serves businesses (`audience_mismatch_business`).
- `not_creator_marketing_activity` events produce no leads unless manually accepted.

## Identity
- `identity.py`: duplicate detection by name prefix / alias / same domain. Auto-merge only with the same domain,
  both brands verified or curated, plus a name/alias match; two curated brands are never auto-merged.
  Similar names alone are only listed (`/admin/identity/duplicates`).
- `merge_brands`: source names become target aliases, source set inactive with `merged_into_id`, `brand_merges` row,
  events re-evaluated, mentions relinked. Nothing is deleted. Admin merges are audited.

## Research worker (continuous)
- `research-worker`: every `RESEARCH_INTERVAL_SECONDS` recovers expired leases, plans (every
  `RESEARCH_PLAN_INTERVAL_SECONDS`, advisory lock) and runs up to `RESEARCH_TASKS_PER_CYCLE` tasks from
  `research_tasks` (claim `FOR UPDATE SKIP LOCKED` with a lease, bounded attempts, exponential backoff; one active
  task per `dedup_key`, so no overlapping jobs).
- Planner task kinds: `event_investigation` (pending events), `opportunity_validation`, `brand_enrichment`
  (provisional brands with inferred industries), `identity_resolution`, `niche_discovery` (creator categories with
  ≥ `RESEARCH_DEMAND_MIN_COUNT` creators: k-anonymous counts only, no creator data in queries),
  `brand_discovery` (rotating global queries, independent of demand) and `source_discovery`.
  Cooldown doubles after each consecutive empty result.
- Workflows are deterministic, bounded by per-task search/fetch budgets and never invent IDs (brand/event IDs come
  from the DB; a fabricated ID fails the FK). Ingest requires a title, a publication date inside the evidence window,
  the brand named on the page and a safe public URL. Found pages become ordinary articles of an inactive
  `research`-origin source, so they go through the same processing, signals and policy.
- Optional `RESEARCH_AGENT_PROVIDER=ollama`: the bounded discovery agent gets a task brief only when the workflow finds
  nothing; its web pages pass the same ingest checks. Traces store tool usage only, never reasoning.

## Admin
- `GET /admin/research`, `GET|POST /admin/research/tasks`, `GET /admin/research/tasks/{id}`,
  `POST /admin/research/tasks/{id}/cancel`, `GET /admin/source-health`, `GET /admin/identity/duplicates|merges`,
  `POST /admin/identity/merge`. All audited, schemas `extra="forbid"`. Pages: Signals (decisions, override), Research
  (queue, task traces), Health (sources, content coverage, identity).

## Evaluation
`python -m app.evaluation.quality [--json]` over `app/evaluation/quality_v1.jsonl` (62 synthetic, author-labelled
cases; regenerated by `build_quality_v1.py`). Results at release (2026-12-19):

| Area | Result |
|---|---|
| Signal detection (n=32) | P 0.833, R 0.714 |
| Creator-marketing opportunity | P 0.917, R 0.688; hard negatives 10/10; role accuracy 1.0; multilingual 0/2 |
| Industry (n=10) | accuracy 0.9, 1 abstained, 0 wrong |
| Identity (n=8) | suspected P 0.714 R 1.0; auto-merge P 1.0 R 0.4 |
| Aliases (n=6) | P 1.0 R 1.0 |
| Compatibility (19 pairs, no embeddings) | eligibility P 1.0 R 0.333; NDCG@3 1.0; MRR 1.0 |

Not tuned to the dataset; misses are listed by the runner. Accuracy on live crawled articles is unmeasured (no
independent ground truth).

## Verification (dev data, 2026-12-18/19)
- Before → after: articles 260 → 368; active brands 68 → 74; article-brand links 97 → 174; events 15 accepted / 19
  candidate / 1 rejected → 17 / 11 / 22; active leads 107 → 17 (withdrawn reasons: `broad_category_only` 84,
  `not_creator_marketing_activity`/`event_not_accepted` 57, `audience_mismatch_business` 27,
  `below_min_compatibility` 25); full text 61 fetched, 4 unavailable; 374 content-derived brand links; outbox 0.
- Sources: afaqs! sitemap 30 new articles, exchange4media 30, Financial Express sitemap 40.
- Research with live SearXNG (one cycle, 10 tasks, 171 s): 5 succeeded, 3 no_finding, 2 skipped (event already
  rejected). Ingested 5 articles (e.g. Hungama/T-Series FastTV on variety.com, Bisleri Origin on cnbctv18.com);
  verified official websites for OpenAI and Meta. Rejections: no publication date, outside window, HTTP 403/429.
- Apple repair, Meta parental controls and Caelux solar events are rejected by the generic relevance policy; Google
  and Adobe/DataQuark B2B tools produce no leads (no rationale / business audience).
- Resources (idle): research-worker ~65 MiB, searxng ~90 MiB, rss-worker ~100 MiB, article-processor ~0.9 GiB.

## Limitations
- English cue lexicons; passive phrasings ("named X brand ambassador"), "co-branded campaign" and first-product
  launches are missed; multilingual articles are not classified.
- Upstream engines behind SearXNG may rate-limit or block; results vary by engine availability.
- Many publisher pages lack machine-readable dates or return 403 to automated fetches; those are skipped.
- Without semantic embeddings for creators, compatibility recall is low; the lead drop above reflects stricter
  rationale requirements, not measured precision gains on live data.
- Auto-merge is conservative (recall 0.4 on the dataset); most duplicates need admin review.
