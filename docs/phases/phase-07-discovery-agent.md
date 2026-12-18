# Phase 7: discovery agent

_Moved verbatim from the former CLAUDE.md. Read only when working on this area._


A **bounded, manually triggered** agent that researches the platform's stored and registered data and may
propose **at most one** evidence-backed brand event or potential sponsorship signal for **human review**.
Objective (stored on every run):

> Discover up to one new, evidence-backed brand event or potential sponsorship signal relevant to the categories
> of creators registered on our platform.

Finishing without a finding is a valid, expected outcome. **Not** in this phase: multi-agent orchestration,
brand enrichment, sponsorship probability, per-creator matching, outreach, negotiation, contracts, payments,
dashboards, publishing candidates to creators, or scheduled/continuous discovery.

### Architecture

```
python -m app.agents.discovery_agent --once          (manual; Compose service `discovery-agent`, profile agent)
  └─ DiscoveryAgent.run()  ── pg_try_advisory_lock(AGENT_RUN_LOCK_KEY): one run at a time (else exit 75)
       ├─ recover runs left 'running' by a killed process → failed "interrupted"
       ├─ agent_runs row (status running, provider, model, budgets)
       └─ loop (≤ AGENT_MAX_ITERATIONS model calls):
            budgets checked in code ─► LLM provider (Ollama local | mock) with tool schemas
            ─► exactly one tool call ─► schema validation (extra fields forbidden) ─► repeated-call check
            ─► per-tool budget ─► tool handler (fixed, parameterized application code)
            ─► agent_tool_calls trace row ─► bounded JSON result back to the model
          ends on: submit (completed) · finish (no_finding) · budget (budget_exhausted) · errors (failed)
LLM:  ollama service (profile llm, internal network only, no published port) ── qwen3:1.7b
```

| Module (`backend/app/agents/`) | Responsibility |
|---|---|
| `config.py` | `AgentSettings` (env only): providers, budgets, limits |
| `llm/base.py`, `llm/ollama.py`, `llm/mock.py` | Provider-neutral request/response types; Ollama `/api/chat` (native tools, `think: false`); scripted mock (tests) and `DemandProbePolicy` (CLI smoke test) |
| `search/` | `disabled` (default), `mock` (tests), `searxng` (JSON API of an instance you operate) |
| `schemas.py` | Pydantic inputs for every tool and the candidate submission |
| `signals.py` | Signal type vocabulary |
| `tools.py` | The tool registry and handlers |
| `ledger.py` | Per-run record of what tools returned (evidence refs, fetchable URLs, seen ids) |
| `validation.py` | Evidence verification, brand resolution, duplicate detection, candidate storage |
| `untrusted.py` | Cleaning/flagging/bounding of external text |
| `web.py` | HTML → text extraction (no rendering, no JavaScript) |
| `orchestrator.py` | The bounded loop, budgets, trace, run lifecycle |
| `discovery_agent.py` | CLI (`--once`) |
| `inspect.py`, `review.py`, `app/routers/discovery.py` | Read views, review CLI, admin-only read API |

**Why a custom loop and no framework:** one agent, one tool per turn, ten tools, hard budgets. A ~400-line loop
with Pydantic schemas keeps every limit and trace row in our own code and is fully testable with a scripted model.
LangChain, LangGraph, CrewAI and AutoGen would add large dependencies without a demonstrated need.

### LLM provider and local model

- `LLMProvider` protocol: `complete(LLMRequest) -> LLMResponse` (system, messages, tool specs, optional JSON
  schema, max output tokens, timeout, temperature 0). Implementations: `OllamaProvider` and `MockProvider`.
  A paid provider could be added later behind the same protocol; none is used or configured.
- **Model: `qwen3:1.7b`** (Ollama library, Q4_K_M GGUF), **Apache-2.0**. Chosen after inspecting the machine:
  Apple M1, 8 CPU cores, 8 GB RAM; Docker Desktop VM 3.83 GiB, of which the running stack already used ~1.8 GB.
  Sizes from the registry manifests: qwen3:0.6b 0.52 GB, **1.7b 1.36 GB**, 4b 2.5 GB (would not fit next to the
  stack). 1.7b is the largest that fits; 0.6b is the fallback (`OLLAMA_MODEL=qwen3:0.6b`).
- Runtime: `ollama/ollama:0.40.23` image (pinned), profile `llm`, `OLLAMA_NUM_PARALLEL=1`,
  `OLLAMA_MAX_LOADED_MODELS=1`, flash attention + q8_0 KV cache (halves KV memory), `num_ctx` 8192,
  `keep_alive` 5 m (the model is unloaded when idle). Weights live in the `ollama-models` volume.
  Inside Docker Desktop on macOS Ollama runs **on the CPU** (no Metal GPU in the Linux VM).
- **No chain-of-thought:** every request sends `"think": false`; the model is asked for one short `reason` per
  tool call, which is stored (≤ 200 chars) as the step `rationale`. Private reasoning is never requested or stored.
- Token accounting: per call `max(provider-reported, characters / 4)` for input and output (Ollama's prompt count
  excludes cached prefix tokens, so the estimate keeps the budget conservative). `estimated_cost` is NULL: local
  inference has no per-token price.

### Tools (the model's only capabilities)

| Tool | Does | Limits |
|---|---|---|
| `get_creator_demand` | Category counts of **onboarded** creators | Aggregates only; counts < `AGENT_DEMAND_MIN_COUNT` (3) shown as `<3`; no ids, names, emails, handles, audience sizes |
| `search_brands(query, limit)` | Active registered brands by normalized name/alias substring, domain or industry key | ≤ 10; returns `brand_id`s the model may cite |
| `search_articles(query, brand_id, date_from/to, similar_to_ref, limit)` | Full-text search (GIN index `ix_articles_fts`, `websearch_to_tsquery`, any word) and/or brand filter, date range, or pgvector neighbours of an article ref (same model + revision only) | ≤ 10; active sources only |
| `search_events(brand_id, query, date range, limit)` | Phase 6 event candidates with their representative article | ≤ 10 |
| `get_recent_source_articles(source_id, limit)` | Latest stored articles of an active source | ≤ 10 |
| `fetch_rss(source_id)` | `RssCrawler.crawl_one`: one **active registered `rss`** source, same advisory lock, due-ness (min interval × backoff), robots.txt, conditional GET, SSRF pinning and `crawl_runs` history as the worker | budget 5; `busy` / `not_due` make no request |
| `search_web(query, k)` | Search provider (default **disabled**) | budget 3; k ≤ 5; non-public result URLs dropped; results are leads only |
| `fetch_webpage(url)` | Readable text of a page | budget 5; **only URLs a tool returned in this run** (search results, stored article URLs, registered brand websites); crawler's SSRF-pinned fetcher, robots.txt, 2 MB, HTML only, no cookies/JS, 401/402/403/407/451 reported as restricted and never retried or bypassed |
| `submit_discovery_candidate(candidate)` | Validate and store one finding (see below) | ≤ 3 attempts; the run ends at the first stored one |
| `finish(outcome="no_finding", summary)` | End without a finding | |

There is no SQL, shell, filesystem, admin-API, arbitrary-HTTP or code-execution tool. The model never sees
database credentials, API keys, JWT secrets, creator identities or full external pages (tests assert this).

### Budgets (enforced in code)

| Budget | Default | Variable |
|---|---|---|
| Model iterations | 12 | `AGENT_MAX_ITERATIONS` |
| Tool calls (incl. rejected, failed, repeated) | 20 | `AGENT_MAX_TOOL_CALLS` |
| Web searches / RSS refreshes / page fetches | 3 / 5 / 5 | `AGENT_MAX_SEARCH_CALLS` / `AGENT_MAX_RSS_CALLS` / `AGENT_MAX_WEBPAGE_FETCHES` |
| Stored submissions | 1 (run ends) | `AGENT_MAX_SUBMISSIONS` (only 1 allowed) |
| Runtime | 300 s | `AGENT_MAX_RUNTIME_SECONDS` (also caps each model call's timeout) |
| Input / output tokens per run | 60 000 / 4 000 | `AGENT_MAX_INPUT_TOKENS` / `AGENT_MAX_OUTPUT_TOKENS` |
| Output tokens per call | 600 | `AGENT_MAX_OUTPUT_TOKENS_PER_CALL` |
| Tool result size | 4 000 chars | `AGENT_MAX_TOOL_RESULT_CHARS` (lists trimmed, JSON stays valid, `omitted_*` counts) |
| Consecutive invalid outputs (no tool call) | 3 | `AGENT_MAX_INVALID_OUTPUTS` |

Rules: one tool call per turn (extra calls are traced as `rejected`, not executed); an identical call (same tool
and arguments, ignoring `reason`) is not executed again (`duplicate_call`); failed calls consume budgets; a
transient model error is retried once. Context stays bounded: only the 3 most recent tool results are kept in full,
older ones are replaced by their one-line summary and refs (which remain citable).

### Prompt-injection protections (independent of the model)

- External text (titles, summaries, snippets, pages) is returned only in `untrusted_*` fields, cleaned (control
  and zero-width characters removed, chat-template markers like `<|im_start|>` and `<tool_call>` replaced),
  length-bounded, and flagged `possible_prompt_injection: true` when it contains instruction-like phrases.
- What actually stops an injected instruction is code: the fixed tool list, argument schemas, budgets, the fetch
  URL allow-list, SSRF/robots checks, and submission validation (an injected "submit X" fails because X is not in
  the evidence). Nothing in external content is executed; HTML is parsed, never rendered.

### Evidence validation, brand resolution and duplicates (`validation.py`)

- Evidence refs (`A`n stored article, `W`n fetched page, `S`n search result) are issued by tools; a submission may
  cite only refs from **this run**. Each excerpt must be a **verbatim** quote of the text the tool retrieved
  (comparison ignores case, whitespace and typographic quotes/dashes). At least one `A`/`W` item is required.
  URLs, titles, publication and retrieval times are copied from the tool result, never from the model.
- `brand_id` must have been returned by a tool in the run and the brand (name or alias) must appear in the cited
  evidence. A `proposed_brand_name` must appear in the evidence; it is resolved with the registry's
  `normalize_name`: one exact name/alias match → linked (`existing`), several → `ambiguous` with
  `possible_brand_ids`, none → `proposed`. **Brands are never created or merged.**
- `event_date` is kept only if it is a cited item's publication date or appears in the cited text;
  `proposed_brand_website` only if its domain matches a cited URL or appears in the text; otherwise dropped
  with a `validation_notes` entry. `existing_event_id` must have been returned by `search_events` and belong to the
  brand; if a cited article is a member of an event, that event is linked automatically.
- `sponsorship_confirmed` is always false on insert; the DB only allows it on `accepted` candidates, and the review
  CLI only for `influencer_campaign` / `public_creator_recruitment`.

| Outcome | Rule (same brand identity, non-rejected candidates) |
|---|---|
| **duplicate** (refused, nothing stored) | a cited normalized URL is already evidence; or same article `content_hash`; or embedding cosine ≥ 0.95; or same event with no new evidence URL |
| **additional evidence** | same event as an existing candidate with new URLs → evidence rows added to that candidate |
| **related / ambiguous** | cosine 0.75–0.95 → stored, with a "possibly the same finding as …" note for the reviewer |
| **new event** | otherwise → `finding_kind` `new_event` (or `existing_event_evidence` when linked to a Phase 6 event) |

Concurrency: submissions take `pg_advisory_xact_lock(0x5349_4441_0003)`, and the partial unique index
`uq_discovery_candidates_dedup_key` (sha256 of brand identity + event id or primary evidence URL, excluding rejected
rows) is the backstop. Rejected candidates never block rediscovery.

### Schema (migration `0006`, additive)

| Table | Key columns / constraints |
|---|---|
| `agent_runs` | `agent_type` (`outbound_discovery`), `objective`, `status` (`pending|running|completed|no_finding|budget_exhausted|failed`), `provider`, `model`, `search_provider`, `budgets` jsonb, `started_at`, `finished_at` (NULL exactly while pending/running), `termination_reason`, `decision_summary`, `tool_call_count`, `model_call_count`, `invalid_output_count`, `input_tokens`, `output_tokens`, `estimated_cost` (NULL for local), `error_message` |
| `agent_tool_calls` | run FK (CASCADE), `sequence` (UNIQUE per run), `step_type` (`tool_call|invalid_output|finish`), `tool_name`, sanitized `arguments` jsonb (≤ 2 KB), `rationale`, `status` (`ok|error|rejected|budget_exceeded|duplicate_call`), bounded `result_summary`, `evidence_refs`, `duration_ms`, `created_at` |
| `discovery_candidates` | run FK, `brand_id` (nullable FK), `brand_resolution` (`existing|proposed|ambiguous`; `existing ⇔ brand_id`), `possible_brand_ids`, `proposed_brand_name` / normalized / website, `title`, `observed_fact`, `signal_type`, `opportunity_hypothesis`, `relevant_creator_categories` (≥ 1), `sponsorship_confirmed` (default false), `status` (`pending_review|accepted|rejected|duplicate`), `finding_kind` (`new_event|existing_event_evidence`), `event_id`, `event_date`, `dedup_key`, `validation_notes`, `review_notes`, `reviewed_at`, timestamps |
| `discovery_evidence` | candidate FK (CASCADE), `agent_tool_call_id` (the call that retrieved it), `article_id`, `source_id`, `evidence_type` (`stored_article|webpage|search_result`), `url`, `normalized_url` (UNIQUE per candidate), `source_title`, `published_at`, `retrieved_at`, `excerpt` (≤ 500), `supports_claim` |

Plus `ix_articles_fts` (GIN, `to_tsvector('english', title || ' ' || summary)`). All shared platform data, no
`user_id`. Signal types: `product_launch`, `marketing_campaign`, `influencer_campaign`, `brand_partnership`,
`funding_announcement`, `market_expansion`, `seasonal_promotion`, `public_creator_recruitment`, `other`.

### Running it (manual only)

```bash
# Local model (once): start Ollama (internal network only) and pull the model (~1.4 GB)
docker compose --profile llm up -d ollama
docker compose exec ollama ollama pull qwen3:1.7b
# One discovery run (exit 0 completed/no_finding, 2 budget_exhausted, 1 failed, 75 another run active)
docker compose --profile agent run --rm discovery-agent
# Without a model: fixed mock policy (reads demand, one search, finishes without a finding)
docker compose --profile agent run --rm -e LLM_PROVIDER=mock discovery-agent
# Inspect and review
docker compose exec backend python -m app.agents.review runs
docker compose exec backend python -m app.agents.review run <run-id>          # full trace
docker compose exec backend python -m app.agents.review candidates --status pending_review
docker compose exec backend python -m app.agents.review candidate <id>        # with evidence
docker compose exec backend python -m app.agents.review decide <id> reject --notes "not a brand event"
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" http://localhost:8000/discovery/candidates   # admin-only, read-only
curl -s -H "X-Admin-API-Key: $ADMIN_API_KEY" http://localhost:8000/agent-runs/<run-id>
docker compose stop ollama          # free ~1.5 GB RAM when not using the agent
```

Admin API (backend port only, `X-Admin-API-Key`; the Next.js proxy refuses the header): `GET /discovery/candidates`
(`status`, `limit`, `offset`), `GET /discovery/candidates/{id}` (with evidence), `GET /agent-runs`,
`GET /agent-runs/{id}` (with trace and candidate ids). No write endpoints.

**Future scheduling (not enabled):** run the same `--once` command from an external scheduler (cron, a Compose
service with a long sleep, or a Postgres-backed job table), keeping the run lock, and only after reviewing
candidate quality and false-positive rates. Concurrency of several agents would need per-objective locks and
shared rate limits for web access.

### Tests

- `tests/test_agent_tools.py`, `tests/test_agent_loop.py` (in the default suite and CI; scripted mock LLM, mocked
  HTTP/DNS via `httpx.MockTransport` and fake resolvers, mock search, synthetic data in `_test`): creator-demand
  privacy, every tool, fetch allow-list, SSRF, robots, paywall/403, non-HTML and JS-only pages, RSS active-only /
  interval / lock, search providers (disabled, mock, SearXNG parsing and errors), untrusted-text handling, injection
  in articles and pages, evidence verification (unknown refs, fabricated quotes, snippet-only), brand
  resolution (existing, proposed, ambiguous, unseen ids, unmentioned brands), date/website dropping, duplicates (URL,
  content hash, semantic, related, event additional evidence, rejected not blocking, 4 concurrent submissions → 1
  row), DB invariants, Ollama request/response/error handling, the loop (happy path and trace, no finding, unknown
  tools, invalid arguments, forbidden fields, repeated calls, one call per turn, per-tool and global budgets,
  runtime, tokens, invalid outputs, JSON-text tool calls, transient/permanent model errors, tool crashes, crash
  recovery, run lock, stale runs, context compaction, bounded results, no secrets or identities sent to the model),
  CLI exit codes, admin endpoints, review rules.
- `tests/test_agent_llm.py`: opt-in real model (`RUN_LLM_TESTS=1`, needs Ollama), synthetic fixtures; asserts the
  run is bounded, fully traced and that anything stored passed validation.

### Verification (2026-12-17)

**Machine and model:** Apple M1, 8 cores, 8 GB RAM; Docker VM 3.83 GiB. `ollama/ollama:0.40.23`, `qwen3:1.7b`
(Ollama id `8f68893c685c`, Q4_K_M, 2.0 B parameters incl. embeddings, 40 960-token native context, Apache-2.0 per
`ollama show --license`), 1.3 GB on disk in `ollama-models`. Ollama peaked at **1.94 GiB** RAM during a run (so
`frontend` and `article-processor` were stopped during the runs and restarted afterwards). CPU only: a tool-choice
turn with a ~2.3–2.6 k-token prompt took **9–15 s**; turns that generate 300–600 tokens took **45–160 s**.

**Real data** (dev database: 112 stored articles from Social Samosa and The Hindu: Business, 3 registered brands,
aggregated demand technology 11 / health & wellness 7, search disabled). 11 runs, **0 candidates stored**:

| Run | Settings | Outcome |
|---|---|---|
| mock `DemandProbePolicy` | defaults | `no_finding` in 3 steps (demand → article search → finish) |
| real model, first two | defaults | `budget_exhausted`: the model kept calling `search_brands` with an invented `brand_name` parameter; run 2 showed repeats being caught as `duplicate_call` |
| real model, after fixes | defaults / probes | correct sequences (`search_brands` → `search_web` (disabled) → `get_creator_demand` → `search_articles` returning 5 real articles as A1–A5), then a 327-token reply that Ollama returned with **empty content and no tool call** (`finish_reason=stop`), then per-call timeouts; ended `failed (model_error)` at **300.1 s** or `budget_exhausted` |
| real model, 1200 s budget | `AGENT_MAX_RUNTIME_SECONDS=1200`, `LLM_TIMEOUT_SECONDS=400` | same pattern: three empty ~330–410-token replies → `failed (too_many_invalid_outputs)` after 454 s |

Three of the real-model runs were diagnostic probes (2–5 iterations, one with an alternative schema) run through the
same agent code. Across all runs the trace has 71 steps: 20 ok, 38 rejected (invalid arguments, mostly invented ids
such as `brand_id: "brand"` or `source_id: "registered_source_id"`, or no tool call), 7 duplicate calls, 6 errors
(web search disabled). Every run terminated by itself and every limit held.

Changes made because of these runs (all model-independent, all covered by tests): repeated calls are detected on the
raw arguments before validation; invalid-argument errors list the expected parameters; model-facing schemas are
flattened (`anyOf [X, null]` → X) with `reason` last (with `reason` first, qwen3:1.7b invented parameter names);
the opening message lists active registered sources with their ids and article results include `source_id`
(previously no tool exposed source ids); the invalid-output limit counts **consecutive** replies (the model narrates
between tool calls); empty replies are traced with finish reason and token count; per-call latency is logged.

**Conclusion:** the agent executes end to end with a real local model and terminates correctly without a finding,
within budget, with a complete trace. It has **not** produced a candidate with the real model: on this hardware
`qwen3:1.7b` does not complete the multi-step research (and the 112 real articles mention none of the registered
brands). The candidate path (validation, brand resolution, duplicates, storage) is verified by the deterministic
tests with a scripted model on synthetic data only. Real-model candidate quality is **unverified**.

**Opt-in real-model test** (`tests/test_agent_llm.py`, synthetic fixtures in `_test`, 600 s budget): **passed** in
338 s. The model ran 12 steps (brand search, disabled web search, an article search with no matches, invalid
`search_events` arguments, three repeats caught as `duplicate_call`, a `fetch_rss` of the synthetic source whose
connection the test suite's network guard blocked, then three empty replies) and ended
`failed (too_many_invalid_outputs)`, bounded, fully traced, with nothing stored.


