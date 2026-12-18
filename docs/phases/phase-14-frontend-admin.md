# Phase 14: frontend consolidation, creator dashboard, admin console

## Frontend
- **Stack decision:** the app uses hand-written CSS (`frontend/app/globals.css`); Tailwind and shadcn were never installed. Adding them
  would be a framework migration, so Phase 14 keeps plain CSS and adds reusable components instead (`components/ui.tsx`:
  `Skeleton`, `EmptyState`, `ErrorState`, `BrandLogo` with initials fallback, `Pager`, `PageHeader`; `components/admin-form.tsx`).
- **Shell:** `components/app-shell.tsx` (sidebar nav, header, notification bell, account menu, skip link, slide-over nav below 860 px,
  Escape closes menus). `app/dashboard/layout.tsx` uses it for creators; `app/admin/layout.tsx` uses it with `area="admin"`.
  Pages read the user through `useApp()` (one `/users/me` call per shell).
- **Routes:** `/dashboard` (overview) · `/dashboard/opportunities` (list, filters, search, sort, pagination, read state) ·
  `/dashboard/opportunities/[id]` (consolidated lead page, opening it marks it read) · `/dashboard/relationships` ·
  `/dashboard/settings` (profile edit, account) · `/dashboard/notifications`, `/dashboard/digests` (unchanged) ·
  `/admin`, `/admin/brands`, `/admin/sources`, `/admin/jobs`. The temporary Phase 3 "notes" demo is no longer shown in the UI (its API remains).
- The admin UI only avoids showing a dead page to non-admins; every `/admin/*` API call is authorized by the server.

## Dashboard (`GET /creators/me/dashboard`)
Definitions are returned with the numbers. Open = status `active` or `saved`.
| metric | definition |
|---|---|
| new_this_week | open leads with `first_matched_at` in the last 7 days |
| high_scoring | open leads with score ≥ 70 (a ranking indicator, not a probability) |
| brands_contacted | relationships where the creator recorded `first_contacted_at` (the platform sends nothing) |
| deals_secured | leads with outcome `deal_secured` (creator-reported, unverified) |
| unread | open leads with `read_at` null |
Also: top 5 open opportunities, 5 latest notifications + unread count, CRM counts by stage and "worth a follow-up" (contacted/awaiting reply,
last contact ≥ 14 days ago). `GET /creators/me/relationships` (paginated, `stage` filter) is a view over the existing CRM; no new tables.

## Read state
`leads.read_at` (migration 0013). Independent of CRM, feedback, notifications, status and matching re-scores (the matcher never touches it).
`GET` never marks read. `POST /creators/me/leads/{id}/read|unread`, `POST /creators/me/leads/read-all` (CSRF). List filters: `q`
(brand/event name, wildcards escaped), `unread`, sort `score|recent|freshness|intent`.

## Admin authorization
- `users.is_admin` (default false) is read from the database on **every** request, never from the JWT, so revocation is immediate.
- Granted only by the trusted backend command: `python -m app.admin_cli grant|revoke --email …` / `list` (existing active users only; idempotent;
  audited with actor `cli`). No API, signup field or profile field can set it (`extra="forbid"`; tested).
- `/admin/*` routes depend on `AdminUser` (GET) or `AdminWrite` (adds CSRF + trusted Origin). Denials return 403 and log the user id only.
  A test walks the OpenAPI schema so a new `/admin` route cannot ship without being in the 401/403 matrix.
- The legacy `X-Admin-API-Key` (scripts) is unchanged and does **not** grant session-admin access; the web proxy still refuses that header.
- Audit: `admin_audit_log` (actor label, action, target, sanitized scalar details ≤100 chars; no secrets/PII beyond the admin's email as actor).
  Brand/source writes call the existing Phase 4 handlers (same validation, conflict and provenance rules) and append the audit row in a separate commit after them.

## Jobs
`admin_jobs` + `app/jobs.py`. `POST /admin/jobs {kind: crawl|rescore, force?}` returns 202 + job id at once; `GET /admin/jobs[/{id}]` for status.
- **No overlap / concurrency limit:** a partial unique index allows one queued/running job per kind; a second request gets 409 `job_already_active` with that job's id.
- Workers (`rss-worker` for crawl, `matching-worker` for rescore) claim jobs with `FOR UPDATE SKIP LOCKED` and a claim token inside their existing loop
  (`jobs.wait_and_run` replaces the idle sleep, checking every `JOB_POLL_SECONDS`). Existing advisory locks and the single loop serialize scheduled and manual runs;
  a busy lock ends the job as `busy`. A running job older than 30 minutes is failed as `worker_interrupted`.
- Results are counts only; errors are a fixed code plus a sanitized message (≤300 chars, URLs and secret-looking text removed). No shell, no external broker.
- UI: status table, manual Refresh, automatic polling every 3 s while a job is active, capped at 60 checks per trigger.

## Tests
Backend: `tests/test_admin.py` (17), `tests/test_dashboard.py` (5). Frontend: `tests/unit/dashboard-admin.test.ts`, `leads.test.ts`;
Playwright: `e2e/dashboard.spec.ts` plus the updated onboarding/research specs.

## Visual theme (Phase 14b)
`frontend/app/theme.css` (loaded after `globals.css`) restyles the app: plum/lilac palette with saffron primary actions, light and dark schemes via `prefers-color-scheme`.
New components in `components/ui.tsx`: `ScoreRing` (animated conic-gradient score, tier colour), `CountUp` (metric count-up), `greeting`. Overview has a greeting hero with a "best match" spotlight; opportunities use status chips instead of the Show dropdown; login/signup have a brand panel.
Motion: one-time ring fill and count-up, hover/focus feedback only; `prefers-reduced-motion` disables them. No API, auth or data changes.
