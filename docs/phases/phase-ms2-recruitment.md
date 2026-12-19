# MS2 direct creator recruitment

MS2 adds the `recruitment_discovery` source adapter to the [MS1 evidence layer](phase-ms1-unified-evidence.md).
The adapter records internal findings. Creator recommendations and digests continue to use their existing pipelines.
The CLI's eligibility proposal is advisory and does not write approval or publication state.

## Discovery and evidence

- The planner reads only aggregate categories of active, onboarded, non-synthetic creators. It prioritizes their
  categories, rotates fixed niche and intent templates by coverage and cooldown, and defaults to India. Small
  categories contribute their taxonomy label without a count. Configured categories scope a run. Search queries
  contain controlled vocabulary and configured geography, with no profile text or creator identifiers.
- The private SearXNG provider uses the existing retry, interval and PostgreSQL search-cache wrappers. Search results
  suggest URLs. The adapter verifies recruitment wording on fetched HTTPS pages and looks for publisher-authored
  calls or applications. It rejects employment postings, access walls, unsupported pages and apparent secondary
  reporting. The fetcher rechecks destination safety, robots rules and rate limits on page redirects.
- Evidence metadata stores publisher and any explicitly labelled agency client, collaboration type, platform, niche,
  geography, requirements, deadline, application link and supporting quotes. Unknowns stay absent. Application links
  come from visible, relevant calls to action on the source to a same-site application or recognized hosted form.
  A relevant embedded form can use the source URL. The adapter does not submit forms or verify acceptance with a test
  application.
- Deterministic extraction runs first. Optional Gemini fills eligible unknown fields from public page text only.
  It shares the model's existing request and token budgets and adds a recruitment-only cap. It cannot decide identity,
  verification, eligibility, or publication. Evidence quotes must match whole visible source sentences for model-filled
  claims. Paid requires explicit payment wording and the MS1 identity and evidence guards. Product exchange is
  `barter`, an explicit product gift is `gifted`, and sale-linked compensation is `affiliate_commission`.
  Hedged pay can be `unknown`. An absent compensation statement is `unspecified`. Agency evidence can
  retain a quoted payment statement while the indirect signal has no verified brand payment classification.
- Legacy news remains on MS1. A revisited listing uses its existing evidence identity and records content revisions.
  Copies recognized by MS1 fingerprints for the same publisher and campaign can attach as supporting evidence.
  Across publishers, this requires an exact fingerprint and the same application link.
  Separate listings on a brand site remain separate when there is insufficient evidence that they describe the same
  campaign. Agency publishers remain separate from client brand identities, even for a client named on the page.

## Lifecycle and execution

An explicit future deadline or a current application statement can establish an active campaign. Standing
program language can establish evergreen availability. Closure or a past deadline expires a listing. Dated old
announcements without current evidence are historical. Other findings stay ambiguous. Explicit deadlines expire on
the next enabled worker tick or evidence lifecycle refresh. Active, evergreen and ambiguous pages have independent
recheck intervals. Consecutive 404/410 or loss of recruitment wording can withdraw a finding. Robots, access and
transport failures defer revalidation. A changed first-party page updates its current terms, including removing stale
payment claims and requirements.

The default budget is six queries with up to eight results per query, 20 content HTTP attempts (including redirects
and retries), and 900 seconds of processing time. Revalidation gets up to five initial slots inside the content
budget. The existing provider limits upstream search attempts per logical query. Robots requests use a strict cache
for each run and the shared safe transport. The adapter caps content attempts at 300 per day and charges them as
they occur. The runner uses a database lease, defers failed runs with backoff, and checkpoints pending URLs, recent
observations and query coverage. The CLI and worker use the same runner and settings.

With the search profile already configured as described in [Development](../DEVELOPMENT.md), a manual local run is:

```sh
docker compose --profile recruitment build recruitment-worker
docker compose --profile recruitment run --rm --no-deps recruitment-worker python -m app.recruitment plan
docker compose --profile recruitment run --rm --no-deps recruitment-worker python -m app.recruitment enable
docker compose --profile recruitment run --rm --no-deps -e EVIDENCE_ADAPTERS_ENABLED=true recruitment-worker \
  python -m app.recruitment run --categories beauty,fitness,fashion,technology --max-searches 4 --max-fetches 12 --llm off
docker compose --profile recruitment run --rm --no-deps recruitment-worker python -m app.recruitment stats
docker compose --profile recruitment run --rm --no-deps recruitment-worker python -m app.recruitment disable
```

Use `findings --json`, `finding <uuid>`, `coverage`, `rejected`, and `usage` for inspection. For scheduled
runs, configure the search provider and `EVIDENCE_ADAPTERS_ENABLED=true`, explicitly enable the adapter row,
and start `docker compose --profile recruitment up -d recruitment-worker`. Omitting the Compose profile keeps
the worker out of the regular stack. The master switch and the adapter's database flag both default to off.
The disable command stops future claims. Use the master kill list for an environment-wide override.

## Migration and limits

Migration `0023` adds availability, revalidation fields and a partial due-date index, and permits the metered
`recruitment` purpose. Its downgrade removes recruitment usage rows and lifecycle data. Migration `0024` widens
the compensation vocabulary to distinguish barter. Its downgrade converts barter to the previous gifted category.
News mirroring, pilot controls and synthetic evidence isolation remain in place.

Static public pages with clear English recruitment wording work best. Login and consent walls, social posts and
JavaScript-only content are inaccessible to this adapter. Ambiguous ownership, vague dates, and missing payment
or application terms remain review items. Reworded copies can escape fingerprint deduplication. Search engine
coverage, form availability and page-owner claims still need review. No automated creator publication is enabled.

## Local experiment, 2026-12-19

All four scoped categories had demand from active, onboarded creators. Fashion met the
aggregation threshold. The other categories provided their labels alone.

| Search sent to private SearXNG | Outcome |
| --- | --- |
| `beauty brand looking for creators to collaborate India` | 6 results |
| `fitness brand looking for creators to collaborate India` | 6 results |
| `fashion brand looking for creators to collaborate India` | 6 results |
| `tech brand looking for creators to collaborate India` | Upstream error |
| `beauty brand influencer collaboration apply India` | Upstream error |
| `tech brand influencer collaboration apply India` | Upstream error during follow-up |

The discovery pass attempted 12 page requests and received 11 pages. The revalidation pass fetched four of those
pages again. The initial pass rejected eight candidates. Three lacked recruitment language, three lacked
first-party recruitment evidence, one lacked a named publisher, and one returned HTTP 403. Inspection of all
four initially accepted pages found two third-party roundups and a guide that linked to the Metabu application.
The extractor was tightened and all three records were withdrawn as editorial references on revalidation.

| Fetched page | Reviewed outcome |
| --- | --- |
| [Metabu application](https://metabucosmetics.com/influencers) | Evergreen recruitment form |
| [Metabu creator guide](https://metabucosmetics.com/journal/how-to-collaborate-with-makeup-brands-india) | Duplicate reference to the same application, withdrawn |
| [InfluencerMetric fashion roundup](https://influencermetric.in/blog/fashion-brands-collaborate-small-influencers-india) | Third-party roundup, withdrawn |
| [InfluencerMetric beauty roundup](https://influencermetric.in/blog/beauty-skincare-brands-collaboration-india) | Third-party roundup, withdrawn |
| [Collabr beauty search](https://collabr.in/search?categories=Beauty) | Named publisher could not be extracted |
| [Collabstr India creator directory](https://collabstr.com/top-influencers/user-generated-content/in/india), [Hypee article](https://www.hypee.co.in/brands-looking-for-influencers), [CollabZap home](https://collabzap.com/) | Insufficient first-party recruitment evidence |
| [Collabr home](https://collabr.in/), [Grynow fitness article](https://www.grynow.in/blog/how-brands-collaborate-with-fitness-influencers-in-india.html), [CollabLocal home](https://www.collablocal.in/) | No recruitment language verified |

[Feedspot's fitness list](https://influencers.feedspot.com/indian_fitness_instagram_influencers/) returned HTTP 403.
The reviewed result was **one publisher and one evergreen application, zero dated active campaigns**. Metabu's
page says “Paid campaigns, free-product barter, your own commission code. No follower minimum.” The signal
records mixed compensation as unknown for a specific collaboration. The site identity was apparent, but MS1 did
not resolve it to a registry brand. No reviewed result had multiple competing registry matches. The signal
remains internal with `creator_eligibility='not_evaluated'`.

Gemini used three calls, 4,147 input tokens and 231 output tokens, with no metered failures, rate limits or quota
refusals. Mean latency was 1,096 ms and maximum latency was 1,142 ms. Revalidation ran with inference off. No further attempt was made after both technology queries failed.
The adapter was disabled again after each run.
