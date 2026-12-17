# sponsorship-intel

Foundation for the Sponsorship Intel SaaS: a **Next.js (App Router, TypeScript)** frontend,
a **FastAPI (Python 3.12)** backend and **PostgreSQL 17 + pgvector**, all run locally with
Docker Compose. Only free, open-source tooling is used.

> Status: Phase 5. Email/password auth (Argon2id, JWT in HttpOnly cookies, CSRF protection),
> per-user tenant isolation, and **creator onboarding** (profile, categories, terms acceptance).
> Instagram details are **self-reported and unverified**: there is no Instagram integration yet (the Basic
> Display API is discontinued; a future phase will use Meta's official APIs for Business/Creator accounts).
> Terms and privacy pages are **development placeholders**, not legal documents.
> Phase 4 adds a shared **brand and source registry** (brands, aliases, industry / business-model taxonomy,
> discovery sources), an idempotent seed, and a **temporary admin API key**. It is a registry only: nothing
> crawls or fetches the registered URLs yet.
> Phase 5 adds a deterministic **RSS crawl pipeline**: an `rss-worker` container fetches active RSS sources on a
> schedule (SSRF-pinned HTTPS, robots.txt, conditional GET, retries with backoff) and stores normalized,
> de-duplicated `articles` with per-run history. No AI, scraping, brand extraction or matching yet.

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
python3 scripts/e2e_auth.py   # optional: end-to-end auth checks through the Next.js proxy
```

Open http://localhost:3000 — the page shows `Backend status: ok`. Then **Sign up** → **Log in** →
**Onboarding** (display name, categories, Instagram username and followers, accept the placeholder terms) →
**Dashboard** (your saved profile, marked self-reported, plus private notes). Logging in again goes straight
to the dashboard once onboarding is complete.

## Tests

```bash
docker compose exec backend pytest -v            # isolated <POSTGRES_DB>_test database (incl. crawler tests;
                                                 # mocked HTTP, external network blocked)
cd frontend && npm run typecheck && npm run lint && npm test && npm run build   # npm test = Vitest
cd frontend && npx playwright install chromium && npm run test:e2e              # browser flow (stack running)
set -a; . ./.env; set +a; python3 scripts/e2e_registry.py   # registry checks (after the seed)
python3 scripts/e2e_auth.py                     # API checks via the proxy (run last: trips the rate limit)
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
| http://localhost:8000/health | FastAPI health endpoint |
| http://localhost:8000/docs | FastAPI OpenAPI UI |
| `localhost:5432` | PostgreSQL (port configurable via `POSTGRES_HOST_PORT`) |

All published ports bind to `127.0.0.1` only.

See [CLAUDE.md](CLAUDE.md) for architecture decisions, environment variables, migrations, the
auth/cookie/CSRF design, tenant isolation rules, the creator profile schema, onboarding redirects,
category taxonomy, terms tracking, the brand/source registry (schema, normalization and duplicate policy,
taxonomy, source types, seed data, admin key, guidance for future crawlers), curl examples, security limitations
and troubleshooting.

### Crawler: what was collected

```bash
docker compose logs -f rss-worker
docker compose exec postgres psql -U sponsorship -d sponsorship_intel -c \
  "SELECT s.name, r.started_at, r.status, r.http_status, r.articles_inserted, r.duplicates_skipped
   FROM crawl_runs r JOIN sources s ON s.id = r.source_id ORDER BY r.started_at DESC LIMIT 10;"
```

### Admin API example

```bash
set -a; . ./.env; set +a     # loads ADMIN_API_KEY without printing it
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" "http://localhost:8000/sources?is_active=true"
curl -s -X PATCH -H "X-Admin-API-Key: $ADMIN_API_KEY" -H 'Content-Type: application/json' \
  -d '{"is_active": false}' http://localhost:8000/brands/<id>     # disable without deleting
```

The admin key is a **temporary development mechanism**; it must be replaced by real admin accounts,
role-based authorization and an audit log before any public launch.
