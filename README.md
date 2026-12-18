# sponsorship-intel

Foundation for the Sponsorship Intel SaaS: a **Next.js (App Router, TypeScript)** frontend,
a **FastAPI (Python 3.12)** backend and **PostgreSQL 17 + pgvector**, all run locally with
Docker Compose. Only free, open-source tooling is used.

> **Status:** Phases 1–10 complete (auth and tenancy, onboarding, registry, RSS crawler, article processing,
> discovery agent, search, matching/leads, research workspace and manual CRM). See
> [docs/PROGRESS.md](docs/PROGRESS.md) for phase status, decisions and limitations.
> Instagram data is self-reported and unverified; legal pages are placeholders; nothing is sent to anyone;
> scores are ranking indicators, not probabilities.

## Quick start

```bash
cp .env.example .env          # then edit values; .env is git-ignored
# JWT_SECRET is required and has no default:
python3 -c "import secrets; print(secrets.token_urlsafe(64))"   # paste into JWT_SECRET= in .env
# Optional, for registry admin calls (else the admin API answers 503):
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # paste into ADMIN_API_KEY= in .env
docker compose up --build -d  # the backend runs `alembic upgrade head` on start
scripts/verify-stack.sh       # bounded readiness + smoke checks
docker compose exec backend python -m app.seed   # example brands + sources (idempotent, re-runnable)
# The rss-worker crawls active RSS sources at start and every 30 min; to crawl now:
docker compose exec rss-worker python -m app.workers.rss_worker --once --force
# The article-processor downloads its model weights (~90 MB) into the model-cache volume on first start,
# then processes pending articles every 5 min; to process now:
docker compose exec article-processor python -m app.workers.article_processor --once
python3 scripts/e2e_auth.py   # optional: end-to-end auth checks through the Next.js proxy
# Discovery agent (manual): local model once (~1.4 GB), then one bounded run
docker compose --profile llm up -d ollama && docker compose exec ollama ollama pull qwen3:1.7b
docker compose --profile agent run --rm discovery-agent
docker compose exec backend python -m app.agents.review candidates     # inspect / review results
# Embedding versions (Phase 8): status, coverage, multilingual backfill (~470 MB download once)
docker compose exec backend python -m app.embeddings versions
docker compose exec article-processor python -m app.embeddings backfill --version multilingual-minilm-l12-v2
```

Open http://localhost:3000 — the page shows `Backend status: ok`. Then **Sign up** → **Log in** →
**Onboarding** (display name, categories, Instagram username and followers, accept the placeholder terms) →
**Dashboard** (your saved profile, marked self-reported, plus private notes). Logging in again goes straight
to the dashboard once onboarding is complete.

## Tests

```bash
docker compose exec backend pytest -v            # isolated <POSTGRES_DB>_test database (incl. crawler and
                                                 # processing tests; mocked HTTP and embedder, no network)
docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -v tests/test_processing_models.py
                                                 # opt-in: real local models on synthetic fixtures
docker compose --profile agent run --rm -e RUN_LLM_TESTS=1 discovery-agent pytest -v tests/test_agent_llm.py
                                                 # opt-in: real local LLM (needs the ollama service + model)
docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -s tests/test_search_eval_models.py
                                                 # opt-in: labelled relevance evaluation, both embedding models
docker compose exec backend env RUN_BENCHMARKS=1 pytest -s tests/test_search_benchmark.py   # opt-in: HNSW vs exact
cd frontend && npm run typecheck && npm run lint && npm test && npm run build   # npm test = Vitest
cd frontend && npx playwright install chromium && npm run test:e2e              # browser flow (stack running)
set -a; . ./.env; set +a; python3 scripts/e2e_registry.py   # registry checks (after the seed)
python3 scripts/e2e_auth.py                     # API checks via the proxy (run last: trips the rate limit)

# Research/CRM browser workflow (Phase 10): SYNTHETIC fixtures in their own <POSTGRES_DB>_e2e_test database
docker compose --profile e2e up -d --build --wait e2e-backend e2e-frontend
export E2E_PASSWORD="e2e $(openssl rand -hex 24)"          # test-only password for the synthetic creators
docker compose --profile e2e exec -T -e E2E_PASSWORD="$E2E_PASSWORD" e2e-backend python -m tests.e2e_fixtures load
cd frontend && E2E_RESEARCH_BASE_URL=http://localhost:3100 \
  E2E_RERUN_CMD="cd .. && docker compose --profile e2e exec -T e2e-backend python -m tests.e2e_fixtures rematch" \
  npx playwright test e2e/research.spec.ts

# Digests and notifications (Phase 11): the digest-worker simulates email by default (nothing is sent).
# Dev inbox: set EMAIL_PROVIDER=smtp SMTP_HOST=mailpit in .env, `docker compose up -d mailpit digest-worker`, open http://127.0.0.1:8025
docker compose exec backend pytest -v tests/test_digest_unit.py tests/test_digest_service.py tests/test_notifications_api.py
```

## URLs

| URL | What |
|-----|------|
| http://localhost:3000 | Next.js dev server |
| http://localhost:3000/api/health | Frontend proxy → backend `/health` |
| http://localhost:3000/signup, `/login`, `/onboarding`, `/dashboard` | Auth and onboarding pages |
| http://localhost:3000/legal/terms, `/legal/privacy` | Placeholder terms / privacy notice |
| `/api/auth/signup`, `/api/auth/login`, `/api/auth/logout` | Auth API (via proxy) |
| `/api/users/me`, `/api/users/profile`, `/api/notes` | Protected API (cookie or Bearer) |
| `/api/taxonomy/categories`, `/api/legal/current` | Public reference data |
| `/api/brands`, `/api/brands/{id}`, `/api/brand-taxonomy` | Brand registry reads (logged-in creators) |
| `http://localhost:8000/brands`, `/sources` (+ `/{id}`) | Registry admin API: `X-Admin-API-Key` header, backend port only (the web proxy refuses it) |
| `http://localhost:8000/discovery/candidates`, `/agent-runs` (+ `/{id}`) | Discovery agent results and traces (admin key, read-only) |
| http://localhost:8000/health | FastAPI health endpoint |
| http://localhost:8000/docs | FastAPI OpenAPI UI |
| `localhost:5432` | PostgreSQL (port configurable via `POSTGRES_HOST_PORT`) |

All published ports bind to `127.0.0.1` only.

See [docs/README.md](docs/README.md) for the documentation index (architecture, security, development commands, per-phase design, limitations).

### Crawler: what was collected

```bash
docker compose logs -f rss-worker
docker compose exec postgres psql -U sponsorship -d sponsorship_intel -c \
  "SELECT s.name, r.started_at, r.status, r.http_status, r.articles_inserted, r.duplicates_skipped
   FROM crawl_runs r JOIN sources s ON s.id = r.source_id ORDER BY r.started_at DESC LIMIT 10;"
```

### Article processing: what was derived

```bash
docker compose logs -f article-processor
docker compose exec postgres psql -U sponsorship -d sponsorship_intel -c \
  "SELECT processing_status, count(*) FROM articles GROUP BY 1;" -c \
  "SELECT name, entity_type, resolution, count(*) FROM article_entities GROUP BY 1,2,3 ORDER BY 4 DESC LIMIT 15;"
```

Embedding/duplicate thresholds and event grouping are **experimental**: event candidates are not verified
events and not sponsorship opportunities. See docs/phases/phase-06-article-processing.md for the pipeline, schema, SQL and limits.

### Discovery agent: runs and candidates

```bash
docker compose exec backend python -m app.agents.review runs              # status, reason, counts, tokens
docker compose exec backend python -m app.agents.review run <run-id>      # step-by-step trace
docker compose exec backend python -m app.agents.review candidate <id>    # finding + verified evidence
docker compose exec backend python -m app.agents.review decide <id> accept|reject|duplicate --notes "..."
```

Candidates are unverified research output (`pending_review`); `sponsorship_confirmed` can only be set by a human
reviewer. See docs/phases/phase-07-discovery-agent.md for the tools, budgets, validation rules, schema and limits.

### Search (Phase 8)

```bash
# creators (cookie, through the proxy) and admins (key, backend port) may search shared platform data
curl -s -b jar.txt "http://localhost:3000/api/search?q=organic%20skincare"                      # hybrid, 5 per type
curl -s -b jar.txt "http://localhost:3000/api/search?q=Mamaearth&type=brands&mode=keyword"
curl -s -b jar.txt "http://localhost:3000/api/search?q=मोबाइल%20गेमिंग&type=niches&mode=semantic"
curl -s -b jar.txt "http://localhost:3000/api/search?q=gaming&type=articles&industry=consumer_electronics&published_after=2026-12-01"
```

The response has separate `articles`, `brands` and `niches` arrays (never one mixed ranking) plus the mode actually
used, the embedding version and scores. Cosine similarity is a ranking signal, **not a probability** of relevance
or sponsorship intent. If the query-embedding service is down, hybrid search degrades to keyword search
(`semantic_available: false`); `mode=semantic` answers 503. See docs/phases/phase-08-taxonomy-search.md.

### Leads (Phase 9)

```bash
# Review an event (only accepted events can become recommendations; values must come from the evidence)
docker compose exec backend python -m app.matching.review events --status candidate
docker compose exec backend python -m app.matching.review accept <event-id> --signal-type product_launch \
    [--event-date 2026-12-20] [--expires-at 2026-12-31] [--collaboration-confirmed] [--unresolved] [--min-audience N]
# Accepting a discovery candidate about a registered brand creates its event automatically:
docker compose exec backend python -m app.agents.review decide <candidate-id> accept
# Matching runs daily in `matching-worker`; run it now / for one creator / for one event:
docker compose exec matching-worker python -m app.workers.matching_worker --once
docker compose exec matching-worker python -m app.workers.matching_worker --once --creator-id <profile-id>
docker compose exec matching-worker python -m app.workers.matching_worker --once --event-id <event-id>
docker compose exec backend python -m app.matching.review runs | lead <lead-id>     # history; why a lead scored
# Creator API (cookie through the proxy; feedback needs X-CSRF-Token)
curl -s -b jar.txt "http://localhost:3000/api/creators/me/leads?min_score=50&sort=score&page_size=20"
curl -s -b jar.txt "http://localhost:3000/api/creators/me/leads/<lead-id>"
curl -s -b jar.txt -X POST http://localhost:3000/api/creators/me/leads/<lead-id>/feedback -H "Origin: $O" \
  -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' -d '{"action":"save"}'
curl -s -b jar.txt -X PUT http://localhost:3000/api/creators/me/matching-profile -H "Origin: $O" \
  -H "X-CSRF-Token: $CSRF" -H 'Content-Type: application/json' -d '{"keywords":["sunscreen"],"niche_ids":[]}'
```

Leads are private to their creator (ownership from the session, never from a client-supplied id; others' leads
answer 404). `last_notified_at` is never set by matching or viewing; a 14-day notification cooldown only affects
`notification_eligible`. See docs/phases/phase-09-matching-leads.md for the formulas, configuration, evaluation and limits.

### Admin API example

```bash
set -a; . ./.env; set +a     # loads ADMIN_API_KEY without printing it
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" "http://localhost:8000/sources?is_active=true"
curl -s -X PATCH -H "X-Admin-API-Key: $ADMIN_API_KEY" -H 'Content-Type: application/json' \
  -d '{"is_active": false}' http://localhost:8000/brands/<id>     # disable without deleting
```

The admin key is a **temporary development mechanism**; it must be replaced by real admin accounts,
role-based authorization and an audit log before any public launch.
