# Phase 13: creator feedback and opportunity outcomes

Optional, private feedback on a lead, layered on the Phase 9 feedback and the Phase 10 CRM. Nothing is learned from it yet
(see `FEEDBACK_LEARNING.md`); it changes no score, CRM stage, lead status or notification state.

## Two separate concepts
| | Question | Values | Current value |
|-|-|-|-|
| **Relevance** | Was the *recommendation* good for me? | `relevant`, `not_relevant`, `unsure` (or none) | `leads.relevance_feedback` |
| **Outcome** | What happened with the *opportunity*? | `not_pursued`, `awaiting_response`, `no_response`, `brand_declined`, `positive_response`, `deal_secured`, `other` | `leads.outcome` |

They are independent: a relevant lead can end in `brand_declined`; a not-relevant one can still be pursued. `not_pursued` is
the creator's own decision (disinterest); `brand_declined` is the brand's answer: labels and hints keep them apart.
Neither value is derived from, or writes to, the CRM stage (`creator_brand_relationships`, per brand) or vice versa; prompts
merely *read* the stage.

## Data (migration `0012`, extends `lead_feedback` and `leads`)
`lead_feedback` stays the append-only history (ownership: composite FK `(lead_id, creator_id)`, CASCADE). New columns:
`kind` (`action|relevance|outcome`), `value`, `reason_codes text[]` (≤4), `note` (private, ≤1000), `source`
(`creator_reported|platform_verified`), `score_snapshot` JSONB (score and sub-scores, tier, `scoring_version`, full
`score_breakdown`, lead status, CRM stage, `last_scored_at`, `last_notified_at`, all as the creator saw them). `leads` gains `outcome` and
`outcome_at` (+ CHECKs); `relevance_feedback` accepts `unsure`. Earlier relevance rows are backfilled to `kind='relevance'`
(they have no snapshot). Reasons: `niche_mismatch, audience_mismatch, outdated_opportunity, incorrect_brand_information,
unsuitable_contact, budget_mismatch, other`; not allowed with `relevant`, `positive_response` or `deal_secured`.
`platform_verified` exists so a future verified source stays distinguishable; **no code path sets it**: every row is
`creator_reported` and shown as "not verified by the platform".

## API (all under `/creators/me`, auth, CSRF on writes, other creators' leads → 404, same rate limit as leads)
- `GET /leads/{id}/feedback`: current relevance and outcome, history (newest 50, with the recommendation at that time), option lists,
  and at most one contextual `prompt` (computed on read).
- `PUT /leads/{id}/feedback/relevance` `{value|null, reasons[], note}` and `PUT /leads/{id}/feedback/outcome` `{value, reasons[], note}`.
  PUT sets the current value and appends a history row; an identical resubmission returns `recorded:false` (the lead row is locked,
  so a concurrent double submit records one row). Unknown values/reasons/over-long or control-character notes → 422.
- `POST /leads/{id}/feedback` (Phase 9) still handles save/dismiss/…; its relevance actions now go through the same function
  (snapshot + history), value-only (existing reasons/notes are kept when the value does not change). It also accepts `unsure`.
Notes are returned only by the feedback endpoint to the owner; they are not in lead lists, digests or notifications.

## Prompts (no scheduler, nothing forced)
Shown on the lead page only: contacted/awaiting reply ≥14 days with no outcome → "how did it go?" (suggests `no_response`);
CRM `not_interested` with no outcome → "did the brand decline, or did you decide not to pursue it?"; `interested` → record an
outcome later; no relevance feedback 3+ days after the match → "was this relevant?". Answering silences the prompt.

## Frontend
"Your feedback" panel on the opportunity page: relevance select, outcome select (with hint and a suggestion button), optional
reasons (checkboxes, max 4) and private note, source label, and a collapsible history showing the score and scoring version
at the time. Updating re-saves; clearing relevance removes the current value but keeps history.

## Tests
`backend/tests/test_feedback.py` (12) and `frontend/tests/unit/feedback.test.ts`; plus the existing leads/CRM/matching tests.
