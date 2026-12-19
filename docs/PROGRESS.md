# Implementation progress

Keep this file short and current: update it whenever a phase lands or a decision/limitation changes.

## Completed phases
| # | Delivered | Detail |
|---|-----------|--------|
| 1 | Next.js + FastAPI + Postgres/pgvector in Compose, `/health` round trip, tests, CI | ARCHITECTURE.md |
| 2 | Email/password auth (Argon2id), JWT HttpOnly cookies, CSRF, rate limits, tenant isolation (demo `notes`) | SECURITY.md |
| 3 | Creator onboarding: profile (self-reported Instagram), categories, terms tracking | phase-03 |
| 4 | Shared brand/source registry, taxonomy, idempotent seed, temporary admin API key | phase-04 |
| 5 | Deterministic RSS crawler (`rss-worker`): SSRF-safe fetch, robots, conditional GET, dedup, run history | phase-05 |
| 6 | `article-processor`: local embeddings (pgvector), duplicate candidates, entities, brand links, event candidates | phase-06 |
| 7 | Manual, bounded local-LLM discovery agent (Ollama), 10 tools, evidence-validated candidates for human review | phase-07 |
| 8 | Niche taxonomy, versioned multilingual embeddings (activate/rollback), HNSW, keyword/semantic/hybrid `GET /search` | phase-08 |
| 9 | `matching-worker`: explainable leads (0.40 intent + 0.45 compatibility + 0.15 freshness) from reviewed events, feedback | phase-09 |
| 10 | Research workspace on `/dashboard`, opportunity detail, public brand contacts with provenance, manual CRM + notes | phase-10 |
| 11 | `digest-worker`: opt-in weekly/daily digests (in-app bell + email via outbox), console/SMTP providers, scoped unsubscribe | phase-11 |
| 12 | On-demand pitch drafts on the lead page: local-LLM draft with validated output, labelled template fallback, revision-checked edits | phase-12 |
| 13 | Creator feedback: relevance (incl. unsure) and opportunity outcomes with reasons, private notes, history and score snapshots; contextual prompts | phase-13 |
| 14 | App shell + creator dashboard/relationships/settings, persistent read state; session admin role (CLI-provisioned) with audit log; admin brand/source console; async crawl/re-score jobs | phase-14 |
| 15A | Continuous brand discovery in `article-processor`: candidates from unresolved ORG mentions, versioned deterministic filtering policy, evidence-backed auto registration (provisional), enrichment (rules, then capped local LLM), optional website verification, incremental historical relinking; admin API + CLI | phase-15a |
| 15B | Continuous sponsorship-signal classification per brand mention (rules, roles, capped local-LLM fallback with verbatim-quote validation), single-source events, versioned automatic eligibility with decision log, sticky manual overrides, open-call lead kind, admin signals API + CLI | phase-15b |
| 15C | Private SearXNG (optional, cached, resilient); sitemap sources (Financial Express fixed) + 7 new sources; robots-respecting full-text enrichment; continuous `research-worker` (planner + leased task queue, bounded deterministic workflows, optional agent follow-up); evidence-based identity merges with history; audience/marketing-relevance policy and evidence-backed lead rationale; admin signals/research/health pages; quality evaluation dataset + runner | phase-15c |
| 15D | Event-driven creator matching (coalesced, leased, superseded-safe requests after onboarding/profile edits); fair research scheduling (group shares, aging, urgent bypass, idle back-off); label-only cold-start niche research; provider health gates + start-up probes + minimal/full-intelligence configs; persisted versioned lead rationale (`m15.3`, `r1`) shown in lead detail; semantic evaluation with the active model; explicit synthetic accounts | phase-15d |
| 15E | Hosted Gemini (free tier) provider over the existing LLM interface: native function calling, JSON output, thought signatures, error/quota mapping; per-purpose provider/model for research agent, signals, enrichment (pitches stay local/template); shared daily request/token/purpose limits with usage + latency (`llm_usage`); outbound privacy guard, labels-only demand; `config/cloud-intelligence.env` (no Ollama); agent findings meeting task success criteria are routed into the automatic mention → signal → event → eligibility pipeline (migration 0019), plus an NER commercial-possessive cue; corroboration confirmed only when event grouping adds an independent story to the investigated event (migration 0020); bounded `--reprocess-stale` | phase-15e |
| Pilot | Private 72-hour pilot deployment: production overlay (`docker-compose.pilot.yml`, Caddy HTTPS, prod frontend/runtime images, log rotation), invite-only signup/login and `users.is_pilot` (`PILOT_ALLOWED_EMAILS`), email only to approved recipients and never to synthetic accounts, evidence links in digests, pilot-only "no new opportunities" status email (migration 0021), operator test email, `deploy/pilot.sh` runbook and `app.pilot_report` | PILOT.md |
| MS1 | Multi-source foundation: unified `evidence_records` (source-independent, unknown vs observed dates, fingerprints, origins), `sponsorship_signals` with 14-type taxonomy in 4 classes (brand-discovery candidates are never signals), conservative identity resolution (ambiguous/unresolved stay candidates), independent-corroboration rules, observed creator/brand relationships (public handles only), adapter framework (disabled by default, quotas, leases, checkpoints, safe-fetch gateway; no external adapter shipped), idempotent bounded mirror of the existing news pipeline (migration 0022); nothing is creator-visible (`creator_eligibility='not_evaluated'`) | MULTI_SOURCE_INTELLIGENCE.md, phase-ms1 |
| MS2 | Opt-in direct creator recruitment adapter, bounded public-page discovery and verification, revalidation, internal CLI and scheduled worker (migrations 0023 and 0024) | phase-ms2-recruitment |
| MS3 | Opt-in official YouTube Data API adapter with conservative disclosure extraction, persistent quotas, internal evidence and relationships, refresh and removal (0025). Live trial blocked by missing API credentials and project approval. | phase-ms3-youtube |
| MS4 | Internal reverse sponsorship discovery: granted public evidence, revision-scoped observations, comparable-creator graph and heuristic brand rank, internal CLI and optional worker (0026–0027). Real trial found no attributable platform creators or candidate brands. | phase-ms4-reverse |
| MS5 | Official brand website monitoring: verified-domain and path grants, conditional HTTP schedules, bounded snapshots, meaningful changes, internal signals and optional worker (0028). Local real-source baselines established on five permitted domains. | phase-ms5-website-monitor |
| MS6 | Governed public affiliate, ambassador and agency case/recruitment intelligence, source-specific terms, historical relationships, internal lifecycle and optional worker (0029). Six network API/permission reviews and a bounded actual public-page trial. | phase-ms6-partnerships |

_MS1 verification (local, 2026-12-19): full backend suite `pytest -W error` 1055 passed, 1 skipped (opt-in); 33 new tests (27 evidence, 6 legacy compatibility); `alembic check` clean; migration 0022 downgrade/upgrade round-trip; historical mirror on the dev database: 491 articles, 35 signals, second run changes nothing._

_MS3 local verification: 144 targeted tests passed with mocked YouTube and Gemini. Migration 0025 round-tripped on an isolated database, applied locally, and passed Alembic drift detection. The worker started at 0025 and skipped external calls. No local YouTube key or approved project was configured._

_MS2 verification (local, 2026-12-19): full backend regression run 1075 passed, 5 skipped. The final focused evidence,
recruitment, fetch and Gemini suite passed all 161 tests after the live-review corrections. Isolated round-trips for
0023 and 0024 passed, Alembic reported no drift, and the local development database is at 0024. The local
article processor and opt-in recruitment worker started at 0024. The latter was smoke-tested with external
discovery off. The bounded experiment verified one evergreen application after editorial exclusions. Two
technology queries returned upstream errors. See [the experiment log](phases/phase-ms2-recruitment.md#local-experiment-2026-12-19)._

_MS4 verification (local, 2026-12-19): 11 focused tests passed and the full backend regression passed 1,097 tests, 5 skipped (`-W error`). Migrations 0026–0027 round-tripped in an isolated database, `alembic check` found no drift and the development database is at head. The rebuilt reverse-worker skipped external work in its smoke test. Synthetic evaluation improved precision from 2/4 to 2/3 at 2/2 recall. The real stored RSS experiment inspected 67 records, found two ambassador statements requiring identity review, and produced zero attributable creator relationships and candidate brands. See [MS4 evaluation](phases/phase-ms4-reverse.md#evaluation-2026-12-19)._

_MS5 local evaluation (2026-12-19): 15 Indian official identity candidates manually reviewed in a separate local corpus; five domains granted, all accessible, ten withheld for terms or incomplete permission review. Initial run established 11 HTML baselines and four sitemaps. Versioned repeat produced one 304 and ten stable responses, zero meaningful changes or signals. Three runs consumed 68 HTTP attempts and zero Gemini calls; no multi-day experiment was started. Migration 0028 applied locally, round-tripped in an isolated database and passed Alembic drift detection. Full backend regression passed 1,106 tests, 5 skipped; final focused compatibility passed 221 tests, 1 skipped, and all 12 final MS5 tests passed. Rebuilt worker smoke test skipped external work. See [MS5 evaluation and runbook](phases/phase-ms5-website-monitor.md#live-cohort-review-2026-12-19)._

_MS6 local evaluation (2026-12-19 UTC): 21 assessed sources, six scoped grants, four usable domains and nine evidence pages. Two official brand programs, one evergreen agency invitation, two public Admitad merchant listings, fourteen agency cards and three separate historical case studies were retained as 22 internal signals. Six unique brands resolved, four creator names were supported in historical cases and zero platform-attributed relationships resulted. A seven-page repeat created no evidence, revisions or signals. The subsequent bounded public network run added two observations. Five runs consumed 35 HTTP attempts and zero search or Gemini calls. Migration 0029 applied and round-tripped with no drift, worker image built and the disabled-worker smoke reported zero requests. Full backend regression passed 1,135 tests with five skips before the final small identity and backoff corrections. Final focused compatibility passed 109 tests. See [MS6 evaluation](phases/phase-ms6-partnerships.md#live-evaluation-2026-12-19-utc--2026-12-20-ist)._

## Key decisions (still binding)
- Free/local only: no paid APIs. Exception authorised by the owner (15E): the Gemini **free tier** for public research data only (research agent, signal classification, brand enrichment), metered by local daily limits; billing is never enabled by the app and private creator data (pitches, profiles) never leaves the machine.
- Application-level tenancy (RLS deferred); shared data has no `user_id`.
- Brands are auto-merged only on strong evidence (same domain, both verified/curated, name/alias match; 15C, `brand_merges`, nothing deleted); everything else is listed for admin review. Since 15A, brands with article evidence that pass the versioned discovery policy are auto-registered as `provisional` (`discovery_method='auto'`), ambiguous names stay pending, and inferred enrichment is labelled `inferred`. Since 15B, events are accepted/rejected by a versioned evidence policy (`sp2-…` since 15C, `review_source='auto_policy'`, logged in `event_decisions`); manual accept/reject is sticky and never auto-reversed. Duplicates, contacts and sponsorship confirmation (`creator_collaboration_confirmed`) still need human review.
- Scores are ranking indicators, not probabilities of sponsorship/revenue.
- Nothing is sent to brands (no outreach). Creators get in-app digests, and email only after explicit opt-in; the default email provider is `console` (simulates). No production email delivery is configured or authorized; Mailpit is dev-only.
- Notification cooldown moves only on a qualifying delivery (in-app persisted or SMTP-accepted email); simulated/failed/unknown never count. Delivery is at-least-once for definite failures and at-most-once for ambiguous SMTP outcomes: no exactly-once claim.
- Instagram data is self-reported; no Meta integration yet. Legal pages are placeholders.
- Migrations run at backend start (`alembic upgrade head`); latest migration `0029`.
- Phase 15D: profile changes queue matching (never inline inference); research shares the worker by group with aging, admin requests (priority 90) first; unavailable providers are gated, never retried in a loop; synthetic accounts are only marked explicitly (CLI/fixtures), never inferred from email domains, never deleted.
- Phase 14: admin = `users.is_admin` checked in the DB per request, granted only by `python -m app.admin_cli`; admin jobs are one active per kind (partial unique index) run by the existing workers; frontend stays plain CSS (no Tailwind/shadcn migration).

## Current limitations (summary; full list in LIMITATIONS.md)
- Dev-grade auth: no JWT revocation, in-process rate limits, a shared legacy admin key for scripts; session admins are a single role (no fine-grained permissions); admin audit log has no retention policy or UI filters.
- Dev-only deployment: `next dev`, no production frontend image or egress-restricted network for the crawler.
- Thresholds (duplicates, events, scoring) are uncalibrated against real data; NER is small and English-only.
- Contacts are manual/seed only; CRM has one stage per brand, no reminders/deals.
- `notes` is a temporary demo model to remove.
- Feedback and outcomes are creator-reported, private and never change scores, CRM stages or notifications; nothing is learned from them yet (phase-13, FEEDBACK_LEARNING.md).
- Pitch drafts are text for the creator to send themselves; generation never changes CRM state, never auto-runs, never overwrites creator edits without explicit confirmation (phase-12).
- Brand discovery (15A): rule-based, English-only, uses tiny NER; recall favours precision (most candidates stay `uncertain` until more evidence), inferred industries can be wrong, website verification is off without a search provider (phase-15a).
- Signals/eligibility (15B/15C): English cue rules (title, summary, up to 40 full-text sentences); measured only on a 62-case synthetic dataset (detection P 0.83 / R 0.71, multilingual 0/2), not on live data; thresholds uncalibrated (phase-15c).
- Research (15C/15D): live search depends on upstream engines behind SearXNG (may block/rate-limit); many publisher pages lack dates or return 403 and are skipped. The local research agent needs ~2.5 GB free Docker memory (qwen3:1.7b); on the 3.8 GB dev VM it was OOM-killed during verification (phase-15d).
- Legacy dev accounts (49 users) are not marked synthetic: which of them are test accounts is an open owner decision (`admin_cli mark-synthetic`).
- Digests: see LIMITATIONS.md (no bounce/complaint handling, tokens never expire, notification/digest rows have no retention policy).

- MS1: new signal types are never published to creators until a per-type eligibility policy is validated; `paid` is recorded only with explicit evidence; synthetic evidence is DB-isolated; adapters are off by default and use only the safe-fetch gateway.

## Upcoming work (not started; confirm scope before starting)
- **Multi-source phases 6-10** (affiliate/agency, e-commerce/hiring, Meta/Instagram, historical prediction, multi-signal ranking): see MULTI_SOURCE_INTELLIGENCE.md.
- **Phase 16: privacy and security hardening** (postponed from 15).
- Production hardening: JWT revocation, finer admin roles, production images, egress controls.
- Terms re-acceptance, matching-profile settings UI.
- Official Instagram (Meta Business/Creator) integration for verified data.
- Production email delivery (needs explicit authorization, a sending domain with SPF/DKIM, bounce handling), outreach (not authorized), retention policies, metrics/alerting.
- Remove `notes`; consider Postgres RLS.
