# Phase 3: creator onboarding

_Moved verbatim from the former CLAUDE.md. Read only when working on this area._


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

