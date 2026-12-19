# MS6 — Affiliate, ambassador and agency intelligence

Implemented as an internal, opt-in public partnership adapter. The design uses PostgreSQL and the existing MS1 evidence, identity, signal and relationship models. It also uses MS2 recruitment rules, MS4 public collaboration attribution and MS5 monitored partnership/campaign URLs. Source coverage depends on current, reviewed access permissions.

## Feasibility review (2026-12-19)

Each grant is for a publisher, exact HTTPS host and named public path. The public page grant is limited to local, bounded factual research with short supporting excerpts. It requires a fresh terms and robots review before expanding scope or operating continuously. Public search results are discovery hints only. An account, API token, affiliate agreement or commercial redistribution permission requires separate approval.

### Affiliate networks

| Source | Verified interface and access requirements | Cost and disposition |
|---|---|---|
| EarnKaro | Public [FAQ](https://earnkaro.com/faq) and [terms](https://earnkaro.com/terms-conditions) describe tracked purchase links, approved sales and registered users. No documented public merchant-list API was verified. | [Signup is free](https://earnkaro.com/), and account signup and sale validation are required to participate. API access, data reuse permission and any API fees are unverified. Pending review, no integration. |
| Cuelinks | [Publisher API](https://developers.cuelinks.com/docs/) documents campaign and offer data. [Authentication](https://developers.cuelinks.com/docs/authentication/) uses a token from a publisher dashboard with read scopes. [Terms](https://www.cuelinks.com/terms.md) restrict automated extraction without permission. | [Publisher registration](https://www.cuelinks.com/publishers) is free and the platform retains part of commission. Obtain an approved publisher account, appropriate read scopes, API data-use permission and confirm limits before integration. Restricted. |
| Admitad | [Affiliate programs](https://developers.mitgo.com/hc/en-us/articles/34481349447058-Affiliate-programs) documents GET /advcampaigns/ and program/ad-space-specific terms. [Authorization](https://developers.mitgo.com/hc/en-us/articles/34481274151442-Authorization-of-third-party-web-applications) requires OAuth2 credentials and scopes. | The [Indian publisher agreement](https://www.admitad.com/terms-for-publishers-india-entities/) requires registration and publisher compliance. Two public merchant FAQ pages state that joining is free. API and commercial reuse fee/permission remain unverified, so the authenticated integration stays restricted. Limited public read-only grant for the two merchant FAQ URLs described below. |
| Impact | [Partner marketplace](https://impact.com/partners/affiliate-partners/) and [official API overview](https://impact.com/partnerships/get-more-efficient-and-grow-your-business-with-impact-apis/) describe partner/brand accounts, account SID and API token. Marketplace participation and program approval are separate. The official developer documentation is described as account-restricted, so a program-catalog endpoint was not verified. | [Brand pricing](https://impact.com/pricing/) lists paid plans starting at $30/month. Partner API terms and fees were not established. Restricted. |
| Awin | [Program information API](https://help.awin.com/apidocs/get-program-information) documents GET /publishers/{publisherId}/programmes with country and relationship filters. [API authentication](https://help.awin.com/apis/apidocs/api-authentication) requires an account token and permissions. | Regional signup conditions differ. [UK information](https://www.awin.com/gb/compliance-and-regulations/application-process-and-joining-fee) describes free signup and manual approval, and [Nordic information](https://www.awin.com/nordics/publishers) describes a refundable deposit. Advertiser APIs may require paid plans. Confirm the India publisher account terms and permission. Restricted. |
| vCommission | Public [FAQ](https://www.vcommission.com/faq/) and [affiliate agreement](https://www.vcommission.com/affiliate-agreement/) require a registered partner and agreement. A public merchant-list API was not verified. | Account approval, allowed data uses, API entitlement and costs require confirmation. Pending review. |

No network API was contacted. The public merchant FAQ pages on Admitad are separately scoped as public evidence. Generic network marketing pages do not establish individual merchant programs or the commission available to a particular creator. The implementation ships no account integration or affiliate-link generation.

### Official programs and agency pages

| Source | Reviewed scope and decision |
|---|---|
| Delan | [Program](https://delan.in/affiliate-program) and [terms](https://delan.in/terms-conditions). Limited public-page research grant. Direct fetch returned 404. Search-indexed content was excluded from the corpus. |
| Be Blu | [Ambassador page](https://in.beblu.co/brand-ambassador/) advertises commission tiers and possible other opportunities. Limited page grant, direct robots.txt returned 403, so the program page was not fetched. |
| Zoho | [Program](https://www.zoho.com/affiliate/), [affiliate agreement](https://www.zoho.com/affiliate/program-agreement.html) and [service terms](https://www.zoho.com/terms.html). Free public information page permitted within reviewed scope. Signup, authenticated service and dashboard excluded. |
| Hocco | [Creator community](https://www.hocco.in/ambassador/creator-community/), [program conditions](https://www.hocco.in/terms-and-conditions/) and [site terms](https://www.hocco.in/terms/). Restrictions on content reuse and commercial linking. Withheld pending permission. |
| NAITRA | [Affiliate page](https://www.naitra.in/pages/referral-affiliate-program), [terms](https://www.naitra.in/pages/terms-of-service-1). Content-use restrictions/incomplete permission review. Withheld. |
| Metabu | [Site terms](https://metabucosmetics.com/policies/terms) restrict scraping. Withheld. |
| Zucker | [Terms](https://zucker.co.in/pages/terms-conditions) restrict content use without permission. Withheld. |
| Motherland Origins | [Affiliate program](https://motherlandorigins.in/pages/affiliate-programme), [legal notice](https://motherlandorigins.in/pages/legal-notice). Permission review incomplete. Withheld. |
| 1OfAKind | [Ambassador page](https://1oaklifestyle.com/pages/1ofakind-ambassador). Site terms/permission review incomplete. Withheld. |
| Influencer.in | [Terms](https://www.influencer.in/terms-and-conditions/) and [privacy](https://www.influencer.in/privacy-policy/) reviewed for public case and recruitment pages. Grant limited to five specific public paths. The [application workflow](https://www.influencer.in/seamless-association-with-influencer-in/) requires an account. The grant excludes the product app, rosters, social embeds and applications. |
| Grynow | [Terms](https://www.grynow.in/terms-conditions.html) restrict copying/publishing content. Withheld. |
| MAD Influence | [Public work](https://madinfluence.com/work). Permission and terms review incomplete. Withheld. |
| WhizCo | [Terms](https://brand.whizco.in/terms) restrict crawling. Withheld. |
| Confluencr | [App terms](https://app.confluencr.com/terms) restrict automated tools. Public-site permission incomplete. Withheld. |
| Incorian | Additional source after two direct access failures. The [creator page](https://incorian.com/influencers), [terms](https://incorian.com/terms) and [contact page](https://incorian.com/contact) support a limited public informational-page grant. The reviewed page is a retail brand's own creator program. Approval and account workflows excluded. |

The core cohort was 20 sources (six networks, nine brand programs and five agencies). Incorian was added as one replacement candidate, bringing the evaluated cohort to 21. Three further alternatives received a brief desk review and stayed outside the fetch cohort. [Desi Raga](https://desiraga.com/pages/terms-and-conditions) requires consent for content reuse, [Growthion](https://www.growthion.in/affiliate) had incomplete site permission review, and [Snapdeal Partners](https://partners.snapdeal.com/) requires a separate approval/access review. No automated requests were made to withheld domains. An additional scoped grant covered the [ONLY](https://www.admitad.com/en-in/store/offers/only-cps-in/) and [AJIO](https://www.admitad.com/store/offers/ajio-cps-in/) public Admitad merchant FAQ pages, after review of the Indian publisher terms and [privacy policy](https://www.admitad.com/privacy/). The grant excludes member areas and all API traffic.

## Data and lifecycle

- `public_partnerships` uses explicit grants. HTTPS, exact host (including www alias), scoped paths and queryless fetching are prerequisites. Safe-fetch rechecks DNS/IPs, redirects, robots, rate limits and payload bounds. Authentication, private paths, social sites and linked forms are excluded from crawling. Approved program URLs, prior MS2 evidence URLs and MS5 active partnership/campaign targets are considered. A bounded optional site-restricted search rotates through aggregated demand labels or predefined cold-start categories. Search snippets cannot create evidence.
- Extraction reads visible HTML, removes hidden markup, strips contact data, rejects prompt instructions and only persists bounded quoted statements. An application link needs a suitable same-site or recognized public form anchor. URLs are recorded for inspection and never submitted. Program eligibility details preserve the source wording, and unstated geography, minimum followers, compensation and deadlines remain unknown.
- Model values in `partnership_observations` are affiliate commission, referral reward, gifted, barter, fixed fee, paid with unspecified basis, hybrid and unspecified. Rate and currency text, conditional wording, quote and application details remain associated with the individual publisher. A disclosure example or potential paid collaboration is excluded from guaranteed payment interpretation. MS1's shared compensation field uses its existing conservative vocabulary. Affiliate commission or a performance campaign alone does not assert a fixed-fee arrangement.
- Agency publisher and client brand identities are separate. A generic or undisclosed agency application stays an unresolved agency opportunity. An authored historical case can retain named creators and a quoted client or campaign. An MS4 relationship needs a resolved registry brand and explicitly linked platform + handle. Names without platform identities remain case evidence, and embedded social media or roster names cannot create relationships.
- Migration 0029 adds `partnership_observations`, with primary key (evidence, signal), an evidence revision, publisher/campaign fields, source-specific terms and optional existing relationship-evidence link. MS1 handles first/last observation, fingerprint revision history, source and quote provenance. MS6's fingerprint preserves symbols such as currency and percentages. Normalized titles for the same resolved brand and program type or a matching application URL support deduplication, while different terms remain separately attributable. Shared fields remain conservative when sources conflict. Ambiguous identities and divergent named programs stay separate for review.
- Explicit future/past deadlines, closed wording and standing applications reuse recruitment lifecycle rules. Undated agency cards remain ambiguous, and explicit past execution remains historical. Rechecks default to 14 days. A temporary failure backs off. Domain-level 401, 403 and 429 responses defer the publisher for at least one day and respect a bounded Retry-After. Two consecutive confirmed 404/410 or no-supported-content rechecks withdraw the observation. Evidence older than 90 days without revalidation and revoked grants are pruned. Manual evidence rejection/dispute is respected. A return from an adapter-owned withdrawal can be validated again. Operator removal deletes source evidence, cascades observation support and removes an orphaned MS6-owned creator relationship. Shared relationships with unrelated evidence survive.
- All findings are internal MS1 signals with `creator_eligibility=not_evaluated`. Existing event, matching, digest and pilot behavior is unchanged. No automation sends private creator inputs to search or Gemini. Optional Gemini is limited to a public-text ambiguity veto under the existing metered research purpose, with zero calls by default.

## Local operations

The adapter flag and evidence master switch are both disabled by default. Search is skipped when its provider is disabled. The optional Compose profile is `partnerships`. Set `PARTNERSHIP_SOURCES` to a JSON host-to-grant map only after reviewing exact URLs and terms. Each grant has `name`, `kind` (brand, agency or network), `paths` (non-root reviewed path prefixes) and optional `seeds`. The default grants are empty.

| Setting | Default |
|---|---:|
| PARTNERSHIP_FETCHES | 24 attempts/run |
| PARTNERSHIP_DAILY_FETCHES | 120 attempts/day |
| PARTNERSHIP_DOMAIN_FETCHES | 8 attempts/domain/run |
| PARTNERSHIP_SEARCHES | 2 searches/run, maximum 12/day across this adapter |
| PARTNERSHIP_RUNTIME_SECONDS | 240 seconds |
| PARTNERSHIP_INTERVAL_SECONDS | 21600 seconds |
| PARTNERSHIP_RECHECK_DAYS | 14 days |
| PARTNERSHIP_GEMINI_CALLS | 0, configurable up to 3 |

HTTP budgets include each metered robots request, retry and redirect. The gateway uses shared per-host pacing (at least five seconds) and a 12-request/minute adapter rate. The leased runner records requests, outcomes and checkpoint state. Successful pages can be rechecked manually with `--repeat`, which skips pages with outstanding failures.

```sh
docker compose --profile partnerships build partnership-worker
docker compose exec -T backend python -m app.partnerships status
# With reviewed PARTNERSHIP_SOURCES and EVIDENCE_ADAPTERS_ENABLED=true supplied to the process:
docker compose exec -T backend python -m app.partnerships enable
docker compose exec -T backend python -m app.partnerships run
docker compose exec -T backend python -m app.partnerships programs
docker compose exec -T backend python -m app.partnerships cases
docker compose exec -T backend python -m app.partnerships observations
docker compose exec -T backend python -m app.partnerships run --repeat
docker compose exec -T backend python -m app.partnerships disable
```

`status` includes recent runs, quota usage, deferred URLs/domains and recent failures. `observations` includes the source-specific details, shared identity, availability, evidence and relationship state. `prune` enforces retention/grants and `remove <evidence UUID>` deletes an individual source observation. The CLI excludes synthetic rows in operational inspections. The worker runs `python -m app.partnerships worker` (or `worker --once` for a smoke check).

## Live evaluation (2026-12-19 UTC / 2026-12-20 IST)

The isolated local database `sponsorship_intel_ms6_live` used eight curated official brand identities (Delan, Be Blu, Zoho, Incorian, Puma, Himalaya, ONLY and AJIO). Puma's [official India terms](https://in.puma.com/in/en/help/terms-and-conditions) and Himalaya's [official site](https://himalayawellness.in/pages/faqs) supported identity checks. [ONLY India](https://www.only.in/pages/terms-and-conditions) and [Reliance Retail AJIO](https://www.relianceretail.com/ajio.html) independently supported the two merchant identities. No changes to the development brand registry were made.

Six domains were permitted for this trial. Four (Zoho, Incorian, Influencer.in, Admitad) returned nine inspected public HTML pages. Delan's program returned 404, and Be Blu's robots response was 403, resulting in denial before a program request. No blocked page was retried. The first run created three observations. Manual review found a sample disclosure on Zoho was incorrectly counted as an additional compensation mechanism, and short agency card labels were lost by the sentence filter. Extraction was corrected and only three parser-related deferrals were cleared. A repeat of the three successfully fetched pages and four further allowed pages established the initial seven-page corpus. A final network-public-page run added two Admitad merchant observations, with zero account or API calls.

| Final observed coverage | Count |
|---|---:|
| Source cohort (reviewed) | 21 |
| Directly granted domains | 6 |
| Domains with usable HTTP 200 content | 4 |
| Inaccessible granted domains | 2 |
| Unique evidence pages | 9 |
| Program/listing observations | 19 |
| Historical case-study observations | 3 |
| Unique MS1 signals | 22 |
| Distinct named brand strings, case-insensitive | 20 |
| Identity-resolved observations / unique resolved brands | 7 / 6 |
| Unresolved observations (including one undisclosed agency invitation) | 15 |
| Evergreen programs / ambiguous listings / historical observations | 3 / 13 / 6 |
| Affiliate commission / hybrid / unspecified compensation | 3 / 1 / 18 |
| Public application URLs extracted | 2 |
| Named historical creator mentions / platform-attributed graph relationships | 4 / 0 |

Representative manually reviewed findings:

- [Zoho](https://www.zoho.com/affiliate/) advertises 15% on qualifying revenue during the first 12 months, subject to conditions including a minimum customer retention period. The extracted application is [Zoho affiliate signup](https://www.zoho.com/affiliate/signup.html). Its compensation is commission, and the source describes eligible sharing channels. No fixed fee was stated.
- [Incorian](https://incorian.com/influencers) advertises creator tiers at 10%, 15% and 20% commission and product gifting. The same public page contains the application form. The record is hybrid (commission plus gifting). Potential paid collaborations are conditional and any fixed fee remains unspecified. No unstated deadline is assigned.
- [Admitad ONLY](https://www.admitad.com/en-in/store/offers/only-cps-in/) and [Admitad AJIO](https://www.admitad.com/store/offers/ajio-cps-in/) identify free-to-join affiliate programs with commission on approved sales/leads. Exact commission is disclosed after signup. Both were resolved to the independently reviewed brand registry, with ambiguous availability, unknown eligibility requirements and no public direct application URL. Indian traffic targeting mentioned by the publisher does not establish creator residency.
- [Influencer.in creator community](https://www.influencer.in/creators/) explicitly invites creators to join. It is an evergreen agency opportunity, with no verified campaign brand, rate or direct application URL from the fetched HTML.
- [Puma case study](https://www.influencer.in/case-studies/puma-casestudy/) names Kareena Kapoor Khan as brand ambassador. [Himalaya case study](https://www.influencer.in/influencer-marketing-for-himalaya/) names Esha Hindocha, Avani Hirannandani and Nidhi Agarwal in a past campaign. No verified platform handle was attributed to any of the four. [Weather & Radar case study](https://www.influencer.in/case-studies/wetter-casestudy/) documents executed farming-creator videos. The brand was left unresolved.
- [Agency campaign cards](https://www.influencer.in/live-campaigns/) contain 14 retained listings. Explicit past execution made three historical (Puma, Flipkart, Wetter) and eleven remained ambiguous due to missing current application dates. An Apply Now button on an undated card is insufficient to establish open availability. The Wetter card and Weather & Radar case may refer to the same company, so the two raw label strings require identity review. Unlabelled numeric ranges and inaccessible dynamic application actions were left unknown. Roster and social-media content was excluded from relationship attribution.

The evaluation established no open fixed-fee sponsorships. All 22 records are internal and none were creator-eligible. No paid services, signup, API, social-platform or outreach actions occurred. The live gateway used explicit reviewed seeds, with automatic search and Gemini disabled. Test fixtures independently exercise compensation, active/expired lifecycle, source conflicts, deduplication, source withdrawal, malicious content, synthetic isolation and a platform-attributed historical relationship.



The bounded repeat of the first seven accepted pages fetched all seven, saw seven existing evidence records, and created zero new evidence records, zero new revisions and zero new signals. Five runs consumed 11, 5, 6, 10 and 3 HTTP attempts respectively (35 total, including 12 robots requests). All runs completed successfully with five expected source/extractor rejections on the first run, no unexpected item errors, zero search calls, zero network API calls and zero Gemini usage rows. The final adapter state is disabled with 35 metered requests, and the evaluation database is kept locally.

## Verification and remaining limits

Migration 0029 was applied to the local development database. A separate PostgreSQL/pgvector test database upgraded from base to 0029, downgraded to 0028, upgraded to 0029 again and passed Alembic drift detection. `alembic check` also passed on development. The rebuilt worker image started on the isolated migration database with the master switch off and reported zero requests. The full backend regression passed 1,135 tests with five skips (pytest -W error), before the final small identity re-resolution and disabled-search/domain-backoff corrections. The final focused MS1–MS6 compatibility and partnership suite, including the YouTube, recruitment, reverse, monitor and evidence tests, passed all 109 tests (pytest -W error).

The live cohort is small, English-language and manually reviewed. Public case evidence can establish prior collaboration while the corresponding platform identity, compensation and current availability remain unknown. Program/card structure varies by publisher and dynamic buttons may have no public link. The source-specific parser is intentionally bounded, so not every card was accepted and repeated observations may miss rewritten cross-publisher duplicates. Current evidence stores at most 20,000 characters and short relevant quotes. Default time-based maintenance relies on running the optional worker or manual prune. Continuous permission review and a larger approved source pool are prerequisites for broader coverage.
