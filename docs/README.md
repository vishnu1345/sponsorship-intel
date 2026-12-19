# Documentation index

| Doc | Read when |
|-----|-----------|
| [PROGRESS.md](PROGRESS.md) | Starting any task: phase status, key decisions, limits, next work |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Stack choices, service communication, env vars, directory layout |
| [SECURITY.md](SECURITY.md) | Auth, cookies/JWT, CSRF, tenant isolation, rate limits, dev-only limitations |
| [DEVELOPMENT.md](DEVELOPMENT.md) | Commands, running tests, CI, troubleshooting |
| [LIMITATIONS.md](LIMITATIONS.md) | Known gaps per area |
| [PILOT.md](PILOT.md) | Private 72-hour pilot: hosting, HTTPS, email, deploy, operations runbook, shutdown |
| phases/phase-03-onboarding.md | Creator profile, categories, terms, onboarding flow |
| phases/phase-04-registry.md | Brand/source registry, normalization, admin key, seed |
| phases/phase-05-rss-crawler.md | RSS worker, fetcher, SSRF guard, articles schema |
| phases/phase-06-article-processing.md | Embeddings, duplicates, entities, event candidates |
| phases/phase-07-discovery-agent.md | Local-LLM discovery agent, tools, budgets, validation |
| phases/phase-08-taxonomy-search.md | Niche taxonomy, versioned embeddings, hybrid search |
| phases/phase-09-matching-leads.md | Scoring, matching worker, leads, feedback |
| phases/phase-10-research-crm.md | Opportunity pages, brand contacts, manual CRM |
| phases/phase-11-digests-notifications.md | Digests, in-app notifications, email outbox/delivery, unsubscribe |
| phases/phase-13-feedback-outcomes.md | Relevance feedback, outcomes, reasons, private notes, score snapshots |
| CODEBASE_GUIDE.md | Maintainer map: structure, request path, auth, data flows, workers, how to extend, commands |
| PHASE_15_PLAN.md | Phase 15 plan (was 16A–C): 15A–15D done |
| phases/phase-15a-brand-discovery.md | Automatic brand candidates, filtering policy, registration, enrichment, website verification, relinking |
| phases/phase-15b-signals-events-eligibility.md | Signal classification, brand roles, single-source events, automatic eligibility, overrides, open calls |
| phases/phase-15c-research-sources-quality.md | SearXNG search, sitemap sources, full text, research worker/tasks, identity merges, relevance/rationale, evaluation |
| phases/phase-15d-pipeline-reliability.md | Event-driven matching requests, fair research scheduling, cold-start niches, provider gates and configs, persisted rationale, semantic evaluation, synthetic accounts |
| phases/phase-15e-hosted-llm.md | Gemini free-tier provider, per-purpose models, quotas/usage, privacy guard, cloud-intelligence config |
| phases/phase-14-frontend-admin.md | App shell, creator dashboard, read state, admin role/audit, admin console, async admin jobs |
| MULTI_SOURCE_INTELLIGENCE.md | Multi-source milestone: architecture audit, migration approach, roadmap of the next phases |
| phases/phase-ms1-unified-evidence.md | Unified evidence, signal taxonomy, identity resolution, corroboration, relationships, adapter framework, news mirror |
| phases/phase-ms4-reverse.md | Governed public collaboration evidence, graph traversal, similarity, candidate ranking, real and synthetic evaluation |
| phases/phase-ms5-website-monitor.md | Official brand monitoring targets, bounded conditional crawler, snapshots, changes, lifecycle and local experiment |
| phases/phase-ms6-partnerships.md | Affiliate and agency source feasibility, programs, historical cases, quoted terms, lifecycle and live evaluation |
| FEEDBACK_LEARNING.md | How feedback could support offline evaluation / tuning later (design notes only) |
| phases/phase-12-pitch-drafts.md | On-demand pitch drafts: local LLM + template fallback, editing, revisions |

Phases 1–2 (scaffold, auth, tenancy) are covered by ARCHITECTURE.md and SECURITY.md.
