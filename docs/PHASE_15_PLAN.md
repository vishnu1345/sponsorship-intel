# Phase 15 plan: automated brand discovery to lead pipeline

Renumbered 2026-12-18: this plan was "Phase 15A–C" and is now **Phase 15A–C**; privacy and security hardening moved to
Phase 16. Status: **15A done** (see [phases/phase-15a-brand-discovery.md](phases/phase-15a-brand-discovery.md)), **15B done**
(see [phases/phase-15b-signals-events-eligibility.md](phases/phase-15b-signals-events-eligibility.md)), **15C done**
(see [phases/phase-15c-research-sources-quality.md](phases/phase-15c-research-sources-quality.md)), **15D done** (reliability, fair
scheduling, explainability, test-data isolation: [phases/phase-15d-pipeline-reliability.md](phases/phase-15d-pipeline-reliability.md)). Sections 1–2 are the original read-only diagnosis (2026-12-18, before 15A).
Goal: previously unknown brands and sponsorship opportunities are found, verified and made eligible for creator matching without a
manually maintained brand registry or per-event approval.

## 1. Current architecture and confirmed bottlenecks
Flow: `rss-worker` (`workers/rss_worker.py`, `crawler/service.py`) → `articles` → `article-processor` (`workers/article_processor.py`,
`processing/service.py: process_batch/_persist`) → `article_embeddings`, `article_duplicate_links`, `article_entities`, `article_brands`,
`events`/`event_articles` (`processing/events.py: assign_event`) → manual review (`matching/review.py`, `agents/review.py`) →
`matching-worker` (`matching/*`) → `leads`.

Bottlenecks (all verified in code/DB):
1. **Brand linking needs a registered brand.** `processing/entities.py` `BrandLexicon` matches only ACTIVE `brands`/`brand_aliases`; NER (spaCy `en_core_web_sm`,
   ORG/PRODUCT only) results with no match are stored as `article_entities.resolution='unresolved'` and then never read. Nothing creates or proposes brands.
2. **`discovery_candidates` cannot create brands.** `agents/validation.py` resolves proposed brands against the registry "never created";
   `matching/review.py: promote_candidate` returns `None` when `brand_id` is null.
3. **Events need an existing brand and ≥2 similar articles** (`assign_event`); status is always `candidate`; no signal-type classification, no intent.
4. **Manual acceptance is mandatory.** Matching reads only `events.status='accepted'` (`matching/facts.py:78`, `matching/inputs.py:61`); accepted only via
   `python -m app.matching.review accept` or accepting a candidate for a registered brand.
5. **No re-link path.** `--reprocess-stale` (`ArticleProcessor.requeue`) re-queues only articles whose `processing_version` differs; adding brands changes nothing.
   Re-extraction is believed idempotent (upserts on `uq_article_entities_mention`, `uq_article_brands_article_brand`, `already_member`) but only re-queue is tested
   (`tests/test_processing_pipeline.py::test_requeue_stale_versions`); re-link was NOT executed.
6. **Agent** (`agents/orchestrator.py`, `tools.py`, `config.py`): qwen3:1.7b on CPU, 20-40 s/call, 300 s budget; search provider `disabled`; tools never read `article_entities`;
   last real run (`59bcecc4…`) called `search_events` 6× on an empty table, one with a model-invented `brand_id` that was not rejected (tool args are not checked against `ledger.seen_brand_ids` for `search_events`);
   dedupe guard only catches exact repeats; manual start only (no scheduler).
7. **Source config:** Financial Express is `source_type='news_website'` (homepage URL); the crawler selects only `source_type='rss'` (`crawler/service.py:208`) so it has never been crawled (0 `crawl_runs`).

## 2. Real-data baseline (dev DB, 2026-12-18)
Active real brands 3 (boAt, Mamaearth, Zivame; all `seed`; plus 9 inactive E2E brands) · articles 148 (The Hindu: Business 82, Social Samosa 66) ·
`article_entities` 745, all `unresolved` (730 organization, 15 product; 455 distinct org names) · `article_brands` 0 · `discovery_candidates` 0 · `events` 0 · `leads` 0.
`processing_version`: 112 articles on the older embedding model (`all-MiniLM-L6-v2`), 36 on `paraphrase-multilingual-MiniLM-L12-v2`.
Representative real brands among unresolved: Nykaa (article "Nykaa ropes in three Gen Z consumers as new Faces of Nykaa"), Curlsense ("The Curl Nation signs Sanya Malhotra brand ambassador for Curlsense"),
Flipkart, Canva, Deloitte India, Bank of Baroda, MX Player. Noise (must be filtered): AI, EU, Rupee, IPO, Sensex, BSE Sensex, CMO, FII, FTA, APAC, Chennai, Digital, "Business Premium", "Founder and Partner", "Digital Head".
Entity rows carry: article_id, name, normalized_name, entity_type, spacy_label, source_field, start/end offsets, extraction_method. No confidence, no context/role.

## 3. Reusable components
- Crawl/processing/embeddings/duplicates; `article_entities` (already holds the raw mentions with offsets) and `article_brands.evidence_entity_id`.
- Brand registry rules: `registry_service.py` (identity conflicts by normalized name + `canonical_domain`), `routers/brands.py: create_brand` handler, `normalization.py`, `brand_taxonomy_terms` (industries/business models), `brand_niches`,
  `brands.discovery_method` (add a new value for automatic), `refresh_entity_embeddings` (embeds new active brands each cycle).
- SSRF-safe fetcher + robots (`crawler/fetch.py`, `netsafe.py`, `robots.py`) for website verification; `agents/web.py`.
- Agent evidence validation (`agents/validation.py`, `ledger.py`, `untrusted.py`); `discovery_candidates`/`discovery_evidence`; `agents/search/searxng.py` provider (exists, unconfigured).
- Matching/scoring (`matching/*`, intent from `signal_type`), `leads`, digests, feedback.
- Admin: session admin role (`admin_auth.py`, `users.is_admin`), `admin_audit_log` (`audit.record`), `admin_jobs` queue (`jobs.py`; kinds `crawl|rescore`, one active per kind, run inside worker loops via `jobs.wait_and_run`), admin console routes (`routers/admin.py`).
- Security rules to keep: no paid services, local models only; untrusted external text escaped; SSRF-safe fetch only; tenant isolation; audit sensitive actions; idempotent restart-safe workers (advisory locks, claim tokens).

## 4. Integration points
### 15A: brand discovery, verification, enrichment, linking (DONE: as built, see the phase doc)
- New aggregation of `article_entities` (unresolved ORG/PRODUCT) by `normalized_name`: article count, source diversity, context words from title/summary (e.g. "signs", "launches", "ambassador", "campaign"); stoplist/heuristics for noise (acronyms, places, indices, job titles, generic nouns).
- New table (migration 0014+), e.g. `brand_candidates` (normalized_name, display name, evidence entity ids, article count, status `new|verified|rejected|registered`, score parts, website, verification result, timestamps). Additive only.
- Verification via SSRF-safe fetch of a candidate website (derive from article links/known-domain lookup; no guessing/probing beyond a single robots-respecting homepage check), name-on-page check, `canonical_domain`.
- Registration: call the same registry path as `create_brand` (identity conflicts, aliases) with `discovery_method='auto'` + provenance; industry from article source context/keywords; embeddings come for free from `refresh_entity_embeddings`.
- Linking: (a) incremental: lexicon already reloaded per batch; (b) historical: re-link from stored `article_entities` (SQL/relink job using `BrandLexicon.resolve`) rather than re-running spaCy; then `assign_event`. New admin job kind `relink` (extend `ADMIN_JOB_KINDS` + CHECK constraint, partial unique index already per kind) run by `article-processor`. Must be idempotent and verified by tests.
- Admin UI: candidate list with approve/reject/override (audited) for the low-confidence band; auto-register above a documented threshold.

### 15B: signal classification, single-source events, auto eligibility
_Done; as built, provisional brands may qualify when named in their evidence, and a moderate signal needs independent corroboration (see the phase doc)._
- Classify articles per linked brand into `agents/signals.py: SIGNAL_TYPES` using rules + local model fallback with Pydantic-validated output and quoted evidence (reuse Phase 12 validation pattern); store type, evidence quote/offsets, method, confidence band.
- Allow single-article events when the signal is strong (explicit campaign/launch/ambassador/collaboration phrase) while keeping the ≥2 rule for weak signals; keep `assign_event` grouping for dedupe.
- Eligibility policy: auto-set `events.status='accepted'` (`review_notes` = auto policy version, new `origin`/`review_source` field) only when brand is verified/active, evidence quote verified verbatim, signal strong, source reputable; everything else stays `candidate` for manual review. Never auto-set `creator_collaboration_confirmed`. Keep manual override/reject in `matching/review.py` and admin UI; audit.
- Matching needs no change (reads `accepted`); scoring already uses `signal_type`.

### 15C: agent reliability, sources, search, orchestration
- Agent: validate tool args against the run ledger (reject unseen `brand_id`), add tools over `article_entities`/`brand_candidates`, stop on repeated empty results, prefer deterministic pipeline; model needs ≥6-8 GB Docker memory or a larger local model; keep `OLLAMA_NUM_CTX=3072` on 4 GB hosts.
- Search: deploy SearXNG (compose profile, local/free), set `SEARCH_PROVIDER=searxng`, `SEARXNG_BASE_URL`; results remain leads, never verification.
- Sources: fix Financial Express (use its RSS feed URL as `source_type='rss'` or add a `news_website` crawler); add more RSS sources via admin console; per-source health in `/admin/sources`.
- Orchestration: scheduled stages (crawl → process → discover/verify brands → relink → classify → auto-eligibility → match → digest) with job status in `admin_jobs`, backoff, per-stage budgets, and an admin "pipeline health" view (counts at each stage).

## 5. Dependencies, migration and compatibility risks
- Order: 15A → 15B → 15C (15B needs registered brands; 15C scales and schedules both). 15A relinking is the first deliverable that makes existing data useful.
- Migrations additive: new `brand_candidates`, signal/evidence columns on `events`/new table, extend `ck_admin_jobs_kind`; keep `CREATE EXTENSION IF NOT EXISTS vector`. Do not edit applied migrations (latest `0013`).
- Risks: false-positive auto brands/events (mitigate with stoplists, thresholds, verification, audit + easy deactivate); re-link double-counting (rely on unique constraints, add tests); `PIPELINE_VERSION`/`processing_version` changes would trigger mass re-queue; embedding-version split (112/36) means `--reprocess-stale` re-embeds 112 articles; worker containers must be restarted after code changes (already bit us in Phase 14); small-model NER quality (`en_core_web_sm`, English only); Hindi/regional content unsupported.
- Existing manual flows (`app.matching.review`, `app.agents.review`, admin console) must keep working; auto-accepted events must be distinguishable and reversible.

## 6. Acceptance criteria (end to end)
Historical: on the 148 existing articles (no new crawl), running the pipeline registers verified real brands (e.g. Nykaa, Curlsense) and not noise (AI, EU, Sensex, IPO); `article_brands` rows appear without re-running spaCy; ≥1 strong-signal event is created from a single article; qualifying events become `accepted` automatically with recorded policy/evidence; ≥1 lead appears for a matching synthetic creator; re-running every stage changes nothing (idempotent counts).
Future/unseen: a new article about a brand never seen before (not in registry) flows from crawl to a lead with no manual step, with verification result and audit trail; a noise/unverifiable name stays unregistered; low-confidence items land in the admin review queue; auto decisions can be reversed in the admin UI.
Quality/safety: tests for each stage (unit + pipeline + API + authorization), `-W error` backend suite and frontend checks pass, CI green, no paid services, SSRF-safe fetches, no secrets/PII in logs, restart-safe workers.

## 7. Current limitations (carry into the work)
- Web search is **disabled** (`SEARCH_PROVIDER=disabled`; SearXNG unconfigured).
- Financial Express misconfigured as `news_website`; only 2 sources produce articles; most registry sources inactive.
- Local inference: qwen3:1.7b is slow on CPU (20-40 s/call) and OOM-killed at `OLLAMA_NUM_CTX=8192` on a 4 GB VM; the agent reliably times out and can hallucinate ids.
- Every event requires **manual acceptance** today; discovery candidates for unregistered brands cannot become events.
- NER is English-only `en_core_web_sm`; unresolved list is ~85% noise by count; no confidence scores; scoring thresholds uncalibrated on real data.
- Workers do not pick up code changes until restarted; Phase 13 CI "Docker stack health" failure is undiagnosed (see GitHub log).
