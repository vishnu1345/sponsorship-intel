# CLAUDE.md — sponsorship-intel

Engineering notes and decision log for this repository. Keep this file current when the
stack, environment variables or commands change.

## Scope

- **Phase 1:** three services wired together with a `/health` round trip, tests and CI.
- **Phase 2:** email/password authentication, JWT in HttpOnly cookies, CSRF
  protection, and application-level multi-tenancy, demonstrated with a temporary `notes` resource.
- **Phase 3:** creator onboarding. Creator profile (one per user), category taxonomy,
  terms acceptance tracking, the `/onboarding` page and onboarding-aware routing.
  Instagram details are **self-reported**; there is no Instagram integration yet.
- **Phase 4:** brand and source registry (shared platform data), brand taxonomy, idempotent seed,
  temporary admin API key.
- **Phase 5:** deterministic RSS crawl pipeline: `articles`, crawl state and run history,
  SSRF-safe fetcher, scheduled `rss-worker` container.
- **Phase 6:** article processing in a separate `article-processor` container with local models:
  embeddings (pgvector), duplicate candidates, entities, brand links with evidence, event candidates.
- **Phase 7:** the first intelligent agent: a bounded, manually run outbound discovery agent (local LLM via
  Ollama, custom loop, ten application-controlled tools) that may store one evidence-backed discovery candidate for
  human review. No multi-agent orchestration, enrichment, probability prediction, matching, outreach or scheduling.
- **Phase 8:** hierarchical niche taxonomy with curated brand links, versioned multilingual embeddings
  (articles, brands, niches) with controlled activation, HNSW indexes, keyword / semantic / hybrid search
  (`GET /search`), shared by the discovery agent. No personalized matching or automated niche classification.
- **Phase 9:** explainable intent scoring of reviewed brand events and personalized, private creator
  recommendations (leads) with feedback, notification-eligibility rules (nothing is sent) and a daily matching worker.
- **Phase 10 (current):** creator research workspace: opportunity dashboard and lead detail page, shared public brand
  contacts with provenance and suitability ranking, and a manual, tenant-owned CRM (relationship stages, history,
  private notes). No contact discovery, outreach, messaging, negotiation, contracts or payments.

No outreach, notifications or payments, no paid APIs, no cloud services, no Kubernetes.

## Architecture decisions

| Decision | Choice | Why |
|----------|--------|-----|
| Frontend | Next.js 16.5 (App Router, TypeScript, Turbopack dev) on **Node.js 24 LTS** | Current supported release line; Node 16 (original brief) is end-of-life. |
| Backend | FastAPI 0.168 + Uvicorn on **Python 3.12** | Supported Python; FastAPI is free/OSS with built-in OpenAPI. |
| Database | `pgvector/pgvector:1.0.0-pg17-trixie` | PostgreSQL 17 with pgvector preinstalled (no custom DB build); Debian-based. |
| Extension enablement | `db/init/01-extensions.sql` (`CREATE EXTENSION IF NOT EXISTS vector`) | Standard `docker-entrypoint-initdb.d` mechanism, versioned in git. |
| App images | `python:3.12-slim-trixie`, `node:24-trixie-slim` | Debian slim images (glibc; fewer native-module surprises than Alpine). |
| Image users | Non-root (`app` for backend, `node` for frontend) | Least privilege by default. |
| Backend image targets | `dev` (adds pytest, `--reload`) and `runtime` (no test tooling) | Compose uses `dev`; CI also builds `runtime` to keep it buildable. |
| Proxy | Next.js `rewrites()` `/api/:path*` → `${BACKEND_URL}/:path*` | No extra nginx container; `BACKEND_URL` is server-side only. |
| Source mounts | Only in `docker-compose.override.yml` (auto-loaded locally); CI sets `COMPOSE_FILE=docker-compose.yml` | CI tests the built images. On Linux, bind-mounted source belongs to the host uid, so the non-root container user cannot write `next-env.d.ts` (this broke CI run #1). |
| Startup ordering | `depends_on: condition: service_healthy` (postgres → backend → frontend) | Waits for real readiness, not just container start. |
| Postgres health check | `pg_isready -h 127.0.0.1 …` (TCP) | During init scripts the temporary server is socket-only, so TCP readiness means init (incl. pgvector) has finished. |
| Port publishing | `127.0.0.1:<port>` | Dev services are not exposed on the LAN. |
| Fonts | System font stack (removed `next/font/google`) | Builds work offline; no third-party fetch at build time. |
| TestClient HTTP lib | `httpx2` | Starlette 1.10 deprecates `httpx` for `TestClient`; tests run with `-W error`. |
| Frontend tests | Vitest unit tests (`npm test`) + Playwright browser e2e (`npm run test:e2e`) | Added in Phase 3 once there was real UI logic (replaced the Phase 1 placeholder). |

### Deviations from the original brief (intentional)

- Node 16-alpine → Node 24 on Debian slim; Python 3.9 → 3.12; Postgres "install pgvector" → image with pgvector preinstalled.
- `create-next-app` was run with explicit flags (`--ts --app --eslint --no-tailwind --use-npm`), pinned to `create-next-app@16.5.3`.
- The scaffold's sample assets/CSS module/README and Google Fonts were removed.
- `frontend/AGENTS.md` is generated by Next.js and re-added by `next dev`; it is committed to keep the tree clean.

## Phase 2 decisions: auth and tenancy

| Decision | Choice | Why |
|----------|--------|-----|
| DB access | SQLAlchemy 2.x (2.0-style `select()` API, pinned 2.1.10) + Psycopg 3 (`postgresql+psycopg://`) | Typed ORM; Psycopg 3 is the maintained driver. Plain `postgresql://` URLs are rewritten to the Psycopg 3 driver. |
| Migrations | Alembic, `backend/alembic/versions/0001_users_and_notes.py` | Versioned schema. The migration re-runs `CREATE EXTENSION IF NOT EXISTS vector` (for DBs not created by `db/init`, e.g. the test DB) and never drops it. |
| When migrations run | `backend/docker-entrypoint.sh` runs `alembic upgrade head` before uvicorn (`RUN_MIGRATIONS=true`) | Simple and safe with one backend replica; no extra service. |
| Session handling | `get_db()` gives one session per request; handlers `commit()` explicitly; anything uncommitted is rolled back on error/close | Clear transaction boundaries. `hide_parameters=True` keeps bound values (hashes) out of error messages. |
| Password hashing | `pwdlib[argon2]`, Argon2id (argon2-cffi RFC 9106 low-memory profile) | Recommended memory-hard KDF. `verify_and_update` rehashes if parameters change. |
| Password policy | 15–1024 characters, any characters (passphrases welcome) | NIST SP 800-63B-style length-first policy; the upper bound caps hashing cost. |
| Email | Pydantic `EmailStr`, then `strip().lower()`; DB `UNIQUE(email)` + `CHECK (email = lower(email))` | Duplicates are prevented by the constraint (409 from `IntegrityError`), not by a racy pre-check. Lowercasing the local part is a deliberate simplification. |
| Tokens | PyJWT HS256, claims `sub iat exp iss aud csrf`, 24 h (`JWT_EXPIRE_MINUTES`) | Decoding pins the algorithm list and requires every claim. |
| Token transport | `si_access` HttpOnly cookie (browser), or `Authorization: Bearer` (explicit API clients). Bearer wins if both are present | No tokens in JS-accessible storage. |
| CSRF | Trusted-Origin check + signed double-submit token (see below) | Defense in depth on top of SameSite=Lax. |
| Rate limiting | In-process sliding window: per client address + endpoint for signup/login, plus per account for login | Lightweight, no Redis. Limitations documented below. |
| Validation errors | Custom 422 handler drops Pydantic's `input` field | Pydantic would otherwise echo a rejected password back to the client. |
| 500 errors | Generic `{"detail": "Internal server error"}`; logs only exception type + route | No internals in responses. |
| Tenancy | Application-level: every tenant-owned table has `user_id` FK; every query filters on the authenticated user | RLS deferred (see Future work). |

## Phase 3: creator onboarding

### Schema and relationship to users (migration `0002`)

```
users (1) ────── (0..1) creator_profiles           UNIQUE(user_id), FK ... ON DELETE CASCADE
  + terms_accepted_at  timestamptz NULL           CHECK both terms fields NULL or both set
  + terms_version      text        NULL
```

| `creator_profiles` column | Type | Rules |
|---|---|---|
| `id` | uuid PK | server-generated |
| `user_id` | uuid NOT NULL, **UNIQUE**, FK `users.id` ON DELETE CASCADE | one-to-one, from the auth token only |
| `display_name` | text NOT NULL | 1–100 chars (DB CHECK), trimmed, no control chars |
| `categories` | text[] NOT NULL | ≥ 1 element (DB CHECK); ids validated against the taxonomy in the API |
| `audience_size` | integer NOT NULL | ≥ 0 (DB CHECK), ≤ 2,147,483,647; **self-reported** Instagram followers |
| `ig_handle` | text NOT NULL | normalized, `^[a-z0-9._]{1,30}$` (DB CHECK); **self-reported, not unique** |
| `onboarding_completed_at` | timestamptz NULL | set once by the server when onboarding completes; preserved on edits |
| `created_at`, `updated_at` | timestamptz | server defaults / `onupdate` |

Decisions:
- **Terms acceptance lives on `users`.** It is account-level, not profile data. The server records it in
  the same transaction as the profile.
- **`ig_handle` is not unique.** Account ownership isn't verified, so a uniqueness rule would let anyone
  block a real creator by claiming their handle first.
- **Category ids are not checked by the database.** A DB CHECK listing the ids would force a migration for
  every taxonomy change. The API validation is authoritative.

### API

| Method & path | Auth | Result |
|---|---|---|
| `GET /users/me` | cookie/Bearer | `{id, email, onboarding_completed}`; also returned by login and signup |
| `GET /users/profile` | cookie/Bearer | 200 profile, or **404 `{"detail": "Creator profile not found"}`** if onboarding hasn't started |
| `POST /users/profile` | cookie + CSRF, or Bearer | **201** created (onboarding completed) / **200** updated; **400** terms missing/false on first submit or unsupported `terms_version`; **422** invalid fields or any unknown field |
| `GET /taxonomy/categories` | public | `[{id, label}]` |
| `GET /legal/current` | public | `{terms_version, placeholder, terms_path, privacy_path}` |

`POST /users/profile` body: `display_name`, `categories`, `audience_size`, `ig_handle`, `accept_terms`,
`terms_version`. `extra="forbid"`: `user_id`, `id`, any timestamp or `instagram_verified` → 422.
Response: the profile, plus `terms_version`, `terms_accepted_at`, `data_source: "self_reported"` and `instagram_verified: false`.

Behavior:
- **Ownership:** `user_id` comes only from `get_current_user`. There is no route that takes a profile id, so
  one user cannot address another's profile.
- **No duplicates:** the handler locks the user row (`SELECT … FOR UPDATE`), then creates or updates the
  profile. `UNIQUE(user_id)` is the database backstop. Tested with 4 concurrent submissions → one 201 and three 200s, one row.
- **Transactional:** the profile fields, terms acceptance and `onboarding_completed_at` are committed
  together; any validation error leaves nothing saved.
- **Timestamps:** `terms_accepted_at` and `onboarding_completed_at` always come from the server clock.
  `onboarding_completed_at` is set once and kept on later edits.
- **Validation order:** Pydantic field validation runs first (422), then the terms check (400). A body that
  has both invalid fields and no terms gets a 422.
- **Updates:** terms are not required. `accept_terms: true` with the current version re-records the
  acceptance; omitted or `false` leaves the recorded acceptance unchanged.

### Category taxonomy (`backend/app/taxonomy.py`)

Stable ids (stored) → labels (display): `technology` Technology, `fashion` Fashion, `beauty` Beauty,
`fitness` Fitness, `gaming` Gaming, `finance` Finance, `education` Education, `food` Food, `travel` Travel,
`lifestyle` Lifestyle, `entertainment` Entertainment, `automotive` Automotive, `sports` Sports,
`photography` Photography, `parenting` Parenting, `health_wellness` Health & Wellness, `other` Other.

- Single source of truth: the frontend loads it from `GET /taxonomy/categories`.
- To extend, append an entry. **Never rename or remove an id that may be stored**; deprecate it and migrate the data first.
- Labels and unknown ids are rejected. So are duplicates and empty lists. At most as many categories as the taxonomy has.

### Validation rules (backend authoritative; `lib/profile-validation.ts` mirrors them for UX)

- **Display name:** trimmed, 1–100 chars, no control characters.
- **Categories:** ≥ 1, known ids only, no duplicates.
- **Audience size:** JSON integer (strict: `"1000"`, `10.5`, `true` rejected), 0 – 2,147,483,647. The form also accepts `12,500`.
- **Instagram username:** trim → remove one leading `@` → lowercase. Then 1–30 of `a-z 0-9 . _`, not starting or
  ending with `.`, no `..`. `@@x` and non-ASCII are rejected.
- **Terms:** `accept_terms` must be `true` and `terms_version` must equal the current version on the first submit.

### Terms acceptance tracking

- `backend/app/legal.py` holds `CURRENT_TERMS_VERSION` (currently `dev-placeholder-2026-12-17`) and
  `TERMS_ARE_PLACEHOLDER = True`. The frontend reads it from `GET /legal/current` and sends it back with the acceptance.
- `/legal/terms` and `/legal/privacy` are **clearly marked development placeholders, not legal agreements.**
  Replace them with reviewed documents and bump the version before production.
- **Scope:** accepting the terms is **not** consent to connect social accounts, send outreach, or process
  unrelated personal data. Those permissions will be requested separately and explicitly in later phases.
- **Future:** when the version changes, users will need a re-acceptance flow (not built yet). Today an
  update may re-accept via `accept_terms: true` with the current version.

### Self-reported vs verified creator data

- `ig_handle` and `audience_size` are typed in by the creator. API responses mark them with
  `data_source: "self_reported"` and `instagram_verified: false`, and the dashboard shows a "Self-reported · unverified" badge.
- Verified data (from Meta's APIs) must be stored **separately** in the future, e.g. a dedicated
  connected-account / metrics table with its own provenance and fetch timestamps. It must never overwrite
  self-reported fields.
- **Instagram:** the **Instagram Basic Display API has been discontinued** by Meta, so it can't be used.
  A future integration will use Meta's supported official Instagram APIs for **professional accounts
  (Business and Creator)**. The **"Connect Instagram (coming soon)"** button only shows an informational
  message: no OAuth, no password collection, no scraping, no fake analytics. When implementing, verify the
  current API products, permissions/scopes, account eligibility, OAuth requirements, rate limits and **App
  Review** requirements against the current official Meta documentation.

### Onboarding flow and redirect behavior

```
signup ─► /login?registered=1 ─► login ─┬─ onboarding_completed=false ─► /onboarding ─► POST /api/users/profile (201)
                                       │                                    └─► refresh /api/users/me ─► /dashboard
                                       └─ onboarding_completed=true  ─► /dashboard
```

- **`proxy.ts`** (Next 16 "proxy", formerly middleware): `/dashboard` or `/onboarding` without the auth
  cookie → `/login`. This is a cookie-presence check only.
- **`lib/use-session.ts`:** each private page calls `useSession("onboarded" | "needs-onboarding")`. It
  fetches `/api/users/me` and then:
  401 → `/login`; dashboard with incomplete onboarding → `/onboarding`; onboarding when already completed → `/dashboard`.
  It stays in `loading` (renders nothing private) until that answer arrives and while redirecting. Since
  both pages decide from the same server value, they can't bounce between each other.
- **Login** uses `onboarding_completed` from the login response (`homeFor()` in `lib/api.ts`).
- **After a successful submit** the page re-fetches `/api/users/me` and then navigates to `/dashboard`.
- **Dashboard** shows the saved profile (display name, category labels, `@handle`, followers with
  "Self-reported · unverified" badges, completion and terms info), plus the Phase 2 notes demo.
- **Editing:** `POST /users/profile` already supports edits (200). No settings UI was built in this phase.
- Next.js `cacheComponents` keeps previously visited routes mounted but hidden (React Activity). Browser
  tests must use visible-only locators (see `e2e/onboarding.spec.ts`).

## Phase 4: brand and source registry (shared platform data)

A curated registry of **brands** and **discovery sources** for future crawlers and agents to read.
Registry only: this phase does **no crawling, scraping, discovery, AI, embeddings or matching**,
and the application makes **no outbound requests** to any registered URL.

### Architecture

```
admin (curl / scripts) ── X-Admin-API-Key ──► backend:8000 directly (127.0.0.1 only)
                                               POST/PATCH /brands, GET/POST/PATCH /sources
browser (creator) ──► frontend /api/* proxy ──► GET /brands, /brands/{id}, /brand-taxonomy (cookie auth)
                         └─ rejects any request carrying X-Admin-API-Key (403, never forwarded)
seed: `python -m app.seed` ──► same normalization + identity rules as the API (app/registry_service.py)
```

Code: `app/models.py` (registry models), `app/normalization.py`, `app/registry_schemas.py`,
`app/registry_service.py` (shared write logic and duplicate policy), `app/admin.py` (admin key guard),
`app/routers/brands.py`, `app/routers/sources.py`, `app/seed.py` + `app/seed_data.py`. Migration `0003`.

### Schema and relationships (migration `0003`)

| Table | Purpose | Key constraints / indexes |
|-------|---------|---------------------------|
| `brand_taxonomy_terms` | Brand classification vocabulary: `classification_type` (`industry` \| `business_model`), stable `key`, `label`, `sort_order`, `is_active` | `UNIQUE(classification_type, key)`; `UNIQUE(id, classification_type)` (composite FK target); key format CHECK |
| `brands` | `id`, `name`, `normalized_name`, `description`, `website`, `canonical_domain`, `logo_url`, `country_code`, `is_active` (default true), `discovery_method` (`manual` \| `seed`), timestamps (timestamptz) | indexes `ix_brands_name`, `ix_brands_normalized_name`, `ix_brands_canonical_domain`, GIN trigram on `normalized_name`; **unique index `uq_brands_identity` on `(normalized_name, COALESCE(canonical_domain, ''))`**. Name alone and domain alone are *not* unique. |
| `brand_aliases` | `brand_id` → brands (CASCADE), `alias`, `normalized_alias` | `UNIQUE(brand_id, normalized_alias)`; index + trigram index on `normalized_alias` (same alias may exist on different brands) |
| `brand_classifications` | brands ↔ taxonomy terms, many-to-many | PK `(brand_id, term_id)`; brand CASCADE, term RESTRICT |
| `sources` | `name`, `homepage_url`, `source_type`, `source_url`, `normalized_source_url`, `language` (default `en`), `country_code`, `description`, `priority` 0–100 (default 50), `is_active`, `origin` (`manual` \| `seed`), timestamps | **`UNIQUE(source_type, normalized_source_url)`**; CHECKs for type, priority range, language/country format; indexes on type and `(is_active, priority)` |
| `source_industries` | sources ↔ industry terms (optional, many-to-many) | composite FK `(term_id, classification_type)` + `CHECK classification_type = 'industry'`: the DB itself refuses a business model here |

`pg_trgm` (bundled with PostgreSQL) is enabled by `0003` for substring name search.

### Shared data vs tenant data

Brands, aliases, taxonomy terms, classifications and sources have **no `user_id`**: they are
platform data, identical for every creator. Tenant isolation from Phase 2 is unchanged:
`notes` and `creator_profiles` are still filtered by owner on every query. Creator-specific
information *about* brands (saved brands, matches, outreach, deals) must go in future
**tenant-owned** tables (`user_id` FK) that reference `brands.id`, never as columns on `brands`.

### Identity and normalization (`app/normalization.py`, one implementation for API and seed)

- **Names / aliases**: NFKC → casefold → `&` → ` and ` → runs of non-alphanumerics → one space → trim.
  `boAt` → `boat`, `H&M` → `h and m`. Legal suffixes (Pvt Ltd, Inc) are *not* stripped.
- **URLs**: `http`/`https` only; no credentials, whitespace or control characters; ≤ 2048 chars; host
  lowercased, IDNA-encoded, trailing dot removed; **IP literals and local names (`localhost`, `.local`,
  `.internal`, single-label hosts…) rejected**; default ports and fragments dropped; path and query kept.
- **`canonical_domain`**: host of the website without a leading `www.`. Subdomains are kept
  (`shop.brand.com` ≠ `brand.com`); no public-suffix reduction.
- **Source identity URL** (`normalized_source_url`): `host-without-www[:port]/path-without-trailing-slash?query`,
  so `http://` vs `https://`, `www.` and a trailing `/` do not create duplicates; a different query does.
- **Country**: ISO 3166-1 alpha-2, uppercased (`in` → `IN`), validated with `pycountry`.
  **Language**: ISO 639-1 (`en`, `hi`) with optional region (`en-IN`).

### Duplicate policy (conservative; nothing is ever auto-merged)

- **Brand hard duplicate → 409**: same `normalized_name` **and** same `canonical_domain` (no website counts as
  one value). Enforced by the API and the `uq_brands_identity` unique index.
- **Possible duplicates → allowed, reported**: create/update responses include `possible_duplicates`
  with a reason: `same_name_different_domain`, `same_domain` (sub-brands on a parent site) or
  `alias_match`. A human decides; there is no merge endpoint yet.
- **Source duplicate → 409**: same `source_type` and same `normalized_source_url`. The same URL under a
  different type (e.g. `rss` vs `sitemap`) is a different source.
- An alias equal to its own brand's name is rejected; duplicate aliases per brand are rejected.

### Brand taxonomy (reference data, migration-managed)

Kept separate from creator content categories (`app/taxonomy.py`, `/taxonomy/categories`).
Initial terms are inserted by `0003`; add or relabel terms in a **new migration**, never change or reuse a `key`.
Retire a term with `is_active=false` (hidden from `/brand-taxonomy`, rejected for new assignments).

- **Industries**: `beauty_personal_care`, `fashion_apparel`, `consumer_electronics`, `technology_software`,
  `finance_fintech`, `food_beverage`, `health_wellness`, `fitness_sports`, `travel_hospitality`, `education`,
  `automotive`, `entertainment`, `home_lifestyle`, `other`.
- **Business models**: `d2c`, `retail`, `ecommerce`, `b2b`, `b2c`, `marketplace`, `subscription`
  (not mutually exclusive: a brand can be both `d2c` and `b2c`).

### Source types

| `source_type` | `source_url` holds |
|---------------|--------------------|
| `rss` | the real, verified feed URL (RSS/Atom), not the homepage |
| `news_website` | the publication's homepage or section page (used when no feed is verified) |
| `brand_website` | a brand's official site or newsroom page |
| `sitemap` | a sitemap XML URL |
| `press_release` | a press-release listing page or wire |
| `public_api` | an official public API endpoint (free, documented access only) |

### API

| Method | Path | Access | Notes |
|--------|------|--------|-------|
| GET | `/brand-taxonomy` | creator or admin | `{industries: [{key,label}], business_models: [...]}` |
| GET | `/brands` | creator or admin | `page` (≥1), `page_size` (1–100, default 20), `q` (normalized substring of name or alias, ≤100 chars, `%`/`_` matched literally), `industry`, `business_model`; unknown filter keys → 422. Creators see active brands only; admins may pass `include_inactive=true` (creators → 403). |
| GET | `/brands/{id}` | creator or admin | Inactive brands → 404 for creators |
| POST | `/brands` | admin | 201 + `possible_duplicates`; 409 hard duplicate; 422 invalid URL/classification/country/alias; `discovery_method` is always `manual` |
| PATCH | `/brands/{id}` | admin | Partial; lists (`industries`, `business_models`, `aliases`) replace the current set; `null` clears nullable fields; `{"is_active": false}` disables without deleting |
| GET | `/sources` | admin | `page`, `page_size`, `source_type`, `is_active`, `industry`; ordered by priority desc |
| GET | `/sources/{id}` | admin | |
| POST | `/sources` | admin | 201; 409 duplicate identity; 422 invalid type/URL/language/priority (`priority` must be an integer 0–100) |
| PATCH | `/sources/{id}` | admin | Partial; `{"is_active": false}` disables without deleting |

All list responses: `{items, total, page, page_size}`. Write bodies use `extra="forbid"`, so server-managed
fields (`normalized_name`, `canonical_domain`, `normalized_source_url`, `discovery_method`, `origin`, `id`,
`user_id`) → 422. There are no DELETE endpoints. No frontend pages were added for the registry.

### Admin API key (TEMPORARY)

- `app/admin.py` → `require_admin`: reads `ADMIN_API_KEY` (pydantic `SecretStr`, ≥ 32 chars, placeholders
  rejected) and compares the `X-Admin-API-Key` header with `secrets.compare_digest` (on UTF-8 bytes).
  Missing or wrong key → 401. Key not configured → **503** (admin API disabled).
- Never hardcoded, never logged (only "rejected invalid admin key on METHOD path" is logged), never returned,
  and passed **only to the backend container**. The Next.js proxy (`frontend/proxy.ts`) rejects any `/api/*`
  request carrying `X-Admin-API-Key` with 403, so the admin API is only usable against the backend port,
  which is published on 127.0.0.1.
- Generate locally: `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` → `ADMIN_API_KEY=` in `.env`,
  then `docker compose up -d backend`. Tests generate a random key per run; CI generates a masked one.
- **This is a development-phase mechanism.** A single shared key has no per-person identity, no
  roles, no rotation and no audit trail. Before a public production launch it must be replaced by real
  admin authentication (individual admin accounts, MFA), role-based authorization, and an **audit log of every
  administrative change**.

### Seed data (`backend/app/seed.py`, `backend/app/seed_data.py`)

```bash
docker compose exec backend python -m app.seed      # safe to run any number of times
```

- Separate from migrations (migrations own schema + taxonomy; the seed owns example records).
- Idempotent: records are matched by registry identity; missing ones are created with
  `discovery_method='seed'` / `origin='seed'`; existing **seed** records are re-synced to the file
  (their `is_active` is left alone so an admin's disable sticks); **manual** records with the same identity
  are never touched (`skipped_manual`). One transaction per run. Prints created/updated/unchanged/skipped counts.
- Brands: **Mamaearth** (`mamaearth.in`; beauty & personal care; D2C, B2C; alias "Mama Earth"),
  **boAt** (`boat-lifestyle.com`; consumer electronics; D2C, B2C; alias "boAt Lifestyle"),
  **Zivame** (`zivame.com`; fashion & apparel; e-commerce, D2C, B2C).
- Sources, verified by one manual request each on 2026-12-17 (the application itself fetched nothing):

| Source | Type | URL | Verification |
|--------|------|-----|--------------|
| The Hindu: Business | `rss` | `https://www.thehindu.com/business/feeder/default.rss` | 200 `application/xml`, RSS 2.0 |
| Social Samosa | `rss` | `https://www.socialsamosa.com/rss` | 200 `application/xml`, RSS 2.0 (`/feed/` is 404) |
| Financial Express | `news_website` | `https://www.financialexpress.com/` | **No RSS verified**: `/feed/` and `/rss` returned 410 Gone, `/business/feed/` redirected to HTML. Registered by homepage. |

  zivame.com answered the automated check with 403 (bot protection); its domain is recorded from public
  information. Feed URLs change: re-verify before any crawler relies on them.

### How future crawlers and agents should consume the registry

- Read sources from the DB (or an internal service API): `WHERE is_active ORDER BY priority DESC`; respect
  `source_type` (only `rss` rows hold feed URLs). Treat `source_industries` as a hint for routing, not a filter of truth.
- Resolve mentions to brands via `normalized_name`, `brand_aliases.normalized_alias` and `canonical_domain`
  using `app.normalization` (never a second normalizer). Ambiguous matches go to review, never auto-merge;
  newly discovered brands should get their own `discovery_method` value (add it via migration).
- **Every fetcher must**, at fetch time (registration-time checks are not enough):
  honour **robots.txt** and each site's **terms of use**; apply **per-domain rate limits** and backoff and a
  descriptive User-Agent; enforce **SSRF protection** (resolve DNS and refuse private, loopback, link-local and
  metadata addresses on every request *and redirect*; cap redirects, response size and time); respect paywalls
  and copyright (store links + short extracts, not full articles); and keep a per-source access policy / kill switch
  (`is_active=false`).

## Phase 5: deterministic RSS crawl pipeline

Collects and normalizes articles from the **active `rss` sources** of the registry. Articles are
inputs for future discovery/signal phases. **Not** in this phase: AI/LLMs, classification, brand
extraction, full-page scraping, embeddings, matching. No paid or cloud services.

### Architecture

```
rss-worker container (python -m app.workers.rss_worker)      same image as backend, no ports
  └─ every RSS_CRAWL_INTERVAL_SECONDS: run_cycle()
       ├─ pg_try_advisory_lock(CRAWLER_LOCK_KEY)  ── held? skip cycle (no overlap, any process/host)
       ├─ close runs left 'running' by a killed worker  → failed "interrupted"
       ├─ sources: source_type='rss' AND is_active ORDER BY priority DESC, name
       └─ per due source (failures isolated; one source never stops the cycle):
            robots.txt ─► fetch (SSRF-pinned httpx, conditional GET) ─► parse (feedparser on bytes)
            ─► normalize (bs4 text, URL identity, UTC dates, hash) ─► persist (ON CONFLICT DO NOTHING)
            ─► crawl_runs + source_crawl_state
```

| Module (`backend/app/crawler/`) | Responsibility |
|---|---|
| `config.py` | `CrawlerSettings` (env only; does not need `JWT_SECRET`) |
| `netsafe.py` | SSRF policy, public-address DNS validation, pinned network backend/transport |
| `fetch.py` | `FeedFetcher`: timeouts, retries/backoff, 429/Retry-After, redirects, size/time limits, politeness |
| `robots.py` | robots.txt (RFC 9309) per origin per cycle, Crawl-delay |
| `parse.py` | feedparser over `BytesIO` (never fetches), entity-declaration rejection, entry cap |
| `normalize.py` | text cleaning, article URL normalization, dates, content hash |
| `store.py` | idempotent inserts with per-row savepoints |
| `service.py` | `RssCrawler`: cycle lock, due-ness/backoff, per-source lifecycle, run history |
| `app/workers/rss_worker.py` | CLI/daemon: readiness wait, schedule, signals, `--once`, `--force` |

The crawler never imports FastAPI and shares only `app.models`, `app.db.normalize_database_url`
and `app.normalization` with the API.

### Schema (migration `0004`)

**`articles`** (shared platform data, no `user_id`)

| Column | Notes |
|---|---|
| `id` UUID PK | |
| `source_id` → `sources.id` | NOT NULL, `ON DELETE RESTRICT` (sources are disabled, not deleted) |
| `title` | NOT NULL, plain text, ≤ 500 chars (CHECK) |
| `summary` | nullable plain text, ≤ 2000 chars written (CHECK allows 4000) |
| `url` | original absolute link as published (tracking params and fragment kept) |
| `normalized_url` | NOT NULL, **`UNIQUE` (`uq_articles_normalized_url`)** = article identity |
| `external_id` | RSS `guid` / Atom `id`, ≤ 1024 chars |
| `published_at` | timestamptz UTC, **NULL when the feed has no valid date** (never invented) |
| `content_hash` | SHA-256 hex of normalized `title + \x1f + summary`; indexed, **not unique** |
| `fetched_at` | timestamptz of the crawl that first stored the article |
| `created_at` | timestamptz, DB default `now()` |

Indexes: `ix_articles_source_id_published_at (source_id, published_at)` (also serves plain
`source_id` lookups, so there is no separate `source_id` index), `ix_articles_published_at`,
`ix_articles_fetched_at`, `ix_articles_content_hash`. The unique constraint provides the
`normalized_url` index.

**`source_crawl_state`**: one row per crawled source, separate from source configuration:
`source_id` (PK, FK, CASCADE), `etag`, `last_modified` (raw HTTP-date, echoed verbatim),
`last_attempted_at`, `last_successful_at`, `consecutive_failures` (≥ 0), `updated_at`.

**`crawl_runs`**: append-only history, one row per attempt: `id`, `source_id` (FK, RESTRICT),
`started_at`, `finished_at`, `status` (`running|success|not_modified|partial_failure|failed`, CHECK;
`finished_at IS NULL` exactly while running), `http_status`, `entries_found`, `articles_inserted`,
`duplicates_skipped`, `invalid_entries` (all ≥ 0), `error_message` (sanitized: no query strings, no
control characters, ≤ 500 chars). Indexes on `(source_id, started_at)`, `started_at`, `status`.

Run status meanings:

| Status | When |
|---|---|
| `success` | Feed fetched and parsed; every entry stored or recognised as duplicate (empty feeds too) |
| `not_modified` | HTTP 304: nothing parsed |
| `partial_failure` | At least one entry stored/duplicate, and some entries invalid (or over `RSS_MAX_ENTRIES_PER_FEED`) |
| `failed` | Fetch error, robots.txt disallow, malformed feed, no usable entries, or DB failure |

### Per-source lifecycle and transactions

1. **Begin** (own transaction): insert `crawl_runs(status='running')`, set `last_attempted_at`.
2. **robots.txt**, then **fetch** with the stored validators. No DB transaction is open during HTTP.
3. **Parse + normalize** in memory. Invalid entries are counted and skipped.
4. **Persist** (one transaction): every article `INSERT … ON CONFLICT (normalized_url) DO NOTHING`
   inside its own SAVEPOINT. Then, **in the same transaction**, run counts/status and the new
   `etag` / `last_modified` / `last_successful_at`, `consecutive_failures = 0`. One commit.
   If anything fails, everything rolls back: **validators never advance past unsaved articles**, so
   the next run re-fetches the full feed.
5. **Failure** (own transaction): run → `failed` + sanitized message, `consecutive_failures + 1`.
   Sources are **never auto-disabled**.

Scheduling: a source is due when `now - last_attempted_at ≥ RSS_MIN_SOURCE_INTERVAL_SECONDS ×
2^consecutive_failures` (capped at 6 h). `--force` ignores this. One cycle runs at worker start, then
one every `RSS_CRAWL_INTERVAL_SECONDS` after the previous cycle ends.

### HTTP fetching and retries (`fetch.py`)

- httpx, HTTP/1.1, **TLS verification always on** (certifi CA bundle + hostname check),
  `trust_env=False` (environment proxies ignored), descriptive `RSS_USER_AGENT`.
- Timeouts: connect `RSS_CONNECT_TIMEOUT_SECONDS`, read/write `RSS_REQUEST_TIMEOUT_SECONDS`, plus a
  hard per-attempt deadline (connect + 3 × read) against slow-drip bodies.
- **Retried** (≤ `RSS_MAX_RETRIES`, delay `RSS_RETRY_BACKOFF_SECONDS × 2^(n-1)` + ≤ 25 % jitter, max 60 s):
  timeouts, connection errors, DNS failures, 408, 500, 502, 503, 504.
- **429**: waits `Retry-After` (seconds or HTTP-date) if ≤ `RSS_MAX_RETRY_AFTER_SECONDS`; longer → the run
  fails now and the source backs off (no hammering, no bypass).
- **Not retried**: other 4xx (401/403/404/410/451…), TLS certificate failures, unsafe destinations,
  oversized responses, malformed encodings, too many redirects.
- **Size**: `Content-Length` > `RSS_MAX_RESPONSE_BYTES` is refused up front; streamed bodies are cut off
  at the limit (counted after decompression, so gzip bombs are bounded).
- **Politeness**: ≥ `RSS_PER_HOST_DELAY_SECONDS` between requests to one host (robots Crawl-delay may
  raise it, ≤ 60 s); sources are processed sequentially.
- **Conditional GET**: sends `If-None-Match` / `If-Modified-Since` from `source_crawl_state`; **304 → no
  parsing**, run `not_modified`. Validators are stored only after a successful persist (see above).
- **robots.txt** (`RSS_RESPECT_ROBOTS_TXT=true`): fetched once per origin per cycle; 4xx = no
  restrictions, 5xx/unreachable = skip the source this cycle (RFC 9309).
- Log lines never contain query strings, credentials or bodies (`logfmt.safe_url`); the `httpx` and
  `httpcore` loggers are set to WARNING because they would log full URLs.

### SSRF protection (`netsafe.py`)

Registered URLs are admin-controlled but still treated as untrusted:

1. **URL policy on every request and every redirect hop**: `http`/`https` only; no credentials; no IP
   literals; no `localhost`, `.local`, `.internal`, `.localhost`, `.lan`, single-label names (so Docker
   service names such as `backend` or `postgres` are rejected); ports 80/443/8080/8443 only;
   https→http downgrade redirects refused; ≤ `RSS_MAX_REDIRECTS` hops.
2. **DNS validation**: the host must resolve, and **every** address must be public. Loopback, RFC 1918,
   CGNAT, link-local (incl. `169.254.169.254` metadata), multicast, reserved, unspecified, documentation
   ranges, IPv6 ULA/link-local, and IPv4 embedded in IPv6 (mapped, 6to4, NAT64; Teredo blocked) all fail.
3. **Pinning against DNS rebinding**: `PinnedTransport` swaps httpx's connection pool for one whose
   `PinnedNetworkBackend` resolves + validates again **at connect time** and opens the socket to the
   validated IP. TLS SNI and certificate verification still use the hostname.
4. **Content safety**: feeds are parsed from bytes only; `<!ENTITY` declarations are rejected and
   feedparser disables external entities; nothing from feeds is executed; HTML is reduced to text.
   Limits on bytes, entries per feed (`RSS_MAX_ENTRIES_PER_FEED`) and field lengths.

Remaining network limitations (before production): see "Known limitations" below. In particular,
egress is not restricted at the network layer.

### URL normalization and deduplication

- Article links are resolved against the feed's **final** URL (after redirects); feed `xml:base` is honoured.
- `normalized_url` = registry `normalize_url` (lowercase scheme/host, IDNA, default port and fragment
  dropped, public host only) + removal of tracking parameters (`utm_*`, `fbclid`, `gclid`, `dclid`,
  `gbraid`, `wbraid`, `msclkid`, `yclid`, `twclid`, `ttclid`, `li_fat_id`, `igshid`, `mc_cid`, `mc_eid`,
  `_hsenc`, `_hsmi`, `mkt_tok`, `oly_*`, `vero_id`, `_ga`, `_gl`, `s_cid`). Every other parameter is kept
  byte-for-byte and in order; path case and trailing slashes are kept. `http` and `https` stay distinct.
- **Dedup = the unique constraint**: `INSERT … ON CONFLICT DO NOTHING`; there's no read-then-write. Concurrent
  writers block on the unique index and the loser inserts nothing. First writer wins; later entries never
  overwrite title/summary/dates.
- `content_hash` is for future near-duplicate work; identical titles across unrelated articles are allowed.
- **Deferred**: cross-domain syndicated copies (same story on two domains), canonical-link resolution,
  and semantic duplicates are later-phase work. Today they become separate rows.

Text normalization: BeautifulSoup (`html.parser`) strips markup and drops `script/style/noscript/
template/iframe/object/svg`. Entities are decoded, with one extra pass for double-escaped feeds
(`&amp;amp;`). Control and zero-width characters are removed. The text is NFC-normalized, whitespace
is collapsed, and long fields are truncated at a word boundary with `…`. Dates come from
feedparser's `published_parsed` only, converted to UTC. Atom `<updated>` is **not** used as a
publication date. Dates before 1995 or more than 2 days in the future become NULL.

### Worker (Docker Compose service `rss-worker`)

- Built from `./backend` (`dev` target, same dependencies as the API), `command: python -m app.workers.rss_worker`,
  `RUN_MIGRATIONS=false`, depends on healthy `postgres` and `backend`; then **waits until
  `alembic_version` equals the code's head** (bounded by `RSS_STARTUP_TIMEOUT_SECONDS`).
- **Overlap prevention**: in-process the loop is sequential; across processes `pg_try_advisory_lock`
  on a dedicated connection. A manual `--once` while a cycle runs exits with code **75** and touches nothing.
- **SIGTERM/SIGINT**: stop flag set; sleeps and retry waits wake immediately; the source in progress
  finishes (bounded by HTTP timeouts); the engine and HTTP client are closed. `stop_grace_period: 60s`.
- Recoverable errors (a source failing, the DB briefly unavailable during a cycle) are logged and the
  schedule continues.

```bash
docker compose logs -f rss-worker                                         # scheduled crawler output
docker compose exec rss-worker python -m app.workers.rss_worker --once    # one cycle now (due sources)
docker compose exec rss-worker python -m app.workers.rss_worker --once --force   # all active RSS sources now
docker compose restart rss-worker                                         # after code changes (no auto-reload)
docker compose stop rss-worker                                            # pause crawling
```

### Inspecting articles and crawl history

```bash
docker compose exec postgres psql -U sponsorship -d sponsorship_intel
```
```sql
-- Latest articles with source
SELECT s.name, a.published_at, a.title, a.normalized_url
FROM articles a JOIN sources s ON s.id = a.source_id
ORDER BY a.published_at DESC NULLS LAST LIMIT 20;

-- Articles per source
SELECT s.name, count(*), count(a.published_at) AS dated, max(a.fetched_at) AS last_fetched
FROM articles a JOIN sources s ON s.id = a.source_id GROUP BY s.name;

-- Recent crawl runs
SELECT s.name, r.started_at, r.status, r.http_status, r.entries_found, r.articles_inserted,
       r.duplicates_skipped, r.invalid_entries, r.error_message, r.finished_at - r.started_at AS took
FROM crawl_runs r JOIN sources s ON s.id = r.source_id ORDER BY r.started_at DESC LIMIT 20;

-- Source health
SELECT s.name, s.is_active, st.consecutive_failures, st.last_attempted_at, st.last_successful_at,
       st.etag IS NOT NULL AS has_etag, st.last_modified
FROM sources s LEFT JOIN source_crawl_state st ON st.source_id = s.id
WHERE s.source_type = 'rss' ORDER BY s.priority DESC;

-- Possible duplicate content across URLs (input for future dedup work)
SELECT content_hash, count(*) FROM articles GROUP BY 1 HAVING count(*) > 1;
```

### Live verification (2026-12-17)

Sources: **Social Samosa** (`https://www.socialsamosa.com/rss`) and **The Hindu: Business**
(`https://www.thehindu.com/business/feeder/default.rss`), both registered and verified in Phase 4,
both allowed by their robots.txt. Financial Express has no verified feed and is a `news_website`, so
it was not crawled.

| Run | Social Samosa | The Hindu: Business |
|---|---|---|
| 1 (scheduled at worker start) | 200, 50 found, **50 inserted** | 200, 60 found, **60 inserted** |
| 2 (`--once`, not forced) | not due, no request | not due, no request |
| 3 (`--once --force`) | **304 Not Modified** (`If-Modified-Since`) | 200 (ignores conditional headers), **60 duplicates, 0 inserted** |

Neither feed sends an `ETag`; both send `Last-Modified`. Only Social Samosa answers 304. Result:
110 articles, 110 distinct `normalized_url`s, all with `published_at`, no HTML, entities or
whitespace runs left.

### Future: distributed scheduling

The worker is one synchronous process, which is enough for tens to hundreds of feeds. When scale
requires more, the existing seams make it possible to move without changing the data model:
- `crawl_source()` becomes the task body;
- the advisory lock becomes per-source locks or `SELECT … FOR UPDATE SKIP LOCKED` over a
  `source_crawl_state.next_due_at` column;
- the schedule loop becomes a queue or scheduler. A Postgres-backed queue is enough before reaching
  for Redis or Celery.

Per-host rate limits would then need shared state (a DB table or token bucket), because
today's are in process memory.

## Phase 6: article processing (embeddings, duplicates, entities, brand links, event candidates)

Turns stored articles into structured, evidence-backed records for future agents and signal
detection. **Local open-source models only** (no paid APIs, no LLMs, no remote inference).
**Not** in this phase: automated brand discovery, research agents, sponsorship signal
classification, opportunity scoring, creator-brand matching, outreach.

### Architecture

```
rss-worker ──INSERT articles (processing_status defaults to 'pending')──► articles
                                                                             │  never waits on processing
article-processor (python -m app.workers.article_processor; image target `processor`)
  start: wait for DB + Alembic head ─► load MiniLM + spaCy ONCE (HF cache on the model-cache volume)
  every PROCESSING_INTERVAL_SECONDS: run_cycle()
    ├─ recover claims stale > PROCESSING_STALE_AFTER_SECONDS  → failed "interrupted" (retried)
    └─ loop: claim batch (FOR UPDATE SKIP LOCKED, status → processing, attempts + 1)
         ├─ brand lexicon from the registry (active brands + aliases), PhraseMatcher
         ├─ embed all titles+summaries (CPU, no DB transaction open)
         └─ per article: NER + known-brand matching (no transaction) ─► ONE short transaction:
              pg_advisory_xact_lock(PROCESSING_LOCK_KEY) · verify our claim stamp ·
              upsert embedding · duplicate links · entities · brand links · event candidates ·
              status → completed (processed_at, processing_version, normalized_title)
```

| Module (`backend/app/processing/`) | Responsibility |
|---|---|
| `config.py` | `ProcessingSettings` (env only), pinned model ids |
| `embeddings.py` | `EmbeddingProvider` protocol, `SentenceTransformerProvider`, input construction/truncation, input hash |
| `entities.py` | `EntityExtractor` (spaCy NER), `BrandLexicon` (known-brand PhraseMatcher, case policy, resolution) |
| `duplicates.py` | exact-content / exact-title / semantic candidate search (pgvector) and link storage |
| `events.py` | conservative event-candidate assignment (representative-article comparison) |
| `service.py` | `ArticleProcessor`: claim, recover, release, retry, per-article persist transaction |
| `app/workers/article_processor.py` | CLI/daemon: readiness, model loading, schedule, signals, `--once` |

### Models, licenses and resources

| Model | Use | Pin | License | Size |
|---|---|---|---|---|
| `sentence-transformers/all-MiniLM-L6-v2` | 384-d sentence embeddings | HF commit `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` | Apache-2.0 | ~90 MB weights, 22.7 M params; 256 tokens (254 content) |
| spaCy `en_core_web_sm` 3.8.0 | NER (ORG, PRODUCT) | wheel URL + SHA-256 in `requirements-processing.txt` | MIT | ~13 MB; parser and lemmatizer excluded at load |

- **Runtime:** PyTorch 2.15.0 **CPU-only** (from `download.pytorch.org/whl/cpu`), sentence-transformers 6.3.0,
  transformers 5.27.1, spaCy 3.8.21. The `processor` image adds these on top of `dev`; the API `runtime` image
  does **not** contain them. No GPU required.
- **Memory:** measured on Docker Desktop (arm64): **~0.5 GB** resident with both models loaded and idle;
  the container peaked at **1.16 GB** while a manual `--once` ran next to the idle scheduled worker (≈ 0.7 GB per
  active process, batch 32). Model load ≈ 36 s on first start (download included), ≈ 10 s from cache. Image
  `processor` 2.21 GB (`dev` 605 MB); cached weights 88 MB. Give Docker ≥ 4 GB RAM for the whole stack.
- **Cache:** weights are downloaded **once**, on first start, for the pinned revision into `HF_HOME=/models/huggingface`
  on the named volume `model-cache` (survives rebuilds). Set `HF_HUB_OFFLINE=1` afterwards to forbid any Hub
  access; inference itself is always local. The spaCy model is a pip wheel baked into the image (no runtime download).
- **Replaceable:** another embedding model only has to implement `EmbeddingProvider` (`count_tokens`,
  `truncate_to_tokens`, `embed`, `model_name`, `model_revision`, `dimensions`, `max_input_tokens`). A model with a
  different dimension needs a new vector column or table (migration); the processor refuses to start on a mismatch.

### Schema (migration `0005`, non-destructive)

**`articles` (new columns, all defaulted or nullable):** `processing_status` (`pending|processing|completed|failed`,
default `pending`, so every existing article became eligible), `processing_attempts` (≥ 0), `processing_claimed_at`
(claim stamp), `processed_at`, `processing_error` (sanitized: no query strings, ≤ 500 chars), `processing_version`
(e.g. `p6.1;emb=sentence-transformers/all-MiniLM-L6-v2@1110a243fdf4;ner=en_core_web_sm-3.8.0`), `normalized_title`
(`app.normalization.normalize_name(title)`). Indexes: `(processing_status, COALESCE(published_at, fetched_at))`,
`COALESCE(published_at, fetched_at)`, `normalized_title`. The crawler is unchanged.

| Table | Key columns | Constraints |
|---|---|---|
| `article_embeddings` | `article_id`, `model_name`, `model_revision`, `dimensions`, `embedding vector(384)`, `input_hash` (sha256 of model, revision and exact input), `created_at` | `UNIQUE(article_id, model_name, model_revision)`, `dimensions = 384`, hash format; index on (model, revision) |
| `article_duplicate_links` | `article_id` (the article whose processing found the match), `related_article_id` (earlier processed), `match_type` (`exact_content|exact_title|semantic_candidate`), `similarity_score` (cosine), `created_at` | no self-links (CHECK); **one row per unordered pair** (unique index on `LEAST/GREATEST`) |
| `article_entities` | `name` (as written), `normalized_name`, `entity_type` (`organization|product|brand`), `spacy_label`, `source_field` (`title|summary`), `start_offset`, `end_offset`, `extraction_method` (`spacy_ner|known_brand_matcher`), `resolution` (`linked|ambiguous|unresolved`), `brand_id`, `candidate_brand_ids uuid[]` | unique mention per (article, field, offsets, method, type); `linked ⇔ brand_id`, `ambiguous ⇔ candidate_brand_ids` (CHECKs) |
| `article_brands` | `article_id`, `brand_id`, `link_method` (`exact_name|alias`), `evidence_entity_id` → `article_entities` (NOT NULL, CASCADE) | `UNIQUE(article_id, brand_id)` |
| `events` | `brand_id`, `name`, `description`, `status` (`candidate` only), `representative_article_id`, `embedding_model`, `embedding_model_revision`, `first_seen_at`, `last_seen_at`, timestamps | `last_seen_at ≥ first_seen_at`; `UNIQUE(id, brand_id)` (composite FK target) |
| `event_articles` | `event_id`, `article_id`, `brand_id`, `is_representative`, `similarity_to_representative` | PK (event, article); **`UNIQUE(brand_id, article_id)`**: one event per brand per article; FK (event_id, brand_id) → events |

All are shared platform data (no `user_id`). There is **no `articles.brand_id`**: an article may mention many
brands, so `article_brands` is many-to-many. Every link is traceable to article text: the evidence entity's
`name` equals `substring(<source_field>, start_offset + 1, end_offset - start_offset)`.

### Embeddings

- Input: `title + "\n" + summary` from the stored, already-normalized fields (summary omitted when missing/empty).
- Length: the model sees 256 tokens (254 + 2 special). The **title is always kept whole** (≤ 500 chars, far below the
  limit). The summary is cut **at a token boundary** to fit the remaining budget (2-token margin), so the embedded
  text is exactly what `input_hash` covers. Truncations are counted in logs (`truncated=`).
- Vectors are L2-normalized; cosine similarity = `1 - (a <=> b)` in pgvector.
- Compatibility: every query joins `article_embeddings` on `model_name` **and** `model_revision`, and events store the
  model they were built with: vectors of different models or revisions are never compared. After changing the model,
  `--reprocess-stale` re-queues completed articles whose `processing_version` differs.
- Exact (sequential) cosine scans for now. When volume justifies it, add `CREATE INDEX … USING hnsw (embedding
  vector_cosine_ops)` (or IVFFlat). Both are approximate: check recall against exact results first, and keep the
  window and model filters.

### Duplicate detection (non-destructive)

The crawler's `UNIQUE(normalized_url)` is unchanged. For each processed article X with effective time
`t = COALESCE(published_at, fetched_at)` (ingestion time is the documented fallback for undated items), candidates are
**completed** articles Y ≠ X with an embedding from the same model/revision and `|t_Y − t| ≤ DUPLICATE_WINDOW_HOURS` (72):

| `match_type` | Rule |
|---|---|
| `exact_content` | same `content_hash` (crawler's sha256 of normalized title + summary) |
| `exact_title` | same `normalized_title` **and** ≥ `DUPLICATE_MIN_TITLE_WORDS` (4) words, so generic titles ("Market update") never match |
| `semantic_candidate` | cosine ≥ `DUPLICATE_SIMILARITY_THRESHOLD` (0.95): an **experimental candidate**, not a verdict |

One link per pair, strongest type wins; `similarity_score` = cosine for every type. Nothing is deleted, merged or
hidden: both articles keep their source, timestamps and text. At most 50 links per article. No clustering.

### Entity extraction and brand linking

- **spaCy NER**: only `ORG → organization` and `PRODUCT → product` are kept. Unknown organizations are stored as
  `unresolved` for future brand discovery; **nothing is added to the brand registry automatically** (they may be
  publishers, regulators, investors…).
- **Known-brand matcher**: spaCy `PhraseMatcher` over names and aliases of **active** brands, token-bounded
  (no substrings: `boats`, `Zivameish`, `unboAted` never match), longest non-overlapping span wins
  (`boAt Lifestyle` over `boAt`).
- **Case policy** (against generic words), from the registered spelling:
  - distinctive inner capitals (`boAt`, `iPhone`): letters must match exactly, so `boat`, `Boat` and `BOAT` are not the brand;
  - a single ordinary word (`Mamaearth`, `Zivame`): as registered or ALL CAPS;
  - multi-word (`Mama Earth`): case-insensitive.
- **Resolution** uses the registry's own `normalize_name` plus the case policy, for NER mentions and matcher spans
  alike: one brand → `linked` (`exact_name` if it was the brand name, else `alias`); several brands → `ambiguous`
  with `candidate_brand_ids`, **no link**; none → `unresolved`.
- **Evidence**: the first linked mention (title before summary, by offset) becomes `article_brands.evidence_entity_id`.
- No confidence scores are stored: neither spaCy's NER nor the matcher produces calibrated probabilities.
- Observed with `en_core_web_sm`: it often labels brand names as **PERSON** (`Mamaearth`, `Zivame`) or splits them
  (`boAt Lifestyle` → `Lifestyle`/PERSON). The deterministic matcher, not NER, is what reliably finds registered brands.

### Event candidates

Per linked brand of an article X (window `EVENT_WINDOW_HOURS` = 72, threshold `EVENT_SIMILARITY_THRESHOLD` = 0.75):
1. **Join** the existing event of that brand whose **representative article** is within the window and has cosine ≥
   threshold with X (the best one if several). Only the representative is compared, so chains of weak similarity
   (A~B, B~C, A≁C) cannot merge unrelated announcements.
2. Otherwise **create** an event only with the most similar **not-yet-grouped** article of the same brand passing the
   same tests; the earlier article is the representative. A lone article never becomes an event, and sharing a brand
   inside the window is never enough on its own.
3. `name` = representative title, `description` = representative summary, both **verbatim** (no generated text).
   `status` is always `candidate`: unverified, **not a sponsorship opportunity**.

**Threshold calibration (required before relying on events):** on a small synthetic set with the real model,
rewrites of the same launch scored 0.75–0.94; different announcements of the same brand (launch vs earnings vs
store opening) scored ≤ 0.52; a syndicated copy with one changed word scored 0.97 and an independent rewrite 0.94
(so 0.95 separates "copy" from "same story, different outlet"). None of this was measured on real articles:
calibrate on labelled real pairs once enough brand-linked articles exist.

### Worker lifecycle, retries and recovery

- **Claiming**: `FOR UPDATE SKIP LOCKED` + status update in one short transaction; concurrent workers never claim the
  same article. A claim is stamped (`processing_claimed_at`); a worker writes results **only if its stamp is still on
  the row** (`SELECT … FOR UPDATE` in the persist transaction), otherwise it drops them (`claim_lost`).
- **Persist serialization**: `pg_advisory_xact_lock(0x5349_5250_0002)` per article transaction, so duplicate and event
  decisions always see every previously committed article; model inference stays parallel and lock-free.
- **Failures**: the article's transaction rolls back completely; status `failed`, sanitized `processing_error`.
  Retried after `PROCESSING_RETRY_BACKOFF_SECONDS × 2^(attempts−1)`, in a **later** cycle (never twice in one cycle),
  up to `PROCESSING_MAX_ATTEMPTS`; then it stays `failed` until `--retry-failed`. A model failure fails the whole batch
  (each article is retried later).
- **Interrupted workers**: rows left `processing` longer than `PROCESSING_STALE_AFTER_SECONDS` are marked `failed`
  ("interrupted") and retried like any failure.
- **SIGTERM/SIGINT**: the article in its persist transaction finishes; the rest of the claimed batch is released to
  `pending` without consuming an attempt; sleeps wake immediately. `stop_grace_period: 60s`.
- **Idempotency**: embeddings upsert on (article, model, revision); entities upsert on their mention key and mentions
  no longer produced are deleted (their brand links cascade); brand links upsert on (article, brand); duplicate links
  insert-if-absent per pair; event membership insert-if-absent per (brand, article). Re-running an article
  (`UPDATE articles SET processing_status='pending'`) yields the same rows.

```bash
docker compose logs -f article-processor
docker compose exec article-processor python -m app.workers.article_processor --once                  # drain the queue now
docker compose exec article-processor python -m app.workers.article_processor --once --max-batches 1  # one batch
docker compose exec article-processor python -m app.workers.article_processor --once --retry-failed   # re-queue failed
docker compose exec article-processor python -m app.workers.article_processor --once --reprocess-stale # after a model change
docker compose restart article-processor     # after code changes (no auto-reload)
```

Log events (key=value, no article bodies): `processing.batch.claimed`, `processing.embeddings.generated`,
`processing.duplicate`, `processing.entity.ambiguous` (`processing.entity.unresolved` at DEBUG),
`processing.brand.linked`, `processing.event.created|joined`, `processing.article.completed|failed|claim_lost`,
`processing.recovered`, `processing.released`, `processing.batch.finish` (counts + `duration_ms`),
`processing.cycle.finish`. Article text is untrusted data: it is tokenized, embedded and pattern-matched, never
executed or interpreted as instructions.

### Inspecting results

```sql
-- Queue state
SELECT processing_status, count(*), max(processing_attempts) FROM articles GROUP BY 1;
SELECT id, processing_attempts, processing_error FROM articles WHERE processing_status = 'failed';

-- Embeddings (metadata; the vector itself is 384 floats)
SELECT model_name, model_revision, dimensions, count(*), min(created_at), max(created_at)
FROM article_embeddings GROUP BY 1, 2, 3;

-- Nearest neighbours of one article (exact cosine; same model and revision only)
SELECT b.title, round((1 - (eb.embedding <=> ea.embedding))::numeric, 3) AS cosine
FROM article_embeddings ea
JOIN article_embeddings eb ON eb.model_name = ea.model_name AND eb.model_revision = ea.model_revision
                          AND eb.article_id <> ea.article_id
JOIN articles b ON b.id = eb.article_id
WHERE ea.article_id = '<article-id>'
ORDER BY eb.embedding <=> ea.embedding LIMIT 5;

-- Duplicate links
SELECT l.match_type, round(l.similarity_score::numeric, 3) AS cosine, a.title, r.title AS related_title
FROM article_duplicate_links l JOIN articles a ON a.id = l.article_id JOIN articles r ON r.id = l.related_article_id
ORDER BY l.created_at DESC;

-- Most frequent unresolved organizations (future discovery input)
SELECT normalized_name, entity_type, count(*) FROM article_entities
WHERE resolution = 'unresolved' GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 20;

-- Brand links with their evidence text
SELECT b.name AS brand, ab.link_method, en.extraction_method, en.source_field, en.name AS mention,
       en.start_offset, en.end_offset, a.title
FROM article_brands ab JOIN brands b ON b.id = ab.brand_id
JOIN article_entities en ON en.id = ab.evidence_entity_id JOIN articles a ON a.id = ab.article_id;

-- Ambiguous mentions awaiting a decision
SELECT name, candidate_brand_ids, article_id FROM article_entities WHERE resolution = 'ambiguous';

-- Event candidates and their supporting articles
SELECT e.name, b.name AS brand, e.status, e.first_seen_at, e.last_seen_at, ea.is_representative,
       round(ea.similarity_to_representative::numeric, 3) AS sim, a.title, s.name AS source
FROM events e JOIN brands b ON b.id = e.brand_id
JOIN event_articles ea ON ea.event_id = e.id JOIN articles a ON a.id = ea.article_id
JOIN sources s ON s.id = a.source_id ORDER BY e.first_seen_at, ea.is_representative DESC;
```

### Tests

- **Deterministic, in the default suite and CI** (no downloads, no network): `tests/processing_helpers.py` provides a
  hashing bag-of-words embedder (test double, 384-d) and a blank spaCy English pipeline whose `EntityRuler` plays the
  NER role; spaCy's tokenizer and `PhraseMatcher`, pgvector and all SQL are real.
  `test_processing_units.py` (input building/truncation, vector validation, case policy, matcher boundaries, offsets),
  `test_processing_pipeline.py` (embedding metadata, empty/long input, exact/title/semantic duplicates, windows, model
  isolation, schema guards, name/alias/multi-brand links, evidence, ambiguity, generic words, inactive brands, unknown
  orgs, events grouped/separate/no chaining/joining/per brand, idempotency, requeue, model and persist failures,
  retry, backoff, max attempts, stale recovery and lost claims, concurrent claiming and workers, graceful release),
  `test_article_processor_worker.py`.
- **Real models (opt-in)**: `tests/test_processing_models.py`, skipped unless `RUN_MODEL_TESTS=1`; runs offline from the
  cache: `docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -v tests/test_processing_models.py`.
- All test brands and articles are **synthetic** (`fixtures.example.com`) and confined to the `_test` database.

### Verification (2026-12-17)

**Real collected articles** (dev database, Social Samosa + The Hindu: Business, from Phase 5):

| Check | Result |
|---|---|
| Migration `0005` on the populated DB | 112 existing articles became `pending`; nothing else changed |
| First cycle | 4 batches (32/32/32/16), **112 completed, 0 failed**, ≈ 12 s after model load; 46 inputs had their summary truncated to fit 254 tokens |
| Embeddings | 112 × 384-d, `sentence-transformers/all-MiniLM-L6-v2` @ `1110a243fdf4` |
| Duplicates | **0 links**: no shared content hash or title; the closest pair (two different daily rupee reports) scored 0.891, below 0.95 |
| Entities | **551** (539 organization, 12 product), all `unresolved`: real companies (Canva 14, Meta 11, Google 10, Flipkart 6, Omnicom, OpenAI, Taco Bell, YouTube, Adobe…) and NER noise (`AI` 24, `EU`, `CMO`, `Rupee`, `Time`) |
| Brand links / events | **0 / 0**: none of the 112 real articles mentions Mamaearth, boAt or Zivame |
| Re-processing all 112 (offline, `HF_HUB_OFFLINE=1`) | fingerprints (ids, hashes, vectors) of every derived table **identical** |

Calibration note from the real data: templated daily reports (rupee, Sensex) score 0.72–0.89 against each other.
For a brand with similar recurring coverage, the 0.75 event threshold could group different days' reports; raise
it or narrow `EVENT_WINDOW_HOURS` if that shows up.

**Synthetic fixtures with the real models** (`tests/test_processing_models.py`, `_test` database only; invented
text, not real announcements): `boAt and Zivame partner with Flipkart…` linked to **boAt, Zivame (title) and
Mamaearth (summary)** with exact offsets; a one-word title variant linked as `semantic_candidate` (0.961); the event
candidate "Mamaearth launches new vitamin C sunscreen range for summer" grouped the original, the variant (0.961) and
a rewrite (0.936), while the same-brand earnings article stayed out; "Boat capsizes near Kochi" linked nothing;
Flipkart and Honasa Consumer stored as unresolved organizations; a second run changed nothing.

## Phase 7: outbound discovery agent (first intelligent agent)

A **bounded, manually triggered** agent that researches the platform's stored and registered data and may
propose **at most one** evidence-backed brand event or potential sponsorship signal for **human review**.
Objective (stored on every run):

> Discover up to one new, evidence-backed brand event or potential sponsorship signal relevant to the categories
> of creators registered on our platform.

Finishing without a finding is a valid, expected outcome. **Not** in this phase: multi-agent orchestration,
brand enrichment, sponsorship probability, per-creator matching, outreach, negotiation, contracts, payments,
dashboards, publishing candidates to creators, or scheduled/continuous discovery.

### Architecture

```
python -m app.agents.discovery_agent --once          (manual; Compose service `discovery-agent`, profile agent)
  └─ DiscoveryAgent.run()  ── pg_try_advisory_lock(AGENT_RUN_LOCK_KEY): one run at a time (else exit 75)
       ├─ recover runs left 'running' by a killed process → failed "interrupted"
       ├─ agent_runs row (status running, provider, model, budgets)
       └─ loop (≤ AGENT_MAX_ITERATIONS model calls):
            budgets checked in code ─► LLM provider (Ollama local | mock) with tool schemas
            ─► exactly one tool call ─► schema validation (extra fields forbidden) ─► repeated-call check
            ─► per-tool budget ─► tool handler (fixed, parameterized application code)
            ─► agent_tool_calls trace row ─► bounded JSON result back to the model
          ends on: submit (completed) · finish (no_finding) · budget (budget_exhausted) · errors (failed)
LLM:  ollama service (profile llm, internal network only, no published port) ── qwen3:1.7b
```

| Module (`backend/app/agents/`) | Responsibility |
|---|---|
| `config.py` | `AgentSettings` (env only): providers, budgets, limits |
| `llm/base.py`, `llm/ollama.py`, `llm/mock.py` | Provider-neutral request/response types; Ollama `/api/chat` (native tools, `think: false`); scripted mock (tests) and `DemandProbePolicy` (CLI smoke test) |
| `search/` | `disabled` (default), `mock` (tests), `searxng` (JSON API of an instance you operate) |
| `schemas.py` | Pydantic inputs for every tool and the candidate submission |
| `signals.py` | Signal type vocabulary |
| `tools.py` | The tool registry and handlers |
| `ledger.py` | Per-run record of what tools returned (evidence refs, fetchable URLs, seen ids) |
| `validation.py` | Evidence verification, brand resolution, duplicate detection, candidate storage |
| `untrusted.py` | Cleaning/flagging/bounding of external text |
| `web.py` | HTML → text extraction (no rendering, no JavaScript) |
| `orchestrator.py` | The bounded loop, budgets, trace, run lifecycle |
| `discovery_agent.py` | CLI (`--once`) |
| `inspect.py`, `review.py`, `app/routers/discovery.py` | Read views, review CLI, admin-only read API |

**Why a custom loop and no framework:** one agent, one tool per turn, ten tools, hard budgets. A ~400-line loop
with Pydantic schemas keeps every limit and trace row in our own code and is fully testable with a scripted model.
LangChain, LangGraph, CrewAI and AutoGen would add large dependencies without a demonstrated need.

### LLM provider and local model

- `LLMProvider` protocol: `complete(LLMRequest) -> LLMResponse` (system, messages, tool specs, optional JSON
  schema, max output tokens, timeout, temperature 0). Implementations: `OllamaProvider` and `MockProvider`.
  A paid provider could be added later behind the same protocol; none is used or configured.
- **Model: `qwen3:1.7b`** (Ollama library, Q4_K_M GGUF), **Apache-2.0**. Chosen after inspecting the machine:
  Apple M1, 8 CPU cores, 8 GB RAM; Docker Desktop VM 3.83 GiB, of which the running stack already used ~1.8 GB.
  Sizes from the registry manifests: qwen3:0.6b 0.52 GB, **1.7b 1.36 GB**, 4b 2.5 GB (would not fit next to the
  stack). 1.7b is the largest that fits; 0.6b is the fallback (`OLLAMA_MODEL=qwen3:0.6b`).
- Runtime: `ollama/ollama:0.40.23` image (pinned), profile `llm`, `OLLAMA_NUM_PARALLEL=1`,
  `OLLAMA_MAX_LOADED_MODELS=1`, flash attention + q8_0 KV cache (halves KV memory), `num_ctx` 8192,
  `keep_alive` 5 m (the model is unloaded when idle). Weights live in the `ollama-models` volume.
  Inside Docker Desktop on macOS Ollama runs **on the CPU** (no Metal GPU in the Linux VM).
- **No chain-of-thought:** every request sends `"think": false`; the model is asked for one short `reason` per
  tool call, which is stored (≤ 200 chars) as the step `rationale`. Private reasoning is never requested or stored.
- Token accounting: per call `max(provider-reported, characters / 4)` for input and output (Ollama's prompt count
  excludes cached prefix tokens, so the estimate keeps the budget conservative). `estimated_cost` is NULL: local
  inference has no per-token price.

### Tools (the model's only capabilities)

| Tool | Does | Limits |
|---|---|---|
| `get_creator_demand` | Category counts of **onboarded** creators | Aggregates only; counts < `AGENT_DEMAND_MIN_COUNT` (3) shown as `<3`; no ids, names, emails, handles, audience sizes |
| `search_brands(query, limit)` | Active registered brands by normalized name/alias substring, domain or industry key | ≤ 10; returns `brand_id`s the model may cite |
| `search_articles(query, brand_id, date_from/to, similar_to_ref, limit)` | Full-text search (GIN index `ix_articles_fts`, `websearch_to_tsquery`, any word) and/or brand filter, date range, or pgvector neighbours of an article ref (same model + revision only) | ≤ 10; active sources only |
| `search_events(brand_id, query, date range, limit)` | Phase 6 event candidates with their representative article | ≤ 10 |
| `get_recent_source_articles(source_id, limit)` | Latest stored articles of an active source | ≤ 10 |
| `fetch_rss(source_id)` | `RssCrawler.crawl_one`: one **active registered `rss`** source, same advisory lock, due-ness (min interval × backoff), robots.txt, conditional GET, SSRF pinning and `crawl_runs` history as the worker | budget 5; `busy` / `not_due` make no request |
| `search_web(query, k)` | Search provider (default **disabled**) | budget 3; k ≤ 5; non-public result URLs dropped; results are leads only |
| `fetch_webpage(url)` | Readable text of a page | budget 5; **only URLs a tool returned in this run** (search results, stored article URLs, registered brand websites); crawler's SSRF-pinned fetcher, robots.txt, 2 MB, HTML only, no cookies/JS, 401/402/403/407/451 reported as restricted and never retried or bypassed |
| `submit_discovery_candidate(candidate)` | Validate and store one finding (see below) | ≤ 3 attempts; the run ends at the first stored one |
| `finish(outcome="no_finding", summary)` | End without a finding | |

There is no SQL, shell, filesystem, admin-API, arbitrary-HTTP or code-execution tool. The model never sees
database credentials, API keys, JWT secrets, creator identities or full external pages (tests assert this).

### Budgets (enforced in code)

| Budget | Default | Variable |
|---|---|---|
| Model iterations | 12 | `AGENT_MAX_ITERATIONS` |
| Tool calls (incl. rejected, failed, repeated) | 20 | `AGENT_MAX_TOOL_CALLS` |
| Web searches / RSS refreshes / page fetches | 3 / 5 / 5 | `AGENT_MAX_SEARCH_CALLS` / `AGENT_MAX_RSS_CALLS` / `AGENT_MAX_WEBPAGE_FETCHES` |
| Stored submissions | 1 (run ends) | `AGENT_MAX_SUBMISSIONS` (only 1 allowed) |
| Runtime | 300 s | `AGENT_MAX_RUNTIME_SECONDS` (also caps each model call's timeout) |
| Input / output tokens per run | 60 000 / 4 000 | `AGENT_MAX_INPUT_TOKENS` / `AGENT_MAX_OUTPUT_TOKENS` |
| Output tokens per call | 600 | `AGENT_MAX_OUTPUT_TOKENS_PER_CALL` |
| Tool result size | 4 000 chars | `AGENT_MAX_TOOL_RESULT_CHARS` (lists trimmed, JSON stays valid, `omitted_*` counts) |
| Consecutive invalid outputs (no tool call) | 3 | `AGENT_MAX_INVALID_OUTPUTS` |

Rules: one tool call per turn (extra calls are traced as `rejected`, not executed); an identical call (same tool
and arguments, ignoring `reason`) is not executed again (`duplicate_call`); failed calls consume budgets; a
transient model error is retried once. Context stays bounded: only the 3 most recent tool results are kept in full,
older ones are replaced by their one-line summary and refs (which remain citable).

### Prompt-injection protections (independent of the model)

- External text (titles, summaries, snippets, pages) is returned only in `untrusted_*` fields, cleaned (control
  and zero-width characters removed, chat-template markers like `<|im_start|>` and `<tool_call>` replaced),
  length-bounded, and flagged `possible_prompt_injection: true` when it contains instruction-like phrases.
- What actually stops an injected instruction is code: the fixed tool list, argument schemas, budgets, the fetch
  URL allow-list, SSRF/robots checks, and submission validation (an injected "submit X" fails because X is not in
  the evidence). Nothing in external content is executed; HTML is parsed, never rendered.

### Evidence validation, brand resolution and duplicates (`validation.py`)

- Evidence refs (`A`n stored article, `W`n fetched page, `S`n search result) are issued by tools; a submission may
  cite only refs from **this run**. Each excerpt must be a **verbatim** quote of the text the tool retrieved
  (comparison ignores case, whitespace and typographic quotes/dashes). At least one `A`/`W` item is required.
  URLs, titles, publication and retrieval times are copied from the tool result, never from the model.
- `brand_id` must have been returned by a tool in the run and the brand (name or alias) must appear in the cited
  evidence. A `proposed_brand_name` must appear in the evidence; it is resolved with the registry's
  `normalize_name`: one exact name/alias match → linked (`existing`), several → `ambiguous` with
  `possible_brand_ids`, none → `proposed`. **Brands are never created or merged.**
- `event_date` is kept only if it is a cited item's publication date or appears in the cited text;
  `proposed_brand_website` only if its domain matches a cited URL or appears in the text; otherwise dropped
  with a `validation_notes` entry. `existing_event_id` must have been returned by `search_events` and belong to the
  brand; if a cited article is a member of an event, that event is linked automatically.
- `sponsorship_confirmed` is always false on insert; the DB only allows it on `accepted` candidates, and the review
  CLI only for `influencer_campaign` / `public_creator_recruitment`.

| Outcome | Rule (same brand identity, non-rejected candidates) |
|---|---|
| **duplicate** (refused, nothing stored) | a cited normalized URL is already evidence; or same article `content_hash`; or embedding cosine ≥ 0.95; or same event with no new evidence URL |
| **additional evidence** | same event as an existing candidate with new URLs → evidence rows added to that candidate |
| **related / ambiguous** | cosine 0.75–0.95 → stored, with a "possibly the same finding as …" note for the reviewer |
| **new event** | otherwise → `finding_kind` `new_event` (or `existing_event_evidence` when linked to a Phase 6 event) |

Concurrency: submissions take `pg_advisory_xact_lock(0x5349_4441_0003)`, and the partial unique index
`uq_discovery_candidates_dedup_key` (sha256 of brand identity + event id or primary evidence URL, excluding rejected
rows) is the backstop. Rejected candidates never block rediscovery.

### Schema (migration `0006`, additive)

| Table | Key columns / constraints |
|---|---|
| `agent_runs` | `agent_type` (`outbound_discovery`), `objective`, `status` (`pending|running|completed|no_finding|budget_exhausted|failed`), `provider`, `model`, `search_provider`, `budgets` jsonb, `started_at`, `finished_at` (NULL exactly while pending/running), `termination_reason`, `decision_summary`, `tool_call_count`, `model_call_count`, `invalid_output_count`, `input_tokens`, `output_tokens`, `estimated_cost` (NULL for local), `error_message` |
| `agent_tool_calls` | run FK (CASCADE), `sequence` (UNIQUE per run), `step_type` (`tool_call|invalid_output|finish`), `tool_name`, sanitized `arguments` jsonb (≤ 2 KB), `rationale`, `status` (`ok|error|rejected|budget_exceeded|duplicate_call`), bounded `result_summary`, `evidence_refs`, `duration_ms`, `created_at` |
| `discovery_candidates` | run FK, `brand_id` (nullable FK), `brand_resolution` (`existing|proposed|ambiguous`; `existing ⇔ brand_id`), `possible_brand_ids`, `proposed_brand_name` / normalized / website, `title`, `observed_fact`, `signal_type`, `opportunity_hypothesis`, `relevant_creator_categories` (≥ 1), `sponsorship_confirmed` (default false), `status` (`pending_review|accepted|rejected|duplicate`), `finding_kind` (`new_event|existing_event_evidence`), `event_id`, `event_date`, `dedup_key`, `validation_notes`, `review_notes`, `reviewed_at`, timestamps |
| `discovery_evidence` | candidate FK (CASCADE), `agent_tool_call_id` (the call that retrieved it), `article_id`, `source_id`, `evidence_type` (`stored_article|webpage|search_result`), `url`, `normalized_url` (UNIQUE per candidate), `source_title`, `published_at`, `retrieved_at`, `excerpt` (≤ 500), `supports_claim` |

Plus `ix_articles_fts` (GIN, `to_tsvector('english', title || ' ' || summary)`). All shared platform data, no
`user_id`. Signal types: `product_launch`, `marketing_campaign`, `influencer_campaign`, `brand_partnership`,
`funding_announcement`, `market_expansion`, `seasonal_promotion`, `public_creator_recruitment`, `other`.

### Running it (manual only)

```bash
# Local model (once): start Ollama (internal network only) and pull the model (~1.4 GB)
docker compose --profile llm up -d ollama
docker compose exec ollama ollama pull qwen3:1.7b
# One discovery run (exit 0 completed/no_finding, 2 budget_exhausted, 1 failed, 75 another run active)
docker compose --profile agent run --rm discovery-agent
# Without a model: fixed mock policy (reads demand, one search, finishes without a finding)
docker compose --profile agent run --rm -e LLM_PROVIDER=mock discovery-agent
# Inspect and review
docker compose exec backend python -m app.agents.review runs
docker compose exec backend python -m app.agents.review run <run-id>          # full trace
docker compose exec backend python -m app.agents.review candidates --status pending_review
docker compose exec backend python -m app.agents.review candidate <id>        # with evidence
docker compose exec backend python -m app.agents.review decide <id> reject --notes "not a brand event"
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" http://localhost:8000/discovery/candidates   # admin-only, read-only
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" http://localhost:8000/agent-runs/<run-id>
docker compose stop ollama          # free ~1.5 GB RAM when not using the agent
```

Admin API (backend port only, `X-Admin-API-Key`; the Next.js proxy refuses the header): `GET /discovery/candidates`
(`status`, `limit`, `offset`), `GET /discovery/candidates/{id}` (with evidence), `GET /agent-runs`,
`GET /agent-runs/{id}` (with trace and candidate ids). No write endpoints.

**Future scheduling (not enabled):** run the same `--once` command from an external scheduler (cron, a Compose
service with a long sleep, or a Postgres-backed job table), keeping the run lock, and only after reviewing
candidate quality and false-positive rates. Concurrency of several agents would need per-objective locks and
shared rate limits for web access.

### Tests

- `tests/test_agent_tools.py`, `tests/test_agent_loop.py` (in the default suite and CI; scripted mock LLM, mocked
  HTTP/DNS via `httpx.MockTransport` and fake resolvers, mock search, synthetic data in `_test`): creator-demand
  privacy, every tool, fetch allow-list, SSRF, robots, paywall/403, non-HTML and JS-only pages, RSS active-only /
  interval / lock, search providers (disabled, mock, SearXNG parsing and errors), untrusted-text handling, injection
  in articles and pages, evidence verification (unknown refs, fabricated quotes, snippet-only), brand
  resolution (existing, proposed, ambiguous, unseen ids, unmentioned brands), date/website dropping, duplicates (URL,
  content hash, semantic, related, event additional evidence, rejected not blocking, 4 concurrent submissions → 1
  row), DB invariants, Ollama request/response/error handling, the loop (happy path and trace, no finding, unknown
  tools, invalid arguments, forbidden fields, repeated calls, one call per turn, per-tool and global budgets,
  runtime, tokens, invalid outputs, JSON-text tool calls, transient/permanent model errors, tool crashes, crash
  recovery, run lock, stale runs, context compaction, bounded results, no secrets or identities sent to the model),
  CLI exit codes, admin endpoints, review rules.
- `tests/test_agent_llm.py`: opt-in real model (`RUN_LLM_TESTS=1`, needs Ollama), synthetic fixtures; asserts the
  run is bounded, fully traced and that anything stored passed validation.

### Verification (2026-12-17)

**Machine and model:** Apple M1, 8 cores, 8 GB RAM; Docker VM 3.83 GiB. `ollama/ollama:0.40.23`, `qwen3:1.7b`
(Ollama id `8f68893c685c`, Q4_K_M, 2.0 B parameters incl. embeddings, 40 960-token native context, Apache-2.0 per
`ollama show --license`), 1.3 GB on disk in `ollama-models`. Ollama peaked at **1.94 GiB** RAM during a run (so
`frontend` and `article-processor` were stopped during the runs and restarted afterwards). CPU only: a tool-choice
turn with a ~2.3–2.6 k-token prompt took **9–15 s**; turns that generate 300–600 tokens took **45–160 s**.

**Real data** (dev database: 112 stored articles from Social Samosa and The Hindu: Business, 3 registered brands,
aggregated demand technology 11 / health & wellness 7, search disabled). 11 runs, **0 candidates stored**:

| Run | Settings | Outcome |
|---|---|---|
| mock `DemandProbePolicy` | defaults | `no_finding` in 3 steps (demand → article search → finish) |
| real model, first two | defaults | `budget_exhausted`: the model kept calling `search_brands` with an invented `brand_name` parameter; run 2 showed repeats being caught as `duplicate_call` |
| real model, after fixes | defaults / probes | correct sequences (`search_brands` → `search_web` (disabled) → `get_creator_demand` → `search_articles` returning 5 real articles as A1–A5), then a 327-token reply that Ollama returned with **empty content and no tool call** (`finish_reason=stop`), then per-call timeouts; ended `failed (model_error)` at **300.1 s** or `budget_exhausted` |
| real model, 1200 s budget | `AGENT_MAX_RUNTIME_SECONDS=1200`, `LLM_TIMEOUT_SECONDS=400` | same pattern: three empty ~330–410-token replies → `failed (too_many_invalid_outputs)` after 454 s |

Three of the real-model runs were diagnostic probes (2–5 iterations, one with an alternative schema) run through the
same agent code. Across all runs the trace has 71 steps: 20 ok, 38 rejected (invalid arguments, mostly invented ids
such as `brand_id: "brand"` or `source_id: "registered_source_id"`, or no tool call), 7 duplicate calls, 6 errors
(web search disabled). Every run terminated by itself and every limit held.

Changes made because of these runs (all model-independent, all covered by tests): repeated calls are detected on the
raw arguments before validation; invalid-argument errors list the expected parameters; model-facing schemas are
flattened (`anyOf [X, null]` → X) with `reason` last (with `reason` first, qwen3:1.7b invented parameter names);
the opening message lists active registered sources with their ids and article results include `source_id`
(previously no tool exposed source ids); the invalid-output limit counts **consecutive** replies (the model narrates
between tool calls); empty replies are traced with finish reason and token count; per-call latency is logged.

**Conclusion:** the agent executes end to end with a real local model and terminates correctly without a finding,
within budget, with a complete trace. It has **not** produced a candidate with the real model: on this hardware
`qwen3:1.7b` does not complete the multi-step research (and the 112 real articles mention none of the registered
brands). The candidate path (validation, brand resolution, duplicates, storage) is verified by the deterministic
tests with a scripted model on synthetic data only. Real-model candidate quality is **unverified**.

**Opt-in real-model test** (`tests/test_agent_llm.py`, synthetic fixtures in `_test`, 600 s budget): **passed** in
338 s. The model ran 12 steps (brand search, disabled web search, an article search with no matches, invalid
`search_events` arguments, three repeats caught as `duplicate_call`, a `fetch_rss` of the synthetic source whose
connection the test suite's network guard blocked, then three empty replies) and ended
`failed (too_many_invalid_outputs)`, bounded, fully traced, with nothing stored.


## Phase 8: niche taxonomy, versioned multilingual embeddings, semantic and hybrid search

Adds a curated **hierarchical niche taxonomy**, **versioned** embeddings (a multilingual model next to the Phase 6
English model, with explicit activation and rollback), brand and niche embeddings, partial **HNSW** indexes, one
central **search service** (keyword, semantic, hybrid) behind `GET /search`, and moves the agent's search tools onto
it. **Not** in this phase: creator onboarding changes, personalized creator–brand matching, automated niche
classification, sponsorship probability, outreach, negotiation, contracts, payments.

### Taxonomy: what is (and is not) a niche

| Concept | Where it lives | Examples |
|---|---|---|
| Creator content category | `app/taxonomy.py` (Phase 3) | `beauty`, `gaming` |
| Industry / business model | `brand_taxonomy_terms` (Phase 4) | `beauty_personal_care` / `d2c` (D2C is a business model, not an industry) |
| **Niche** (topic a brand or creator can be about) | **`niches`** (hierarchical) | Beauty and Personal Care › Skincare › Organic Skincare |
| Seasonal context | not modelled (search text only) | Diwali, Holi: **not niches** |
| Signal type | `app/agents/signals.py` (Phase 7) | `seasonal_promotion` |

**`niches`** (migration `0007`): `id`, `name` (1–100), `slug` (UNIQUE, `^[a-z0-9]+(-[a-z0-9]+)*$`, ≤ 80),
`description` (≤ 1000), `parent_id` (self-FK, RESTRICT), `keywords text[]` (≤ 30, cleaned and de-duplicated by the
service), `is_active`, timestamps. Rules: no self-parent (CHECK), **no cycles** (service check *and* trigger
`trg_niches_no_cycle` → `check_violation`), depth ≤ 10, duplicate slugs refused (service + unique constraint).
Code: `app/niches.py` (rules), `app/routers/niches.py`.

**`brand_niches`**: PK (brand, niche), `assignment_method` **`manual|seed` only** (CHECK): links are curated. Nothing
assigns niches from embedding similarity, and similarity between a brand and a niche is never stored as a link.

**Seed** (`python -m app.seed`, idempotent): 28 niches in 6 roots (beauty, technology, fitness, fashion, food,
finance; includes Hindi keywords such as निवेश, BGMI) and 4 brand links (Mamaearth → Skincare, Haircare; boAt → Audio
and Wearables; Zivame → Lingerie and Innerwear). Matched by slug; existing niches are never overwritten
(`kept_existing`), so admin edits survive.

API: `GET /niches` (creator or admin; `include_inactive` admin only), `POST /niches`, `PATCH /niches/{id}` (admin;
422 on cycles/duplicates), `GET /brands/{id}/niches` (creator or admin), `PUT /brands/{id}/niches` (admin, replaces
the set, method `manual`).

### Embedding model evaluation

Facts checked against the Hugging Face API (model card, `config.json`, `sentence_bert_config.json`, file sizes):

| | all-MiniLM-L6-v2 (Phase 6, version 1) | **paraphrase-multilingual-MiniLM-L12-v2** (version 2) |
|---|---|---|
| Revision | `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` | `e8f8c211226b894fcb81acc59f3b34ba3efd5f42` |
| License | Apache-2.0 | Apache-2.0 |
| Dimensions / pooling | 384 / mean | 384 / mean (no Normalize module: the provider L2-normalizes) |
| Languages | English | 50+, incl. Hindi, Marathi, Gujarati, Urdu |
| Max input | 256 tokens (254 content) | **128 tokens** (126 content): titles + shorter summary slices |
| Architecture / weights | 6 layers, ~90 MB | 12 layers, 250k vocab, **471 MB** safetensors |
| Interface | `SentenceTransformerProvider` (unchanged) | same provider, same `EmbeddingProvider` protocol |
| CPU (Docker, M1) | load ≈ 5 s cached | download+load 143 s first time, ≈ 5 s cached; 113 articles in 3.5 s |

Same dimension does **not** mean compatible vectors: the two spaces are never compared (see below).

### Versioned embeddings (`embedding_versions`)

| Column | Notes |
|---|---|
| `id`, `key` (unique, e.g. `multilingual-minilm-l12-v2`), `model_name`, `model_revision` (unique pair), `dimensions` (= 384) | identity |
| `status` `candidate|active|retired`, `activated_at`, `retired_at`, `notes` | **exactly one active** (partial unique index) |
| `duplicate_similarity_threshold`, `event_similarity_threshold` | per model; required to be active; never copied from another version |

Embedding rows (`article_embeddings`, new `brand_embeddings`, `niche_embeddings`) carry `embedding_version_id`
(FK RESTRICT), `model_name`, `model_revision`, `dimensions`, `input_hash` (sha256 of model, revision and exact input),
`pipeline_version` (`a1` articles, `b1` brands, `n1` niches: bump when the input recipe changes), `created_at`;
brand/niche rows also store `input_text` and `truncated`. Unique per (owner, version). Migration `0007` registers
version 1 (active, thresholds 0.95/0.75 from Phase 6) and version 2 (candidate, no thresholds) and tags the 113
existing article embeddings as version 1 / `a1`. Downgrade deletes only non-version-1 vectors.

**Rules in code:** every vector query filters on `embedding_version_id` (search) or on model + revision (Phase 6
duplicate/event code, unchanged); the processor loads the **active** version's model from the database (no
`EMBEDDING_MODEL` env any more) and refuses a provider that does not match its version; query vectors are checked
against the active version's model and revision before any comparison (mismatch → semantic disabled).

**Inputs** (`app/embeddings/inputs.py`):
- **articles**: unchanged Phase 6 input (`title \n summary`, summary cut at a token boundary), no full-text fetch;
- **brands**: `Brand: <name>. Also known as: <aliases>. Industry: <labels>. Business model: <labels>. Niches:
  <curated niche names>. Description: <registry description, ≤ 600 chars>`; a missing description is simply left
  out (nothing is generated);
- **niches**: `<root> > … > <niche>. <description>. Related terms: <keywords>`.

A brand/niche embedding is **stale** when the current input hash differs (any of those fields changed); the
article-processor refreshes stale/missing brand and niche embeddings of the active version every cycle
(`REFRESH_ENTITY_EMBEDDINGS`, default true), and new articles are embedded with the active version.

### Migration procedure (controlled, non-destructive)

```bash
docker compose exec backend python -m app.embeddings versions             # list, status, thresholds
docker compose exec backend python -m app.embeddings coverage --version multilingual-minilm-l12-v2
# 1. backfill (runs the model: use the article-processor container; bounded batches, retried, idempotent)
docker compose exec article-processor python -m app.embeddings backfill --version multilingual-minilm-l12-v2
#    --kind articles|brands|niches, --batch-size, --limit; `rebuild` re-embeds everything of that version
# 2. calibrate: nearest-neighbour distribution on real articles + re-scored Phase 6 links (never sets thresholds)
docker compose exec backend python -m app.embeddings calibrate --version multilingual-minilm-l12-v2
# 3. activate: refused unless coverage is 100 % (articles, brands, niches), all vectors unit length, thresholds set
docker compose exec backend python -m app.embeddings activate multilingual-minilm-l12-v2 \
    --duplicate-threshold 0.95 --event-threshold 0.75
```

- Old vectors stay until purged; a failed or interrupted backfill leaves every existing embedding untouched (no
  transaction is open during inference; each batch commits its own upserts) and can simply be re-run.
- **Activation** takes the processing advisory lock, so no article is persisted half-way through the switch. A
  running processor notices the new active version at its next persist (`VersionChanged`: releases its batch) or
  cycle and reloads the model; nothing needs a restart.
- **Rollback**: `activate minilm-l6-v2` (its vectors are kept; backfill first if articles arrived meanwhile:
  activation refuses incomplete coverage). `purge <key> --yes` deletes the vectors of a **retired** version only.
- Phase 6 duplicate links and event memberships are kept as they are (their scores were computed with the model
  recorded on the event); new links use the active version and its thresholds.

**Threshold calibration for version 2 (2026-12-17).** Labelled synthetic pairs (`tests/search_eval_data.py`):
copies 0.974–0.997, rewrites of the same story 0.713–0.851, different announcements of the same brand 0.194–0.637,
English↔Hindi translations 0.409 and 0.846 (MiniLM-L6: 0.158 and −0.053). Real articles (113): nearest neighbour
within 72 h p50 0.479, p90 0.710, p99 0.834, max 0.838; the Phase 6 data has no duplicate links or events to
re-score. Chosen: **duplicate 0.95** (above every rewrite, below every copy) and **event 0.75** (above every
"different" pair; misses the weakest rewrite at 0.713; kept conservative because 10 % of real nearest neighbours
already exceed 0.71). Both remain experimental until labelled real pairs exist.

### Search (`app/search/`, `GET /search`)

```
GET /search ─► SearchService.search(query, types, mode, limit, filters)
   ├─ query vector: HttpQueryEmbedder ──POST /embed──► article-processor:8001 (internal; same loaded model)
   │      unavailable / wrong model → hybrid degrades to keyword; mode=semantic → 503
   ├─ per type, separately: keyword pool (≤ 50) + semantic pool (≤ 50, active version only)
   ├─ fusion: exact name/alias matches first, then RRF  Σ 1/(60 + rank)  (no raw-score addition)
   └─ hydrate: articles (source, all linked brands), brands (industries, business models, niches), niches (parent, path)
```

- **Query embeddings** come from the article-processor, which already holds the model (the API image has no torch;
  memory is tight). `ThreadingHTTPServer` on the Compose network only (no published port), ≤ 500 characters,
  4 KB bodies, concurrency 2 (`QUERY_EMBEDDING_CONCURRENCY`), timeout 3 s from the API. The agent uses the same
  endpoint.
- **Keyword**: articles: `websearch_to_tsquery('english', 'w1 or w2 …')` over the Phase 7 GIN index
  `ix_articles_fts`, plus articles linked to an exactly named brand first; brands: exact normalized name/alias
  (tier 3), substring (2), domain/industry key (1), then `'simple'` FTS on name + description (new GIN
  `ix_brands_fts`); niches: exact/partial normalized name, slug or keyword, then `'simple'` FTS. `english` stems
  English; `simple` (no stemming, no stop words) suits mixed-language registry text. Devanagari words are tokenized
  whole by both configs, so Hindi keyword search matches **exact words only**; multilingual recall comes from the
  semantic side.
- **Semantic**: cosine `1 - (embedding <=> q)` over the active version, re-sorted exactly after the index scan.
- **Hybrid**: Reciprocal Rank Fusion, `k = 60` (Cormack et al. 2009), over bounded pools; exact brand-name/alias
  matches are pinned first so a brand query always finds the brand. Scores returned per item: `semantic_similarity`,
  `semantic_rank`, `keyword_score`, `keyword_rank`, `rrf_score`, `exact_match`. **Cosine is not a probability** of
  relevance or sponsorship intent, and the three entity types are never merged into one ranking.
- **Filters**: `brand_id`, `source_id`, `industry` (articles via linked brands, brands via classification),
  `published_after` / `published_before` (articles with a publication date; dates = UTC days). Active sources and
  active brands/niches only.

`GET /search` (creator cookie/Bearer or admin key): `q` (1–200 chars), `type` `all|articles|brands|niches`, `mode`
`hybrid` (default) `|keyword|semantic`, `limit` 1–20 (default 5, per type), filters above; unknown parameters → 422.
Per-user rate limit 60/min (`SEARCH_RATE_LIMIT_*`, 429). The handler is synchronous (FastAPI thread pool: the event
loop never blocks), queries run with `statement_timeout` 5 s; DB errors → 503. Response: `query`, `mode` (actually
used), `requested_mode`, `types`, `limit`, `embedding {version, model, revision}`, `semantic_available`,
`degraded_reason`, `ranking`, `took_ms`, `articles`, `brands`, `niches`. Only shared platform data is searched: no
creator profiles, source admin configuration, agent traces or discovery candidates.

**Agent tools** (`app/agents/tools.py`): `search_articles` (query text) and `search_brands` now call the same
`SearchService` (hybrid, keyword if the embedder is unavailable), keep their limits, ledger refs, untrusted-text
handling and output fields, and add `search_mode` and a per-item `match` (`exact_name|keyword|semantic_only`).
`similar_to_ref` (article neighbours) is unchanged except that it now filters on the active embedding version.

### Vector indexes

| Index | Definition | Why |
|---|---|---|
| `ix_article_embeddings_hnsw_v2` | `hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64) WHERE embedding_version_id = 2` | article search of the multilingual version |
| `ix_brand_embeddings_hnsw_v2` | same, on `brand_embeddings` | brand search (small today; grows with the registry) |
| niches | **no vector index** | tens of rows: an exact scan is cheaper |
| `ix_*_embeddings_version` | btree on `embedding_version_id` | coverage, backfill, purge |

Partial indexes contain only compatible vectors (one version); queries inline the integer version id so the planner
can use them. Search sets `hnsw.ef_search = max(64, pool)` and `hnsw.iterative_scan = relaxed_order` (pgvector ≥ 0.8;
keeps returning rows when filters remove candidates) per transaction. A new version needs its own partial index
(migration) before its volume makes exact scans slow. `CREATE INDEX` on a populated table blocks writes to it while
it builds (use `CREATE INDEX CONCURRENTLY` in a non-transactional migration at scale); building needs
`maintenance_work_mem` roughly the size of the index.

**Measurements (2026-12-17, Docker on Apple M1).**
- Real data (113 vectors): the planner chooses a sequential scan + top-N sort (0.83 ms); forcing the index gives
  0.37 ms. Index sizes: articles 240 kB, brands 16 kB, `ix_articles_fts` 216 kB.
- Controlled synthetic benchmark (`tests/test_search_benchmark.py`, 20 000 random clustered unit vectors, 200
  clusters, 30 queries, server execution time): exact top-10 median **11.0 ms** (p95 12.3); HNSW median **0.28–0.35 ms**
  with recall@10 **1.0** at ef_search 40/64/100 when queries are held-out points of the data clusters. With queries
  drawn far from every cluster (new random centres) recall@10 fell to 0.29 / 0.49 / 0.69: HNSW is approximate, and
  recall depends on the data. Index 39 MB for 20 000 vectors; inserting them with index maintenance took 34 s.
- So: HNSW is faster than exact search at 20 000 vectors **on this synthetic workload**; at today's 113 real vectors
  the difference is irrelevant and the planner rightly scans. Re-measure recall on real queries when volume grows.

### Relevance evaluation (labelled synthetic set)

`tests/search_eval_data.py`: 7 invented brands + the 3 seed brands, 28 invented articles (25 English, 3 Hindi),
14 queries (10 English, 4 Hindi) with hand-labelled relevant articles, brands and niches. **All synthetic**, in the
`_test` database only. Real-model run (`tests/test_search_eval_models.py`, exact vector scans; P@5 is capped by the
1–3 relevant items per query):

| Model / mode | Articles P@5 / R@5 / MRR | Brands MRR | Niches MRR | Article MRR en / hi | Median latency |
|---|---|---|---|---|---|
| keyword (model-independent) | 0.271 / 0.667 / 0.786 | 0.583 | 0.727 | 1.00 / 0.25 | 5 ms |
| MiniLM-L6 semantic | 0.357 / 0.810 / 0.899 | 0.927 | 0.725 | 1.00 / 0.65 | 14 ms |
| MiniLM-L6 hybrid | 0.357 / 0.810 / 0.946 | 0.927 | 0.740 | 1.00 / 0.81 | 16 ms |
| **multilingual semantic** | 0.386 / 0.857 / 0.964 | **1.000** | **0.909** | 0.95 / **1.00** | 20 ms |
| **multilingual hybrid** | 0.386 / 0.857 / **1.000** | **1.000** | **0.909** | **1.00 / 1.00** | 23 ms |

Latency includes query embedding in-process (no HTTP). On this small set the multilingual model improves Hindi
queries clearly and English slightly. 14 queries is far too few for statistical claims; re-evaluate on labelled
real queries.

**Real data (dev DB, 113 real articles from Social Samosa and The Hindu: Business, 3 brands, 28 niches; version 2
active):** coverage 100 % for every kind, all vectors 384-d and unit length. Example results (`limit=3`):
- "Mamaearth": keyword and hybrid return the brand first (`exact_match`); no real article mentions it, so semantic
  article results are unrelated people-moves stories (cosine 0.23–0.27).
- "Organic skincare": niche Organic Skincare (0.771, exact) › Skincare › Luxury Skincare; brand Mamaearth (0.444);
  no real article is about skincare (best: a biosimilar story at 0.326, a keyword hit on "organic" growth).
- "Mobile gaming" / "मोबाइल गेमिंग": niche Mobile Gaming (0.711 / 0.653) then Gaming; top article for both the TVS
  Motor esports-clubs story (0.397 / 0.386). Keyword search finds nothing for the Hindi query.
- "Diwali promotions" / "दिवाली ऑफर": no Diwali articles exist; results are weak matches (≤ 0.39). Seasonal
  contexts are not niches, so no niche is relevant.
Semantic search always returns the nearest items, however weak: read `semantic_similarity` before trusting a result.

### Tests

`test_niches.py` (hierarchy, slugs, duplicates, cycles via service and trigger, seed idempotency and preserved edits,
brand links, API), `test_embeddings.py` (brand/niche inputs, metadata, backfill idempotency and rebuild, wrong-model
refusal, failure keeps old vectors, bounded retries, stale detection, processor refresh, activation rules,
version switch in a running processor, purge, query-embedding server/client), `test_search.py` (semantic/keyword/
hybrid per type, RRF, exact name and alias, FTS stemming, Hindi keywords, model mismatch, version isolation,
fallback and 503, filters, bounds, empty results, multiple linked brands, API auth/validation/rate limit, HNSW plan
and recall vs exact, agent tools), `test_search_eval.py` (harness with the hashing embedder). Opt-in:
`test_search_eval_models.py` (`RUN_MODEL_TESTS=1`, real models, offline from cache) and
`test_search_benchmark.py` (`RUN_BENCHMARKS=1`). CI downloads no model and calls no external API.

### Resources

Weights in `model-cache`: +471 MB for version 2. The article-processor holds **one** embedding model (the active
version) plus spaCy; the CLI `backfill` loads a second copy in its own process while it runs. Versions 1 and 2 both
keep their 113 article vectors (≈ 180 kB each) until version 1 is purged.


## Phase 9: explainable sponsorship intent scoring and personalized creator–brand matching

Turns **reviewed** brand events into private, ranked, explained recommendations ("leads") for each onboarded creator.
**Not** in this phase: contact discovery, notification delivery (email, WhatsApp, Instagram, push), outreach,
negotiation, contracts, payments, learning from feedback, autonomous weight tuning, model training.

### Vocabulary: what is (and is not) an opportunity

| Term | Meaning | Where |
|---|---|---|
| Observed event | Something a brand did that the evidence reports (a launch, a campaign) | `events` (Phase 6 groupings or promoted discovery candidates) |
| Potential signal | The *type* of that event: a marketing activity that **may** involve creators | `events.signal_type` |
| Explicit collaboration intent | The evidence itself says the brand seeks creators; **confirmed by a reviewer** | `events.creator_collaboration_confirmed` (only for `public_creator_recruitment`, `explicit_collaboration_invitation`, `influencer_campaign`) |
| Personalized recommendation | A reviewed event ranked for one creator, with breakdown and reasons | `leads` (tenant-owned) |

Signal types (`app/agents/signals.py`; Phase 7 types plus `explicit_collaboration_invitation`, `general_brand_news`):
`public_creator_recruitment`, `explicit_collaboration_invitation`, `influencer_campaign`, `marketing_campaign`,
`product_launch`, `seasonal_promotion`, `brand_partnership`, `market_expansion`, `funding_announcement`,
`general_brand_news` (and Phase 7's `other`). **A launch, funding round or expansion is never treated as
sponsorship intent**: explanations say so explicitly unless a reviewer confirmed creator collaboration.

### Eligibility and review (migration `0008`)

- Only `events.status = 'accepted'` can produce leads. `events` gained `origin` (`article_grouping` |
  `discovery_candidate`), `signal_type`, `event_date` + `event_date_source` (`reviewer` | `discovery_evidence`),
  `expires_at`, `creator_collaboration_confirmed`, `has_unresolved_information`, `min_audience_size`, `reviewed_at`,
  `review_notes`. CHECKs: accepted ⇒ signal type and reviewed_at; confirmed ⇒ accepted; date ⇔ date source.
  `representative_article_id` / embedding model are nullable now, but required for `article_grouping` events.
- **Event review CLI** (no dashboard): `python -m app.matching.review events|event|accept|reject|lead|runs`.
  Every value entered must come from the evidence (known event date, explicit deadline, explicit audience
  requirement, explicit creator call).
- **Discovery candidates**: pending, rejected and duplicate candidates are never visible to creators.
  `app.agents.review decide <id> accept` now calls `promote_candidate`: a candidate about a **registered** brand
  becomes an accepted event (`origin = discovery_candidate`, title/observed fact/signal/validated date copied,
  confirmation only for confirmable types), or accepts the unreviewed Phase 6 event it was linked to. Proposed or
  ambiguous brands are not promoted (a lead needs a registered brand). The agent's `search_events` tool only lists
  events with a representative article.
- **Expiry is computed, never a stored status**: `expires_at` passed → excluded (`expired_deadline`); freshness
  below 5 → `no_longer_actionable`. Also excluded: inactive brand, no evidence, no valid date, intent below the minimum.

### Creator matching profile (private)

- `creator_profiles` gained optional `content_description` (≤ 500) and `keywords` (≤ 20, ≤ 40 chars each);
  `creator_niches` links a creator to **niches they selected** (≤ 10, active only). Onboarding is unchanged;
  nothing is required and nothing is inferred (no Instagram scraping; follower counts stay self-reported).
  `GET|PUT /creators/me/matching-profile` (PUT needs CSRF; unknown niche ids → 422; `extra="forbid"`).
- **Creator embedding** (`creator_embeddings`, pipeline `c1`): text = category labels with their platform
  descriptions (`CATEGORY_DESCRIPTIONS`), selected niche names, keywords, content description. **Not** included:
  name, handle, audience. Stored: creator id, embedding version, model, revision, dimensions, vector, input hash,
  truncated flag, timestamp, **no input text**. Regenerated when the input hash changes (a profile edit) or for a
  new active version. Private: used only by the matching service; never by `/search` or agent tools (a test asserts
  neither module references the table); never logged.
- Audience size is only compared with an **explicit** brand requirement (`events.min_audience_size`, entered from
  the evidence); otherwise it plays no role.

### Event embeddings

`event_embeddings` (pipeline `e1`, input text stored: shared data): brand name, signal type, event title,
description, reviewed observed facts of accepted candidates, up to 3 supporting article titles. No generated text.
Versioned like Phase 8 embeddings; regenerated when the input hash changes; only accepted events are embedded.

**Where vectors come from:** the matching worker runs in the backend image (no torch); creator and event texts are
embedded by the article-processor's new internal `POST /embed-documents` (≤ 16 texts × ≤ 2000 chars, 128 KB body,
cut to the model's token limit, returns model + revision). The worker stores vectors only if model and revision
equal the **active** version; otherwise nothing is stored (`IncompatibleEmbedding`) and semantic relevance is
recorded as missing. Inference runs with no transaction open.

### Scoring (`app/matching/config.py` + `app/matching/scoring.py`, pure functions)

All weights and thresholds are **experimental** and live in one frozen, versioned `ScoringConfig`
(`SCORING_VERSION = "m9.1"`, `fingerprint()` = sha256 of the config, pinned in a test: any change must bump
the version). Weights are validated (≥ 0, sum to 1). Same inputs + config + evaluation time ⇒ same output.

**Intent (0–100, creator-independent, computed once per event per run, persisted in `event_intent_scores` per
scoring version with its evidence summary):** base weight by signal type

| recruitment | invitation | influencer | marketing | launch | seasonal | partnership | expansion | funding | general news |
|---|---|---|---|---|---|---|---|---|---|
| 95 | 90 | 80 | 70 | 60 | 55 | 50 | 45 | 35 | 10 |

plus additive adjustments, clamped to 0–100:

| Adjustment | Points | Basis (documented, no invented credibility scores) |
|---|---|---|
| snippet only (no stored article / fetched page) | −20 | search snippets are leads, not evidence (Phase 7 rule) |
| brand not named in any evidence title | −5 | indirect mention |
| primary source | +5 | the brand's own domain (`canonical_domain`) or a `brand_website` / `press_release` source |
| independent corroboration | +5 **flat** | ≥ 2 distinct publishers **after** collapsing copies (Phase 6 duplicate links + identical content hash = one story); article count never adds more |
| confirmed creator collaboration | +10 | reviewer confirmation from explicit evidence |
| unresolved / contradictory information | −20 | reviewer flag |

**Compatibility (0–100, per creator–event pair, no LLM):** `0.35·category + 0.45·semantic + 0.20·niche_keyword`.
- *Category*: max weight of `CATEGORY_INDUSTRY_MAP[creator category][brand industry]` × 100. The map is central,
  configurable, weighted (e.g. beauty → beauty_personal_care 1.0, fashion_apparel 0.6, health_wellness 0.6;
  gaming → entertainment 0.8, consumer_electronics 0.8) and keyed by the real taxonomy ids (a test checks every
  category id is present).
- *Semantic*: `combined = 0.6·cos(creator, event) + 0.4·cos(creator, brand)` (the event's own content weighs more;
  if one embedding is missing the other is used alone), transformed by the bounded linear map
  `clamp((combined − 0.10) / (0.60 − 0.10)) × 100`. The anchors are experimental; cosine is a similarity, **not a
  probability**. Same embedding version only.
- *Niche/keyword*: `max(niche, keyword)` (never added, so one match is not counted twice). Niche: creator-selected
  niche equal to a curated brand niche 1.0, ancestor/descendant 0.6. Keywords: distinct normalized keywords found as
  whole words/phrases (`normalize_name` boundaries: "serum" ≠ "serums") in the event title, description, reviewed
  facts and evidence titles/excerpts, divided by `min(number of keywords, 3)`.
- *Missing features* do not penalize: weights are renormalized over the available features, and `available` /
  `missing` are recorded. Category **or** semantic must be available, otherwise `insufficient_features`.
  Category relations and semantic relevance stay separate features; similarity never assigns a niche.

**Freshness:** `100 · 2^(−age_days / half_life)`; half-lives: recruitment / invitation / seasonal 7, influencer /
marketing 14, launch / partnership 21, expansion 30, funding 45, general news 10, **default 14**. Reference date:
reviewed `event_date` (an upcoming date → age 0, "upcoming"), else the earliest evidence publication date
(`first_published`: a repeated announcement does not reset it), else `first_seen_at` (`first_observed`). Fallback
dates more than 24 h in the future are invalid and skipped; no valid date → excluded. Dates are never invented.

**Final:** `0.40·intent + 0.45·compatibility + 0.15·freshness`. Eligible only if intent ≥ 30, compatibility ≥ 40,
not expired, actionable, and any explicit audience requirement is met: freshness can never rescue an irrelevant
brand. Tiers: high ≥ 70, medium ≥ 50, else low; an excluded item is always `low`. Labelled everywhere as a
ranking score, **not** a probability of sponsorship, collaboration or revenue. Breakdown (`leads.score_breakdown`):
version, fingerprint, evaluation time, formula, final (score, tier, eligibility, reasons, thresholds),
contributions, intent (base, adjustments, evidence summary), compatibility (features, weights used, available,
missing), freshness (reference date, kind, age, half-life), explanations, evidence refs, retrieval sources.

**Explanations** are template sentences from stored facts and computed features (no LLM, no persuasion), each
tagged `observed_fact`, `inferred_relevance`, `timing` or `caveat`. Unless collaboration was confirmed, every lead
says there is no evidence the brand seeks creator sponsorships. Nothing claims a brand wants a particular creator.

### Pipeline (`app/matching/service.py`)

1. Refresh stale/missing event and creator embeddings of the active version (HTTP, batches of 16).
2. Load accepted events once; compute intent once; persist `event_intent_scores`.
3. Per creator (no Cartesian product), **retrieval**: union of events whose brand industry is mapped from the
   creator's categories (weight ≥ 0.5), events whose brand has a niche in the creator's niche lineage, the 50
   nearest events (creator vs event vector) and the events of the 20 nearest brands (pgvector, active version),
   ranked by number of sources then semantic rank, recency, id, **capped at 100**; plus the events of the creator's
   existing leads (always re-scored so they can expire). Cross-category candidates enter through semantics/niches.
   **Exhaustive mode** scores every eligible event (evaluation only).
4. **Ranking**: full scoring; ties broken by final, intent, compatibility, reference date (newer), event id.
5. **Upsert** in one transaction per creator (`SELECT … FOR UPDATE` on the creator's leads).

### Leads (`leads`, tenant-owned) and feedback

Columns: `id, creator_id, brand_id, event_id, intent_score, compatibility_score, freshness_score, score, tier,
score_breakdown, scoring_version, status, status_changed_at, relevance_feedback, feedback_at, first_matched_at,
last_scored_at, last_notified_at, created_at, updated_at`. `UNIQUE(creator_id, event_id)`; composite FK
`(event_id, brand_id) → events(id, brand_id)` so the brand is always the event's brand; indexes on
`(creator_id, status, score DESC, id)`, `(creator_id, score DESC, id)`, `event_id`, `brand_id`. Evidence is not
copied: leads reference the event, whose articles / candidate evidence are the evidence relations.

| Status | Set by | Matching may change it? |
|---|---|---|
| `active` | matching (new eligible lead), creator (`unsave`, `restore`) | → `expired` (deadline passed / not actionable) or `withdrawn` (otherwise ineligible) |
| `saved` | creator | **never** (scores still update) |
| `dismissed` | creator | **never** (never reactivated) |
| `expired`, `withdrawn` | matching | → `active` when eligible again |

A lead is created only for an eligible opportunity. `first_matched_at` is kept; `last_scored_at`, scores,
breakdown and version update on every run. **`lead_feedback`** is append-only history (`save, unsave, dismiss,
restore, relevant, not_relevant, clear_relevance`), written only when the state changes (no duplicate rows), with
a composite FK `(lead_id, creator_id) → leads(id, creator_id)`. Feedback never changes scores or weights (no
automated training), and a dismissal is not evidence that the brand lacks intent.

### Notification eligibility (nothing is sent)

`app/matching/notifications.py`: notification-eligible ⇔ status active/saved, breakdown eligible, score ≥ 50, and
`last_notified_at` is NULL or ≥ 14 days old (`NotificationConfig`). The cooldown never zeroes the score or hides
the lead. `last_notified_at` is written by **no** code path in this phase (not by matching, scoring, listing or
viewing; tests assert it); only explicitly labelled test fixtures set it. A future delivery phase must set it in
the same transaction as the delivery record.

### API (`app/routers/leads.py`)

| Method & path | Notes |
|---|---|
| `GET /creators/me/leads` | `page` (≥ 1), `page_size` (1–50, default 20), `min_score`, `status` (`open` = active + saved, default; `all`; or one status), `signal_type`, `notification_eligible`, `sort` (`score`, `recent`, `freshness`, `intent`; ties by lead id) |
| `GET /creators/me/leads/{id}` | adds `score_breakdown`, `evidence` (URLs, titles, sources, dates, verified excerpts), `last_notified_at` |
| `POST /creators/me/leads/{id}/feedback` | CSRF; `{"action": …}`; idempotent (`recorded: false` when nothing changed) |
| `GET/PUT /creators/me/matching-profile` | optional matching fields |

Item fields: brand (id, name, website, logo), event (id, title, description, signal type, event date, expiry),
score, tier, scores, freshness reference, eligibility, `sponsorship_confirmed` + note, reasons, status, relevance
feedback, notification eligibility, timestamps, scoring version, `score_note`. Ownership comes **only** from the
authenticated user's profile (no route takes a creator id; a `creator_id` query parameter is ignored); another
creator's lead → 404. No agent traces, admin configuration or embeddings are returned. Rate limit
`LEADS_RATE_LIMIT_MAX` per creator per window (429). Onboarding must be complete (else 404).

### Worker (`app/workers/matching_worker.py`, Compose service `matching-worker`)

Scheduled (one run at start, then every `MATCHING_INTERVAL_SECONDS`, default daily) or `--once`
[`--creator-id <profile>` | `--event-id <event>`]. Each run is a full **reconciliation** (new or edited profiles,
newly accepted/rejected events, expiry, a new scoring version), so incremental updates need no event bus.
`pg_try_advisory_lock(0x5349_4d41_0004)` on a dedicated connection: a second run exits **75** and records nothing;
no lock or transaction is held during inference. One creator failing never stops the run (`partial`, exit 2).
Exit codes 0 completed, 2 partial, 1 failed / not ready, 75 locked. No Celery, Redis or Kafka.

**`matching_runs`**: trigger, scope, scoring version, embedding version, status (`running|completed|partial|failed`),
timestamps, duration, eligible events, creators selected/processed, candidates retrieved, leads created/updated,
excluded, expired, withdrawn, embeddings generated, failures, sanitized `error_summary` (exception class names
only). Logs carry counts and ids only: no descriptions, keywords, vectors or personal data. Inspect a lead with
`python -m app.matching.review lead <id>` (full breakdown and explanations).

### Evaluation (labelled SYNTHETIC set, `tests/matching_eval_data.py`)

13 invented brands, 22 events (incl. an unreviewed candidate, a rejected event, an expired call, a 200-day-old
launch, a story syndicated 5 times, a strong-signal finance brand), 6 creators (Beauty, Tech, Fitness, Gaming,
Lifestyle, and a categories-only Beauty profile), hand-assigned graded labels. Baseline: **category-only** (eligible
events with a mapped industry, by mapping weight then recency). Bounded retrieval limit 8 (to make recall
measurable). Synthetic and tiny: **indicative only**, not real-world quality, and nothing here predicts conversion.

| Run (2026-12-17) | P@3 | P@5 | MRR | NDCG@5 | Retrieval recall | Job time |
|---|---|---|---|---|---|---|
| Category-only baseline | 0.889 | 0.767 | 1.000 | 0.865 / 0.854 | — | — |
| Matcher, hashing test embedder (CI) | 0.889 | 0.667 | 1.000 | 0.911 | 0.926 | 0.10 s |
| Matcher, multilingual MiniLM-L12 (v2) | 0.889 | 0.800 | 0.889 | 0.870 | 0.889 | 0.36 s |

(The baseline is model-independent; its NDCG differs slightly between the two runs because events with the same
mapping weight and the same date are tie-broken by their randomly generated ids.) Reading:
the matcher ranks the relevant creator call first for Beauty, Tech, Fitness and Gaming, never recommends the
unreviewed/rejected/expired/stale events, keeps the finance recruitment (intent 100) away from Beauty creators, and
counts the 5 syndicated copies as one publisher. P@5 can fall below the baseline because thresholds return
fewer than 5 leads for some creators. With the real model, MRR is lower than the baseline: for the Lifestyle creator
the top result is the Glowleaf skincare recruitment (lifestyle → beauty map weight 0.5, intent 100), which the
labels mark as not relevant. These numbers come from 6 creators; they do not support statistical claims.

### Verification (2026-12-17)

**Real data (dev DB):** migration `0008` applied to the populated DB (round trip downgrade/upgrade clean,
`alembic check` clean). The real data has **no reviewed events and no discovery candidates** (115 articles, none
linked to a registered brand), so **0 eligible events and 0 leads**: no opportunity was fabricated. The worker
embedded the 12 onboarded (test-account) creator profiles through `/embed-documents` with the active multilingual
version (12 unit-length vectors, pipeline `c1`); a second `--once` generated 0 embeddings and created nothing.

**Worked example (SYNTHETIC, `_test` DB, real multilingual model,
`RUN_MODEL_TESTS=1 pytest -s tests/test_matching_worked_example.py` in the article-processor):** Beauty creator
(keywords sunscreen/serum, niche Skincare) top 3:

| Event (synthetic) | Intent | Compat. | Fresh. | Final | Tier |
|---|---|---|---|---|---|
| Glowleaf Organics invites skincare creators for serum campaign (confirmed, deadline in 10 d) | 100 | 92.0 | 82.0 | 93.70 | high |
| Glowleaf Organics launches vitamin C sunscreen | 60 | 83.7 | 84.8 | 74.39 | high |
| Lumina Haircare festive haircare offers | 55 | 69.3 | 74.3 | 64.32 | medium |

The finance brand's recruitment (intent 100, freshness 100) got compatibility 19.9 → excluded
(`below_min_compatibility`, tier low). The unreviewed candidate produced no event and no lead. After a labelled
fixture set `last_notified_at` on the top lead and a rerun 1 h later: score 93.70 → 93.66 (freshness only), still
`active` and listed, `notification_eligible: false`. Reruns: 0 created, 3 updated, 3 rows for 3 distinct pairs.
Creator B reading creator A's lead → 404.

### Tests

`test_matching_scoring.py` (config pin and validation, signal weights, adjustments, syndication, corroboration,
clamping, half-lives, date fallbacks, future/invalid dates, expiry vs freshness, cosine transform, category map,
missing features, niche hierarchy, keyword boundaries and double counting, formula, thresholds, tiers, audience
requirement, determinism, tie-break, explanations), `test_matching_pipeline.py` (eligibility, candidate promotion,
snippet-only evidence, review functions, embeddings versioning/staleness/incompatible model/no embedder, privacy of
creator embeddings, bounded vs exhaustive retrieval, cross-category, deterministic order, intent persistence,
idempotency, preserved saved/dismissed/feedback/notification, cooldown, expiry and reactivation, withdrawal,
profile changes, creator selection, run history, partial failure and recovery, event-scoped runs, worker lock and
CLI), `test_leads_api.py` (auth, onboarding, fields, cross-tenant 404, ignored client creator id, detail and
evidence, pagination and filters, viewing never notifies, notification filter, feedback history and idempotency,
CSRF, reruns keep feedback, matching profile validation, rate limit, search exposes no creator data),
`test_matching_eval.py`, `test_matching_worked_example.py`, plus the `/embed-documents` endpoint in
`test_embeddings.py`. Opt-in real model: `test_matching_eval_models.py` and the worked example with
`RUN_MODEL_TESTS=1`. All fixtures are synthetic (`fixtures.example.com`, invented brands) and live in `_test`.


## Phase 10: creator research workspace, public brand contacts and a manual CRM

Lets creators explore their recommendations, inspect evidence and score explanations, view **public business
contacts** of the brand, and keep a **manual pipeline** with private notes. **Not** in this phase: automated contact
discovery or enrichment, email/Instagram/WhatsApp sending, outreach, negotiation, contracts, payments, autonomous
CRM updates, Kanban boards.

### Separate concepts (never derived from one another)

| Concept | Owner / table | Changed by |
|---|---|---|
| Recommendation state | `leads.status` (active, saved, dismissed, expired, withdrawn) | matching worker + creator feedback |
| Eligibility | `leads.score_breakdown.final.eligible` | matching worker |
| **CRM stage** | `creator_brand_relationships.crm_stage` | **the creator only** (`PATCH …/status`) |
| Creator feedback | `leads.relevance_feedback`, `lead_feedback` | creator |
| Notification eligibility | computed (`app/matching/notifications.py`) | nobody sends anything |

`opportunity_kind` (computed by the backend, `app/matching/presentation.py`): `explicit_collaboration` (a reviewer
confirmed creator collaboration), `potential` (a marketing signal: launch, campaign, seasonal, partnership,
recruitment/invitation not yet confirmed; collaboration is inferred), `brand_intelligence` (funding, expansion,
general news: context only).

### Schema (migration `0009`, additive)

**`brand_contacts`** (shared platform data: no creator columns). `id, brand_id → brands (CASCADE), contact_type,
contact_value` (as published), `normalized_value` (duplicate detection), `department, contact_name, job_title,
description, source_url, source_kind, discovery_method (manual|seed), verification_status
(unverified|source_verified|stale|invalid), last_verified_at, is_active (default true), admin_notes` (internal, never
returned to creators), timestamps. **`UNIQUE(brand_id, contact_type, normalized_value)`**: the same address may
belong to several brands (agencies, parent companies). CHECKs: vocabularies; `source_verified` ⇒ `source_url` and
`last_verified_at`; lengths.

| `contact_type` | | `department` (suitability tier) |
|---|---|---|
| `email` | syntax-validated (`email-validator`, no DNS, no SMTP), personal webmail domains refused | `influencer_partnerships` (1) |
| `contact_form` | official contact form URL | `brand_partnerships` (2) |
| `partnership_page` | official collaboration page (tier ≤ 3 even when its department is unknown) | `marketing` (4), `public_relations` (5) |
| `instagram` | `instagram.com/<handle>` only | `business_development` (6), `general_inquiries` (7) |
| `linkedin` | `linkedin.com/company|school|showcase|in/<slug>` only | `customer_support` (8), `unknown` (9) |
| `other_url` | any other public business page (http/https, public host, no credentials) | |

Vocabularies live in `app/contacts/config.py` (single source; extend there **and** in the model CHECK lists via a
migration). Normalization (`app/contacts/service.py`): email lowercased whole (display value kept as entered);
URLs via the registry `normalize_url` + `source_identity_url`; Instagram/LinkedIn reduced to the profile identity.

**`creator_brand_relationships`** (tenant-owned): `id, creator_id → creator_profiles (CASCADE), brand_id,
crm_stage (default new), first_contacted_at, last_contacted_at, contact_source ('creator_reported')`, timestamps;
`UNIQUE(creator_id, brand_id)`. Created **lazily and idempotently** (`INSERT … ON CONFLICT DO NOTHING`, then
`SELECT … FOR UPDATE`) on the first stage change or note. A lead without a row shows `new`. All leads of the creator
for that brand share it (leads join on `(creator_id, brand_id)`).

**`crm_status_history`** (append-only): `relationship_id, creator_id` (composite FK to the relationship, so the
owner always matches), `lead_id` (the lead the change was made from; SET NULL), `previous_stage, new_stage`
(CHECK `previous IS DISTINCT FROM new`: no no-op rows), `actor ('creator')`, `change_source ('manual')`, `reason`
(≤ 500), `created_at` (taken **after** the row lock, so the history order is the commit order).

**`creator_brand_notes`**: `relationship_id, creator_id` (composite FK), optional `lead_id`, `content` (1–5000
chars, no control characters except newline/tab), timestamps. Stored verbatim and rendered as **text** (React
escaping, `white-space: pre-wrap`); never HTML.

### Contact provenance and verification

- `source_verified` = the contact was **observed at `source_url` on `last_verified_at`**. It does **not** mean the
  address delivers mail, that a person works there, has authority, is interested, or agrees to be contacted.
- A named person or job title requires a `source_url` (no inferred roles). No address is ever generated from
  patterns or employee names.
- **Freshness policy:** a `source_verified` contact older than `CONTACT_FRESHNESS_DAYS` (90) is **shown as stale**
  (`effective_status`) and flagged `needs_reverification`; nothing is deleted or rewritten. Re-verifying
  (`PATCH {"verification_status": "source_verified"}`) sets `last_verified_at = now`; marking `stale`/`invalid` keeps
  the previous date.
- **One write path:** `create_contact` / `update_contact` validate everything (types, normalization, provenance,
  dates, duplicates with the unique constraint as backstop). The admin API and the seed use them; future crawlers,
  agents and enrichment providers must too, each with its own `discovery_method` value (added by migration).

**Suitability ranking** (`rank_contacts`, deterministic, `SuitabilityPolicy` in `config.py`): tier by department
(partnership pages lifted to tier 3), then verification (verified > unverified > stale), then most recently verified,
then id. Inactive and `invalid` contacts are excluded. Every item gets a label and an explanation; support and
general channels say they are not meant for partnership requests (and when nothing better exists). It is an ordering
by documented purpose, **not** a probability of a reply.

### Seeded real contacts (verified manually on 2026-12-18; the application fetched nothing)

| Brand | Contact | Type / department | Source |
|---|---|---|---|
| Mamaearth | `support@mamaearth.in` | email / customer_support | `https://mamaearth.in/` (schema.org `contactPoint`, `contactType: customer service`) |
| Mamaearth | `https://support.mamaearth.in/support/home` | other_url / customer_support | the website's "Contact" link |
| Mamaearth | `instagram.com/mamaearth.in`, `linkedin.com/company/mama-earth-in` | instagram, linkedin / unknown | footer links on `https://mamaearth.in/` |
| boAt | `https://support.boat-lifestyle.com/` | other_url / customer_support | linked from `https://www.boat-lifestyle.com/` |
| boAt | `instagram.com/boat.nirvana`, `linkedin.com/company/boat-lifestyle` | instagram, linkedin / unknown | footer links on `https://www.boat-lifestyle.com/` |
| Zivame | **none** | | `zivame.com` answered 403 (bot protection): nothing could be verified |

No partnership or marketing contact was published on the pages checked, so none is stored. An address found only
in a script configuration variable on boAt's site was **not** used. Seed contacts are `discovery_method='seed'`,
`source_verified` with the fixed verification date (they turn stale after 90 days unless re-verified). The seed
never modifies existing rows (admin edits survive) and creates no duplicates (second run: `unchanged=7`).

### CRM stages and transitions (`app/crm.py`)

| Stage | Meaning | Allowed next stages |
|---|---|---|
| `new` | no action recorded (also shown without a relationship row) | researching, contacted, interested, not_interested, closed |
| `researching` | the creator is researching the brand | new, contacted, interested, not_interested, closed |
| `contacted` | the creator reports reaching out (sets `first/last_contacted_at`, `creator_reported`) | researching, awaiting_reply, interested, not_interested, closed |
| `awaiting_reply` | waiting for an answer (**requires a recorded contact**) | contacted, interested, not_interested, closed |
| `interested` | the creator reports the brand expressed interest (**only by explicit creator update**) | contacted, awaiting_reply, not_interested, closed |
| `not_interested` | the brand declined / the creator decided against it | researching, contacted, interested, closed |
| `closed` | closed for now | researching, contacted, interested (reopen) |

Permissive by design (manual corrections and reopening). Same stage → `changed: false`, no history row. `contacted`
accepts an optional `contacted_at` (timezone required, last 365 days, not future); first/last contact keep min/max.
Invalid transitions → **409** with the allowed list. **Never automatic:** the matching worker, scoring, expiry,
contact copying/opening, notes and feedback do not touch stages (tests assert the matching code does not reference
the CRM tables; an expired event leaves the relationship untouched). Stage changes never modify lead scores,
status, feedback or `last_notified_at`.

### API

| Method & path | Notes |
|---|---|
| `GET /creators/me/leads` | new: `crm_stage` filter (`new` includes leads without a relationship); items add `opportunity_kind`, `crm` |
| `GET /creators/me/leads/{id}` | adds brand overview (description, industries, business models, niches), event status / date source / first seen / first published / confirmation / caveats, evidence `summary`, `retrieved_at`, `supports_claim`, `representative`, and `crm.related_leads` |
| `PATCH /creators/me/leads/{id}/status` | CSRF; `{stage, reason?, contacted_at?}` → `{crm, changed, history_entry, shared_with_leads}` |
| `GET /creators/me/leads/{id}/status-history` | newest first (≤ 50) |
| `GET/POST /creators/me/leads/{id}/notes`, `PATCH/DELETE …/notes/{note_id}` | CSRF on writes; notes are brand-wide (shared by the brand's leads) |
| `GET /brands/{id}/contacts` | creator: only brands that appear in **their own leads** (else 404, same as unknown), active non-invalid contacts, ranked, `limit` ≤ 20, `CONTACTS_RATE_LIMIT_MAX`/window (429); no internal fields (`admin_notes`, normalization, discovery method) and no CRM data. Admin: all fields, `include_inactive` |
| `POST /brands/{id}/contacts`, `PATCH /brands/{id}/contacts/{cid}` | admin key only (backend port; the web proxy refuses the header); 409 duplicate, 422 validation |

Ownership always comes from the authenticated user's profile (`_owned_lead`); another creator's lead → 404; extra
body fields (e.g. `creator_id`) → 422. Stage changes run in one transaction with a row lock on the relationship.

### Frontend

- `/dashboard` (now `.dash-page`, wider layout): **Opportunities** section (`app/dashboard/opportunities.tsx`) with
  status / signal / CRM stage filters, sort by score or recency, pagination (10 per page), loading / empty / error
  states, cards (logo or initial, brand, title, kind badge with colour **and** text, signal, known vs fallback date,
  CRM stage, description, one reason, confirmation note, score "84.1 ranking score" + tier, Save/Dismiss/Restore,
  View details).
- `/dashboard/opportunities/[leadId]` (`lead-detail.tsx`, `crm.tsx`, `contacts.tsx`): opportunity overview, why this
  matches (backend scores only, never recalculated, never a percentage), evidence (only `http(s)` links,
  `target="_blank" rel="noopener noreferrer"`), pipeline (stage select, reason, first/last contacted, recent history,
  notes CRUD with confirm on delete), brand overview, contacts (copy email / open page with explanations,
  verification and source link; honest empty state; no "AI discovery" button).
- Types in `lib/leads.ts` mirror the backend responses; helpers are unit-tested (`tests/unit/leads.test.ts`).
  No new UI framework; styles in `globals.css` (focus outlines, responsive grid at ≤ 820 px, dark-mode colours).

### Privacy of notes and CRM data

Notes and CRM rows are tenant-owned and returned only through the `/creators/me/...` routes. They are never part of
brand data, embeddings (`app/embeddings`, `app/matching/inputs.py`), search, agent tools or any LLM call (tests
assert those modules do not reference the tables). Logs carry no note content.

### Tests

`tests/test_contacts.py` (normalization, invalid values, per-brand uniqueness and DB backstop, provenance rules,
staleness, full ranking order and exclusions, support-only explanation, update history, admin API incl. 409/422/404,
creator listing (ranked, no internal fields, bounds, anti-harvesting 404, inactive filter, 401), rate limit, seed
idempotency with real-only data), `tests/test_crm.py` (default `new`, lazy creation, shared stage across a brand's
leads, history, no-op changes, CRM filter, transition rules and reopen, CSRF/auth, cross-tenant 404s, notes CRUD and
validation, HTML stored verbatim, scores/feedback/notification untouched, matching reruns + expiry keep CRM,
concurrent updates → one relationship and a consistent history chain, DB refuses no-op history rows, detail fields).
Browser: `frontend/e2e/research.spec.ts` against the `e2e` profile (below).

### Browser e2e with SYNTHETIC data (`docker compose --profile e2e`)

`e2e-backend` (port 8100) and `e2e-frontend` (port 3100) use their own database `<POSTGRES_DB>_e2e_test`
(created by `python -m tests.e2e_fixtures create-db` before migrations). `python -m tests.e2e_fixtures load`
(refuses any database not ending in `_test`) resets it, runs the registry seed, creates invented brands
(Glowleaf Organics, Lumina Haircare, Voltix Audio on `*.example.com`), four accepted events, three **SYNTHETIC**
Glowleaf contacts (one stale support address) and two creators whose password comes from `E2E_PASSWORD`, then runs
matching (hashing test embedder). Creator A gets two Glowleaf leads and one Lumina lead; creator B one Voltix lead.

### Verification (2026-12-18)

- Migration `0009` on the populated dev DB: upgrade → downgrade → upgrade clean, `alembic check` clean.
- Backend suite **703 passed, 5 skipped** (48 new). Frontend typecheck, lint, Vitest (41) and build pass.
- Seed: first run `brand_contacts: created=7`, second `unchanged=7`.
- `scripts/verify-stack.sh`, `scripts/e2e_registry.py` (incl. 3 new contact checks), `scripts/e2e_auth.py` pass.
- Playwright: onboarding spec (3) and research spec (3) pass. The research spec covers login → dashboard (3 cards,
  explicit vs potential badges, no `%`) → detail → description and known event date → evidence links (`rel`,
  `target`) → breakdown wording → 3 ranked contacts (stale support last) → copy email (clipboard checked) and open-page
  link, stage still New → Researching → Contacted with history → note (HTML shown as text) → reload persists → the
  other Glowleaf lead shows Contacted and the same note → Lumina's empty contacts state → matching rerun keeps stage
  and note → creator B sees "Opportunity not found" for A's lead and only their own Voltix lead at New.
- Real dev DB: matching worker `--once` completed (0 eligible events, 0 leads; 16 creators processed); no CRM rows
  exist and none were created. Real contacts are only the 7 seeded ones above; all synthetic contacts live in
  `_test` / `_e2e_test` databases.


## Service communication

```
Browser ──► frontend:3000  (Next.js)
              │  rewrite /api/:path*  →  ${BACKEND_URL}/:path*
              ▼
            backend:8000   (FastAPI)  ── DATABASE_URL ──►  postgres:5432 (PostgreSQL 17 + pgvector)
                                                                 ▲
            rss-worker     (python -m app.workers.rss_worker) ───┤   ──► public RSS feeds (HTTPS, SSRF-pinned)
            article-processor (python -m app.workers.article_processor) ─┤  local models (model-cache volume)
            discovery-agent (manual, profile agent) ─────────────────────┤  ──► ollama:11434 (profile llm, internal only)
            matching-worker (python -m app.workers.matching_worker) ─────┘  ──► article-processor:8001/embed-documents
```

- Containers talk over the default Compose network using **service names** (`backend`, `postgres`).
- The browser only ever calls same-origin `/api/...`; it never needs the backend's address.
- Host access: `127.0.0.1:3000`, `127.0.0.1:8000`, `127.0.0.1:${POSTGRES_HOST_PORT}`.

## Environment variables

Copy `.env.example` → `.env` (git-ignored). Compose refuses to start if the DB variables are missing.

| Variable | Used by | Default / example | Notes |
|----------|---------|-------------------|-------|
| `POSTGRES_USER` | postgres, backend | `sponsorship` | Required. |
| `POSTGRES_PASSWORD` | postgres, backend | placeholder | Required. Dev-only value; never commit a real one. |
| `POSTGRES_DB` | postgres, backend | `sponsorship_intel` | Required. |
| `POSTGRES_HOST_PORT` | compose | `5432` | Change if a local Postgres already uses 5432. |
| `BACKEND_HOST_PORT` | compose, verify script | `8000` | |
| `FRONTEND_HOST_PORT` | compose, verify script | `3000` | |
| `BACKEND_URL` | frontend (server side) | `http://localhost:8000`; Compose sets `http://backend:8000` | Read by `next.config.ts`. `next dev` reads it at start; `next build` bakes it into the build output, so set it at build time for production images. |
| `DATABASE_URL` | backend, Alembic | built by Compose | `postgresql://USER:PASS@postgres:5432/DB` (driver switched to Psycopg 3 automatically). |
| `TEST_DATABASE_URL` | pytest | Compose: `…/${POSTGRES_DB}_test` | Isolated DB. Must end in `_test` or the suite refuses to run. Created and migrated by `tests/conftest.py`. |
| `ENVIRONMENT` | backend | `development` | `production` refuses `AUTH_COOKIE_SECURE=false` and empty `TRUSTED_ORIGINS`. |
| `JWT_SECRET` | backend | **none, required** | ≥ 32 chars, placeholder values rejected. Generate with `python3 -c "import secrets; print(secrets.token_urlsafe(64))"`. |
| `JWT_EXPIRE_MINUTES` | backend | `1440` (24 h) | Also the cookie `Max-Age`. |
| `JWT_ISSUER` / `JWT_AUDIENCE` | backend | `sponsorship-intel` / `sponsorship-intel-web` | Verified on every request. |
| `AUTH_COOKIE_SECURE` | backend | `true` (code default); `.env.example`: `false` | `false` is only for local http://localhost development. |
| `TRUSTED_ORIGINS` | backend | `http://localhost:3000,http://127.0.0.1:3000` | Comma-separated browser origins allowed for state-changing requests. Required by Compose. |
| `AUTH_RATE_LIMIT_MAX` / `AUTH_RATE_LIMIT_WINDOW_SECONDS` | backend | `10` / `60` | `0` disables. |
| `TRUST_PROXY_HEADERS` | backend | `false` | Only enable behind a proxy that sets `X-Forwarded-For` itself (not the Next.js dev proxy). |
| `ADMIN_API_KEY` | backend only | empty (admin API disabled → 503) | **Temporary** shared key for `X-Admin-API-Key`. ≥ 32 random chars; generate with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`. Never give it to the frontend. |
| `RSS_CRAWL_INTERVAL_SECONDS` | rss-worker | `1800` | Scheduled cycle interval (60 – 86400). |
| `RSS_MIN_SOURCE_INTERVAL_SECONDS` | rss-worker | `900` | Minimum time between fetches of one source; × 2^failures, max 6 h. |
| `RSS_PER_HOST_DELAY_SECONDS` | rss-worker | `5` | Politeness delay per host. |
| `RSS_CONNECT_TIMEOUT_SECONDS` / `RSS_REQUEST_TIMEOUT_SECONDS` | rss-worker | `10` / `20` | Connect / read-write timeouts. |
| `RSS_MAX_RETRIES` / `RSS_RETRY_BACKOFF_SECONDS` | rss-worker | `3` / `2` | Transient failures only. |
| `RSS_MAX_RETRY_AFTER_SECONDS` | rss-worker | `300` | Longer `Retry-After` → fail now, retry in a later cycle. |
| `RSS_MAX_RESPONSE_BYTES` | rss-worker | `5000000` | Decompressed body limit. |
| `RSS_MAX_REDIRECTS` / `RSS_MAX_ENTRIES_PER_FEED` | rss-worker | `5` / `500` | |
| `RSS_RESPECT_ROBOTS_TXT` | rss-worker | `true` | |
| `RSS_USER_AGENT` | rss-worker | `SponsorshipIntelRSS/0.5 (+feed reader; …)` | Quote it in `.env`. Add a contact URL/email for production. |
| `RSS_STARTUP_TIMEOUT_SECONDS` | rss-worker | `300` | Max wait for DB + migrations at start. |
| *(no `EMBEDDING_MODEL` since Phase 8)* | article-processor | — | The model is the active row of `embedding_versions` (`python -m app.embeddings`). |
| `EMBEDDING_BATCH_SIZE` / `EMBEDDING_DEVICE` | article-processor | `32` / `cpu` | |
| `SPACY_MODEL` | article-processor | `en_core_web_sm` | Installed as a pinned wheel in the `processor` image. |
| `HF_HUB_OFFLINE` | article-processor | `0` | `1` forbids any Hugging Face Hub access once weights are cached. |
| `PROCESSING_BATCH_SIZE` / `PROCESSING_INTERVAL_SECONDS` | article-processor | `32` / `300` | |
| `PROCESSING_MAX_ATTEMPTS` / `PROCESSING_RETRY_BACKOFF_SECONDS` | article-processor | `3` / `300` | Backoff × 2^(attempts−1); retried in a later cycle. |
| `PROCESSING_STALE_AFTER_SECONDS` | article-processor | `1800` | Claims older than this are treated as interrupted. |
| `DUPLICATE_WINDOW_HOURS` / `DUPLICATE_MIN_TITLE_WORDS` / `EVENT_WINDOW_HOURS` | article-processor | `72` / `4` / `72` | Experimental. |
| `DUPLICATE_SIMILARITY_THRESHOLD` / `EVENT_SIMILARITY_THRESHOLD` | article-processor | unset | Emergency overrides only: thresholds are stored per embedding version. |
| `QUERY_EMBEDDING_PORT` / `QUERY_EMBEDDING_CONCURRENCY` | article-processor | `8001` / `2` | Internal query-embedding endpoint (no published port); `0` disables. |
| `REFRESH_ENTITY_EMBEDDINGS` | article-processor | `true` | Refresh stale/missing brand and niche embeddings each cycle. |
| `QUERY_EMBEDDING_URL` | backend, discovery-agent | `http://article-processor:8001` | Empty = keyword search only. |
| `QUERY_EMBEDDING_TIMEOUT_SECONDS` / `QUERY_EMBEDDING_CONCURRENCY` | backend | `3` / `4` | Per API process. |
| `SEARCH_RATE_LIMIT_MAX` / `SEARCH_RATE_LIMIT_WINDOW_SECONDS` | backend | `60` / `60` | Per user (or the admin key); `0` disables. |
| `SEARCH_CANDIDATE_POOL` / `SEARCH_RRF_K` / `SEARCH_HNSW_EF_SEARCH` / `SEARCH_STATEMENT_TIMEOUT_MS` | backend | `50` / `60` / `64` / `5000` | Hybrid pools, RRF constant, HNSW search breadth, query timeout. |
| `MATCHING_INTERVAL_SECONDS` | matching-worker | `86400` | Scheduled reconciliation interval (60 – 604800). |
| `MATCHING_EMBEDDING_TIMEOUT_SECONDS` | matching-worker | `60` | `/embed-documents` timeout; `QUERY_EMBEDDING_URL` empty = no creator/event embeddings (semantic recorded as missing). |
| `LEADS_RATE_LIMIT_MAX` / `LEADS_RATE_LIMIT_WINDOW_SECONDS` | backend | `120` / `60` | Lead reads + feedback per creator; `0` disables. |
| `CONTACTS_RATE_LIMIT_MAX` / `CONTACTS_RATE_LIMIT_WINDOW_SECONDS` | backend | `30` / `60` | Brand-contact reads per creator; `0` disables. |
| `CONTACT_FRESHNESS_DAYS` | backend | `90` | `source_verified` contacts older than this are shown as stale (not deleted). |
| `E2E_BACKEND_HOST_PORT` / `E2E_FRONTEND_HOST_PORT` | compose (profile `e2e`) | `8100` / `3100` | Synthetic research e2e stack (`<POSTGRES_DB>_e2e_test`). |
| `LLM_PROVIDER` | discovery-agent | `ollama` | `ollama` or `mock` (fixed smoke-test policy). No paid/cloud LLM APIs. |
| `OLLAMA_BASE_URL` / `OLLAMA_MODEL` / `OLLAMA_NUM_CTX` | discovery-agent | `http://ollama:11434` / `qwen3:1.7b` / `8192` | Operator configuration, never model input. |
| `LLM_TIMEOUT_SECONDS` | discovery-agent | `120` | Per model call (also capped by the remaining run time). |
| `SEARCH_PROVIDER` / `SEARXNG_BASE_URL` | discovery-agent | `disabled` / empty | `searxng` only against an instance you operate or may use (JSON enabled). |
| `AGENT_MAX_ITERATIONS` / `AGENT_MAX_TOOL_CALLS` | discovery-agent | `12` / `20` | Enforced in code. |
| `AGENT_MAX_SEARCH_CALLS` / `AGENT_MAX_RSS_CALLS` / `AGENT_MAX_WEBPAGE_FETCHES` | discovery-agent | `3` / `5` / `5` | Failed calls count. |
| `AGENT_MAX_RUNTIME_SECONDS` | discovery-agent | `300` | |
| `AGENT_MAX_INPUT_TOKENS` / `AGENT_MAX_OUTPUT_TOKENS` | discovery-agent | `60000` / `4000` | Per run, conservative estimate. |
| `AGENT_MAX_TOOL_RESULT_CHARS` | discovery-agent | `4000` | Size of each tool result sent to the model. |
| `AGENT_DEMAND_MIN_COUNT` | discovery-agent | `3` | Smaller category counts are shown as `<3`. |
| `AGENT_RESPECT_ROBOTS_TXT` | discovery-agent | `true` | For `fetch_webpage`. |
| `LOG_LEVEL` | rss-worker, article-processor | `INFO` | `DEBUG` also logs each invalid entry's reason. |
| `RUN_MIGRATIONS` | backend entrypoint | `true` | Set `false` to skip `alembic upgrade head` at start. |

Init scripts in `db/init/` run **only on an empty data volume**. Changing DB credentials after first start requires `docker compose down -v` (destroys local data).

## Directory structure

```
sponsorship-intel/
├── .github/workflows/ci.yml   # CI: backend tests, frontend checks, compose stack health
├── backend/
│   ├── app/
│   │   ├── main.py            # FastAPI app, routers, error handlers, GET /health
│   │   ├── config.py          # pydantic-settings Settings (env only)
│   │   ├── db.py              # engine, session factory, get_db dependency
│   │   ├── models.py          # User, CreatorProfile, Note (tenant-owned); Brand, BrandAlias,
│   │   │                      #   BrandTaxonomyTerm, Source + link tables (shared registry)
│   │   ├── normalization.py   # name / URL / domain / country / language normalization (registry)
│   │   ├── registry_schemas.py# registry request/response models, pagination
│   │   ├── registry_service.py# registry write logic + duplicate policy (API and seed)
│   │   ├── admin.py           # TEMPORARY X-Admin-API-Key guard, registry viewer dependency
│   │   ├── seed.py / seed_data.py # idempotent registry seed (python -m app.seed)
│   │   ├── crawler/           # RSS pipeline: config, netsafe, fetch, robots, parse, normalize, store, service
│   │   ├── processing/        # article processing: config, embeddings, entities, duplicates, events, service
│   │   ├── niches.py          # niche taxonomy rules (slugs, cycles, curated brand links)
│   │   ├── embeddings/        # versions, inputs, jobs (backfill/coverage/activate/purge), CLI, query server/client
│   │   ├── search/            # SearchService (keyword, semantic, hybrid RRF), text-search expressions
│   │   ├── contacts/          # Phase 10: contact vocabularies + suitability policy (config), validation/ranking (service)
│   │   ├── crm.py             # Phase 10: CRM stages, transitions, history, notes helpers
│   │   ├── matching/          # Phase 9: config (versioned weights), scoring (pure), facts, inputs, embeddings,
│   │   │                      #   service (retrieval, ranking, upserts, runs), notifications, review (CLI), settings
│   │   ├── agents/            # discovery agent: config, llm/, search/, schemas, tools, ledger, validation,
│   │   │                      #   untrusted, web, orchestrator, discovery_agent (CLI), inspect, review (CLI)
│   │   ├── workers/rss_worker.py # crawler worker (scheduled / --once / --force)
│   │   ├── workers/article_processor.py # processing worker (scheduled / --once / --retry-failed / --reprocess-stale)
│   │   ├── workers/matching_worker.py # matching worker (scheduled daily / --once [--creator-id | --event-id])
│   │   ├── taxonomy.py        # creator category ids + labels (single source of truth)
│   │   ├── legal.py           # CURRENT_TERMS_VERSION, placeholder flag, legal page paths
│   │   ├── profiles.py        # profile lookup / response helpers, onboarding_completed
│   │   ├── schemas.py         # request/response models (no hashes, no owner ids)
│   │   ├── security.py        # Argon2id hashing, JWT create/verify, CSRF digests
│   │   ├── deps.py            # get_current_user, verify_trusted_origin, require_csrf
│   │   ├── rate_limit.py      # in-memory sliding-window limiter
│   │   └── routers/           # auth.py, users.py (me + profile), notes.py, meta.py (taxonomy, legal),
│   │                          #   brands.py (+ /brand-taxonomy), sources.py (admin), registry_common.py
│   ├── alembic/ + alembic.ini # migrations (URL from DATABASE_URL)
│   ├── docker-entrypoint.sh   # alembic upgrade head, then exec uvicorn
│   ├── alembic/versions/      # 0001 users+notes, 0002 creator_profiles + terms, 0003 brand/source registry,
│   │                          #   0004 articles + source_crawl_state + crawl_runs,
│   │                          #   0005 processing state, embeddings, duplicate links, entities, article_brands, events
│   │                          #   0006 agent runs/candidates, 0007 niches, embedding versions, brand/niche embeddings, HNSW
│   │                          #   0008 event review fields, creator matching profile, creator/event embeddings,
│   │                          #   event_intent_scores, leads, lead_feedback, matching_runs
│   │                          #   0009 brand_contacts, creator_brand_relationships, crm_status_history,
│   │                          #   creator_brand_notes
│   ├── tests/                 # conftest (isolated _test DB), test_health, test_auth, test_notes, test_profile,
│   │                          #   test_registry_{normalization,schema,brands,sources,seed},
│   │                          #   test_crawler_{normalize,fetch,netsafe,service}, test_rss_worker,
│   │                          #   crawler_helpers.py (feed fixtures, fake DNS, mock HTTP),
│   │                          #   test_processing_{units,pipeline,models}, test_article_processor_worker,
│   │                          #   processing_helpers.py (hashing embedder, blank spaCy NER, synthetic fixtures)
│   ├── Dockerfile             # base / dev / processor (CPU torch + models) / runtime targets
│   ├── requirements.txt       # runtime deps (pinned)
│   ├── requirements-dev.txt   # + pytest, httpx2, spaCy (blank pipeline for tests)
│   ├── requirements-processing.txt # processor image: sentence-transformers, transformers, en_core_web_sm wheel
│   └── pytest.ini
├── db/init/01-extensions.sql  # CREATE EXTENSION vector
├── frontend/
│   ├── app/                   # App Router: /, /signup, /login, /onboarding, /dashboard, /legal/{terms,privacy}
│   ├── components/            # Instagram "coming soon" placeholder, legal version label
│   ├── lib/api.ts             # same-origin fetch helper (X-CSRF-Token, 422 field errors), types, homeFor()
│   ├── lib/use-session.ts     # auth + onboarding-status gate for private pages
│   ├── lib/profile-validation.ts # client mirror of profile validation
│   ├── proxy.ts               # Next 16 "proxy" (ex-middleware): cookie-less /dashboard, /onboarding -> /login;
│   │                          #   refuses /api/* requests carrying X-Admin-API-Key
│   ├── tests/unit/            # Vitest unit tests (npm test)
│   ├── e2e/                   # Playwright browser tests (npm run test:e2e; needs the stack running)
│   ├── vitest.config.ts / playwright.config.ts
│   ├── next.config.ts         # rewrites using BACKEND_URL
│   ├── package.json / package-lock.json
│   └── Dockerfile             # deps / dev targets
├── scripts/verify-stack.sh    # bounded readiness + smoke checks (local and CI)
├── scripts/e2e_auth.py        # end-to-end auth/CSRF/tenancy/profile checks through the Next.js proxy
├── scripts/e2e_registry.py    # end-to-end registry checks (admin direct to backend, creator via proxy)
├── docker-compose.yml           # services; runs source baked into images
├── docker-compose.override.yml  # local dev only: source bind mounts for hot reload
├── .env.example
├── CLAUDE.md
└── README.md
```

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

# Database shell
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

## Authentication and authorization flow

```
Browser                       Next.js :3000                    FastAPI :8000                 Postgres
  │ POST /api/auth/signup ──────► rewrite ──────────────────────► validate, Argon2id hash ─────► INSERT users (UNIQUE email)
  │ ◄──────────────────────────── 201 {id,email} | 409 | 422
  │ POST /api/auth/login ───────► rewrite ──────────────────────► verify hash, issue JWT
  │ ◄── Set-Cookie: si_access (HttpOnly) + si_csrf (readable) ─── 200 {id,email}
  │ GET /api/users/me  (cookie) ► rewrite ──────────────────────► get_current_user ───────────► SELECT user by JWT sub
  │ POST /api/notes  (cookie + X-CSRF-Token, Origin) ───────────► require_csrf → user_id from JWT
  │ POST /api/auth/logout (X-CSRF-Token) ───────────────────────► Set-Cookie: Max-Age=0 (both)
```

- **`get_current_user`** (`app/deps.py`): reads `Authorization: Bearer` (if present) or the `si_access`
  cookie. It verifies the signature with the pinned algorithm, `exp`/`iat`, `iss`, `aud` and that all
  required claims exist, then loads the user by `sub`. Unknown or inactive users get **401**. The user id
  only ever comes from the verified token, never from the request body or URL.
- **Login failures** always return `401 {"detail": "Invalid email or password"}`. Unknown emails are
  verified against a dummy hash so timing is similar.
- **Signup duplicates** return **409**, which does reveal that an email is registered (required by the spec).
  A real product would usually send an email instead (see Future work).

### Cookies and JWT through the proxy

- The browser only talks to `http://localhost:3000`. Next.js rewrites `/api/*` to FastAPI and passes
  `Set-Cookie` through unchanged (checked by `scripts/e2e_auth.py`).
- Cookies have no `Domain` attribute (host-only on the frontend origin), `Path=/`, `SameSite=Lax`,
  `Max-Age` = JWT lifetime, `Secure` unless `AUTH_COOKIE_SECURE=false`.
- `si_access` is **HttpOnly** and holds the JWT. `si_csrf` is readable by same-origin JS and holds the CSRF token.
  Nothing auth-related is stored in localStorage or sessionStorage.
- **Logout only clears the cookies. It does not revoke the JWT**: a copied token stays valid until `exp`
  (there is a test that pins this down). See Future work.

### CSRF protection

For state-changing requests (POST/PUT/PATCH/DELETE):
1. **Trusted origin**: if `Origin` is present it must be in `TRUSTED_ORIGINS` (`null` is rejected);
   otherwise `Referer`, if present, must be. Applies to signup, login, logout and notes.
   Requests with neither header come from non-browser clients and are allowed through this step.
2. **Signed double-submit token** (cookie-authenticated requests): the `X-CSRF-Token` header must match the
   token whose SHA-256 digest is inside the signed JWT (`csrf` claim). An attacker who can plant a
   `si_csrf` cookie still cannot produce a matching header. Logout requires the token when the session is valid.
3. Bearer-authenticated requests skip step 2, because the browser never attaches that header automatically.

### Tenant isolation strategy

- Each registered user is a tenant. **Tenant-owned tables must have `user_id UUID NOT NULL REFERENCES
  users(id) ON DELETE CASCADE`** (indexed), and **every** query for private data filters on
  `user_id == current_user.id`. See `_get_owned_note` in `app/routers/notes.py` for the pattern.
- Ownership is assigned on the server from the token. Write schemas use `extra="forbid"`, so a client-supplied
  `user_id` (or `id`) is rejected with **422**, never silently ignored.
- Another tenant's resource returns **404** (same as missing), so its existence is not revealed.
- Future tenant-owned data: creator profiles, personalized recommendations, outreach, negotiations, deals.
  Shared platform data (brands, public sponsorship signals, public brand embeddings) has **no** `user_id`.
- `notes` is a **temporary** demo model and should be removed when real tenant-owned models exist.

### Rate limiting

- Signup and login: `AUTH_RATE_LIMIT_MAX` requests per `AUTH_RATE_LIMIT_WINDOW_SECONDS`, per endpoint per
  client address, and for login also per account (normalized email). Over the limit returns **429** with `Retry-After`.
- The Next.js dev proxy **forwards a client-supplied `X-Forwarded-For` unchanged** (verified: spoofed values
  reached the backend), so `TRUST_PROXY_HEADERS=false`. Consequently, all browser traffic through Next.js
  shares the proxy's address bucket, which in local dev is effectively a global per-endpoint limit.
  In production, put a reverse proxy that sets `X-Forwarded-For` in front of the app and enable `TRUST_PROXY_HEADERS`.
- Counters are in memory: per process, reset on restart.

### Commands: register, log in, call protected endpoints

```bash
O=http://localhost:3000
# Signup (Origin header as a browser would send it)
curl -i -X POST $O/api/auth/signup -H 'Content-Type: application/json' -H "Origin: $O" \
  -d '{"email":"you@example.com","password":"a long memorable passphrase"}'
# Login, saving cookies
curl -i -c jar.txt -X POST $O/api/auth/login -H 'Content-Type: application/json' -H "Origin: $O" \
  -d '{"email":"you@example.com","password":"a long memorable passphrase"}'
# Protected endpoint with the cookie
curl -b jar.txt $O/api/users/me
# State-changing request: echo the CSRF cookie in the header
CSRF=$(awk '$6=="si_csrf"{print $7}' jar.txt)
curl -b jar.txt -X POST $O/api/notes -H 'Content-Type: application/json' -H "Origin: $O" \
  -H "X-CSRF-Token: $CSRF" -d '{"content":"hello"}'
curl -b jar.txt $O/api/notes
# Bearer alternative (API clients): token = si_access cookie value; no CSRF token needed
TOKEN=$(awk '$6=="si_access"{print $7}' jar.txt)
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/users/me
# Logout
curl -b jar.txt -c jar.txt -X POST $O/api/auth/logout -H "Origin: $O" -H "X-CSRF-Token: $CSRF"
```

`jar.txt` contains a live token: delete it afterwards.

### Development-only security limitations

- `AUTH_COOKIE_SECURE=false` in `.env.example` is only acceptable for http://localhost. `ENVIRONMENT=production` refuses it.
- The backend port 8000 is also published on 127.0.0.1 for debugging, bypassing the Next.js proxy (Bearer and cookie both still enforced).
- Rate limits are in-memory and coarse behind the Next.js proxy (see above).
- 24 h access tokens with no revocation; logout does not invalidate copies of a token.
- No email verification or password reset; signup 409 reveals whether an account exists.
- Single shared HS256 secret; no key rotation (`kid`) yet.

### Future production improvements (not implemented)

- Short-lived access tokens (5–15 min) with **rotating refresh tokens** and reuse detection.
- **Server-side session revocation** (session table or token denylist keyed by `jti`), "log out everywhere".
- **Email verification** and **password reset** flows (single-use, expiring tokens), plus non-enumerating signup.
- **Distributed rate limiting** (e.g. Redis or a gateway) with per-account and per-IP policies and lockout alerts.
- **PostgreSQL Row-Level Security** as defense in depth: `ENABLE ROW LEVEL SECURITY` on tenant tables with
  policies like `user_id = current_setting('app.user_id')::uuid`, set per transaction via `SET LOCAL`,
  using a non-owner, non-superuser application role.
- JWT key rotation (asymmetric keys / `kid`), breached-password checks, MFA, audit logging.

- Discovery agent:
  - **Model quality:** a 1.7 B-parameter local model on CPU is slow and weak at multi-step research; it often stops
    early or picks weak evidence. Validation prevents unsupported findings from being stored, but it cannot make
    the model find good ones. Candidates are unverified research output for human review only.
  - **Data coverage:** it can only read what the crawler stored (2 RSS feeds), registered sources and, if configured,
    a SearXNG instance; web search is disabled by default. Summaries only (no article bodies).
  - **Verification:** excerpts are checked verbatim, but whether the observed fact is a faithful summary of them is
    the reviewer's job. Proposed brand names are not checked against external registries.
  - **Operations:** manual runs only, one at a time; no retention policy for runs and traces; review is CLI-only
    (admin API is read-only); the admin key limitations apply.

- Search and taxonomy (Phase 8):
  - **Relevance** is evaluated on 14 synthetic labelled queries only; there is no labelled real query set yet.
    Semantic search always returns its nearest items, however weak (no calibrated similarity floor).
  - **Multilingual**: keyword search treats Devanagari as whole words (no stemming, no transliteration:
    "Diwali" ≠ "दिवाली"); the 128-token limit of the multilingual model cuts long summaries earlier than MiniLM.
  - **Query embeddings** depend on the article-processor being up (one process, concurrency 2); during a model
    switch or outage search falls back to keywords. No query cache.
  - **Niches** are a small curated seed with no admin UI; brand↔niche links are manual. Similarity is not a
    taxonomy relation and is never stored as one. Creator profiles are not linked to niches yet.
  - **HNSW** was benchmarked on synthetic vectors; recall on real queries at scale is unmeasured. Each new
    embedding version needs its own partial index migration.
  - Rate limits are in-process (per API process), like the auth limits.

- Matching (Phase 9):
  - **Weights, thresholds, half-lives, the category map and the cosine anchors are experimental** and were chosen
    by judgement, checked only on a 6-creator synthetic set. There is no real outcome data: the score ranks
    opportunities, it does not predict sponsorship, collaboration or revenue.
  - **Real data** has no reviewed events yet, so no real leads exist; quality on real events is unmeasured.
  - Opportunities depend on human review (CLI only, no dashboard); review values are trusted as entered.
  - Source reliability uses only documented, structural signals (primary source, independent publishers);
    syndication detection relies on Phase 6 duplicate links and identical content hashes (rewrites with new text
    on another domain count as independent).
  - Keyword matching is exact on normalized words (no stemming or transliteration); the multilingual model cuts
    creator/event texts at 128 tokens.
  - A full run re-scores every creator (fine for hundreds; thousands need per-creator scheduling or sharding).
    Creator embeddings need the article-processor; without it semantic relevance is missing (not penalized).
  - Notification eligibility exists, delivery does not; feedback is stored but not used for ranking.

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

## Known limitations

- Phase 10 (contacts and CRM):
  - **Contacts are manual/seed only.** No crawler, agent or enrichment provider writes contacts yet; real contacts
    exist only for Mamaearth and boAt (support channels and official social profiles: neither publishes a
    partnership contact on the pages checked; Zivame's site refused verification, so it has none). Source
    verification is a one-time manual observation; nothing re-checks it, so contacts simply turn stale after 90 days.
  - **No deliverability or identity checks:** syntax and domain policy only; personal webmail domains are refused by a
    fixed list. A named person or role is accepted only with a source URL, but the source itself is not fetched.
  - **Suitability is a fixed ordering** by documented purpose (not learned, not a probability of a reply).
  - **CRM:** one shared stage per brand (no per-opportunity stages, no deals, no reminders, no Kanban); contact dates
    are creator-reported; notes have no full-text search or export; the contacts rate limit and the leads rate limit
    are in-process (reset on restart, per API process).
  - **Frontend:** no settings UI for the matching profile; logos are loaded from registry URLs (none are seeded);
    the detail page reads the breakdown structure of scoring version m9.1.

- Dev-only setup: Next.js runs `next dev`; no production frontend image or reverse proxy yet.
- Auth is development-grade (see "Development-only security limitations" and "Future production improvements").
- `notes` is a temporary demo model.
- Instagram data is self-reported only; no verified Instagram connection. Legal pages are placeholders.
- No profile settings/edit UI (the API supports updates). No re-acceptance flow for new terms versions.
- Registry: admin access is a single temporary shared key (no per-admin identity, roles, rotation or audit log);
  no admin UI, no merge/delete endpoints, no change history; possible duplicates are only reported.
  `canonical_domain` keeps subdomains (no public-suffix list). Name search is a normalized substring match
  (no fuzzy/phonetic matching). Seed URLs were verified once and may go stale. Nothing fetches sources yet;
  robots.txt, terms, rate limiting and fetch-time SSRF protection are enforced by the Phase 5 RSS crawler.
- RSS crawler:
  - **Network security:** egress is not restricted at the network layer. The SSRF guard is in the
    application, and the worker shares the Compose network with Postgres and the backend. Production
    should run it in an egress-only network with a deny-by-default firewall or egress proxy. DNS uses
    the container resolver (no DNSSEC). Robots and politeness state are in process memory.
  - **Data and dedup:** no cross-domain, syndicated or semantic dedup; `http` and `https` variants of
    one URL are distinct. Summaries come from feed text only (no page fetch). Atom entries without
    `<published>` get NULL dates.
  - **Operations:** no retention policy for `articles` and `crawl_runs`; no metrics or alerting
    beyond logs and `crawl_runs`; synchronous and single process.
  - **Terms of use:** each site's terms are not checked automatically. An admin must review them
    before registering a feed.
- Article processing:
  - **Thresholds are uncalibrated** (0.95 duplicates, 0.75 events, 72 h windows): only a small synthetic probe and
    the 112 real articles support them. Event candidates are unverified and must never be shown as sponsorship
    opportunities.
  - **NER quality:** `en_core_web_sm` is small and English-only; it often tags brands as PERSON, misses Indian
    company names and tags noise (`AI`, `EU`, `CMO`) as organizations. Registered brands rely on the matcher.
    Hindi/Hinglish text is not handled.
  - **Brand matching:** exact names/aliases only (no fuzzy matching, transliteration or possessive variants in NER
    spans). Single-word brands written in lowercase (`mamaearth`) are not matched; a brand named after a common word
    (e.g. "Apple") would still match the capitalized word. Re-processing does not remove an event membership whose
    brand link disappeared after a registry edit.
  - **Embeddings:** title + feed summary only (no article body); 256-token limit (MiniLM) / 128 (multilingual);
    persist transactions are serialized by one advisory lock.
  - **Operations:** the `processor` image is large (CPU torch, 2.2 GB); weights download from the Hugging Face Hub on
    first start; no retention policy for derived tables; `processing_attempts` counts every claim (a manual reset to
    `pending` does not zero it, `--retry-failed`/`--reprocess-stale` do).
