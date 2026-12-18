# Documentation index

| Doc | Read when |
|-----|-----------|
| [PROGRESS.md](PROGRESS.md) | Starting any task: phase status, key decisions, limits, next work |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Stack choices, service communication, env vars, directory layout |
| [SECURITY.md](SECURITY.md) | Auth, cookies/JWT, CSRF, tenant isolation, rate limits, dev-only limitations |
| [DEVELOPMENT.md](DEVELOPMENT.md) | Commands, running tests, CI, troubleshooting |
| [LIMITATIONS.md](LIMITATIONS.md) | Known gaps per area |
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
| PHASE_16_PLAN.md | Planned (not started): automated brand discovery → events → leads; diagnosis, integration points, acceptance criteria |
| phases/phase-14-frontend-admin.md | App shell, creator dashboard, read state, admin role/audit, admin console, async admin jobs |
| FEEDBACK_LEARNING.md | How feedback could support offline evaluation / tuning later (design notes only) |
| phases/phase-12-pitch-drafts.md | On-demand pitch drafts: local LLM + template fallback, editing, revisions |

Phases 1–2 (scaffold, auth, tenancy) are covered by ARCHITECTURE.md and SECURITY.md.
