# Phase 15A: automatic brand discovery, registration, enrichment and linking

Status: **done** (2026-12-18). Plan and later sub-phases: [PHASE_15_PLAN.md](../PHASE_15_PLAN.md) (15B events/eligibility,
15C agent/sources/orchestration). Code: `backend/app/brand_discovery/`, `backend/app/processing/linking.py`.

## Lifecycle (runs continuously; no manual step)
`article-processor` cycle → **after the batches** `BrandDiscoveryService.run_cycle()` → brand/niche embeddings refresh.

1. **Ingest** unresolved `spacy_ner` mentions not yet in `brand_candidate_mentions` (bounded, idempotent: UNIQUE entity_id)
   into `brand_candidates` (one row per normalized name; different names are never merged).
2. **Requeue** on a policy change (`policy_version` differs) or new evidence. Admin-rejected candidates stay rejected.
3. **Assess** (`rules.py`, deterministic, pure): offsets re-validated (`field[start:end] == name`); hard noise rules
   (generic terms, financial indices/currencies, public institutions, places, publishers/sections, events/leagues,
   job titles/functions, likely persons, extraction noise, dated titles); surname fragments; then context signals around
   each mention: marketing (+3: subject of launches/partners/signs/appoints…, partnership object, "ambassador for X",
   "joins X as / CMO at X / X's CMO"), business (+2: invests/expands/cuts prices…), weak commercial vocabulary (+1), plus
   +1 each for title mention, ≥2 articles, ≥2 sources, brand-like spelling, organization suffix, second strong article.
   `score` is a rule-point total, **not a probability**. Outcomes: `rejected`, `uncertain` (kept, reconsidered),
   `ambiguous` (e.g. a one-word group name prefixing ≥2 subsidiary-like names: Tata → Tata Motors, Tata Electronics),
   `accept` (needs a marketing/business context and score ≥ `BRAND_DISCOVERY_MIN_REGISTER_SCORE`, ≥ the short-name
   threshold for ≤3-letter acronyms or lowercase names).
4. **Identity resolution** with the registry's own rules: `BrandLexicon.resolve` (normalizer + case policy + aliases) →
   `matched_existing`; several brands → `ambiguous`; same normalized name/alias but inactive or differently cased →
   `ambiguous` (an administrator's deactivation is never undone); legal/regional variant (`Ltd`, `Company`, `India`…) of
   one active **auto** brand → alias added (`brand_enrichments` method `legal_suffix`); of a curated brand → `ambiguous`.
5. **Register** (`discovery_method='auto'`, `verification_state='provisional'`, no website) under the
   `uq_brands_identity` constraint; conflicts → `ambiguous`.
6. **Enrich** (no transaction open during network/model calls): industry by keyword rules (name ×3, evidence text ×1;
   news-generic words such as "AI", "digital", "platform" count only inside the name), local LLM (`qwen3:1.7b` via
   Ollama) **only** when rules cannot decide, closed answer set, ≤ `BRAND_ENRICHMENT_LLM_MAX_CALLS` per cycle, cached in
   `inference_cache`, bounded retries when unavailable; business models and niches by rules. Stored in
   `brand_enrichments` with `status='inferred'` and applied to `brand_classifications` / `brand_niches`
   (`assignment_method='auto_inferred'`). `ENRICHMENT_VERSION` bump → auto brands re-enriched, replacing only rows this
   pipeline inferred. Missing values are allowed.
7. **Website verification** (separate from identity verification): only domains returned by a search provider whose
   first label equals the compacted name, then one SSRF-safe, robots-respecting homepage GET (crawler fetcher) that must
   show the name. Verified → `brands.website`, `verification_state='website_verified'`, meta description stored as a
   `website`/`verified` enrichment. No provider → `unavailable`. Nothing is guessed or probed.
8. **Relink** stored mentions (`processing/linking.py`, no spaCy/crawl): unresolved mentions whose name is a registry
   form, links to inactive brands, and — when the registry fingerprint changed — every linked/ambiguous mention; each
   affected article is rewritten under the processing advisory lock exactly like `_persist` (first linked mention is
   the evidence), then `assign_event` with the article's ACTIVE-version vector. Fingerprint stored after a complete run.

## Schema (migration 0014, additive)
`brand_candidates`, `brand_candidate_mentions`, `brand_discovery_decisions` (append-only: one row per outcome change,
with policy parameters, features and quotes), `brand_enrichments`, `inference_cache`, `pipeline_state`;
`brands.verification_state` (`curated|provisional|website_verified`); CHECK lists widened: `brands.discovery_method`
+`auto`, `brand_niches.assignment_method` +`auto_inferred`, `admin_jobs.kind` +`brand_discovery`.

## Reliability
One cycle cluster-wide (session advisory lock; others get `busy`); candidates locked `FOR UPDATE SKIP LOCKED`; one short
transaction per candidate; failure → attempts+1, backoff `BRAND_DISCOVERY_RETRY_BACKOFF_SECONDS × 2^n`, sanitized error,
gives up after `BRAND_DISCOVERY_MAX_ATTEMPTS` until new evidence; bounded batches per cycle; all state in PostgreSQL, so a
restart resumes. Re-running changes nothing (tested and verified on real data).

## Policy (versioned, auditable)
`Policy` = ruleset version + thresholds → `policy_version` `bd1-<hash>` stored on candidates and every decision; changing
`BRAND_DISCOVERY_MIN_REGISTER_SCORE`, `BRAND_DISCOVERY_MIN_SCORE_SHORT_NAMES` or `BRAND_DISCOVERY_GROUP_PREFIX_MIN_ORGS`
re-evaluates all unresolved candidates automatically (registered brands are never auto-removed).

## Observability and overrides
- Admin API (session admin, CSRF on writes): `GET /admin/brand-discovery` (states, links, last cycle, policy),
  `GET /admin/brand-discovery/candidates?status=&q=`, `GET …/candidates/{id}` (mentions, decisions, enrichments),
  `POST …/candidates/{id}/actions {reconsider|reject}` (audited). `POST /admin/jobs {kind: brand_discovery, reconsider?}`
  runs a cycle in the article-processor loop. Brand deactivation stays in the brand console (relinking removes links).
- CLI: `python -m app.brand_discovery status|candidates|show NAME|run [--reconsider]|preview`.

## Verification (2026-12-18)
- Tests: `tests/test_brand_discovery.py` (rules, lifecycle, ambiguity, duplicates, evidence validation, registration,
  enrichment incl. LLM cache/unavailable, website verification, relinking incl. deactivation, events, locking, retries,
  policy change, worker, admin API/authorization).
- Real data (154 articles, 755 mentions, no new crawl, no spaCy re-run): 473 candidates → 61 registered, 2 matched
  as aliases, 308 uncertain, 102 rejected; mentions linked 0 → 183; `article_brands` 0 → 76 over 52 articles; 3 cycles of
  49 s / 33 s / 29 s (evaluate batch 200, 3 LLM calls each). Events stayed 0 (grouping still needs ≥2 similar articles: 15B).
- Live synthetic check (`python -m tests.brand_discovery_live_check`, isolated `<db>_bd_live_test`): RSS crawler →
  real NER/embeddings → auto-registered and linked; second article reused the brand; worker restart changed nothing.

## Limitations
- Only NER mentions in titles/summaries; mentions spaCy missed are found only when the article is reprocessed
  (`en_core_web_sm`, English only). Single-mention brands with weak context stay `uncertain` (e.g. TikTok, Amazon).
- Near-identical names with different words stay separate brands (LatentView / Latent View Analytics, Hungama / Hungama
  Digital Media Entertainment); only legal/regional suffix variants are aliased. Agencies, sports clubs and B2B firms
  are registered when the context is commercial.
- Inferred industries can be wrong when an article describes a person's previous employer (e.g. Plum →
  consumer electronics); they are labelled `inferred`, never verified.
- No website verified yet: `SEARCH_PROVIDER=disabled` (SearXNG is 15C). Brands stay `provisional`.
- Agent proposals (`discovery_candidates` with a proposed brand) are not yet fed into candidates (15C).
