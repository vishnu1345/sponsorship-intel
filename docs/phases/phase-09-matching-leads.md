# Phase 9: matching and leads

_Moved verbatim from the former CLAUDE.md. Read only when working on this area._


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


