# Known limitations

_Moved verbatim from the former CLAUDE.md._

## Known limitations

- Phase 10 (contacts and CRM):
  - **Contacts are manual/seed only.** No crawler, agent or enrichment provider writes contacts yet; real contacts
    exist only for Mamaearth and boAt (support channels and official social profiles: neither publishes a
    partnership contact on the pages checked; Zivame's site refused verification, so it has none). Source
    verification is a one-time manual observation; nothing re-checks it, so contacts simply turn stale after 90 days.
  - **No deliverability or identity checks:** syntax and domain policy only; personal webmail domains are refused by a
    fixed list. A named person or role is accepted only with a source URL, but the source itself is not fetched.
  - **Suitability is a fixed ordering** by documented purpose (not learned, not a probability of a reply).
  - **CRM:** one shared stage per brand (no per-opportunity stages, no deals, no reminders, no Kanban); contact dates
    are creator-reported; notes have no full-text search or export; the contacts rate limit and the leads rate limit
    are in-process (reset on restart, per API process).
  - **Frontend:** no settings UI for the matching profile; logos are loaded from registry URLs (none are seeded);
    the detail page reads the breakdown structure of scoring version m9.1.

- Dev-only setup: Next.js runs `next dev`; no production frontend image or reverse proxy yet.
- Auth is development-grade (see "Development-only security limitations" and "Future production improvements").
- `notes` is a temporary demo model.
- Instagram data is self-reported only; no verified Instagram connection. Legal pages are placeholders.
- No profile settings/edit UI (the API supports updates). No re-acceptance flow for new terms versions.
- Registry: admin access is a single temporary shared key (no per-admin identity, roles, rotation or audit log);
  no admin UI, no merge/delete endpoints, no change history; possible duplicates are only reported.
  `canonical_domain` keeps subdomains (no public-suffix list). Name search is a normalized substring match
  (no fuzzy/phonetic matching). Seed URLs were verified once and may go stale. Nothing fetches sources yet;
  robots.txt, terms, rate limiting and fetch-time SSRF protection are enforced by the Phase 5 RSS crawler.
- RSS crawler:
  - **Network security:** egress is not restricted at the network layer. The SSRF guard is in the
    application, and the worker shares the Compose network with Postgres and the backend. Production
    should run it in an egress-only network with a deny-by-default firewall or egress proxy. DNS uses
    the container resolver (no DNSSEC). Robots and politeness state are in process memory.
  - **Data and dedup:** no cross-domain, syndicated or semantic dedup; `http` and `https` variants of
    one URL are distinct. Summaries come from feed text only (no page fetch). Atom entries without
    `<published>` get NULL dates.
  - **Operations:** no retention policy for `articles` and `crawl_runs`; no metrics or alerting
    beyond logs and `crawl_runs`; synchronous and single process.
  - **Terms of use:** each site's terms are not checked automatically. An admin must review them
    before registering a feed.
- Article processing:
  - **Thresholds are uncalibrated** (0.95 duplicates, 0.75 events, 72 h windows): only a small synthetic probe and
    the 112 real articles support them. Event candidates are unverified and must never be shown as sponsorship
    opportunities.
  - **NER quality:** `en_core_web_sm` is small and English-only; it often tags brands as PERSON, misses Indian
    company names and tags noise (`AI`, `EU`, `CMO`) as organizations. Registered brands rely on the matcher.
    Hindi/Hinglish text is not handled.
  - **Brand matching:** exact names/aliases only (no fuzzy matching, transliteration or possessive variants in NER
    spans). Single-word brands written in lowercase (`mamaearth`) are not matched; a brand named after a common word
    (e.g. "Apple") would still match the capitalized word. Re-processing does not remove an event membership whose
    brand link disappeared after a registry edit.
  - **Embeddings:** title + feed summary only (no article body); 256-token limit (MiniLM) / 128 (multilingual);
    persist transactions are serialized by one advisory lock.
  - **Operations:** the `processor` image is large (CPU torch, 2.2 GB); weights download from the Hugging Face Hub on
    first start; no retention policy for derived tables; `processing_attempts` counts every claim (a manual reset to
    `pending` does not zero it, `--retry-failed`/`--reprocess-stale` do).

- Dashboard and admin (Phase 14):
  - One admin role (no per-action permissions); the audit log has no retention policy and the UI shows only the latest entries.
  - Jobs only complete while the matching/rss worker containers run; a job queued with no worker stays `queued`. Job results are counts only;
    a crashed worker's job is failed as `worker_interrupted` after 30 minutes. The audit row for a brand/source write is a second commit,
    so a crash between the two can lose the audit row (the write itself is never lost).
  - Brand/source admin screens edit core fields only (industries/business-model terms remain API-managed). Read state is per opportunity, not per notification.
  - The admin "re-score" job is a full matching run for all creators. Dev-mode Next.js logs "instant navigation" validation warnings for the client-rendered pages.
  - Not verified live: the crawl job against real feeds (only through unit tests with a fake crawler); the rescore job was run end to end on synthetic e2e data.

- Feedback and outcomes (Phase 13):
  - Self-reported and unverified; no reminders (prompts appear only when the lead page is opened); one current relevance and one
    current outcome per lead (older values live in the history); outcomes are per lead while the CRM stage is per brand.
  - Pre-`0012` relevance history rows have no score snapshot. Feedback is not used for ranking or learning (FEEDBACK_LEARNING.md).
  - History is capped to the newest 50 in the API; the lead list shows `unsure` only as stored data (no badge).

- Pitch drafts (Phase 12):
  - **Small local model:** qwen3:1.7b drafts can be generic or stiff and are slow on CPU-only hosts (tens of seconds). Validation blocks
    unsupported numbers/links/claims, not every awkward or subtly wrong sentence: creators must review. A conservative template is the fallback.
  - **Memory/time on small hosts:** with the default `OLLAMA_NUM_CTX=8192` the Ollama runner was OOM-killed on a 4 GB Docker VM
    shared with the other services; `OLLAMA_NUM_CTX=3072` produced a real draft in ~42 s. A 90 s budget can time out on such hosts
    (raise `PITCH_LLM_TIMEOUT_SECONDS`); the creator then gets the template or keeps the existing draft.
  - **Constrained JSON decoding** (Ollama `format` schema) stalled/timed out on the CPU-only Docker VM, so it is off by default.
  - Generation is request-scoped (not a queue); concurrency cap and rate limiter are per API process. One current draft per lead,
    no draft history; the audience figure is self-reported. Real-model quality was checked on synthetic data only.

- Digests and notifications (Phase 11):
  - **Email is development-grade:** only the console simulator and a plain SMTP client (tested against a local fake
    server and Mailpit). No production provider, SPF/DKIM/DMARC setup, bounce/complaint handling or suppression feedback.
    A server-accepted email (`sent`) does not prove inbox placement.
  - **Delivery guarantees:** no exactly-once claim. A crash between the SMTP reply and the outcome commit, or a dropped
    connection during DATA, leaves the delivery `unknown` (not retried, cooldown not moved, so the lead may reappear). A
    consent withdrawal that lands after the delivery was marked `sending` (seconds) cannot stop that email.
  - **Unsubscribe tokens** are stateless and never expire (so old emails keep working); rotating `JWT_SECRET` invalidates
    them. The public unsubscribe endpoint is rate limited per client address in process memory only.
  - **Selection:** min score and max leads are operator settings (not per user); "unchanged" is a material-field hash, not
    a semantic diff; creators in the `contacted`/`awaiting_reply`/`interested` CRM stages are deliberately not re-notified.
  - **Operations:** no retention for digests/notifications/deliveries; a single poll tick (default 60 s) bounds delivery
    precision; no metrics/alerting beyond logs and the delivery tables; timezone names come from the platform tz database.
- **Pipeline reliability (Phase 15D, phase-15d):**
  - The research agent reads page dates from `article:published_time` / `<time>` only (not JSON-LD); such pages are
    rejected on the agent path. The local model needs ~2.5 GB free Docker memory; on a 4 GB VM it can be OOM-killed
    (seen during verification: Ollama HTTP 500, gate opened, no doomed retries).
  - Provider gates are per process and in memory; matching-request latency is at least the coalesce window plus the
    poll interval; global discovery (priority 30) overtakes fresh niche tasks only after ~15 h of aging.
  - Semantic threshold comparison uses 14 synthetic events / 45 pairs (8 held out); not live accuracy.
  - Synthetic marking is manual; legacy dev accounts are unmarked pending an owner decision.
  - `next dev` instant-navigation validation notices on `/admin/signals` and `/admin/research` (dev-only).
- **Research, sources, quality (Phase 15C, phase-15c):**
  - Signal/audience/relevance cues are English lexicons; passive ambassador phrasing, "co-branded campaign" and
    first-product launches are missed; multilingual articles are not classified. Measured only on a synthetic,
    author-labelled 62-case dataset; live precision/recall is unmeasured.
  - Search depends on public engines behind the private SearXNG, which may block or rate-limit automated queries;
    results vary. Pages without machine-readable dates, or that return 403/429, are skipped.
  - Full text only where robots.txt allows and the page is not marked paywalled; extraction is JSON-LD /
    `<article>` heuristics.
  - Auto-merge is deliberately conservative (dataset recall 0.4); most duplicates wait for admin review.
  - Without creator embeddings, the rationale requirement leaves few leads (compatibility recall 0.33 on the dataset).
- **Signals, events, eligibility (Phase 15B, phase-15b):**
  - Deterministic English rules over title + summary only (no full text); recall is unmeasured and precision was only
    read manually on a small sample. Policy thresholds and evidence-confidence bands are uncalibrated.
  - Business-audience (B2B) detection is a keyword cue; large-platform product updates pass as product launches.
  - Duplicate-brand detection is a name-prefix heuristic (pending only, never merged); inferred industries are
    down-weighted, not verified. Open calls are detected from text and never set the reviewer-confirmed flag.
- **Brand discovery (Phase 15A, phase-15a):**
  - Filtering is deterministic English rules over small-model NER; it favours precision, so many real brands stay
    `uncertain` until more commercial-context evidence arrives, and some non-brands (agencies, venues, teams) register.
  - Registration identity is article evidence only; website verification needs a search provider (disabled by default)
    and only accepts domains whose first label equals the compacted name.
  - Inferred industries/niches (rules or local LLM) can be wrong and are labelled `inferred`; nothing is verified by them.
  - Same-name different organizations are kept apart only when the registry or rules see a conflict; ambiguous names wait
    for an admin decision (no automatic merge).
- **Hosted LLM (Phase 15E, phase-15e):** Gemini free-tier quotas are per project and unpublished per model; local limits (`GEMINI_DAILY_*`) are conservative defaults to tune. Free-tier prompts may be used by Google, so only public data is sent (enforced by caller choice + outbound guard, not by a full DLP). Daily-quota 429s are recognised by message text; pacing is per process. Live results are in phase-15e. Agent findings are routed into the automatic pipeline only when they meet a task-specific usefulness rule (independent publisher within the event's time window / new brand or unlinked article). Whether cited coverage concerns the same announcement is decided by event clustering, not the agent. NER still misses brand names spaCy does not tag at all. A corroboration counts only when event grouping adds the story to the investigated event within 48 h. Website verification can attach a same-named but unrelated company (seen with PRP Group and QUEO in development).
- **Private pilot (PILOT.md):** single VM, no high availability or backups beyond the disk. Behind the HTTPS proxy all clients share the per-IP auth rate-limit bucket (the per-account login limit still applies). Inbox placement with a free-mail sender through Brevo is not guaranteed. A fresh pilot database starts with only the seed registry, so early digests may be status-only.
- **Multi-source evidence (MS1, phase-ms1):** near-duplicate/syndication detection is a simhash heuristic over a bounded recent window, so reworded copies of one source can still count as independent; identity resolution uses names, aliases, domains, country and category only; evidence quality and freshness bands are uncalibrated; no creator-visible output, API or UI exists for the new tables (CLI only); findings from the opt-in MS2 recruitment adapter also stay internal; creator-reported outcomes are not fed from private feedback.

- **Direct creator recruitment (MS2):** Static, publicly accessible recruitment pages only. Rules favor explicit English wording and leave weak identity, availability, and compensation evidence unresolved. Fingerprints can miss rewritten copies, and a linked form does not establish whether submissions are being accepted. Search coverage depends on the configured provider.

- **Affiliate and agency intelligence (MS6):** Governed public-page source grants only. Network APIs need separate account/permission/cost review. English rules, capped HTML and per-source card layouts limit recall. Unresolved client brands, ambiguous application state, source-dependent rates and named creators without explicit platform handles stay internal for review. See [MS6 feasibility and local evaluation](phases/phase-ms6-partnerships.md).
