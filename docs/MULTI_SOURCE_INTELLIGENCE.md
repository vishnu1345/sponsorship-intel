# Multi-Source Sponsorship Intelligence: architecture, migration and roadmap

Milestone goal: grow from news-centric discovery into an engine that learns sponsorship intent from many source types
(direct creator recruitment, YouTube, Instagram, ads, affiliate programs, brand site changes, agencies, hiring,
e-commerce, history, creator-reported outcomes) **without** replacing what already works. MS1 is the shared foundation.
[MS2](phases/phase-ms2-recruitment.md) adds public direct recruitment discovery, [MS3](phases/phase-ms3-youtube.md) adds gated YouTube evidence, and [MS4](phases/phase-ms4-reverse.md) adds internal reverse discovery from governed public collaboration reports. [MS5](phases/phase-ms5-website-monitor.md) adds official website monitoring with conditional baselines and meaningful change detection. [MS6](phases/phase-ms6-partnerships.md) adds governed public affiliate, ambassador and agency intelligence with source-specific terms and historical case evidence. Schema/rules/ops detail of MS1:
[phases/phase-ms1-unified-evidence.md](phases/phase-ms1-unified-evidence.md).

## 1. Architecture audit (what exists, what was reused)

| Need | Existing component | Decision |
|------|--------------------|----------|
| Source registry, crawl config | `sources` (+ `crawl_config`), `source_crawl_state`, `crawl_runs` | **Reused**: evidence points at `sources` when one exists; adapters add only their own state (`adapter_state`, `adapter_runs`). |
| Safe fetching | `crawler.netsafe` (SSRF guard, pinned IP), `FeedFetcher` (retries, Retry-After, size/time limits), `RobotsPolicy` | **Reused**: adapters can reach the network only through `SafeFetchGateway`, a thin wrapper that adds quota and rate limit. |
| Brand identity | `brands`, `brand_aliases`, `brand_candidates`, `brand_merges`, `identity.py` (merge rules), `brand_discovery` | **Reused**: resolution reads the registry and follows merges; it never writes brands. Unresolved identities stay on the signal (investigation queue) instead of creating registry rows. |
| Article evidence | `articles`, `article_contents`, `article_duplicate_links` | **Preserved**: still the source of truth for news; mirrored 1:1 into evidence (`evidence_records.article_id`). |
| Signal classification | `article_signals` (rules + capped LLM), `signals/` | **Preserved and reused**: its output is mirrored; no second classifier, no new LLM calls (Gemini controls untouched). |
| Events, eligibility, leads | `events`, `event_articles`, `event_decisions`, `matching/`, `leads`, notifications | **Untouched**: new signals are *not* events and nothing in matching/notifications/routers reads the new tables (enforced by a test). |
| Worker patterns | `article_processor` stages, leases/claims, `pipeline_state`, `admin_jobs` | **Reused**: the mirror is one more bounded stage after signals; adapters use the same lease/back-off pattern. |
| Synthetic isolation | `users.is_synthetic` (accounts only) | **Extended** to evidence level with DB-enforced rules (below). |

Not duplicated: no second brand table, no second fetcher, no second event model, no graph database, no agent framework.

## 2. Proposed architecture

```
 source adapter (discover → fetch → normalize → extract → validate)      existing rss-worker → articles → article-processor
          │  EvidenceDraft + SignalCandidate                                           │ (unchanged)
          ▼                                                                            ▼
  ingest_evidence ──► evidence_records  ◄── mirror (articles, article_signals, duplicate links) ──┘
          │                │  origin_evidence_id (copies)                     
          ▼                ▼
  record_signal ──► sponsorship_signals ◄─ signal_evidence ─► evidence   (identity: resolved | ambiguous | unresolved)
          │
          ├─► brand_creator_relationships (resolved brand × observed creator, public handles only) ─► relationship_evidence
          └─► creator_eligibility = not_evaluated   ── gate (future phase): validated per-type eligibility ──► events/leads
```

Principles: (1) evidence is source-independent and immutable in meaning (one row per observed item; changes are
revisions); (2) a signal is a claim supported by evidence, never a fact by itself; (3) weak/ambiguous evidence degrades
the claim (paid → unknown, unresolved identity → weak quality), never the other way round; (4) corroboration counts
independent publishers/origins only; (5) nothing reaches creators until a validated eligibility policy exists.

## 3. Migration approach (incremental, idempotent)

1. Migration `0022` is additive only (new tables). No existing row is modified; downgrade drops the new tables.
2. The article-processor mirrors **after** its existing stages, in bounded batches (`EVIDENCE_MIRROR_BATCH`): processed
   articles → evidence (idempotent on `article_id`), Phase 6 duplicate links → `origin_evidence_id`, classified
   `article_signals` → signals through `LEGACY_TYPE_MAP` (cursor in `pipeline_state`). A crash or re-run changes nothing.
3. Roll-back switch: `EVIDENCE_MIRROR_ENABLED=false` stops mirroring; legacy behaviour is identical either way
   (regression-tested: legacy tables and leads are byte-identical before/after a mirror cycle).
4. Later phases switch individual signal types to creator-visible only through a validated eligibility policy.

## 4. Roadmap

| Phase | Scope | Builds on MS1 | Open questions to settle first |
|-------|-------|---------------|--------------------------------|
| 2 Direct recruitment discovery | Brand and agency recruitment, ambassador programs and application links | Opt-in adapter, public pages via the safe-fetch gateway, quoted requirements and revalidation | Validate coverage and approve a creator-facing policy before publication |
| 3 YouTube mining | [Official API metadata and disclosure evidence](phases/phase-ms3-youtube.md) | Opt-in leased adapter, dated video evidence, internal relationships and quota counters | Validate findings with an approved API project before live use |
| 4 Reverse sponsorship discovery | [Internal creator-to-brand graph and ranking](phases/phase-ms4-reverse.md), implemented | `resolve_brand`, revision-scoped relationship evidence, pgvector niche similarity | Real trial yielded no attributable platform creators; wider approved source coverage and validation required |
| 5 Website monitoring | [Official brand website baselines and meaningful changes](phases/phase-ms5-website-monitor.md), implemented | `revision` + normalized snapshots, conditional safe fetch, MS2 recruitment lifecycle | Source permissions, broader coverage and long-duration real change validation |
| 6 Affiliate / agency discovery **implemented** | Reviewed public brand programs and agency case/recruitment pages | `affiliate_partnership`, `ambassador_program`, `agency_recruitment`, historical relationship observations | Reviewed path grants, robots, account/API approval required separately |
| 7 E-commerce / hiring | Marketplace/job listings as indirect indicators | `influencer_marketing_hiring`, `indirect_indicator` class | Classifying roles reliably |
| 8 Meta / Instagram intelligence | Official Meta APIs (Ad Library, Graph) with verified data | adapter with credentials, `access=official_api`, quotas | Meta app review; no scraping; data-use terms |
| 9 Historical prediction | Seasonality / recurrence from collaboration history | relationships timeline, `topic_key`, freshness | Enough real history; evaluation protocol |
| 10 Multi-signal ranking | Combine signal classes, quality, corroboration, history into lead ranking | quality/verification/freshness fields | Offline evaluation first (FEEDBACK_LEARNING.md); creator-reported outcomes enter via the private feedback path |

Constraints for every phase: no paid services unless authorised, official APIs or robots-respecting public pages only,
untrusted content validated, creator-visible output only after eligibility validation, Gemini limits unchanged.
