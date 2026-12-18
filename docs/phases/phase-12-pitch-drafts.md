# Phase 12: personalized pitch drafts

On-demand, creator-reviewed outreach **drafts** for a lead. The platform sends nothing, contacts no brand and never changes
the CRM stage because a draft exists. Local inference only (existing Ollama provider); no new dependency or agent framework.

## Data (`pitches`, migration `0011`)
One **current** pitch per lead (`UNIQUE(lead_id)`), tenant-owned (`user_id` FK CASCADE, indexed) and bound to the lead's creator
by a composite FK `(lead_id, creator_id) -> leads(id, creator_id)` (a pitch can never point at another creator's lead). Columns:
`subject`, `body`, `generation_status` (`generating|succeeded|failed`, of the **last attempt**), `generation_method`
(`llm|template`), `provider`, `model`, `prompt_version`, `fallback_reason`, `error_code`, `revision` (optimistic concurrency),
`creator_edited`, `generation_token` (guards stale finishers), `generation_started_at`, `generated_at`, `edited_at`, `grounding`
(JSONB: evidence used, department, missing facts; no contact data). CHECKs: text together, succeeded has text, length bounds.

## Context (`app/pitches/context.py`)
Only what the draft needs: creator display name, categories, niches, keywords, own description, self-reported follower count
(labelled unverified); brand name/description/industries; event title/description/signal/date/confirmation; up to 3 evidence
articles (verified excerpt preferred); up to 2 documented alignment reasons; the department label of the best **suitable** public
contact (customer support / unknown purpose are skipped). No email addresses, ids, CRM notes, other creators. External text is
cleaned/bounded (`app.agents.untrusted`); any item that looks like an instruction is **dropped** (counted in
`dropped_untrusted_items`) and the model gets the rest under `untrusted_*` keys. Missing facts are listed in `missing`; nothing is
invented.

## Generation (`service.py`, `prompt.py`, `template.py`)
Three phases, **no DB transaction during inference**: (1) claim: lock/create the row, reject duplicates (`409
generation_in_progress`; a `generating` row older than `PITCH_STALE_SECONDS` is abandoned), require `confirm_replace` for edited
text, set a fresh token, commit; (2) infer: bounded total time (`PITCH_LLM_TIMEOUT_SECONDS`) and attempts
(`PITCH_LLM_MAX_ATTEMPTS`), then validate; (3) finish only if the token still matches (an edit or newer claim revokes it).
Model output is parsed with Pydantic (`subject`/`body`, `extra=forbid`) and then rejected when it contains links or addresses,
numbers/percentages not in the context (the follower count may be quoted), "engagement rate", guarantees, claimed prior
collaborations or "you are looking for creators" claims. Failure ⇒ a clearly labelled **template** draft (`generation_method=template`,
`fallback_reason`), unless a draft already exists: then the existing draft is kept and the request answers `502 generation_failed`.
The creator can also ask for the template explicitly (`method: "template"`). Per-process concurrency cap (`PITCH_MAX_CONCURRENT`,
429 `busy`) and per-user rate limit (`PITCH_RATE_LIMIT_*`, 429 `rate_limited`). Constrained JSON decoding is opt-in
(`PITCH_CONSTRAINED_OUTPUT`), see limitations. This uses request-scoped generation, not a job queue: the existing workers are
unchanged.

## API (CSRF on writes; other users' leads/pitches → 404)
- `GET /creators/me/leads/{lead_id}/draft` → `{draft|null, ai_drafting, review_note}`; never generates.
- `POST /creators/me/leads/{lead_id}/draft/generate` body `{confirm_replace?, method?: auto|template}`. 409
  `confirm_replace_edited_draft` | `generation_in_progress`, 429, 502 (draft kept).
- `PATCH /pitches/{id}` body `{subject, body, revision}`: plain text only; 409 `revision_conflict` (returns the current draft).
  Editing keeps the original provenance, sets `creator_edited`, bumps `revision`.

## Frontend
"Pitch draft" panel on the opportunity detail page: Generate / Regenerate (confirms before replacing edited or unsaved text),
Use template, editable subject/body, Save (revision-checked, conflict → load latest), Copy, AI vs template badge with the
fallback reason, "what this draft is based on" (evidence links, department, missing facts) and a review-before-use reminder.

## Tests
`backend/tests/test_pitches.py` (38, inference always mocked) and `frontend/tests/unit/pitches.test.ts`.
