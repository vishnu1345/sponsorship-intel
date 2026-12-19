# MS1: unified evidence and sponsorship signal architecture

Design context and roadmap: [../MULTI_SOURCE_INTELLIGENCE.md](../MULTI_SOURCE_INTELLIGENCE.md). Code: `backend/app/evidence/`,
migration `0022`, tests `test_evidence.py`, `test_evidence_legacy.py` (fixtures: `tests/evidence_fixtures.py`).

## Schema (shared platform data, no `user_id`)
- `evidence_records`: one observed public item of any source. Identity `(source_type, identity_key)` where the key is the
  external id or normalized URL; re-observation bumps `observation_count`, changed content bumps `revision` (previous
  fingerprints kept in `provenance.fingerprint_history`). `published_at` (source's own date, **NULL = unknown**) is separate
  from `observed_at`/`last_observed_at` (when we saw it). Also: `canonical_url`, `publisher_key`, bounded scrubbed
  `observed_text`, `content_fingerprint` (sha256 of casefolded words), `near_fingerprint` (64-bit simhash),
  `origin_evidence_id` (the earliest evidence this copies), `provenance` and `meta` JSONB, `verification_status`
  (unverified/verified/disputed/rejected), `article_id` (unique link to the mirrored article), `is_synthetic`.
- `sponsorship_signals`: a claim about a brand identity. Taxonomy in `evidence/taxonomy.py`: 14 types in 4 classes
  (`sponsorship_signal`, `indirect_indicator`, `context_activity`, `brand_discovery_candidate`; a `brand_discovery` signal
  is never a sponsorship signal). Fields: identity (`resolved|ambiguous|unresolved`, `brand_id` only when resolved,
  `identity_basis`, `candidate_brand_ids`, `subject_name/domain/key`), `compensation_type` + `compensation_basis`,
  `verification_status` (unverified/single_source/corroborated/confirmed/disputed), `evidence_quality`, `lifecycle`,
  `freshness_at` + `freshness_basis` (`published` | `observed_only`), `effective_at`, `expires_at`, `requirements`
  (explicit recruitment requirements, each backed by a verbatim `_quote`), `topic_key`, unique `dedup_key`,
  `creator_eligibility` (`not_evaluated`).
- `signal_evidence`: many evidence per signal with role (primary/supporting/contradicting) and a verbatim quote.
- `observed_creators`, `creator_platform_identities`, `brand_creator_relationships`, `relationship_evidence`: external
  research subjects identified only by public platform handles; **no FK to users, creator profiles, CRM or notes**; no
  names/emails. Relationships need a resolved registry brand; the evidence timeline is the collaboration history.
- `adapter_state` (enabled flag, checkpoint, quota window, failure back-off, lease), `adapter_runs` (status, metrics).

## Rules (enforced in code and by CHECK constraints)
- **No inferred paid sponsorship**: `paid` needs a basis (`explicit_statement|disclosure_label|creator_reported`), a verbatim
  quote and a sponsorship-class signal; weak evidence downgrades it to `unknown` (`paid_*_downgraded` reasons). `confirmed`
  exists only through `confirm_signal` (resolved identity, sponsorship class, verified + strong evidence + quote); ingestion
  never sets it.
- **Identity** (`resolution.py`): resolved only with exactly one registry match plus corroboration (domain match, trusted
  brand, or country/category agreement). A different evidence domain for a same-named brand → `ambiguous`
  (`same_name_different_domain`); several matches, country conflict, untrusted name-only → `ambiguous`; no match →
  `unresolved`. Ambiguous/unresolved keep `brand_id` NULL, quality `weak`, and appear in `open-identities`;
  `reresolve_open_signals` retries them later and merges into an existing resolved signal.
- **Independence** (`corroboration.py`): copies (same fingerprint, or simhash ≤ `EVIDENCE_NEAR_DUPLICATE_DISTANCE`, or an
  explicit `derived_from`) share an origin; one publisher counts once; repeats are the same row; contradicting/rejected/
  disputed evidence never corroborates. `corroborated` = ≥ 2 independent groups; quality is raised one step by it.
- **Quality**: per evidence 0–4 points (first-party/ad-library source, known date, verbatim quote, verified) → weak/moderate/strong;
  signal quality = best item (+1 if corroborated), capped at `weak` for unresolved/ambiguous identities.
- **Privacy**: emails and phone numbers are scrubbed from observed text; contact-like metadata keys are dropped; observed
  creators carry only public handles.
- **Synthetic isolation**: `is_synthetic` fixtures can only link to synthetic rows (composite foreign keys including
  `is_synthetic`), can never be `eligible` (CHECK), are hidden from operator summaries by default, and nothing in
  matching/notifications/routers/pitches/CRM/feedback/profiles references the new tables (test).
- **Eligibility**: `creator_eligibility='eligible'` additionally requires a policy version, a resolved identity and a
  sponsorship-class signal (CHECK). MS1 never sets it.

## Legacy compatibility (`legacy.py`, `adapters/news.py`)
Mirror after the signal stage (bounded, idempotent, read-only on legacy tables): processed articles → evidence (title +
summary + extracted full text; undated stays NULL); Phase 6 duplicate links → origins; classified `article_signals` →
signals via `LEGACY_TYPE_MAP` (`public_creator_recruitment`/`explicit_collaboration_invitation` → `direct_creator_recruitment`,
`influencer_campaign` → `creator_led_advertising`, `marketing_campaign`, `product_launch`, `seasonal_promotion` →
`seasonal_activity`); funding/expansion/brand-partnership/general news, `none` strength and non-responsible brand roles
(agency, publisher, venue, parent, incidental) are counted as skipped, not mirrored. Identity is the existing pipeline's link
(`legacy_article_brand_link`); one signal per brand/type/ISO-week (`topic_key`).
Operations: `python -m app.evidence status|mirror|reset-cursor|open-identities|adapters|enable|disable`.

## Source adapter framework (`adapters/`)
`SourceAdapter` = discover → fetch → normalize → extract → validate (+ `advance_checkpoint`), described by `AdapterSpec`
(capabilities, access mode, rate limit, quota, retry policy, default enabled, restriction note). `AdapterRunner` owns
persistence: master switch + kill list + `adapter_state.enabled` (new adapters start disabled), lease (stale leases expire),
daily request quota, per-item transactions with the checkpoint saved in the same transaction (restart-safe), per-item
failure isolation, exponential run back-off (cap 6 h), metrics in `adapter_runs`. Network only via `SafeFetchGateway`
(existing SSRF-safe fetcher + robots.txt). **MS1 registers no adapter that contacts an external source**; `news_rss` only
documents how stored articles become evidence and is not runnable.

## Verification (local)
See PROGRESS.md for the recorded run: new tests cover ingestion for 7 source types, provenance, unknown vs observed dates,
revisions, scrubbing, resolution (ambiguous/unresolved/same-name-different-domain), compensation/requirements guards,
dedup and independent corroboration, confirmation, freshness, expiry, synthetic isolation (DB-level), relationships,
adapter gating/quota/lease/back-off/robots/checkpoints, and legacy-pipeline compatibility (byte-identical legacy tables and
leads), idempotence and incremental mirroring.

## Limitations
- Near-duplicate detection is a simhash heuristic over a bounded 90-day window (5000 rows): rewritten copies of one press
  release are not detected unless `derived_from` is supplied, so independent-source counts can still be inflated. On the
  local database 12 of 35 mirrored signals read `corroborated`; that figure is **not validated** against real independence.
- Resolution is name/alias/domain/country/category only; no legal-entity data. Legacy mirrored signals trust the existing
  article→brand link (which can be wrong, e.g. same-named companies seen in 15E).
- Evidence quality/freshness bands are uncalibrated heuristics, not probabilities.
- No creator-visible output, API or UI exists for the new tables; no admin pages (CLI only). `creator_reported_outcome`
  is in the taxonomy but nothing feeds it: private feedback/CRM data is deliberately not copied into shared evidence.
- Mirror runs inside the article-processor image (rebuild needed to deploy); a persistently failing article is retried
  every cycle (counted in `errors`) and can occupy part of the batch.
