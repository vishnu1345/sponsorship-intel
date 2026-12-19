# MS5 official brand website monitoring

MS5 adds an optional, internal website-monitoring adapter (`official_website_monitor`) using the existing PostgreSQL registry, MS1 evidence and sponsorship signals, the shared safe-fetch gateway and leased adapter runner. The master switch and adapter row default to disabled. No creator-facing publication policy is added.

## Identity, scope and access

A reviewed `MONITOR_DOMAINS` grant is necessary before any request. Every domain must resolve through the existing registry to one active curated or website-verified brand with an official HTTPS website and matching canonical domain. Ambiguous, provisional, conflicting, merged and inactive identities have no monitoring access. Grants are exact host names with the `www` equivalent. `MONITOR_PATH_GRANTS` optionally limits a domain to approved path prefixes. `MONITOR_SEEDS` optionally specifies reviewed starting pages. Otherwise the official home page is used. Review terms and permitted retention before granting access, and remove grants when terms change. The operator is responsible for obtaining permission where required.

Discovery uses same-site public navigation and page links, JSON-LD product URLs and sitemaps advertised in robots.txt. Sitemap indexes and URL sets are parsed with an XML size/entry cap and entity/DOCTYPE rejection. Queryless URLs are preferred; known tracking keys are removed and only bounded numeric Shopify sitemap cursor parameters are retained. Credentials, unsafe hosts, cross-domain redirects, account/cart/payment paths, signed query links and non-HTML media/document assets are excluded. Redirects, DNS and all HTTP hops are checked by the pinned safe transport. Robots requests are strictly checked and metered. The five-second request interval and shared per-host delay apply to content, redirects and robots traffic; stricter crawl delays are respected. No browser automation, JavaScript execution, form submission, login or CAPTCHA solving is involved.

## Persistence and change interpretation

Migration `0028` adds `monitor_pages` (per-brand target, current/previous normalized snapshots, validators, status, schedule and failure counters) and `monitor_changes` (bounded history of additions, modifications, observed removals and confirmed page disappearance). Its foreign keys enforce synthetic isolation and remove page state when its evidence is deleted. MS5-owned signals with their final evidence deleted are withdrawn by a database trigger. Brand identity, legacy events, RSS evidence, relationships, contacts and prior adapters retain their existing models.

HTML is parsed with visible-content extraction shared with MS2. Selected visible link labels, product names and SKUs from JSON-LD, canonical URLs, explicit announcements and first-party recruitment/affiliate/ambassador statements and requirements form a sorted, bounded snapshot. Navigation, hidden content, cookie prompts, timestamps, contacts and tracking parameters are excluded from content fingerprints; prices, inventory and changing display metadata are deliberately outside the detector. No raw page HTML is stored. A maximum of 120 normalized items and 20,000 evidence characters are retained per page, plus the previous snapshot and at most 300 change records. Truncated item sets cannot establish a listing removal. Product or collection addition records a newly observed listing. It does not establish a release or sale date.

The first successful crawl, recovery of a withdrawn page, and a changed extractor version establish a baseline. A stable observation generates no new change or signal. Subsequent meaningful additions/modifications are stored with the old and current observed dates, the item before/after, source URL and supporting text. Only explicit launch wording supports `product_launch`; campaign announcements support `marketing_campaign`; qualified first-party calls use the existing MS2 rules for recruitment, affiliate and ambassador statements, including explicit follower requirements and deliverables. Campaign mentions with ambiguous wording can receive an optional bounded Gemini YES/NO interpretation using an already observed public quote and the existing metered research-agent purpose. It cannot infer payment or publish findings. Gemini defaults to zero calls. Compensation stays unknown in MS5 and publication/effective dates are never inferred. Historical context and all creator-related findings stay `not_evaluated`.

Same normalized item keys and explicit application URLs are reused across pages to deduplicate claims at brand level. Canonical/redirect aliases are resolved within the grant. Repeated observed wording and cosmetic changes create no extra signals. A change signal supported by multiple pages survives withdrawal of one source; losing final support withdraws it. Explicit program deadlines are respected and current standing program support is revalidated, with a 60-day observation window for undated signals. A listing removed from a particular page says nothing about its global availability. Two consecutive 404/410 responses establish page removal. Transient/network, access/robots and parse failures defer the next attempt without treating the page as removed. A 401, 403 or 429 also defers the affected domain. Grant withdrawal or invalid identity retires its MS5 pages, evidence and claims, and retains earlier adapters' data.

## Operator commands and budgets

Set the ignored `.env` file or pass explicit environment overrides. The default budget is 60 HTTP attempts per run, 250 per 24-hour quota window, 12 domains per run, 12 HTTP attempts per domain per run, 40 target URLs per brand and a 600-second wall-clock budget. Every HTTP hop counts, including robots, redirects and retries. Scheduling uses a persistent due timestamp per page and a round-robin domain checkpoint. Default intervals are 24 hours (ordinary pages), six hours (partnership pages) and 30 minutes (worker ticks). `schedule` sets a per-page interval in minutes (minimum 60). `run --repeat` is a bounded diagnostic that rechecks successful HTML pages before their normal due time; failed pages remain on backoff. Conditional ETag/Last-Modified validators are sent only with a matching snapshot version. A 304 updates revalidation without a change. Expiry/permission cleanup works even with discovery disabled.

```sh
docker compose --profile monitor build monitor-worker
docker compose --profile monitor run --rm --no-deps monitor-worker python -m app.monitor status
docker compose --profile monitor run --rm --no-deps monitor-worker python -m app.monitor enable
docker compose --profile monitor run --rm --no-deps -e EVIDENCE_ADAPTERS_ENABLED=true monitor-worker python -m app.monitor run
docker compose --profile monitor run --rm --no-deps monitor-worker python -m app.monitor pages
docker compose --profile monitor run --rm --no-deps monitor-worker python -m app.monitor page <page-uuid>
docker compose --profile monitor run --rm --no-deps monitor-worker python -m app.monitor changes
docker compose --profile monitor run --rm --no-deps monitor-worker python -m app.monitor signals
docker compose --profile monitor run --rm --no-deps monitor-worker python -m app.monitor schedule <page-uuid> 360
docker compose --profile monitor run --rm --no-deps monitor-worker python -m app.monitor disable
docker compose --profile monitor run --rm --no-deps monitor-worker python -m app.monitor prune
```

`status` shows the grants, identity coverage, run history and quota/optional inference counters; `page` includes snapshots and revision dates; `pages` includes failure/validator state. `remove <page-uuid>` deletes the MS5 capture and its change history with signal withdrawal. Revoke the domain or path grant for permanent source removal. Manual schedule/remove/prune refuse changes while an adapter lease is active. Start the optional local worker only when its grants and adapter state are configured.

## Live cohort review, 2026-12-19

The development registry contained three curated canonical Indian-brand sites. For the experiment we populated a separate PostgreSQL database (`sponsorship_intel_ms5_live`) with 15 manually reviewed Indian brand identities using official sources, including the three existing curated brands. No existing tenant or brand registry data was changed. All five granted websites independently resolved to the cohort registry identity. Ten other identities were withheld because published terms restricted automated extraction/reuse or permission review was incomplete. Those domains received zero monitor HTTP requests. Brand identity verification does not establish monitoring permission.

| Brand / creator niche | Official domain and source review | Monitoring decision |
|---|---|---|
| boAt / technology | [boat-lifestyle.com](https://www.boat-lifestyle.com/pages/terms-of-use) | Terms restrict automated collection and product listings; withheld |
| Mamaearth / beauty | [mamaearth.in](https://mamaearth.in/policies/contact-information) | Official identity, monitoring terms review incomplete; withheld |
| Zivame / fashion | [zivame.com](https://www.zivame.com/) | Existing curated identity, previous 403 and permission review incomplete; withheld |
| Metabu / beauty | [metabucosmetics.com](https://metabucosmetics.com/policies/terms) | Express prohibition on scraping; withheld |
| Plum / beauty | [plumgoodness.com](https://plumgoodness.com/pages/terms-conditions) | Automated navigation/copying restricted; withheld |
| The Whole Truth Foods / fitness and food | [thewholetruthfoods.com](https://thewholetruthfoods.com/pages/terms-of-service) | Automated data mining/crawling restricted; withheld |
| Yoga Bar / fitness and food | [yogabars.in](https://www.yogabars.in/pages/terms-conditions) | Automated crawling restricted; withheld |
| Slurrp Farm / food and family | [slurrpfarm.com](https://slurrpfarm.com/pages/terms-and-conditions) | Automated collection requires permission; withheld |
| mCaffeine / beauty | [mcaffeine.com](https://www.mcaffeine.com/pages/terms-and-conditions-1) | Non-commercial content licence and copying restriction; withheld |
| Boldfit / fitness | [boldfit.com](https://www.boldfit.com/policies/terms-of-service) | Content copying/exploitation restriction; withheld |
| Ziffon / home and lifestyle | [ziffonindia.com](https://www.ziffonindia.com/termsandconditions) | Limited public factual research; home, catalog and public press links |
| BharatGen / technology | [bharatgen.com](https://bharatgen.com/media-kit/) | Public media kit and press releases only, scoped path grants |
| MUSTHAV / sustainability and technology | [musthav.co.in](https://musthav.co.in/legal/terms) | Public press kit only, expressly made available for reporting |
| Aloha / creator tools | [usealoha.app](https://usealoha.app/press) | Public press kit only, scoped path grant |
| Chitale Bandhu / food | [chitalebandhu.in](https://www.chitalebandhu.in/pages/terms-conditions) | Limited public factual research of product names/links; no copyrighted media reproduction |

The trial is local research of short public facts and links, not publication or commercial redistribution of protected website content. The source grants for this experiment are invocation-local, and no outbound requests were made to sites withheld during review.

### Initial baseline

With five domain grants, a 28-attempt global ceiling, nine attempts per domain and inference disabled, all five sites returned useful HTML. The run reached its quota with 11 HTML baselines, four parsed sitemaps, four expected failures and zero signals or observed changes. Three Aloha media assets were rejected after discovery and an HTML Ziffon sitemap was rejected by the XML parser. The subsequent corrections reject binary/media URLs before fetching and enforce target counts using insert-returning rather than driver row counts. The initial Chitale pending queue reached 43 targets against the intended 40 limit; never-observed excess targets were trimmed on the next maintenance pass. The extractor was versioned and successfully fetched HTML was rebaselined before measuring repeat stability. Existing baseline facts were not counted as new launches.

| Domain | Successful HTML pages | Parsed sitemaps | Distinct extracted snapshot items | HTTP attempts (all hops) |
|---|---:|---:|---|---:|
| BharatGen | 4 | 0 | 3 launch-related statements | 9 |
| Chitale Bandhu | 1 | 4 | 8 product listings | 6 |
| MUSTHAV | 1 | 0 | 0 classified items | 2 |
| Aloha | 1 | 0 | 0 classified items | 5 |
| Ziffon | 4 | 0 | 15 collection listings | 6 |
| Total | 11 | 4 | 26 distinct entries | 28 |

There were no creator application or affiliate/ambassador program entries in the successful HTML baseline snapshots. The BharatGen entries were existing launch statements and were not verified as separate products or new changes. The 10 withheld domains are policy exclusions, not HTTP access failures. Gemini calls and external search calls were zero.

### Versioned repeat and usage

The corrected extractor rebaselined all 11 previously successful HTML pages in 97.3 seconds, using 20 HTTP attempts. It recognized seven distinct BharatGen launch-related statement entries, eight Chitale product listings and 15 Ziffon collection entries. Four evidence revisions reflected extractor normalization changes, so those were excluded from the meaningful-change count. The final repeat of the same 11 pages took 96.6 seconds and 20 HTTP attempts, with one HTTP 304 and ten stable full responses. It recorded zero evidence revisions, zero meaningful changes and zero signals. There were no HTTP access-blocked domains among the five granted sites.

Across all three runs, the adapter consumed 68 HTTP attempts (including robots and redirects), 330.7 seconds of runner wall time, zero search calls and zero Gemini calls. The final store contains 66 targets: 15 successful (11 HTML pages and four sitemaps), 50 pending and one failed XML sitemap. The current and previous normalized snapshot columns total 9,055 PostgreSQL bytes. Chitale's pending queue was trimmed to its 40-target cap. The three rejected media-asset target rows were removed by the final extension filter. The live adapter is disabled after the repeat. No scheduled multi-day run was started.

The short interval demonstrated acquisition and stable re-observation on real sites. It produced no evidence of a genuinely new launch or new creator recruitment. Synthetic fixtures cover product and collection changes, explicit launch and program requirements, removal, conditional requests, duplicate support and unsafe input. A longer reviewed run is still needed to measure real change recall and false positives.

## Local engineering verification

The full backend suite ran twice with warnings treated as errors in isolated `_test` PostgreSQL databases. The first run passed 1,103 tests with five skipped in 263.27 seconds; after acquisition corrections, the second run passed 1,106 tests with five skipped in 264.08 seconds. The final focused compatibility run covering the crawler, evidence, recruitment, YouTube, reverse discovery, Gemini and monitor passed 221 tests with one opt-in skip (37.89 seconds). All 12 final MS5 tests passed in 6.23 seconds, including the final dispute/removal, Gemini-cap and direct deletion safeguards added while the full regression was running. The development database migrated from `0027` to `0028` and `alembic check` found no schema drift. A separate migration test database upgraded from base to head, downgraded to `0027`, re-upgraded to `0028 (head)` and passed drift detection. The rebuilt monitor-worker image completed `worker --once` against that test database with `master_switch_off` and zero HTTP attempts.

## Optional 48–72-hour local experiment (not started)

Use the existing isolated live cohort DB and recheck the publisher terms before any additional run. Keep the exact reviewed grants (and scoped press paths), `MONITOR_GEMINI_CALLS=0`, and a conservative daily budget. The following command uses the already-running local backend container, code and database connection; it starts no deployment. Set the adapter flag once, and use its regular page schedules for the trial. In the example a 72-hour `timeout` sends SIGTERM to stop the worker. A shorter run can use `48h` instead.

```sh
# From the repository root, for the separately created local corpus.
export MONITOR_DOMAINS=chitalebandhu.in,ziffonindia.com,bharatgen.com,musthav.co.in,usealoha.app
export MONITOR_SEEDS=https://www.chitalebandhu.in/,https://www.ziffonindia.com/,https://www.ziffonindia.com/press-and-media,https://bharatgen.com/media-kit/,https://bharatgen.com/press-releases/,https://musthav.co.in/resources/press,https://usealoha.app/press
export MONITOR_PATH_GRANTS='{"bharatgen.com":["/media-kit","/press-releases"],"musthav.co.in":["/resources/press"],"usealoha.app":["/press"]}'
docker compose exec -T -e MONITOR_DOMAINS -e MONITOR_SEEDS -e MONITOR_PATH_GRANTS backend \
  sh -c 'export DATABASE_URL="${DATABASE_URL}_ms5_live"; python -m app.monitor enable'
docker compose exec -T -e MONITOR_DOMAINS -e MONITOR_SEEDS -e MONITOR_PATH_GRANTS \
  -e EVIDENCE_ADAPTERS_ENABLED=true -e MONITOR_GEMINI_CALLS=0 -e MONITOR_FETCHES=24 \
  -e MONITOR_DAILY_FETCHES=80 -e MONITOR_DOMAIN_FETCHES=9 backend \
  sh -c 'export DATABASE_URL="${DATABASE_URL}_ms5_live"; timeout --signal=TERM 72h python -m app.monitor worker'
# After the scheduled local trial has stopped, inspect, then disable discovery.
docker compose exec -T -e MONITOR_DOMAINS -e MONITOR_SEEDS -e MONITOR_PATH_GRANTS backend \
  sh -c 'export DATABASE_URL="${DATABASE_URL}_ms5_live"; python -m app.monitor status; python -m app.monitor changes; python -m app.monitor signals; python -m app.monitor disable'
```

Record accessible and denied targets, successful pages by kind, conditional-hit rate, stable observations, meaningful change samples, false positives, missing content, daily attempts and inference usage. Validate each current/previous quote and URL against the stored snapshots, and distinguish newly observed listings from explicit announcements. Synthetic fixtures exercise true changes where the short real observation interval cannot demonstrate them. The trial is opt-in and can be stopped at any time. Do not expand source coverage without reviewing the new grants.

## Known limits

Targets are bounded and prioritized. Pagination requiring interactive or authenticated access, JavaScript-only content, multimedia and PDF catalogs are outside the crawler. English deterministic rules miss many announcements and programs; product names and URLs are factual observations with limited metadata. Listing rearrangements and stale publisher information can create ambiguous observations. Exact URL/quote deduplication cannot establish that differently worded campaigns are the same activity. Baselines and public change signals do not validate future sponsorship intent, eligibility or ranking quality. Source terms, robots coverage and product-page structure materially limit practical acquisition.
