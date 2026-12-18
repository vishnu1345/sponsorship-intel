# Authentication, tenant isolation, security limitations

_Moved verbatim from the former CLAUDE.md._

## Administrator access (Phase 14)

`users.is_admin` is evaluated in the database on every request (not a token claim), so revocation is immediate. It is set only by
`python -m app.admin_cli grant|revoke` (trusted shell access to the backend); no API, signup or profile body can set it. All `/admin/*`
routes require an admin session, and writes also require CSRF + trusted Origin, independent of the frontend guard. The legacy
`X-Admin-API-Key` never grants session-admin access and is still refused by the web proxy. Sensitive actions (grant/revoke, brand/source
create and update, job triggers) are written to `admin_audit_log` with sanitized details. Job errors shown to admins are sanitized
(no URLs, tokens or stack traces).

## Feedback and outcomes (Phase 13)

Feedback rows are bound to the lead's creator by composite FK; every endpoint resolves the lead through the caller's own profile
(others get 404) and writes need CSRF. Notes are plain text (≤1000, control characters rejected), private to the owner, returned
only by the feedback endpoint and never placed in digests, notifications, logs or any shared view. Outcomes are always
`creator_reported`; no endpoint can set `platform_verified`.

## Pitch drafts (Phase 12)

Tenant-owned `pitches` rows (`user_id` + composite FK to the creator's lead); every query filters on the token's user, others get 404;
writes need CSRF; GET never generates. Article/event/brand text is untrusted: cleaned, bounded, instruction-like items dropped,
labelled `untrusted_*` for the model, and the model's JSON is validated and rejected if it adds links, addresses, unsupported numbers or
claims. Drafts are plain text, rendered as text; the creator sends them manually. Prompts/outputs are not logged.

## Digest email and unsubscribe (Phase 11)

Tenant-owned notification tables carry `user_id` (CASCADE) and every API query filters on the token's user. Email goes only to
users with an explicit `email_opt_in` (strict boolean, set by the user), rechecked right before sending. Unsubscribe uses a
scoped HS256 token (audience `sponsorship-intel-unsubscribe`, scope `digest_email_unsubscribe`) that is not a session and can only
turn digest email off; the endpoint is public, cookie-less (so not CSRF-exposed), idempotent, rate limited and answers an
invalid token with a generic 400. Email content is HTML-escaped, headers reject line breaks, links require sign-in, logs carry
no addresses or bodies (console provider logs the recipient domain only).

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


