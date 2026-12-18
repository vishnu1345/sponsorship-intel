# Codebase guide

A map for maintaining the project. Details live in the linked docs; this page says where things are and how they connect.
**Implemented** = in the repo and tested. **Planned** = only in docs (see [PHASE_16_PLAN.md](PHASE_16_PLAN.md)). Paths are relative to `sponsorship-intel/`.

## 1. Repository layout
| Path | Responsibility |
|---|---|
| `backend/app/main.py` | FastAPI app; registers every router in `backend/app/routers/` |
| `backend/app/models.py`, `schemas.py`, `registry_schemas.py` | SQLAlchemy 2.x models; Pydantic request/response models (writes use `extra="forbid"`) |
| `backend/app/auth.py`, `admin_auth.py`, `admin.py` | Session auth, CSRF; session admin guards; legacy `X-Admin-API-Key` guard |
| `backend/app/routers/` | One file per area: `auth`, `users`, `brands`, `sources`, `leads` (opportunities, CRM, notes), `contacts`, `pitches`, `feedback`, `notifications`, `dashboard`, `admin`, `search`, `discovery`, `niches`, `meta`, `notes` |
| `backend/app/crawler/` | RSS crawl: `service.py`, `fetch.py` (SSRF-safe), `netsafe.py`, `robots.py`, `parse.py`, `normalize.py` |
| `backend/app/processing/` | Article pipeline: `service.py`, `entities.py` (spaCy + brand lexicon), `duplicates.py`, `events.py`, `embeddings.py` |
| `backend/app/embeddings/`, `matching/` | Versioned embeddings + search; creator-to-event matching and scoring (`scoring.py`, `service.py`, `review.py`) |
| `backend/app/agents/` | Discovery agent: `orchestrator.py`, `tools.py`, `validation.py`, `llm/`, `search/` |
| `backend/app/pitches*`, `feedback.py`, `digests/`, `notifications*` | Pitch drafting, feedback/outcomes, digests and email outbox (names vary; grep the router's imports) |
| `backend/app/jobs.py`, `audit.py`, `admin_cli.py` | Admin job queue, audit log, admin provisioning command |
| `backend/app/workers/` | `rss_worker`, `article_processor`, `matching_worker`, `digest_worker` |
| `backend/alembic/versions/` | Migrations (latest `0013`) |
| `backend/tests/` | pytest; isolated `<POSTGRES_DB>_test` DB (`conftest.py`, `db_reset.py`); synthetic e2e fixtures `e2e_fixtures.py` |
| `frontend/app/`, `components/`, `lib/` | Next.js 16 App Router pages, shared components (`app-shell.tsx`, `ui.tsx`), API clients/types |
| `docker-compose.yml`, `.env.example` | All services and env vars ([ARCHITECTURE.md](ARCHITECTURE.md) lists every variable) |
| `docs/` | [README](README.md) index, [PROGRESS](PROGRESS.md), [SECURITY](SECURITY.md), [LIMITATIONS](LIMITATIONS.md), `phases/phase-NN-*.md` per feature |

## 2. Request path
Browser → Next.js (`frontend/lib/api.ts` `apiFetch`, same-origin `/api/*`) → `frontend/proxy.ts` (blocks `X-Admin-API-Key`, redirects unauthenticated page visits) →
`next.config.ts` `rewrites()` → FastAPI (`/api/x` becomes `/x`) → router function → SQLAlchemy session from `get_db()` (one per request, explicit commit) → PostgreSQL 17 + pgvector.
The backend is also published on 127.0.0.1:8000 for operators and tests.

## 3. Authentication, authorization, tenancy ([SECURITY.md](SECURITY.md))
- Login sets an HttpOnly JWT cookie (`si_access`); Bearer also accepted. `get_auth_context` resolves the user on each request.
- State-changing requests: `require_csrf` = trusted `Origin` + signed double-submit `si_csrf` cookie echoed as `X-CSRF-Token` (`apiFetch` does this).
- Tenancy: user id only from the verified token. Tenant tables carry an indexed `user_id`/`creator_id` and **every** query filters on it; other tenants' rows return 404. Shared data (brands, sources, articles, events) has no owner.
- Admin (Phase 14): `users.is_admin` read from the DB on every request (not a token claim); set only by `python -m app.admin_cli grant|revoke`; `/admin/*` uses `AdminUser`/`AdminWrite`. Legacy API key is for scripts only and never grants session admin.
- Rate limits are in-process (limitation: not shared across replicas). No JWT revocation (planned/not built).

## 4. Data model and flows
```
sources ─< crawl_runs, source_crawl_state        brands ─< brand_aliases, brand_taxonomy terms, brand_niches, brand_contacts
sources ─< articles ─< article_entities           articles >─< article_brands >─ brands
articles ─ article_embeddings, article_duplicate_links
events (per brand) ─< event_articles >─ articles   discovery_candidates ─< discovery_evidence
users ─ creator_profiles ─< leads >─ events        (leads: score, status, read_at, outcome)
users ─< creator_brand_relationships ─< crm_status_history, creator_brand_notes
leads ─ pitches, lead_feedback                     users ─ notification_preferences ─< digests ─< digest_items, notifications, notification_outbox
admin_audit_log, admin_jobs
```
Main flow: crawl → `articles` → process (embed, dedupe, entities, brand links, candidate events) → **manual** event acceptance → matching → `leads` → CRM/pitch/feedback → digests/notifications.
Automatic discovery of new brands and automatic event eligibility are **planned**, not implemented.

## 5. Pipelines
- **Crawling** (`workers/rss_worker.py`, `crawler/service.py: run_cycle`): only `source_type='rss'` active sources; per-source interval, robots.txt, conditional GET, limits; SSRF-safe pinned-IP fetch. Advisory lock `CRAWLER_LOCK_KEY` stops overlapping cycles.
- **Processing** ([phase-06](phases/phase-06-article-processing.md)): `processing/service.py` claims batches (status `pending`→`processing`→`completed|failed`, bounded attempts), embeds, finds duplicates, extracts ORG/PRODUCT entities, links only **registered** brands, groups ≥2 similar articles per brand into `candidate` events. `--reprocess-stale` re-queues articles from another pipeline version only.
- **Embeddings/search** ([phase-08](phases/phase-08-taxonomy-search.md)): versioned (`embedding_versions`, one active), pgvector HNSW; `routers/search.py` keyword/semantic/hybrid; `python -m app.embeddings ...` manages versions.
- **Agent** ([phase-07](phases/phase-07-discovery-agent.md)): manual only (`python -m app.agents.discovery_agent`); bounded tool loop over stored data; Ollama `qwen3:1.7b`; web search disabled by default; submissions validated against run evidence and stored as `discovery_candidates` for human review; cannot create brands or events by itself.
- **Matching** ([phase-09](phases/phase-09-matching-leads.md)): `matching-worker` scores creators × `accepted` events (0.40 intent + 0.45 compatibility + 0.15 freshness), writes `leads` with explanations. Scores are ranking indicators, not probabilities.
- **CRM/research** ([phase-10](phases/phase-10-research-crm.md)), **digests** ([phase-11](phases/phase-11-digests-notifications.md)), **pitches** ([phase-12](phases/phase-12-pitch-drafts.md)), **feedback** ([phase-13](phases/phase-13-feedback-outcomes.md)), **dashboard/admin** ([phase-14](phases/phase-14-frontend-admin.md)).

## 6. Workers: scheduling, claiming, retries, concurrency
Each worker is a container running a loop (`python -m app.workers.<name>`; `--once` for one pass). Common rules ([CLAUDE.md](../CLAUDE.md)): idempotent and restart-safe; claim work transactionally
(`FOR UPDATE SKIP LOCKED` or status + claim timestamp/token); stale claims recovered after a timeout; bounded retries with backoff; per-item failure isolation; Postgres advisory locks for
single-runner stages (crawler, processing, matching); graceful stop via a `threading.Event`. Admin jobs (`jobs.py`, `admin_jobs`): one queued/running job per kind (partial unique index), claimed with a token,
run by `rss-worker` (`crawl`) and `matching-worker` (`rescore`) through `jobs.wait_and_run`; stale `running` jobs fail as `worker_interrupted` after 30 min. **Workers load code at start: restart them after backend changes.**

## 7. Security and privacy mechanisms
Secrets only in `.env` (git-ignored; never logged); SSRF-safe fetcher for all outbound fetches; external text (feeds, pages, LLM output) is untrusted and escaped/validated; Pydantic `extra="forbid"`; CSRF + Origin checks;
admin actions audited with sanitized details; job errors sanitized; no PII in logs; digests/notifications never include private notes or feedback; email only after opt-in with scoped unsubscribe tokens; local models only, no paid APIs.

## 8. How to extend
- **Endpoint:** add a function in `backend/app/routers/<area>.py` with typed Pydantic schemas (`extra="forbid"` for writes), dependencies `Annotated[..., Depends(require_csrf)]` for writes, filter by the caller's id, register the router in `main.py`, add tests in `backend/tests/` (use `make_client`, `register_and_login`, `csrf_headers`; test 401/403/404 and cross-tenant access).
- **Migration:** change `models.py`, then `docker compose exec backend alembic revision --autogenerate -m "msg"`; review it (CHECK constraints are not autogenerated, write them by hand); additive and reversible; never edit applied migrations; run `alembic check` and a downgrade/upgrade cycle; add new tables to `tests/db_reset.py` TRUNCATE list.
- **Frontend page:** create `frontend/app/dashboard/<name>/page.tsx` (+ client component), use `useApp()` / `useFetch` (`lib/`) and `components/ui.tsx`, add a link in `components/app-shell.tsx`; read `frontend/AGENTS.md` first (Next.js 16 differs from older versions); add Vitest tests for pure helpers.
- **Worker:** add `backend/app/workers/<name>.py` (loop + `--once`, advisory lock, claim/retry pattern from `article_processor.py`), a service in `docker-compose.yml` reusing the backend image, env vars in `.env.example` and `ARCHITECTURE.md`; to run admin jobs, add a kind to `models.ADMIN_JOB_KINDS` + migration CHECK and call `jobs.wait_and_run`.
- **External provider:** define a small interface + factory like `agents/llm/` or `agents/search/` (settings-selected, a `mock` for tests, `disabled` default for anything networked); route HTTP through the SSRF-safe fetcher; no paid service without explicit approval; document env vars.

## 9. Local commands ([DEVELOPMENT.md](DEVELOPMENT.md) has the full list)
```bash
cp .env.example .env && docker compose up --build -d      # stack (frontend :3000, backend :8000)
docker compose logs -f backend rss-worker article-processor matching-worker
docker compose exec backend pytest -W error -q            # backend tests (isolated _test DB)
docker compose exec backend alembic current|check|upgrade head
cd frontend && npm run typecheck && npm run lint && npm test && npm run build
docker compose exec backend python -m app.admin_cli grant --email you@example.com
docker compose exec backend python -m app.seed            # registry seed (idempotent)
docker compose exec postgres sh -c 'psql -U $POSTGRES_USER -d $POSTGRES_DB'   # inspect data
docker compose restart rss-worker matching-worker         # after backend code changes
docker compose --profile e2e up -d --build --wait e2e-backend e2e-frontend    # synthetic demo stack :3100
```
Debugging tips: 401/403 → cookie/CSRF/Origin (`TRUSTED_ORIGINS`); empty opportunities → check each stage's table counts (articles → `article_brands` → events `accepted` → `leads`); stuck admin job → worker not running or old code; Ollama HTTP 500 → lower `OLLAMA_NUM_CTX` (3072) or add Docker memory.
