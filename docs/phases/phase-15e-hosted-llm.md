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
- Default models in that file are `gemini-3.5-flash-lite` (classification/enrichment) and `gemini-3.6-flash`
  (agent), with `GEMINI_THINKING_LEVEL=minimal`. Both are listed "Free of charge" on the free tier of the official
  pricing page as of 2026-12-19. That page shows no free-tier RPM/RPD for text models, so the actual limits are
  per project in AI Studio. Re-check with `gemini_check --list` before changing models.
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

## Limitations
- Free-tier quotas are per Google Cloud project and are not published per model in the docs. The local limits are
  conservative guesses: tune them to the limits AI Studio shows.
- Rate-limit messages from the provider are classified by text ("per day"/"daily"/`quota_exceeded`). An
  unrecognised daily-quota message is treated as a per-minute limit: the gate cools down and the call is not
  repeated in a loop.
- Pacing is per process, not global. The shared daily limits are global.
- Thought signatures are kept in memory only, so a restarted agent run starts a new conversation (runs are already
  restart-safe: an interrupted run is marked `interrupted`).
