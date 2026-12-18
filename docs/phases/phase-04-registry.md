# Phase 4: brand and source registry

_Moved verbatim from the former CLAUDE.md. Read only when working on this area._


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

