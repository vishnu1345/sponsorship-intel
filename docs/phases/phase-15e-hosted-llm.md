# Phase 15E — Hosted LLM provider (Gemini free tier) for public research

Why: on the 8 GB development machine (3.8 GB Docker VM) containerised Ollama was OOM-killed or timed out (phase-15d).
Gemini's free tier now powers the existing intelligence engine for **public** work. Ollama and the disabled modes are
unchanged, and production can choose any provider per purpose.

Nothing new was added on top of the existing system. It still uses the same `LLMProvider` interface, `DiscoveryAgent`
orchestration, tool registry and argument validation, evidence validation (`submit_candidate`), research workflows,
provider gates (15D) and deterministic fallbacks. There is no SDK dependency: the provider calls the official REST API
through the pinned `httpx`.

## Provider (`app/agents/llm/gemini.py`)
- Endpoint: `POST {GEMINI_BASE_URL}/models/{model}:generateContent`, with `GEMINI_BASE_URL` defaulting to
  `https://generativelanguage.googleapis.com/v1beta`. The key goes only in the `x-goog-api-key` header. It never
  appears in a URL, log, error, prompt or response (`SecretStr` in settings).
- Mapping:
  - The system prompt becomes `systemInstruction`.
  - Tools become `functionDeclarations[].parametersJsonSchema` (the existing Pydantic JSON schemas), with
    `toolConfig.functionCallingConfig.mode=AUTO`.
  - Assistant tool calls become `role:model` `functionCall` parts. Tool results become `role:user`
    `functionResponse` parts, each carrying the call `id`.
  - `response_schema` becomes `responseMimeType: application/json` plus `responseJsonSchema`.
- Thought signatures (Gemini 3+) are kept as opaque `ToolCall.provider_data` and sent back unchanged with the call.
  They are never stored or logged. `thought` parts (reasoning summaries) are dropped.
- Usage: input = `promptTokenCount + toolUsePromptTokenCount`; output = `candidatesTokenCount + thoughtsTokenCount`.
  Thinking counts toward `maxOutputTokens`, which is why `GEMINI_MIN_OUTPUT_TOKENS` sets a floor under each call.
- Error mapping:

| Condition | Result |
|---|---|
| Timeout, transport error, HTTP 5xx | transient `LLMError` (the agent retries once; signals/enrichment use their bounded attempts) |
| 429 per minute | `LLMError("rate limit")`: the gate records a failure and cools down; there is no immediate retry |
| 429 per day / `quota_exceeded` | `QuotaExhausted`: work is deferred |
| 401 / 402 / 403 (incl. `FREE_TIER_VERIFICATION_REQUIRED`, billing) | "unavailable", non-transient. **Never** an upgrade, billing or other paid path. |
| 404 | model not served to this project |
| 400 | rejected request |
| `MALFORMED_FUNCTION_CALL` / `UNEXPECTED_TOOL_CALL` / `TOO_MANY_TOOL_CALLS` | no tool calls, counted as an invalid output by the agent |
| `promptFeedback.blockReason` / safety finish with no output | non-transient `LLMError` |

- Pacing: `GEMINI_MIN_INTERVAL_SECONDS` (default 6 s, per process) keeps a worker under free-tier per-minute limits.

## Per-purpose configuration (`app/agents/llm/factory.py`)
| Purpose | Switch | Model | Data sent |
|---|---|---|---|
| research agent | `RESEARCH_AGENT_PROVIDER=gemini` (research-worker) | `RESEARCH_AGENT_GEMINI_MODEL` → `GEMINI_MODEL` | public research brief (niche label / brand name / query), stored public news, search results, SSRF-fetched public pages, registered brand facts; creator demand as **category labels only** (`agent_public_only`) |
| signal classification | `SIGNALS_LLM_PROVIDER=gemini` (article-processor) | `SIGNALS_GEMINI_MODEL` → `GEMINI_MODEL` | brand name + public article title/summary |
| brand enrichment | `BRAND_ENRICHMENT_LLM_PROVIDER=gemini` (article-processor) | `BRAND_ENRICHMENT_GEMINI_MODEL` → `GEMINI_MODEL` | brand name + public news excerpts + taxonomy keys |
| pitch drafting | `PITCH_LLM_PROVIDER` accepts only `ollama` / `disabled` | — | private creator data: **never hosted** (validation rejects `gemini`) |

- Model IDs are configuration, not code constants. Code default is empty, and a missing key or model leaves the
  purpose on its deterministic path, never a failing call.
- `python -m app.agents.llm.gemini_check [--list]` checks each configured purpose against `GET models/{id}`, and
  `--list` lists the models served to the key. Neither generates content.
- Worker start-up registers a `gemini` gate with the same probe. It shows in `/admin/pipeline-health` and `/admin/health`.
- The signal classification version includes the active model, so switching provider or model reclassifies through the
  existing versioning.
- Circuit gates are per provider (`gate("gemini")` vs `gate("ollama")`), so a Gemini rate limit never pauses Ollama
  and vice versa.

## Quotas, budgets, usage (`app/agents/llm/usage.py`, migration `0018`, table `llm_usage`)
- `MeteredProvider` wraps the hosted provider for one purpose. Before each call it reserves a request under an
  advisory lock: daily requests, daily tokens and the purpose cap are shared across all workers through the database.
  When any of them is used up it raises `QuotaExhausted` **without sending anything**.
- The quota day is midnight America/Los_Angeles, matching the provider's daily reset.
- One `llm_usage` row per (day, provider, model, purpose) holds counts only: requests, input/output tokens, failures,
  rate-limited, local quota refusals, latency total/max/count. There is no content and no identifiers.
  `GET /admin/pipeline-health` → `llm_usage_today` reports these together with the configured limits.
- On quota exhaustion:
  - Signals: the pair keeps its rule result and is retried after the backoff, with **no attempt used**.
  - Enrichment: the brand is not marked enriched, is retried on a later cycle, and **no attempt is used**.
  - Research agent: the service checks the remaining quota before a run (`agent: quota_exhausted`; the deterministic
    workflow result stands). A run that hits the limit mid-way ends `failed / quota_exhausted`.
  - A provider 429 also records a gate failure. A local limit does not.
- Per-task budgets are the existing agent budgets (iterations, tool calls, searches, fetches, runtime, input/output
  tokens), plus `GEMINI_PURPOSE_DAILY_REQUESTS`.

## Privacy and data policy
Free-tier content may be used by Google to improve its products ("Used to improve our products: Yes" on the pricing
page). Therefore:
1. Only public research data is sent (see table). Creator identities, handles, emails, profiles, notes, CRM, pitches
   and platform statistics are not sent. `get_creator_demand` in public-only mode returns labels without counts.
2. `OutboundGuard` checks every request body before sending:
   - E-mail addresses are redacted.
   - A request containing the value of any secret-named environment variable (`*KEY*`, `*SECRET*`, `*TOKEN*`,
     `*PASSWORD*`, `DATABASE_URL`, ≥12 chars) is refused (`OutboundRefused`), and nothing is sent.
3. Fetched content and model output stay untrusted: tool arguments are validated by the registry, outputs by the
   closed vocabularies, and findings by evidence validation.

## Configurations
- `config/cloud-intelligence.env` sets `COMPOSE_PROFILES=search` (SearXNG only, **no Ollama**) and Gemini for
  research/signals/enrichment. Embeddings stay local in article-processor. It also sets `PITCH_LLM_PROVIDER=disabled`
  and console email.
- The file uses `gemini-3.5-flash-lite` for every purpose, with `GEMINI_THINKING_LEVEL=minimal`. It is listed
  "Free of charge" on the free tier of the official pricing page as of 2026-12-19. `gemini-3.6-flash` is also
  free, but it took 37 s for a trivial prompt and returned 503s in live tests; `gemini-3.8-flash` returned 503
  "high demand". That page shows no free-tier RPM/RPD for text models, so the actual limits are
  per project in AI Studio. Re-check with `gemini_check --list` before changing models.
- Budgets in the file are deliberately conservative: 100 requests / 300k tokens per (Pacific) day, split
  `research_agent:50,signals:30,enrichment:20`; per agent run `AGENT_MAX_ITERATIONS=10`,
  `AGENT_MAX_INPUT_TOKENS=40000`, `AGENT_MAX_TOOL_RESULT_CHARS=3000`. Compose now passes the `AGENT_MAX_*` run
  budgets to research-worker, where research tasks run the agent.
- `config/minimal.env` and `config/full-intelligence.env` are unchanged.

## Setup (operator)
1. Create a key in Google AI Studio (aistudio.google.com → API keys) on a project **without billing**. Restrict it
   to the Generative Language API if offered. A new key may return 401 for about a minute.
2. Add `GEMINI_API_KEY=...` to the git-ignored `.env` with an editor. Don't paste it into a shell command, a
   committed file or a chat.
3. Rebuild and start:
   - `docker compose --env-file .env --env-file config/cloud-intelligence.env build research-worker article-processor`
   - `docker compose --env-file .env --env-file config/cloud-intelligence.env up -d`
4. Check: `docker compose --env-file .env --env-file config/cloud-intelligence.env exec research-worker python -m app.agents.llm.gemini_check`

## Tests
`tests/test_gemini.py` uses mocked HTTP only: no network and no key. It covers:
- request mapping, thought-signature round trip, JSON-schema output, thought parts dropped;
- every error class, malformed/unknown/schema-invalid tool calls in a full agent run, evidence-validated submission;
- secret refusal and e-mail redaction;
- labels-only demand, pitch provider rejection;
- daily, token and purpose limits with usage/latency rows;
- quota deferral without attempts for signals and enrichment, per-provider gates, the pipeline-health usage block.

## Live verification (2026-12-19, free-tier key, `gemini-3.5-flash-lite`)
- `gemini_check`: key valid; all configured models served.
- A two-turn function-calling smoke test passed: thought signatures were returned and accepted, and the
  `functionResponse` turn with role `user` was accepted.
- First live cycle: every agent call got `400 INVALID_ARGUMENT`. The cause was an existing schema bug:
  `_inline_refs` stripped every `title` key, which also removed the candidate's `title` property while leaving it
  in `required`. Ollama ignored it; Gemini validates schemas. After the fix the full tool set is accepted. The
  circuit gate opened after the failures, as designed.
- Second cycle: six admin-priority tasks (niches Fashion/Fitness/Beauty, events TVS Motor funding and L&T Finance
  campaign, one global discovery query). Each ran its deterministic workflow first; the agent followed up only
  because that workflow found nothing.

| Metric | Deterministic workflows | Gemini agent | Earlier Ollama agent (qwen3:1.7b, 18 runs) |
|---|---|---|---|
| Outcome | 6/6 `no_finding` (and 6/6 in the first cycle) | 4 candidates submitted, 1 no finding, 1 failed (503 twice, after its one retry) | 0 candidates: 9 model errors, 2 too many invalid outputs, 7 budget exhausted |
| Tool calls | — | 36 in total, 33 accepted; 2 schema-invalid submissions were corrected on the next turn, 1 repeated call was refused; no unknown tools | — |
| Latency | 11–30 s per task (search + fetch) | 1.1–10.2 s per model call (mean 4.7 s); 20–52 s per run | timeouts at 120–300 s |
| Tokens | 0 | 38 model calls; 16k–39k input and 177–966 output tokens per run (173k / 3.5k in total; prompts grow with each tool result) | — |

- Evidence quality (all 4 candidates are `pending_review`, `sponsorship_confirmed=false`; the validator dropped an
  unsupported event date and an unsupported website):
  1. **Lifestyle × Sharvari sale campaign** (`new_event`, from a fetched afaqs page). This is a genuine additional
     discovery: the article had been stored by RSS a day earlier with **no brand linked** (the generic name
     "Lifestyle" was not resolved deterministically).
  2. **NikeSKIMS India launch** (`existing_event_evidence`): accurate and verbatim-supported, but only a weak
     creator-marketing signal. The creator categories are over-broad (fashion, fitness, health, sports).
  3. **L&T Finance tagline** and 4. **TVS Motor ₹500 cr Times Cricket stake** (`existing_event_evidence`): both
     accurate, but each re-cites the event's **same single source**. The task asked for independent corroboration,
     so they add no new evidence. Their categories (e.g. lifestyle/technology for a lender, entertainment for a
     cricket stake) are loose.
- Summary: tool calling works reliably and the shared evidence validation held. There was one real additional
  discovery. Corroboration tasks still find no independent sources, mostly because search returned none and the
  agent used no web search in these runs (stored articles only). Human review stays required.
- Not live-tested: signal classification and brand enrichment on Gemini. Both are covered by mocked tests only; the
  article-processor was not switched to the cloud config during verification.

## Agent findings in the automatic pipeline (follow-up after the first live runs)
Why every Gemini candidate needed human review: `submit_discovery_candidate` wrote only to the legacy Phase 7
queue (`discovery_candidates`, `pending_review`). The automatic Phase 15 chain (mentions → `article_brands` →
signals → events → eligibility → leads) never saw agent evidence. The only exception was fetched pages, which the
research task ingested as ordinary articles.

Changes (migration `0019`, `app/agents/routing.py`):
- **Task-specific success criteria** (`TaskSpec`, research tasks only; manual discovery-agent runs keep the legacy
  queue):
  - *Corroboration* (event investigation) requires at least one cited article/page that is not one of the event's
    articles **and** comes from a different source and web domain, published within `RESEARCH_MAX_PAGE_AGE_DAYS`
    (45) of the event's own coverage. An older page about another launch by the same brand is refused.
  - *Discovery* (niche / global) requires an unregistered brand or an article not yet linked to the cited brand.
  - Anything else is refused with the reason and requirement (nothing stored; at most 3 submission attempts per
    run). The agent can keep looking or finish.
  - Research results record `submissions` separately from `useful_findings`. A task is `succeeded` only with a
    useful finding.
- **Routing**: a useful finding is stored with status `routed`. For every cited stored article, the brand name is
  located **verbatim** in the article's own title, summary or full text and recorded as a mention
  (`article_entities.extraction_method = 'agent_evidence'`, `unresolved`). From there the existing policies decide:
  `relink` links registered names, 15A brand discovery evaluates unregistered names (its intake now reads agent
  mentions), and signals and eligibility classify and decide as for any linked pair. Nothing is accepted because an
  agent said so. Pages fetched in the run are routed again after the task ingests them. Agent mentions and their
  links survive article reprocessing.
- **Search guidance**: the first runs made no `search_web` calls. The system prompt's "suggested approach" named
  only stored-data tools, and the brief stated no success requirement. The prompt now names `search_web` →
  `fetch_webpage` for when stored articles cannot satisfy the task, and each task states its requirement. Searching
  is not forced.
- **Token reduction**: the first turn of each run is ~10k characters, resent every turn (system 2.0k, tool schemas
  7.0k, source list 0.7k), and up to three recent tool results of ≤4,000 chars ride along. Research tasks now hide
  the tools they can't use (RSS refresh/source articles; creator demand for corroboration; about 1.3k chars) and the
  source list that only those tools need. The cloud config caps tool results at 3,000 chars and sets
  `AGENT_MAX_ITERATIONS=10` and `AGENT_MAX_INPUT_TOKENS=40000` (now passed through Compose). Evidence is still
  verified against the full stored/fetched text.
- **Missed brand linkage (Lifestyle)**: the article was stored with **no mentions at all**, because the small spaCy
  model labels "Lifestyle" as PERSON and only ORG/PRODUCT spans become brand candidates. This was not specific to
  that campaign. A PERSON/NORP/FAC/WORK_OF_ART span followed by a possessive commercial phrase ("X’s latest sale
  campaign", "X’s new collection/stores/range/tagline"…) is now an organization mention (`PIPELINE_VERSION p6.2`);
  places and "X’s ambassador" are excluded. 15A gains the matching `possessive_commercial` marketing cue
  (`rules-2`). Registration is still decided by the 15A policy. Older articles benefit only when reprocessed; a
  name that NER does not tag at all ("Nykaa ropes in …" gives no entity) is still missed.

## Follow-up live verification (2026-12-19, cloud config, Ollama stopped)
- **Providers**: startup probes on article-processor and research-worker: `gemini ok`, `search ok`, `ollama
  disabled`. Ollama was stopped (`docker compose stop ollama`).
- **Signals and enrichment on Gemini**: three pairs were classified by `gemini-3.5-flash-lite`. WhatsApp and Muse
  were each `product_launch`/moderate with a verbatim quote, and no call failed. 21 more pairs were deferred at the
  per-cycle LLM cap and kept rule results. One brand enrichment ran (Instagram, industry `technology_software`,
  stored as `inferred`). Usage: signals 5 requests / 968 tokens, enrichment 1 / 227.
- **Fallback**: `python -m app.signals run --reclassify` with Gemini unreachable (`GEMINI_BASE_URL` to an `.invalid`
  host) made 2 failed calls, opened the circuit, and classified all 449 pairs with rules (64 meaningful, cycle `ok`).
  With an empty key the provider is not configured and no LLM call is attempted.
- **Agent runs** (4 tasks, `live15e-3:*`). Searching happened in every run: 6 `search_web`, 5 `fetch_webpage`
  (1 refused as an unseen URL, 1 HTTP 403 not bypassed).

  | task | tools | outcome | input / output tokens |
  |---|---|---|---|
  | niche discovery (fashion) | 4 (2 web searches) | no_finding (nothing verifiable) | 12,697 / 200 |
  | global discovery (celebrity campaigns) | 5 (1 search, 1 fetch) | no_finding (Pirelli page had no publication date, so it was not usable) | 17,989 / 296 |
  | corroborate Disney Consumer Products (Marvel launch) | 9 (2 searches, 3 fetches, 2 submissions) | routed, but the page was a July 2026 Spider-Man release, not the same launch, and ingestion dropped it as outside the evidence window. This led to the time-window rule above (added after this run). | 31,987 / 1,049 |
  | corroborate WhatsApp (SIM binding) | 6 (1 search, 1 fetch, 1 submission) | routed: TechCrunch article on Muse launching in India, ingested, agent mention linked to WhatsApp | 24,213 / 581 |

  Average input per run: 21.7k tokens (first cycle: about 27k per run for 6 runs, 164k in total).
- **Downstream (automatic)**: the processor kept the agent mention and linked it, and signals classified the six
  brands on the TechCrunch article. The event builder made new candidate events for Meta (product_launch) and Muse
  (market_expansion), each single-source moderate. It did **not** attach the article to the WhatsApp SIM-binding
  event, because it is about a different announcement. No live run reached an accepted event or a lead.
  That path is covered by `test_routed_second_publisher_corroborates_event_to_acceptance_and_leads`: a moderate
  single-source candidate becomes `accepted` (`corroborated`) and gets a creator lead after an agent-routed
  second-publisher article.

## Corroboration is decided by event grouping (migration `0020`)
The submission check (another publisher and domain, within the time window) only decides whether a finding is
*routed*. Whether it corroborates the **same commercial event** is decided afterwards by the existing grouping and
deduplication. `routing.confirm_corroborations` runs every research-worker cycle; it is database-only, with no
LLM or fetch.
- The candidate records the investigated event (`discovery_candidates.event_id`).
- **corroborated**: a cited article joined that event (`event_articles`, via embedding grouping or the duplicate
  rules) and is a different story from every other member. Stories are compared by Phase 6 duplicate links and
  content hash, the same story keys eligibility counts, and the article must come from another publisher. The
  research task then becomes `succeeded` with `result.agent.corroboration = corroborated`.
- **not_corroborated**: the coverage was grouped into a different event of the brand, is a copy of the event's
  story or from the same publisher, was never stored (undated / outside the window), or was not grouped within 48 h.
- Until then a corroboration task finishes as its deterministic outcome with `corroboration: pending`. Discovery
  tasks still succeed when routed.
- Tests: `test_corroboration_is_confirmed_only_when_grouping_adds_an_independent_story_to_the_event` and the
  not-corroborated cases (different event, syndicated copy, bounded wait).

## Bounded reprocessing with the improved extraction (2026-12-19)
`python -m app.workers.article_processor --once --reprocess-stale --since-days 14 --limit 300 --unlinked-only`
re-queues only recent articles with no brand link, newest first. It ran once on the development data with
`SIGNALS_LLM_PROVIDER=off` and enrichment LLM off (0 Gemini calls):
- 296 re-queued, 297 processed, 0 failed.
- The commercial-possessive rule recovered "Lifestyle" (Lifestyle's latest sale campaign). It also recovered
  "FabriCare" (FabriCare's new campaign), a case the rule was not written for.
- 15A registered both: FabriCare `website_verified`, Lifestyle `provisional`. Relink added 2 links and signals
  created 2 candidate marketing-campaign events.

## Limitations
- Usefulness checks at submission are structural. The same-event decision depends on embedding grouping within
  `EVENT_WINDOW_HOURS`, so a genuinely corroborating story that grouping misses is `not_corroborated` after 48 h.
- Website verification can attach the wrong same-named company. In development, "PRP Group" (Indian PR consultancy)
  was verified against an Indonesian manufacturer's site and "QUEO" against a Colombian firm. Treat
  `website_verified` as "a site with that name answered", not identity proof.
- Free-tier quotas are per Google Cloud project and are not published per model in the docs. The local limits are
  conservative guesses: tune them to the limits AI Studio shows.
- Rate-limit messages from the provider are classified by text ("per day"/"daily"/`quota_exceeded`). An
  unrecognised daily-quota message is treated as a per-minute limit: the gate cools down and the call is not
  repeated in a loop.
- Pacing is per process, not global. The shared daily limits are global.
- Thought signatures are kept in memory only, so a restarted agent run starts a new conversation (runs are already
  restart-safe: an interrupted run is marked `interrupted`).
