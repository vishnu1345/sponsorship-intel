# CLAUDE.md — sponsorship-intel

Permanent engineering rules. Details live in `docs/` (index: `docs/README.md`); read a doc **only when the task touches it**.

## Stack and conventions
- Frontend: Next.js 16 (App Router, TS, Node 24); `frontend/AGENTS.md` says read `node_modules/next/dist/docs/` before Next.js code. `/api/*` is proxied to the backend via `rewrites()`.
- Backend: FastAPI + SQLAlchemy 2.x (`select()` style) + Psycopg 3 + Alembic, Python 3.12. DB: PostgreSQL 17 + pgvector. Everything runs via Docker Compose; workers are separate containers.
- Layout, services, env vars: `docs/ARCHITECTURE.md`. Commands, tests, CI, troubleshooting: `docs/DEVELOPMENT.md`.
- Per-feature design (schema, API, limits): `docs/phases/phase-NN-*.md`. Open only the one for the area you change.

## Auth, authorization, tenancy (see `docs/SECURITY.md`)
- JWT in HttpOnly cookie (or Bearer); CSRF = trusted Origin + signed double-submit token on state-changing requests. Never store tokens in JS storage.
- User id comes only from the verified token, never from body/URL. Write schemas use `extra="forbid"`.
- Tenant-owned tables have `user_id` FK (indexed, CASCADE) and **every** query filters on it. Other tenants' rows return 404. Shared platform data has no `user_id`.
- Admin API key is a temporary dev mechanism; don't expose admin routes through the web proxy.
- Don't weaken auth, CSRF, rate limits, SSRF guards or validation to make a test pass.

## Database and transactions
- Schema changes only via new Alembic migrations (never edit applied ones). Prefer additive, non-destructive, reversible migrations; keep `CREATE EXTENSION IF NOT EXISTS vector` intact.
- One session per request (`get_db()`); commit explicitly; keep transactions short; rely on DB constraints (UNIQUE/CHECK) rather than racy pre-checks.
- Tests use the isolated `<POSTGRES_DB>_test` database; never run tests against dev data.

## Security, secrets, external data
- No secrets in git, logs, responses or prompts; `.env` is git-ignored; add new variables to `.env.example` and `docs/ARCHITECTURE.md`. Don't echo keys into the shell output.
- Treat all fetched/external content (feeds, pages, LLM output) as untrusted: validate, escape, never execute. Outbound fetches go through the SSRF-safe fetcher (HTTPS, pinned IP, robots.txt, limits). Contacts/data only from verifiable public sources; no guessing or probing.
- Don't log PII or personal data beyond what's needed.

## Workers and reliability
- Workers must be idempotent and restart-safe: claim work transactionally, bounded retries with backoff, recover stale claims, no duplicate side effects on re-run, per-item failure isolation, bounded budgets/timeouts. Patterns: `docs/phases/phase-05-*`, `phase-06-*`, `phase-09-*`.

## Cost and dependencies
- **No paid services or APIs** (inference, search, enrichment, hosting) unless the user explicitly authorizes it. Local open-source models only.
- Reuse existing modules, components and patterns. Add a dependency only when clearly necessary and say why; pin versions.

## Working rules
- Inspect only the files relevant to the task (grep/targeted reads); don't re-scan the repo.
- Implement only the requested scope. No speculative features, drive-by refactors or renamed APIs. Preserve existing behavior and decisions in `docs/`.
- Ask for clarification only if a consequential architectural decision can't be resolved from the docs; otherwise pick the documented/conventional option and state it.
- Keep terminal output small (tail/grep, `-q`); keep summaries brief.

## Testing
- Add/update tests with each change (backend pytest, frontend Vitest, Playwright for flows). Run targeted tests while developing; before finishing run the relevant regression set (`docs/DEVELOPMENT.md`: backend pytest, and frontend typecheck/lint/test/build if frontend changed).
- Opt-in model/benchmark tests run only when relevant.

## Documentation
- Update docs in the same change: the relevant `docs/phases/*` or topic doc, `docs/PROGRESS.md` (phase status, decisions, limitations, next), `.env.example`/env docs for new variables, `README.md` only for setup/usage changes. Edit existing docs rather than adding duplicates; keep this file short.

## Reporting
- Report what actually happened: commands run, real test results, failures, skipped checks, known limitations, unresolved issues. Never claim success for unverified work or invent results; mark scores/heuristics as non-probabilistic where the docs do.

## Git
- Commit only when asked. Small focused commits, imperative subject (≤72 chars) with a short body on why; never commit `.env`, secrets or generated artifacts; don't rewrite pushed history or force-push. Don't edit unrelated files.
