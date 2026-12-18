# Phase 15D: pipeline reliability, fair scheduling, explainability, test-data isolation

Completes the outstanding Phase 15 requirements on top of 15A–15C, reusing the existing workers, queues and agent.
Migration `0017` (additive): `users.is_synthetic`, table `creator_match_requests`.

## Event-driven creator matching
- `POST /users/profile` (onboarding or changed categories / audience size / description) and
  `PUT /creators/me/matching-profile` (changed keywords / niches) call `matching.requests.request_match` in the same
  transaction. No inference in the HTTP request: it only upserts one **pending** row per creator (partial unique index),
  merging reasons, counting `edits` and pushing `not_before` by `MATCHING_REQUEST_COALESCE_SECONDS` (rapid edits →
  one run). Unchanged matching inputs (fingerprint of categories, keywords, description, audience size, niches) queue
  nothing; display name / handle edits are not matching inputs.
- The matching-worker polls requests every `JOB_POLL_SECONDS` (`jobs.wait_and_run(tick=…)`): recovers expired leases,
  claims due rows (`FOR UPDATE SKIP LOCKED`, lease), and runs `MatchingService.run(trigger="creator", creator_ids=…)`
  under the existing matching advisory lock (never concurrent with a full run). Creator/event embeddings are refreshed
  inside that run through article-processor `/embed-documents` (asynchronous to the request).
- Stale protection: a request finishing on a profile that changed meanwhile is recorded `superseded`; the newer pending
  request then runs. Matching runs are serialized, and each run reads the current profile, so an older run cannot
  overwrite newer results. Failures retry with backoff (`MATCHING_REQUEST_MAX_ATTEMPTS`), then `failed`.
- The scheduled full reconciliation (`MATCHING_INTERVAL_SECONDS`) and admin re-score jobs are unchanged.

## Fair research scheduling
- Kinds are grouped: `urgent` (identity_resolution, event_investigation), `enrichment` (brand_enrichment,
  opportunity_validation), `discovery` (brand_discovery, niche_discovery), `sources` (source_discovery).
- Tasks at or above `RESEARCH_URGENT_PRIORITY` (admin requests, 90) are claimed first. Otherwise a group is chosen by
  smooth weighted round-robin over the groups that have due work (`RESEARCH_FAIR_SHARES`, state row
  `pipeline_state.research_fair_state` locked `FOR UPDATE`, so several workers share one schedule); empty groups give
  their turn away. Within a group: `priority + min(AGING_MAX, AGING_PER_HOUR × hours waited)`, then age.
- Leases, retries, dedup keys and cooldowns are unchanged. When a search provider is configured but its gate is open,
  only search-free kinds are claimed and the planner skips search kinds (`skipped_no_search`).
- `RESEARCH_EMPTY_STREAK_PAUSE` is now implemented: after that many consecutive no-finding tasks the cycle interval
  doubles per further streak, capped at `RESEARCH_EMPTY_PAUSE_MAX_FACTOR`; any finding resets it.

## Cold-start niche discovery
- Demand aggregation excludes synthetic and inactive accounts. With ≥ `RESEARCH_DEMAND_MIN_COUNT` genuine creators in
  a category the niche task carries the aggregate count and keywords shared by at least that many creators (k-anonymous).
  Below the threshold (even one creator) a **label-only** task is planned (`{category, label, cold_start: true}`):
  public taxonomy label only, no counts, keywords, descriptions, handles or emails. Tasks are shared by all creators of
  the category (dedup key per category) and global discovery is planned as before.

## Providers: health, gates, configurations
- `app/providers.py`: one in-memory gate per provider per worker (`ollama`, `search`, `embeddings`): 2 consecutive
  provider failures (timeouts, connection errors, 5xx, 429) open it for 60 s (doubling to 30 min), then one trial call.
  Invalid model output is not a provider failure. Disabled providers are never called. Workers probe Ollama
  (`/api/tags`, model present), SearXNG (`/healthz`) and the embedding service at start-up and persist states to
  `pipeline_state` (`provider:<name>:<worker>`), shown in `GET /admin/pipeline-health` and on `/admin/health`.
- Gated call sites: signals LLM fallback (deferred, no attempt used), brand enrichment LLM (bounded attempts still
  count), research agent follow-up (`agent: provider_unavailable`), search (`ResilientSearchProvider`), matching
  embedding refresh (semantic recorded as missing, rules still apply).
- `config/minimal.env` (deterministic only, console email) and `config/full-intelligence.env` (profiles `llm,search`,
  local Ollama for signals / enrichment / pitch / research agent, private SearXNG, console email) layer over `.env`:
  `docker compose --env-file .env --env-file config/full-intelligence.env up -d`. Email stays simulated in both.

## Recommendation explainability (`m15.3`, rationale `r1`)
- `matching.scoring.build_rationale` stores `score_breakdown.rationale` for every evaluated pair, eligible or not:
  basis (`niche_or_keyword` / `semantic_relevance` / `curated_industry_fit` / `corroborated_industry_fit`), each
  scoring input actually used with its value and threshold (semantic cosine score, category mapping weight and
  industry source, matched niches/keywords), event facts (signal, audience, marketing relevance, review source),
  business-audience fit and exclusion reasons (`{code, label}`) for withdrawn/ineligible leads. Built only from the
  scoring inputs; no generated text. Lead detail (`GET /creators/me/leads/{id}`) returns it and the page shows
  "Recommendation basis" (and "Why it is not recommended now" for withdrawn leads). CRM, pitches, feedback and
  notification history are untouched.

## Semantic evaluation
- `python -m app.evaluation.quality --embeddings http://article-processor:8001 --thresholds …` embeds the compatibility
  cases with the **active** model (same text builders as live matching, `matching.inputs.creator_text/event_text`) and
  reports eligibility P/R/F1, NDCG@3 and MRR per threshold for all cases, the development subset and 8 held-out cases
  (`holdout_15d`, written and labelled before the comparison). Synthetic, author-labelled data: regression signals,
  not live accuracy.
- Result (MiniLM-L12 multilingual, 14 events / 45 pairs; cosine range 0.07–0.50): precision 1.0 at every threshold;
  recall 0.609 at 30–40 and 0.565 at 45–60 (development 0.556 → 0.444; held-out 0.643 at every threshold); NDCG@3 and
  MRR 1.0 throughout. The threshold stays **45**: lowering it to 40 gains one development pair, with no held-out
  difference, and the dataset is too small to justify a change.

## Synthetic / test accounts
- `users.is_synthetic` (default false) is set only explicitly: `python -m app.admin_cli mark-synthetic|unmark-synthetic
  --email …` (audited), `list-synthetic`, and the e2e fixtures. Never inferred from email domains; nothing is deleted.
- Excluded from research demand, admin overview creator counts (`synthetic_accounts` reported separately) and lead counts
  in the admin signals views. Synthetic creators are still matched (e2e flows need leads).

## Verification (2026-12-19)
- Backend `pytest -W error`: full suite green after fixes; `tests/test_phase15d.py` 24 tests (onboarding and profile
  triggers, coalescing, superseded runs, retries, lock contention, fair shares under sustained enrichment load, urgent
  priority, aging, search-unavailable claiming, idle back-off, cold-start and k-anonymous niches, synthetic exclusion,
  provider gates and probes, embedding outage, pipeline-health API, rationale persistence and tenant isolation, agent
  ingestion → discovery → eligibility → lead, fabricated ids / repeated calls / invalid output, provider failure
  gating, and two SIGKILL tests). Frontend: tsc, lint, 74 Vitest tests, production build.
- Kill/restart: a child process claims a matching request (or research task), commits part of its effects and is
  SIGKILLed; the orphaned lease is not reclaimed until it expires, then recovery re-runs it exactly once (attempt 2)
  with identical leads / no duplicate articles.
- Onboarding → leads through the real API and matching-worker loop (isolated e2e DB, no embedding service): HTTP
  19–36 ms; request → active leads 11.5–14.9 s (dominated by the 10 s coalesce window and the 5 s poll).
- Playwright: `e2e/admin-intel.spec.ts` (synthetic admin: signals, research, health incl. pipeline health) and
  `e2e/research.spec.ts` pass on the e2e profile.
- Live research (dev data; `config/full-intelligence.env`, SearXNG + qwen3:1.7b on CPU, 3 bounded `--once` cycles,
  11 tasks). The fair scheduler served urgent, enrichment and discovery groups alternately (state after cycle 1:
  urgent 4, discovery 4, enrichment 3). Findings: 1 new article (KFC India event investigation); official websites
  verified for AAAI, Hungama, Toyota and JioStar. Niche discovery ran for the first time (Fashion, Travel, and the
  label-only cold-start Lifestyle and Fitness tasks: 12 results each, every fetched page older than the evidence
  window, no finding). Global discovery (admin-requested, priority 90; enqueued through the same `planner.enqueue`
  as the admin route) ran: 6 results, 4 fetched, all outside the evidence window, no finding.
- Live agent: started after every no-finding task, but on the 3.8 GB Docker VM Ollama's runner was OOM-killed while
  loading the model (HTTP 500) in cycles 1–2. The gate opened after 2 failures and allowed one trial per cooldown
  (no retry loop). With the e2e stack stopped and `OLLAMA_NUM_CTX=6144`, one run executed for real: model turn 1
  (116 s) called `search_articles` (5 stored articles), then the next model call timed out (120 s, then 63 s within
  the 300 s run budget); terminated `model_error`, nothing stored. No agent-originated finding was produced live;
  the agent ingestion → discovery → eligibility → lead path is verified only with the scripted test model.
- Dev data after the 15D restart: reconciliation on `m15.3` persisted rationale on all 163 leads (20 active: 15
  `semantic_relevance`, 5 `corroborated_industry_fit`).

## Limitations
- The research agent's `fetch_webpage` reads `article:published_time` / `<time>` dates, not JSON-LD; pages dated only
  in JSON-LD are rejected (`no_publication_date`) on the agent path (the deterministic workflow reads JSON-LD).
- Provider gates are per worker process and in memory (persisted only for visibility); a restart resets them.
- Event-driven matching latency is bounded below by the coalesce window plus the poll interval.
- Global discovery tasks (priority 30) overtake fresh label-only niche tasks (45) only after ~15 h of waiting; admin
  requests are immediate.
- `next dev` reports instant-navigation validation notices on `/admin/signals` and `/admin/research` (dev-only, not
  runtime errors); not addressed here.
