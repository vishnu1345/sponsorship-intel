# sponsorship-intel

Foundation for the Sponsorship Intel SaaS: a **Next.js (App Router, TypeScript)** frontend,
a **FastAPI (Python 3.12)** backend and **PostgreSQL 17 + pgvector**, all run locally with
Docker Compose. Only free, open-source tooling is used.

> Status: Phase 3. Email/password auth (Argon2id, JWT in HttpOnly cookies, CSRF protection),
> per-user tenant isolation, and **creator onboarding** (profile, categories, terms acceptance).
> Instagram details are **self-reported and unverified**: there is no Instagram integration yet (the Basic
> Display API is discontinued; a future phase will use Meta's official APIs for Business/Creator accounts).
> Terms and privacy pages are **development placeholders**, not legal documents.

## Quick start

```bash
cp .env.example .env          # then edit values; .env is git-ignored
# JWT_SECRET is required and has no default:
python3 -c "import secrets; print(secrets.token_urlsafe(64))"   # paste into JWT_SECRET= in .env
docker compose up --build -d  # the backend runs `alembic upgrade head` on start
scripts/verify-stack.sh       # bounded readiness + smoke checks
python3 scripts/e2e_auth.py   # optional: end-to-end auth checks through the Next.js proxy
```

Open http://localhost:3000 — the page shows `Backend status: ok`. Then **Sign up** → **Log in** →
**Onboarding** (display name, categories, Instagram username and followers, accept the placeholder terms) →
**Dashboard** (your saved profile, marked self-reported, plus private notes). Logging in again goes straight
to the dashboard once onboarding is complete.

## Tests

```bash
docker compose exec backend pytest -v            # isolated <POSTGRES_DB>_test database
cd frontend && npm run typecheck && npm run lint && npm test && npm run build   # npm test = Vitest
cd frontend && npx playwright install chromium && npm run test:e2e              # browser flow (stack running)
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
| http://localhost:8000/health | FastAPI health endpoint |
| http://localhost:8000/docs | FastAPI OpenAPI UI |
| `localhost:5432` | PostgreSQL (port configurable via `POSTGRES_HOST_PORT`) |

All published ports bind to `127.0.0.1` only.

See [CLAUDE.md](CLAUDE.md) for architecture decisions, environment variables, migrations, the
auth/cookie/CSRF design, tenant isolation rules, the creator profile schema, onboarding redirects,
category taxonomy, terms tracking, curl examples, security limitations and troubleshooting.
