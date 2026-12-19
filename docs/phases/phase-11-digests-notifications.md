# Phase 11: sponsorship digests and notifications

Automated, **opt-in** digests of a creator's best new opportunities: an in-app notification (bell) and, only after
explicit consent, an email. **Not** in this phase: production email delivery, browser push, SMS/WhatsApp, any message
to a brand (outreach), external message brokers, per-user score thresholds.

## Concepts

| Concept | Where | Notes |
|---|---|---|
| Preferences | `notification_preferences` (1 row/user) | default: weekly, Monday 09:00, `Asia/Kolkata`, in-app **on**, email **off** |
| Digest | `digests`, `digest_items` | immutable snapshot of what was selected (JSONB), survives re-scoring/expiry/lead deletion |
| In-app notification | `notifications` | plain text; unread count, read state |
| Delivery | `notification_deliveries` | one row per (digest, channel): `email` and `in_app` tracked independently |
| Outbox | `notification_outbox` | job queue for email, inserted in the same transaction as the digest |

Cooldown (`leads.last_notified_at`) is **only** moved by a qualifying delivery: an in-app notification persisted, or an
email accepted by an SMTP server (`sent`). `simulated`, `failed`, `cancelled`, `unknown` and pending deliveries never
count. Matching, scoring, viewing, CRM changes and selection never write it. CRM stage and recommendation state are never
modified by this phase.

## Schedule

`next_digest_at` (UTC) is stored per user and computed from local wall-clock time (`app/notifications/schedule.py`), so
09:00 stays 09:00 across DST. New users get their first digest at their **next** slot. If the worker was down, missed
occurrences collapse into one digest (no backlog). Changing schedule fields recomputes it. `disabled` stops both channels.

## Lead selection (`app/notifications/selection.py`)

Reuses `app.matching.notifications.notification_eligible_clause` (status active/saved, `final.eligible`, score floor, the
14-day lead cooldown) with the floor set to `DIGEST_MIN_SCORE` (60), then adds:
accepted, non-expired event (`expires_at`); CRM stage **new or researching only** (contacted, awaiting reply, interested,
not interested and closed brands are not re-recommended by notification); **one lead per brand** (best score), also
across digests (a brand notified within the cooldown is not announced again through a sibling lead); at most
`DIGEST_MAX_LEADS` (5); leads already in a digest whose email is still pending/sending are skipped; **unchanged
previously notified leads are suppressed** after the cooldown unless a material field changed (event name/description,
signal type, sponsorship confirmation, expiry, event date, tier: the decaying score value is deliberately excluded).
Empty selection → no digest, no notification, no email (the schedule still advances).

## Reliability

* **Generation**: one transaction per user; the preference row is locked `FOR UPDATE SKIP LOCKED`; `UNIQUE(user_id,
  scheduled_for)` makes a replay of the same occurrence a no-op. Digest, items, notification, deliveries and outbox row
  commit together (transactional outbox), and `next_digest_at` advances in the same transaction.
* **Claiming**: `UPDATE … WHERE id IN (SELECT … FOR UPDATE SKIP LOCKED) RETURNING`, so several workers never take one job.
* **Delivery steps**: (1) recheck consent under a row lock and set the delivery to `sending` (committed *before* the network
  call); (2) send; (3) record the outcome guarded by the claim token.
* **Retries**: only definite, retryable failures (connect errors, SMTP 4xx) retry, up to `DIGEST_MAX_ATTEMPTS` (3) with
  backoff `DIGEST_RETRY_BACKOFF_SECONDS × 2^(attempt−1)`. Permanent failures (5xx, refused recipient, auth) fail at once.
* **Ambiguous outcomes**: if the connection drops/times out while the message body is in flight, the delivery is recorded
  `unknown` and is **never retried automatically** (a retry could duplicate the email). The same applies to a claim that
  went stale after `sending` began (worker crash mid-send). Nothing here claims exactly-once delivery: a crash between a
  successful SMTP reply and the outcome commit shows as `unknown`; an `unknown` email does not move the cooldown, so the
  lead can reappear in a later digest.
* **Recovery**: claims older than `DIGEST_STALE_AFTER_SECONDS` are resolved as above (not started → back to `pending`).
* **Shutdown**: SIGTERM finishes the email in flight and releases unprocessed claims.

## Email

`app/notifications/providers.py`: `EmailProvider` interface; `console` (default, simulates, logs metadata only, status
`simulated`) and `smtp` (stdlib `smtplib`, optional STARTTLS/SSL/auth, timeouts). Plain text + HTML; every dynamic value is
HTML-escaped (brand names and event titles come from untrusted feeds); headers reject line breaks. Content: brand, event,
recommendation reason, **sponsorship confirmation status** ("confirmed by a reviewer" vs "not confirmed"), score caveat and
an authenticated detail link (`APP_BASE_URL/dashboard/opportunities/{lead_id}`, sign-in required), plus
`List-Unsubscribe` + `List-Unsubscribe-Post: List-Unsubscribe=One-Click`. Optional **Mailpit** (dev only) is in
`docker-compose.override.yml`: set `EMAIL_PROVIDER=smtp`, `SMTP_HOST=mailpit`; inbox at `http://127.0.0.1:8025`.

Private-pilot additions (see `docs/PILOT.md`):
- Each item also lists up to two **evidence links**: the event's public source articles, representative first, http(s)
  only, escaped. They are stored in the snapshot (`evidence`).
- **Recipient guard**: synthetic accounts are never emailed. With `PILOT_ALLOWED_EMAILS` set, any other recipient is
  cancelled with `recipient_not_allowed` before the provider is called.
- **Status email** (`DIGEST_EMPTY_STATUS_EMAIL=true`, pilot accounts only): when nothing qualifies at the scheduled
  time, a zero-item digest is recorded and one email says no new opportunities were found. It recommends nothing,
  repeats nothing, creates no in-app notice and does not move the cooldown. Migration `0021` allows `item_count = 0`.
- **Test email**: `python -m app.workers.digest_worker --test-email ADDRESS` sends one fixed message (no user data, no
  digest rows) to an address in `PILOT_ALLOWED_EMAILS`. It prints provider acceptance, which is not inbox receipt.

## Consent and unsubscribe

Email requires `email_opt_in = true`, set only by the user (`PATCH /notifications/preferences`, strict boolean). Consent is
rechecked immediately before sending; opt-out/disable/unsubscribe cancels unsent emails (`cancelled`). Unsubscribe tokens
are stateless HS256 JWTs signed with `JWT_SECRET`, with their own audience/scope (`digest_email_unsubscribe`): they cannot
be used as sessions and only switch digest **email** off (in-app untouched). The action is idempotent. The public page
`/unsubscribe?token=…` needs a click (mail scanners that prefetch links cannot unsubscribe anyone); the one-click POST
(`/api/notifications/unsubscribe?token=…`) serves RFC 8058.

## API (all authenticated and tenant-scoped unless noted; state changes need CSRF)

| Route | Purpose |
|---|---|
| `GET/PATCH /notifications/preferences` | read (defaults if never saved) / partial update |
| `GET /notifications`, `GET /notifications/unread-count` | in-app notifications (`unread_only`, pagination ≤ 50) |
| `POST /notifications/{id}/read`, `POST /notifications/read-all` | idempotent read state |
| `GET /digests`, `GET /digests/{id}` | history; detail with item snapshots and per-channel delivery status |
| `POST /notifications/unsubscribe` | **public**, token in `?token=` or JSON body; 30 requests/min per client address |

Other users' ids answer 404. Per-user limit `NOTIFICATIONS_RATE_LIMIT_MAX`.

## Worker

`python -m app.workers.digest_worker` (service `digest-worker`): a tick every `DIGEST_POLL_INTERVAL_SECONDS` =
initialize schedules → generate due digests (≤ `DIGEST_GENERATION_BATCH`) → recover stale claims → dispatch (≤
`DIGEST_DISPATCH_BATCH`). `--once`; `--once --user-id <id> --force` generates a digest for one user now (ignores only the
schedule; eligibility, cooldown and consent still apply; does not move `next_digest_at`). Compatible with the matching
worker: it only reads leads and writes `last_notified_at`, which matching never changes (tested).

## Frontend

Bell with unread badge on `/dashboard` (polls every 60 s and on focus, marks read on click), `/dashboard/digests` (history),
`/dashboard/digests/{id}` (snapshot + delivery status), `/dashboard/notifications` (settings), public `/unsubscribe`.

## Tests

`tests/test_digest_unit.py` (schedule incl. DST, tokens, templates/escaping, SMTP outcome classification against a local
fake SMTP server), `tests/test_digest_service.py` (selection, generation, idempotency, retries, ambiguity, recovery,
concurrency, consent, matching compatibility), `tests/test_notifications_api.py` (auth, CSRF, tenant isolation,
unsubscribe), `frontend/tests/unit/notifications.test.ts`.
