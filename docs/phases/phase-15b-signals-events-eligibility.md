# Phase 15B: sponsorship signals, single-source events, automatic eligibility

Status: done (2026-12-18). Code: `backend/app/signals/`, `app/processing/events.py` (`allow_single`),
`app/matching/{facts,scoring,presentation,review}.py`, `app/routers/{admin,leads}.py`, migration `0015`.
Plan: [../PHASE_15_PLAN.md](../PHASE_15_PLAN.md) section 15B.

## Pipeline (continuous, no manual step)
`article-processor` runs, after each processing cycle and after brand discovery (15A), one bounded signals cycle under
a session advisory lock (`SIGNALS_LOCK_KEY`). Admins can also queue an `event_signals` job (optional `reclassify`).

1. **Sync**: one `article_signals` row per `article_brands` pair; pairs that are no longer linked are deleted and their
   events are re-evaluated. Pairs are re-queued when the classification version (`sc1-…`, from the ruleset and LLM
   settings) changes.
2. **Classify** (`signals/rules.py`) every pair against the existing taxonomy (`agents/signals.py`). The result is a
   signal type and subtype, a strength (`strong` / `moderate` / `weak` / `none`), the brand's **role** and a verbatim
   quote with its field and offset, plus explicit event dates and deadlines, an open-call flag and reasons.
   - Appointments, commentary and interviews, and corporate news are never signals or are downgraded.
   - Funding and expansion count as context signals and are always moderate.
   - A signal is strong only in the title or lead sentence and only when the brand is named in the title.
   - Business-audience activities (tools for brands or marketers, enterprise products) are flagged.
3. **Roles**: `primary`, `co_primary`, `partner`, `parent`, `agency`, `publisher`, `venue`, `incidental`. Only
   primary and co-primary brands get events. In "Agency bags mandate for Client" the client is primary. In "X signs
   ambassador for Y" Y is primary and X is parent. In "Club onboards Brand as official partner" the brand is primary
   (sponsor) and the club is partner.
4. **LLM fallback** (optional, `SIGNALS_LLM_PROVIDER=ollama`): only for pairs the rules mark uncertain (commercial
   words, brand in the title, no pattern).
   - Bounded: a per-cycle cap, a timeout, at most `SIGNALS_LLM_MAX_ATTEMPTS` with backoff, and results cached in
     `inference_cache`.
   - The output is validated against a closed vocabulary and must contain a verbatim quote that names the brand.
     LLM-only signals are at most moderate and need corroboration.
   - With Ollama unavailable, the rule result stands.
5. **Events**: a meaningful pair joins the same story's event of that brand (content hash or a duplicate link), or
   otherwise `assign_event(allow_single=True)`. If no similar event exists, this creates a **single-source** event
   (`origin='single_source'`). The old two-article rule no longer blocks events; similarity grouping still dedupes.
   A brand can have several distinct events.
6. **Eligibility** (`signals/eligibility.py`, pure, versioned policy `sp1-…`) for every event flagged
   `needs_evaluation`, re-evaluated every `SIGNALS_REEVALUATE_HOURS`:
   - **rejected**: no linked evidence; the brand is not responsible (agency, venue, publisher …); no meaningful
     signal; expired deadline or end date; newest evidence older than `SIGNALS_MAX_EVIDENCE_AGE_DAYS`.
   - **candidate** (pending), each with a reason:
     - inactive brand;
     - suspected duplicate brand (a name prefix of another linked brand);
     - provisional brand not named in the quote or title;
     - LLM-only single source;
     - single moderate source;
     - context signal without high confidence;
     - business-audience only.
   - **accepted**: a strong single source, or moderate signals from ≥ `SIGNALS_MODERATE_MIN_STORIES` independent
     stories. Syndicated copies (same content hash or duplicate links) count once.
   - **Evidence confidence** (`high` / `medium` / `low`) is a band, not a probability, and is kept separate from lead
     scores.
7. **Persisted on the event**:
   - `observed_fact` (the quote), `brand_role`, `classification_method`, `evidence_confidence`, `decision_reasons`,
     `policy_version`, `explicit_open_call`, `review_source='auto_policy'`, `evaluated_at`, `event_date` /
     `expires_at` from explicit text;
   - every status change is logged in `event_decisions` (actor `pipeline`).
   - `creator_collaboration_confirmed` is never set automatically.
8. **Matching**: a change in the accepted set queues one `rescore` job, which the matching worker runs. Scoring
   (`m15.1`):
   - inferred (not curated) industries count ×0.6 in category compatibility, and inferred-only niches count as
     hierarchical matches;
   - explanations quote the source and say "selected automatically, not reviewed by a person", with caveats for
     provisional brands and inferred industries.
   - Leads stay unique per (creator, event). Lead state rules (withdrawn or expired, CRM, feedback, notification
     cooldown) are unchanged.

## Manual decisions
- Accept or reject (`matching/review.py`, admin `POST /admin/signals/events/{id}/actions`, audited) sets
  `review_source='manual'`. The pipeline never changes those events again, so a manually rejected event is never
  re-accepted.
- `reconsider` returns the event to the automatic policy.
- Promoted agent candidates (`discovery_candidate`) are also left alone.

## Lead presentation
- `opportunity_kind` gains `open_call`: the source explicitly invites creators, but no reviewer confirmed it.
- `explicit_collaboration` still needs a reviewer.
- Lead detail shows the observed quote, "Selected by" (automatic policy with its confidence band, or a person) and the
  open-call note. The lead API adds `basis`.

## Observability
- `GET /admin/signals`: counts by signal type, strength and role; methods; events by status and source; pending
  reasons; identity conflicts; queue and errors; auto-policy lead counts; last cycle.
- `GET /admin/signals/events[?status&signal_type&review_source&q]` and `/{id}` (evidence quotes, decisions, leads).
- CLI: `python -m app.signals status|signals|events|event ID|run [--reclassify]`.
- Each cycle logs a `signals.cycle` line.

## Configuration
`SIGNALS_*` in `.env.example` and [../ARCHITECTURE.md](../ARCHITECTURE.md). Changing a policy value changes
`sp1-…`, which re-evaluates non-manual events. Changing the rules changes `sc1-…`, which re-classifies.

## Verification (2026-12-18)
- Tests: `tests/test_signals.py` (34), covering rules, roles, dates, eligibility, LLM validation, the DB lifecycle,
  syndication, idempotency, expiry, staleness, manual overrides, the unavailable provider, the lock, matching, the
  worker and admin. Full backend suite 912 passed, 5 skipped.
- Isolated live check `tests/signals_live_check.py` (`<db>_sig_live_test`, real models). An unseen synthetic brand
  goes through crawl → processor → discovery (provisional) → signal → one event (the syndicated copy joins and counts
  once) → accepted (high) → rescore → a lead for the beauty creator, none for the finance creator. A restart changes
  nothing.
- Dev data, before → after:
  - before: 0 events and 0 leads;
  - signals: 76 pairs classified, 29 with a signal (18 strong, 11 moderate);
  - events: 27, of which 14 accepted and 13 pending;
  - leads: 72 active and 50 withdrawn (after policy refinement), for 18 synthetic creators;
  - timing: the first cycle took 131 s (dominated by 3 CPU LLM calls); re-evaluation 0.24 s; rescore about 2.6 s.
- My manual reading of the 14 accepted events, which is not a measured accuracy: every quote is verbatim and the
  responsible brand is correct, but 4 are questionable creator opportunities:
  - Caelux (B2B solar partnership);
  - Apple (repair programmes);
  - Meta (teen safety features);
  - Google (Gemini agent; inferred industry `education` is wrong).

## Limitations
- Rules are English, title- and summary-only, and precision-leaning. Recall is unmeasured.
- Business-audience detection is a keyword cue.
- Large-platform product updates (Meta, Apple, Google) pass as product launches and match every tech creator.
- Duplicate-brand detection is a name-prefix heuristic and does not merge anything.
- Industries inferred in 15A can be wrong; they are down-weighted, not ignored.
- No relevance labels exist to calibrate the policy. The evidence confidence bands and thresholds are uncalibrated.
