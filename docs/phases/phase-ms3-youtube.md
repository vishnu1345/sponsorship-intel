# MS3 YouTube sponsorship evidence

The opt-in adapter reads public metadata from the official YouTube Data API v3. It uses aggregate demand from active, onboarded, non-synthetic creators and fixed niche and disclosure phrases. Searches rotate across niches, intents and preferred languages within the configured region and recency window. Coverage cooldowns persist between runs. A per-run response cache avoids duplicate calls, fresh observations are reused, resource IDs are batched in groups of 50, and newly discovered channels are monitored via their uploads playlists. Search relevance language and region are discovery settings. Country is YouTube's channel country when supplied. Niche hints describe discovery provenance. Neither represents an audience demographic.

## API project and retention

Use an existing approved Google Cloud project with YouTube Data API v3 enabled and a restricted public-data API key. Confirm the derived-data use case for this project before setting `YOUTUBE_USE_APPROVED=true`. The [Developer Policies](https://developers.google.com/youtube/terms/developer-policies) restrict derived data and require refresh or removal of public API data within 30 days. The [additional policies](https://developers.google.com/youtube/terms/derived-metrics-policy) describe the amendment and allowances for accepted use cases. Document data use, retention, and the removal-request process in the applicable privacy notice before enabling the service for users.

The [current quota table](https://developers.google.com/youtube/data/determine_quota_cost) gives search its own 100-call default daily pool and other reads a shared 10,000-unit default pool. Each supported read costs one unit of its pool. Counters reserve units in PostgreSQL before sending each attempt. They include failures and retries and reset by Pacific calendar day. Local defaults are 25 search calls and 500 other read units per day, and 4 search calls and 30 read units per run. Keep those caps within the real project's allowance, including other consumers of the same quota. Provider rate limits stop the affected work. The fixed HTTPS API client uses the shared public-address-pinned transport and passes the key by header. It follows no redirects and reads no HTML, media, captions, or links from descriptions.

Keep the maintenance worker running whenever the store contains API data. It schedules refresh at 14 days and purges data at 28 days, including linked claims and unsupported relationships. Inspection filters expired observations. Missing or non-public videos are removed on successful refresh responses. Deletion preserves the site's YouTube content. For a verified removal request, promptly run `remove-channel UC…` (within seven calendar days). It removes the local copies and retains a hashed suppression marker for future discovery. Run `prune` manually if the worker will be offline. API data in these tables and backups must follow the same retention limits.

## Evidence

The shared evidence, link, signal and observed relationship models retain the original publication date and current observation. Each video has one evidence identity. Distinct brands can have separate claims in a video. Repeat ingestion adds no extra relationship observation. Different retained videos can add separate observations. This is an evidence count, not a count of contracts. Changed descriptions update evidence and remove unsupported claims. Channel IDs and public handles are separate. Hidden or absent subscriber counts remain unknown. A missing or conflicting handle defers creation of a creator relationship without blocking video evidence.

Named disclosures, explicit gifts and named commission statements can support attributed claims. The official paid-product-placement flag without a named disclosure, generic tags, promo codes and ordinary reviews cannot establish a sponsor's identity or compensation. Explicit sponsorship disclosures retain unknown monetary terms. Gemini is optional for narrow, verbatim ambiguity resolution. Use it only when the project's terms and privacy arrangements permit sharing the metadata with Gemini, then set `YOUTUBE_GEMINI_APPROVED=true` and a small `YOUTUBE_LLM_CALLS`. It shares existing request and token limits and meters usage under `youtube`.

Findings describe historical YouTube observations and remain `not_evaluated`. They do not establish current recruitment terms or cross-platform sponsorship willingness.

## Local commands

Set the settings in the ignored `.env` file. Enable both `EVIDENCE_ADAPTERS_ENABLED` and the adapter row after the project is approved.

```sh
docker compose --profile youtube build youtube-worker
docker compose --profile youtube run --rm youtube-worker python -m app.youtube enable
docker compose --profile youtube run --rm youtube-worker python -m app.youtube run
docker compose --profile youtube run --rm youtube-worker python -m app.youtube observations
docker compose --profile youtube run --rm youtube-worker python -m app.youtube status
docker compose --profile youtube up -d youtube-worker
```

For a bounded four-niche trial set `YOUTUBE_CATEGORIES=beauty,fitness,fashion,technology`, use four searches and a small video cap, review each first-pass disclosure, and report only the resulting verified observations. The `status` command lists reserved quota and today's Gemini usage. `disable` blocks new discovery claims and leaves maintenance available. The adapter processes a bounded first page per search and uploads playlist. Its English disclosure rules miss indirect, spoken-only and some regional-language disclosures.

Live evaluation was blocked locally because no YouTube API key or approved project configuration was available. No live requests, quota charges, Gemini calls or findings are reported.
