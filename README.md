# sponsorship-intel

Foundation for the Sponsorship Intel SaaS: a **Next.js (App Router, TypeScript)** frontend,
a **FastAPI (Python 3.12)** backend and **PostgreSQL 17 + pgvector**, all run locally with
Docker Compose. Only free, open-source tooling is used.

> Status: Phase 2. Email/password auth (Argon2id, JWT in HttpOnly cookies, CSRF protection) and
> per-user tenant isolation, demonstrated with a temporary `notes` resource. No sponsorship features yet.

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
**Dashboard** (shows your email and your private notes).

## Tests

```bash
docker compose exec backend pytest -v            # isolated <POSTGRES_DB>_test database
cd frontend && npm run typecheck && npm run lint && npm run build
```

## URLs

| URL | What |
|-----|------|
| http://localhost:3000 | Next.js dev server |
| http://localhost:3000/api/health | Frontend proxy → backend `/health` |
| http://localhost:3000/signup, `/login`, `/dashboard` | Auth pages |
| `/api/auth/signup`, `/api/auth/login`, `/api/auth/logout` | Auth API (via proxy) |
| `/api/users/me`, `/api/notes` | Protected API (cookie or Bearer) |
| http://localhost:8000/health | FastAPI health endpoint |
| http://localhost:8000/docs | FastAPI OpenAPI UI |
| `localhost:5432` | PostgreSQL (port configurable via `POSTGRES_HOST_PORT`) |

All published ports bind to `127.0.0.1` only.

See [CLAUDE.md](CLAUDE.md) for architecture decisions, environment variables, migrations, the
auth/cookie/CSRF design, tenant isolation rules, curl examples, security limitations and troubleshooting.
