# Phase 10: research workspace, contacts, CRM

_Moved verbatim from the former CLAUDE.md. Read only when working on this area._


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


