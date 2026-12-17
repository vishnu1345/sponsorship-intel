# sponsorship-intel

Foundation for the Sponsorship Intel SaaS: a **Next.js (App Router, TypeScript)** frontend,
a **FastAPI (Python 3.12)** backend and **PostgreSQL 17 + pgvector**, all run locally with
Docker Compose. Only free, open-source tooling is used.

> Status: infrastructure skeleton only — a `/health` endpoint wired end to end. No business logic yet.

## Quick start

```bash
cp .env.example .env          # then edit values; .env is git-ignored
docker compose up --build -d
scripts/verify-stack.sh       # bounded readiness + smoke checks
```

Open http://localhost:3000 — the page shows `Backend status: ok`.

| URL | What |
|-----|------|
| http://localhost:3000 | Next.js dev server |
| http://localhost:3000/api/health | Frontend proxy → backend `/health` |
| http://localhost:8000/health | FastAPI health endpoint |
| http://localhost:8000/docs | FastAPI OpenAPI UI |
| `localhost:5432` | PostgreSQL (port configurable via `POSTGRES_HOST_PORT`) |

All published ports bind to `127.0.0.1` only.

See [CLAUDE.md](CLAUDE.md) for architecture decisions, environment variables, commands and troubleshooting.
