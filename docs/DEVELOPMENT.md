# Development commands, CI, troubleshooting

_Moved verbatim from the former CLAUDE.md._

## Development commands

```bash
# Stack
cp .env.example .env
docker compose up --build -d
scripts/verify-stack.sh                 # TIMEOUT_SECONDS=180 by default
docker compose logs -f backend
docker compose down                     # keep DB data
docker compose down -v                  # also delete DB volume (re-runs init scripts)

# Migrations (run automatically at backend start)
docker compose exec backend alembic current
docker compose exec backend alembic upgrade head
docker compose exec backend alembic revision --autogenerate -m "describe change"   # dev override mounts ./backend/alembic
docker compose exec backend alembic check            # models and migrations in sync?
docker compose exec backend alembic downgrade -1

# Backend tests (isolated <POSTGRES_DB>_test database, created automatically)
docker compose exec backend pytest -v
# or on the host, against the Compose Postgres:
cd backend && python3.12 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
set -a; . ../.env; set +a
TEST_DATABASE_URL="postgresql://$POSTGRES_USER:$POSTGRES_PASSWORD@localhost:$POSTGRES_HOST_PORT/${POSTGRES_DB}_test" pytest -v

# End-to-end auth checks through the Next.js proxy (stack must be running; trips the login rate limit at the end)
python3 scripts/e2e_auth.py

# Frontend checks (host, Node 24)
cd frontend && npm ci && npm run typecheck && npm run lint && npm test && npm run build

# Browser e2e (stack must be running; run BEFORE scripts/e2e_auth.py, or restart the backend
# afterwards, because that script deliberately trips the shared login rate limit)
cd frontend && npx playwright install chromium     # once; downloads Chromium for Playwright
npm run test:e2e                                    # E2E_BASE_URL defaults to http://localhost:3000

# Profile API by hand (after the curl login below):
curl -s $O/api/legal/current
curl -s $O/api/taxonomy/categories
curl -b jar.txt -X POST $O/api/users/profile -H 'Content-Type: application/json' -H "Origin: $O" \
  -H "X-CSRF-Token: $CSRF" -d '{"display_name":"Ada","categories":["technology"],"audience_size":12500,
  "ig_handle":"@ada","accept_terms":true,"terms_version":"dev-placeholder-2026-12-17"}'
curl -b jar.txt $O/api/users/profile

# Registry: seed (idempotent) and end-to-end checks (needs ADMIN_API_KEY in .env)
docker compose exec backend python -m app.seed
set -a; . ./.env; set +a; python3 scripts/e2e_registry.py

# Registry by hand. Admin calls go to the backend port directly, NOT through :3000/api.
# Load the key into the shell without echoing it:
set -a; . ./.env; set +a
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" "http://localhost:8000/sources?source_type=rss&is_active=true"
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" -H 'Content-Type: application/json' \
  -d '{"name":"Example","homepage_url":"https://example.com/","source_type":"news_website","source_url":"https://example.com/","priority":40,"industries":["technology_software"]}' \
  http://localhost:8000/sources
curl -s -X PATCH -H "X-Admin-API-Key: $ADMIN_API_KEY" -H 'Content-Type: application/json' \
  -d '{"is_active":false}' http://localhost:8000/sources/<id>          # disable, not delete
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" -H 'Content-Type: application/json' \
  -d '{"name":"Example Brand","website":"https://www.example-brand.com","country_code":"IN","industries":["fashion_apparel"],"business_models":["d2c","b2c"],"aliases":["ExBrand"]}' \
  http://localhost:8000/brands
# Creator reads through the proxy (jar.txt from "Commands: register, log in" below):
curl -s -b jar.txt "http://localhost:3000/api/brands?q=boat&industry=consumer_electronics&page=1&page_size=20"
curl -s -b jar.txt http://localhost:3000/api/brand-taxonomy

# RSS crawler (see "Phase 5")
docker compose exec rss-worker python -m app.workers.rss_worker --once          # due sources now
docker compose exec rss-worker python -m app.workers.rss_worker --once --force  # all active RSS sources now
docker compose logs -f rss-worker
docker compose exec backend pytest -v tests/test_crawler_*.py tests/test_rss_worker.py   # crawler tests (no network)

# Article processing (see "Phase 6")
docker compose exec article-processor python -m app.workers.article_processor --once
docker compose logs -f article-processor
docker compose exec backend pytest -v tests/test_processing_*.py tests/test_article_processor_worker.py
docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -v tests/test_processing_models.py   # real models

# Brand discovery (see phase-15a): runs automatically after each article-processor cycle
docker compose exec article-processor python -m app.brand_discovery status
docker compose exec article-processor python -m app.brand_discovery candidates --status uncertain --limit 20
docker compose exec article-processor python -m app.brand_discovery show "Brand Name"
docker compose exec article-processor python -m app.brand_discovery preview --limit 50   # dry run, no writes
docker compose exec article-processor python -m app.brand_discovery run [--reconsider]
docker compose exec backend pytest -q tests/test_brand_discovery.py
docker compose exec article-processor python -m tests.brand_discovery_live_check   # isolated <db>_bd_live_test, real models
# Signals / events / eligibility (see phase-15b): runs automatically after brand discovery
# Unified evidence (MS1, see phases/phase-ms1-unified-evidence.md): mirrored automatically after each cycle
docker compose exec backend python -m app.evidence status
docker compose exec backend python -m app.evidence mirror --batches 5
docker compose exec backend python -m app.evidence open-identities
docker compose exec backend pytest -v tests/test_evidence.py tests/test_evidence_legacy.py
# MS2 recruitment, opt-in. See phase-ms2-recruitment for provider and adapter switches.
docker compose --profile recruitment run --rm --no-deps recruitment-worker python -m app.recruitment plan
docker compose exec backend pytest -q tests/test_recruitment.py
docker compose exec article-processor python -m app.signals status
docker compose exec article-processor python -m app.signals signals --type product_launch --limit 20
docker compose exec article-processor python -m app.signals events --status candidate
docker compose exec article-processor python -m app.signals run [--reclassify]
docker compose exec backend pytest -q tests/test_signals.py
docker compose exec article-processor python -m tests.signals_live_check   # isolated <db>_sig_live_test, real models
# Research / search / quality (see phase-15c)
docker compose --profile search up -d searxng          # private SearXNG; then SEARCH_PROVIDER=searxng, SEARXNG_BASE_URL=http://searxng:8080
docker compose exec research-worker python -m app.workers.research_worker --once
docker compose exec backend python -m app.evaluation.quality [--json]
docker compose exec backend pytest -q tests/test_phase15c.py tests/test_evaluation_quality.py
# Pipeline reliability (see phase-15d). Two documented configurations over the same compose file (later --env-file wins):
docker compose --env-file .env --env-file config/minimal.env up -d            # deterministic only: no Ollama/SearXNG, console email
docker compose --env-file .env --env-file config/full-intelligence.env up -d  # + profiles llm,search; local LLM fallbacks + research agent
docker compose --env-file .env --env-file config/full-intelligence.env run --rm research-worker python -m app.workers.research_worker --once
#   (Ollama needs ~2.5 GB free for qwen3:1.7b at OLLAMA_NUM_CTX=8192; on a 4 GB Docker VM pass -e OLLAMA_NUM_CTX=4096..6144)
docker compose exec backend python -m app.admin_cli mark-synthetic --email x@example.com   # also unmark-synthetic, list-synthetic (audited)
docker compose exec matching-worker sh -c 'cd /app && python -m app.evaluation.quality --embeddings http://article-processor:8001 --thresholds 35,40,45,50,55'
docker compose exec backend pytest -q tests/test_phase15d.py
# Hosted LLM (see phase-15e): Gemini free tier for public research/classification/enrichment, no Ollama.
#   GEMINI_API_KEY goes in .env only (edit the file; never paste it into commands).
docker compose --env-file .env --env-file config/cloud-intelligence.env build research-worker article-processor
docker compose --env-file .env --env-file config/cloud-intelligence.env up -d
docker compose --env-file .env --env-file config/cloud-intelligence.env exec research-worker python -m app.agents.llm.gemini_check [--list]
docker compose exec backend pytest -q tests/test_gemini.py   # mocked HTTP only

# Discovery agent (see "Phase 7"; manual only)
docker compose --profile llm up -d ollama && docker compose exec ollama ollama pull qwen3:1.7b
docker compose --profile agent run --rm discovery-agent                         # one bounded run
docker compose --profile agent run --rm -e LLM_PROVIDER=mock discovery-agent    # no model
docker compose exec backend python -m app.agents.review runs | run <id> | candidates | candidate <id>
docker compose exec backend pytest -v tests/test_agent_*.py
docker compose --profile agent run --rm -e RUN_LLM_TESTS=1 discovery-agent pytest -v tests/test_agent_llm.py

# Niches, embeddings and search (see "Phase 8")
docker compose exec backend python -m app.embeddings versions | coverage [--version KEY]
docker compose exec article-processor python -m app.embeddings backfill --version KEY [--kind articles|brands|niches]
docker compose exec backend python -m app.embeddings calibrate --version KEY
docker compose exec backend python -m app.embeddings activate KEY --duplicate-threshold X --event-threshold Y
docker compose exec backend python -m app.embeddings purge KEY --yes      # retired versions only
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" "http://localhost:8000/search?q=organic%20skincare&mode=hybrid"
docker compose exec backend pytest -v tests/test_niches.py tests/test_embeddings.py tests/test_search*.py
docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -s tests/test_search_eval_models.py
docker compose exec backend env RUN_BENCHMARKS=1 pytest -s tests/test_search_benchmark.py

# Matching and leads (see "Phase 9")
docker compose exec backend python -m app.matching.review events --status candidate | event <id> | runs | lead <id>
docker compose exec backend python -m app.matching.review accept <event-id> --signal-type TYPE [--event-date D] \
    [--expires-at D] [--collaboration-confirmed] [--unresolved] [--min-audience N] [--notes TEXT]
docker compose exec matching-worker python -m app.workers.matching_worker --once [--creator-id ID | --event-id ID]
docker compose logs -f matching-worker
docker compose exec backend pytest -v tests/test_matching_*.py tests/test_leads_api.py
docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -s tests/test_matching_eval_models.py \
    tests/test_matching_worked_example.py

# Brand contacts and CRM (see "Phase 10")
set -a; . ./.env; set +a
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" "http://localhost:8000/brands/<brand-id>/contacts?include_inactive=true"
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" -H 'Content-Type: application/json' -d '{"contact_type":"partnership_page",
  "contact_value":"https://brand.example.com/collab","department":"brand_partnerships",
  "source_url":"https://brand.example.com/collab","source_kind":"official_partnership_page",
  "verification_status":"source_verified"}' http://localhost:8000/brands/<brand-id>/contacts
curl -s -X PATCH -H "X-Admin-API-Key: $ADMIN_API_KEY" -H 'Content-Type: application/json' \
  -d '{"verification_status":"source_verified"}' http://localhost:8000/brands/<brand-id>/contacts/<contact-id>  # re-verified now
curl -s -X PATCH -H "X-Admin-API-Key: $ADMIN_API_KEY" -H 'Content-Type: application/json' \
  -d '{"is_active":false}' http://localhost:8000/brands/<brand-id>/contacts/<contact-id>                         # deactivate
docker compose exec backend pytest -v tests/test_contacts.py tests/test_crm.py
docker compose --profile e2e up -d --build --wait e2e-backend e2e-frontend      # SYNTHETIC research e2e (see README)

# Admin console (see phase-14): admins are provisioned only with the backend command, for an existing active user
docker compose exec backend python -m app.admin_cli grant --email you@example.com      # also: revoke, list
docker compose exec backend pytest -v tests/test_admin.py tests/test_dashboard.py
# Jobs run inside rss-worker (crawl) and matching-worker (rescore); both must be running to complete a job from /admin/jobs.

# Feedback and outcomes (see phase-13)
docker compose exec backend pytest -v tests/test_feedback.py

# Pitch drafts (see phase-12): mocked inference in CI; live check needs `docker compose --profile llm up -d ollama` + the model
docker compose exec backend pytest -v tests/test_pitches.py

# Digests and notifications (see "Phase 11")
docker compose logs -f digest-worker
docker compose exec backend pytest -v tests/test_digest_unit.py tests/test_digest_service.py tests/test_notifications_api.py
docker compose exec digest-worker python -m app.workers.digest_worker --once                       # one tick now
docker compose exec digest-worker python -m app.workers.digest_worker --once --user-id <user-id> --force   # manual digest
# Mailpit (DEV ONLY, override file): in .env set EMAIL_PROVIDER=smtp SMTP_HOST=mailpit, then
docker compose up -d mailpit && docker compose up -d digest-worker      # inbox: http://127.0.0.1:8025 (default provider simulates)
# Sample digest from SYNTHETIC data: load the e2e fixtures (see README), opt the e2e creator in via the API/UI, then run the
# worker once against the e2e database with -e DATABASE_URL=<…_e2e_test url> -e DIGEST_MIN_SCORE=50 (the fixtures' second brand scores 55.8).

# Database shell
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```


## CI (GitHub Actions)

`.github/workflows/ci.yml` runs three jobs on push to `main` / PRs:

1. **backend-tests** — Python 3.12 with a disposable `pgvector` service container. `pytest -v -W error`
   against `sponsorship_intel_test`; `JWT_SECRET` is generated randomly by `conftest.py`.
2. **frontend-checks** — Node 24, `npm ci`, typecheck, lint, Vitest unit tests, production build.
3. **compose-stack** — copies `.env.example` to `.env` and fills in a random, masked `JWT_SECRET`. It builds images (incl. backend
   `runtime` target), runs `up -d` and `scripts/verify-stack.sh` (bounded waits, fails on non-200 / non-`ok`),
   checks `alembic current` is at head and `alembic check`, runs pytest in the container, runs the
   **Playwright browser tests** (Chromium installed on the runner, report uploaded on failure), runs the
   registry seed **twice** (asserting the second run changes nothing) and `scripts/e2e_registry.py`
   (with a random, masked `ADMIN_API_KEY`), then `scripts/e2e_auth.py` through the Next.js proxy.
   The `rss-worker` must log a finished cycle (bounded wait) right after start-up, before any source exists;
   CI sets `RSS_CRAWL_INTERVAL_SECONDS=86400`, so it never fetches the live feeds the seed registers.
   All crawler tests use mocked HTTP and fake DNS, and `tests/conftest.py` blocks Python socket connections
   to public addresses, so the test suite cannot reach the internet.
   The `article-processor` image is **built but not started** (its first start would download model weights from
   the Hugging Face Hub). Instead CI checks, offline, that the image contains the pinned spaCy model,
   sentence-transformers and CPU-only torch, that the worker CLI starts, and runs the deterministic processing tests
   inside that image. Processing logic is covered by those tests (hashing embedder, blank spaCy pipeline, real
   pgvector); the real-model test is opt-in (`RUN_MODEL_TESTS=1`) and not part of CI.
   Phase 8: the niche, embedding-version and search tests run in the default suite and again inside the
   `processor` image (hashing embedder, real pgvector incl. the HNSW index); the embedding CLI (`versions`,
   `coverage`) is run offline; the second seed run must report 28 unchanged niches and 4 unchanged brand links;
   `scripts/e2e_registry.py` checks `/search` (keyword mode, which needs no model) and `/niches` through the proxy.
   The real-model evaluation and the HNSW benchmark are opt-in and never run in CI.
   Phase 9: the matching tests (scoring, pipeline, labelled evaluation, worked example) run in the default suite and
   again in the `processor` image (hashing embedder); the matching worker runs once with `QUERY_EMBEDDING_URL`
   empty (no model, no network) and its run history must read `completed`.
   Phase 10: contact and CRM tests run in the default suite; the second seed run must report 7 unchanged brand
   contacts; `scripts/e2e_registry.py` checks the admin contact list, the creator anti-harvesting 404 and that admin
   writes are refused through the proxy; the `e2e` profile (`e2e-backend`, `e2e-frontend`) is started with a random,
   masked `E2E_PASSWORD`, SYNTHETIC fixtures are loaded into `<db>_e2e_test`, and the Playwright research spec runs
   the full workflow (including a matching rerun through `E2E_RERUN_CMD` and the cross-creator check).
   The **discovery agent** is tested by the deterministic suite (scripted LLM, mocked HTTP and search); CI then runs
   the agent CLI once with `LLM_PROVIDER=mock` and checks it ends `no_finding`. The `ollama` service is never
   started in CI (no model downloads, no web search, no live sites). On failure the job prints `ps` + logs; it always runs
   `down --volumes --remove-orphans` on a per-run `COMPOSE_PROJECT_NAME`.
   It sets `COMPOSE_FILE=docker-compose.yml`, so the dev override (bind mounts) is not used.

To reproduce CI locally: `COMPOSE_FILE=docker-compose.yml docker compose up --build -d && scripts/verify-stack.sh`.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `Bind for 127.0.0.1:5432 failed: port is already allocated` | A host Postgres is running. Set `POSTGRES_HOST_PORT=5433` in `.env`. Same for 8000/3000. |
| `required variable POSTGRES_USER is missing` | Create `.env` from `.env.example`. |
| `pgvector extension is not enabled` | The volume was initialized before `db/init` existed. `docker compose down -v && docker compose up -d` (deletes local DB data), or run `CREATE EXTENSION vector;` manually. |
| Postgres auth fails after changing `.env` | Credentials are fixed at first init. Recreate the volume (`down -v`). |
| Frontend shows `Backend unreachable: HTTP 500` | Backend not healthy or `BACKEND_URL` wrong. `docker compose ps`, `docker compose logs backend`. |
| Frontend container fails with missing modules after changing `package.json` | `docker compose build frontend && docker compose up -d --renew-anon-volumes frontend`. |
| Linux: frontend logs `EACCES: permission denied, open '/app/next-env.d.ts'` and requests hang | Your host uid is not 1000, so the container's `node` user cannot write the bind-mounted `./frontend`. Run without the dev override (`COMPOSE_FILE=docker-compose.yml docker compose up --build -d`, no hot reload), or make `./frontend` writable by uid 1000. |
| Code changes not picked up | Backend reloads from `./backend/app`; frontend uses Turbopack HMR from `./frontend`. Restart the service if file events are not delivered (some VM/WSL setups). |
| `required variable JWT_SECRET is missing` / `JWT_SECRET must be a random value` | Generate one: `python3 -c "import secrets; print(secrets.token_urlsafe(64))"` and put it in `.env`. |
| Login works but `/dashboard` bounces to `/login` | The cookie was not stored. Over plain HTTP set `AUTH_COOKIE_SECURE=false` (local only), and open the app via an origin listed in `TRUSTED_ORIGINS`. |
| `403 Untrusted origin` | Add the exact browser origin (scheme://host:port) to `TRUSTED_ORIGINS` and restart the backend. |
| `403 CSRF token missing or invalid` | Send the `si_csrf` cookie value in `X-CSRF-Token`; log in again if the session changed. |
| Playwright: `Too many attempts` / login stays on `/login` | The shared login rate limit was used up (often by `scripts/e2e_auth.py`). `docker compose restart backend` or wait 60 s. |
| Playwright: `strict mode violation … resolved to 2 elements` | A hidden, still-mounted previous route matched. Use `getByRole(...)` or `.filter({ visible: true })`. |
| Onboarding submit returns 400 "outdated terms version" | `CURRENT_TERMS_VERSION` changed while the page was open: reload. |
| `429 Too many attempts` | Wait `Retry-After` seconds, or restart the backend (in-memory counters). `scripts/e2e_auth.py` trips this on purpose. |
| pytest: `TEST_DATABASE_URL is not set` / `must end in '_test'` | Run tests in the container (`docker compose exec backend pytest`) or set `TEST_DATABASE_URL` as shown above. |
| `alembic check` reports new operations | Models changed without a migration: `alembic revision --autogenerate -m ...` and review it. |
| Admin call returns `503 Administrative API is not configured` | Set `ADMIN_API_KEY` in `.env` and `docker compose up -d backend` (recreates the container with the new env). |
| Admin call returns `401` | Wrong/missing `X-Admin-API-Key`. Load it with `set -a; . ./.env; set +a` and send `$ADMIN_API_KEY`. |
| Admin call via `localhost:3000/api/...` returns `403 Administrative requests are not accepted…` | By design: call the backend port (`localhost:8000`) directly. |
| Backend fails to start: `ADMIN_API_KEY must be a random value` | The key is shorter than 32 chars or a placeholder: generate a new one. |
| `ModuleNotFoundError: pycountry` after pulling | `docker compose build backend && docker compose up -d backend` (new dependency). |
| `rss-worker` logs `worker.waiting reason="database at revision 0003…"` | The backend has not applied migrations yet (it does at start). Check `docker compose logs backend`. |
| `--once` exits with code 75 | A crawl cycle is already running (advisory lock). Wait for it, or check `docker compose logs rss-worker`. |
| A source shows `not_due` | It was attempted < `RSS_MIN_SOURCE_INTERVAL_SECONDS` ago (longer after failures). Use `--once --force`. |
| Run `failed` with `fetch disallowed by robots.txt` | The site disallows the feed for this User-Agent. Respect it, or deactivate the source. |
| Run `failed` with `unsafe destination` | The feed URL or a redirect points to a non-public/blocked host or port. Fix the source URL. |
| Run `failed` with `HTTP 403/404/410` | Feed blocked or moved: verify the URL manually, update or deactivate the source. It is retried with backoff, never auto-disabled. |
| Worker code changes not picked up | The worker has no auto-reload: `docker compose restart rss-worker` (after `docker compose build rss-worker` for new dependencies). |
| `article-processor` logs `worker.model_load_failed` on first start | It could not download the weights (no internet), or `HF_HUB_OFFLINE=1` with an empty cache. Start once online; the `model-cache` volume keeps them. |
| `article-processor` OOM-killed / exit 137 | Give Docker Desktop more memory (≥ 4 GB total) or lower `EMBEDDING_BATCH_SIZE` / `PROCESSING_BATCH_SIZE`. |
| Articles stuck in `processing` | A worker died mid-batch; they are recovered after `PROCESSING_STALE_AFTER_SECONDS` (default 30 min). |
| Articles `failed` with attempts = max | Inspect `processing_error`, fix the cause, then `--once --retry-failed`. |
| Backend crash-loops with `No module named 'pgvector'` after pulling | Rebuild: `docker compose build backend rss-worker article-processor && docker compose up -d`. |
| `discovery-agent` fails with `cannot reach Ollama` | `docker compose --profile llm up -d ollama` (and pull the model). Or run with `-e LLM_PROVIDER=mock`. |
| Run `failed` with `model 'qwen3:1.7b' is not available` | `docker compose exec ollama ollama pull qwen3:1.7b`. |
| Agent run `budget_exhausted` (`max_runtime`) | CPU inference in Docker is slow: raise `AGENT_MAX_RUNTIME_SECONDS`, or use `qwen3:0.6b`. |
| Agent exits with code 75 | Another discovery run holds the run lock. |
| Ollama container OOM-killed | Stop `frontend`/`article-processor` while running the agent, give Docker more memory, or use `qwen3:0.6b`. |
| Docker Engine stopped / builds fail with "no space left" | The host disk is full. Free space, then quit and reopen Docker Desktop. **Never** use Troubleshoot → "Clean / Purge data" or "Reset to factory defaults": they delete the database volume. |
| `Cannot connect to the Docker daemon` | Start Docker Desktop (macOS/Windows) or `sudo systemctl start docker` (Linux). |
| Windows | Use WSL2 (`wsl --install`) with Docker Desktop's WSL2 backend; keep the repo inside the WSL filesystem. |

### Installing prerequisites

```bash
# macOS (Homebrew)
brew install python@3.12 node@24 git gh && brew install --cask docker
# Debian/Ubuntu
sudo apt-get update && sudo apt-get install -y python3 python3-venv git docker.io docker-compose-v2
curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash - && sudo apt-get install -y nodejs
# RHEL/Fedora
sudo dnf install -y python3.12 git nodejs docker docker-compose-plugin   # or the Docker CE repo
```


