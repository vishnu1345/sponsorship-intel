# Phase 6: article processing

_Moved verbatim from the former CLAUDE.md. Read only when working on this area._


Turns stored articles into structured, evidence-backed records for future agents and signal
detection. **Local open-source models only** (no paid APIs, no LLMs, no remote inference).
**Not** in this phase: automated brand discovery, research agents, sponsorship signal
classification, opportunity scoring, creator-brand matching, outreach.

### Architecture

```
rss-worker ──INSERT articles (processing_status defaults to 'pending')──► articles
                                                                             │  never waits on processing
article-processor (python -m app.workers.article_processor; image target `processor`)
  start: wait for DB + Alembic head ─► load MiniLM + spaCy ONCE (HF cache on the model-cache volume)
  every PROCESSING_INTERVAL_SECONDS: run_cycle()
    ├─ recover claims stale > PROCESSING_STALE_AFTER_SECONDS  → failed "interrupted" (retried)
    └─ loop: claim batch (FOR UPDATE SKIP LOCKED, status → processing, attempts + 1)
         ├─ brand lexicon from the registry (active brands + aliases), PhraseMatcher
         ├─ embed all titles+summaries (CPU, no DB transaction open)
         └─ per article: NER + known-brand matching (no transaction) ─► ONE short transaction:
              pg_advisory_xact_lock(PROCESSING_LOCK_KEY) · verify our claim stamp ·
              upsert embedding · duplicate links · entities · brand links · event candidates ·
              status → completed (processed_at, processing_version, normalized_title)
```

| Module (`backend/app/processing/`) | Responsibility |
|---|---|
| `config.py` | `ProcessingSettings` (env only), pinned model ids |
| `embeddings.py` | `EmbeddingProvider` protocol, `SentenceTransformerProvider`, input construction/truncation, input hash |
| `entities.py` | `EntityExtractor` (spaCy NER), `BrandLexicon` (known-brand PhraseMatcher, case policy, resolution) |
| `duplicates.py` | exact-content / exact-title / semantic candidate search (pgvector) and link storage |
| `events.py` | conservative event-candidate assignment (representative-article comparison) |
| `service.py` | `ArticleProcessor`: claim, recover, release, retry, per-article persist transaction |
| `app/workers/article_processor.py` | CLI/daemon: readiness, model loading, schedule, signals, `--once` |

### Models, licenses and resources

| Model | Use | Pin | License | Size |
|---|---|---|---|---|
| `sentence-transformers/all-MiniLM-L6-v2` | 384-d sentence embeddings | HF commit `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` | Apache-2.0 | ~90 MB weights, 22.7 M params; 256 tokens (254 content) |
| spaCy `en_core_web_sm` 3.8.0 | NER (ORG, PRODUCT) | wheel URL + SHA-256 in `requirements-processing.txt` | MIT | ~13 MB; parser and lemmatizer excluded at load |

- **Runtime:** PyTorch 2.15.0 **CPU-only** (from `download.pytorch.org/whl/cpu`), sentence-transformers 6.3.0,
  transformers 5.27.1, spaCy 3.8.21. The `processor` image adds these on top of `dev`; the API `runtime` image
  does **not** contain them. No GPU required.
- **Memory:** measured on Docker Desktop (arm64): **~0.5 GB** resident with both models loaded and idle;
  the container peaked at **1.16 GB** while a manual `--once` ran next to the idle scheduled worker (≈ 0.7 GB per
  active process, batch 32). Model load ≈ 36 s on first start (download included), ≈ 10 s from cache. Image
  `processor` 2.21 GB (`dev` 605 MB); cached weights 88 MB. Give Docker ≥ 4 GB RAM for the whole stack.
- **Cache:** weights are downloaded **once**, on first start, for the pinned revision into `HF_HOME=/models/huggingface`
  on the named volume `model-cache` (survives rebuilds). Set `HF_HUB_OFFLINE=1` afterwards to forbid any Hub
  access; inference itself is always local. The spaCy model is a pip wheel baked into the image (no runtime download).
- **Replaceable:** another embedding model only has to implement `EmbeddingProvider` (`count_tokens`,
  `truncate_to_tokens`, `embed`, `model_name`, `model_revision`, `dimensions`, `max_input_tokens`). A model with a
  different dimension needs a new vector column or table (migration); the processor refuses to start on a mismatch.

### Schema (migration `0005`, non-destructive)

**`articles` (new columns, all defaulted or nullable):** `processing_status` (`pending|processing|completed|failed`,
default `pending`, so every existing article became eligible), `processing_attempts` (≥ 0), `processing_claimed_at`
(claim stamp), `processed_at`, `processing_error` (sanitized: no query strings, ≤ 500 chars), `processing_version`
(e.g. `p6.1;emb=sentence-transformers/all-MiniLM-L6-v2@1110a243fdf4;ner=en_core_web_sm-3.8.0`), `normalized_title`
(`app.normalization.normalize_name(title)`). Indexes: `(processing_status, COALESCE(published_at, fetched_at))`,
`COALESCE(published_at, fetched_at)`, `normalized_title`. The crawler is unchanged.

| Table | Key columns | Constraints |
|---|---|---|
| `article_embeddings` | `article_id`, `model_name`, `model_revision`, `dimensions`, `embedding vector(384)`, `input_hash` (sha256 of model, revision and exact input), `created_at` | `UNIQUE(article_id, model_name, model_revision)`, `dimensions = 384`, hash format; index on (model, revision) |
| `article_duplicate_links` | `article_id` (the article whose processing found the match), `related_article_id` (earlier processed), `match_type` (`exact_content|exact_title|semantic_candidate`), `similarity_score` (cosine), `created_at` | no self-links (CHECK); **one row per unordered pair** (unique index on `LEAST/GREATEST`) |
| `article_entities` | `name` (as written), `normalized_name`, `entity_type` (`organization|product|brand`), `spacy_label`, `source_field` (`title|summary`), `start_offset`, `end_offset`, `extraction_method` (`spacy_ner|known_brand_matcher`), `resolution` (`linked|ambiguous|unresolved`), `brand_id`, `candidate_brand_ids uuid[]` | unique mention per (article, field, offsets, method, type); `linked ⇔ brand_id`, `ambiguous ⇔ candidate_brand_ids` (CHECKs) |
| `article_brands` | `article_id`, `brand_id`, `link_method` (`exact_name|alias`), `evidence_entity_id` → `article_entities` (NOT NULL, CASCADE) | `UNIQUE(article_id, brand_id)` |
| `events` | `brand_id`, `name`, `description`, `status` (`candidate` only), `representative_article_id`, `embedding_model`, `embedding_model_revision`, `first_seen_at`, `last_seen_at`, timestamps | `last_seen_at ≥ first_seen_at`; `UNIQUE(id, brand_id)` (composite FK target) |
| `event_articles` | `event_id`, `article_id`, `brand_id`, `is_representative`, `similarity_to_representative` | PK (event, article); **`UNIQUE(brand_id, article_id)`**: one event per brand per article; FK (event_id, brand_id) → events |

All are shared platform data (no `user_id`). There is **no `articles.brand_id`**: an article may mention many
brands, so `article_brands` is many-to-many. Every link is traceable to article text: the evidence entity's
`name` equals `substring(<source_field>, start_offset + 1, end_offset - start_offset)`.

### Embeddings

- Input: `title + "\n" + summary` from the stored, already-normalized fields (summary omitted when missing/empty).
- Length: the model sees 256 tokens (254 + 2 special). The **title is always kept whole** (≤ 500 chars, far below the
  limit). The summary is cut **at a token boundary** to fit the remaining budget (2-token margin), so the embedded
  text is exactly what `input_hash` covers. Truncations are counted in logs (`truncated=`).
- Vectors are L2-normalized; cosine similarity = `1 - (a <=> b)` in pgvector.
- Compatibility: every query joins `article_embeddings` on `model_name` **and** `model_revision`, and events store the
  model they were built with: vectors of different models or revisions are never compared. After changing the model,
  `--reprocess-stale` re-queues completed articles whose `processing_version` differs.
- Exact (sequential) cosine scans for now. When volume justifies it, add `CREATE INDEX … USING hnsw (embedding
  vector_cosine_ops)` (or IVFFlat). Both are approximate: check recall against exact results first, and keep the
  window and model filters.

### Duplicate detection (non-destructive)

The crawler's `UNIQUE(normalized_url)` is unchanged. For each processed article X with effective time
`t = COALESCE(published_at, fetched_at)` (ingestion time is the documented fallback for undated items), candidates are
**completed** articles Y ≠ X with an embedding from the same model/revision and `|t_Y − t| ≤ DUPLICATE_WINDOW_HOURS` (72):

| `match_type` | Rule |
|---|---|
| `exact_content` | same `content_hash` (crawler's sha256 of normalized title + summary) |
| `exact_title` | same `normalized_title` **and** ≥ `DUPLICATE_MIN_TITLE_WORDS` (4) words, so generic titles ("Market update") never match |
| `semantic_candidate` | cosine ≥ `DUPLICATE_SIMILARITY_THRESHOLD` (0.95): an **experimental candidate**, not a verdict |

One link per pair, strongest type wins; `similarity_score` = cosine for every type. Nothing is deleted, merged or
hidden: both articles keep their source, timestamps and text. At most 50 links per article. No clustering.

### Entity extraction and brand linking

- **spaCy NER**: only `ORG → organization` and `PRODUCT → product` are kept. Unknown organizations are stored as
  `unresolved` for future brand discovery; **nothing is added to the brand registry automatically** (they may be
  publishers, regulators, investors…).
- **Known-brand matcher**: spaCy `PhraseMatcher` over names and aliases of **active** brands, token-bounded
  (no substrings: `boats`, `Zivameish`, `unboAted` never match), longest non-overlapping span wins
  (`boAt Lifestyle` over `boAt`).
- **Case policy** (against generic words), from the registered spelling:
  - distinctive inner capitals (`boAt`, `iPhone`): letters must match exactly, so `boat`, `Boat` and `BOAT` are not the brand;
  - a single ordinary word (`Mamaearth`, `Zivame`): as registered or ALL CAPS;
  - multi-word (`Mama Earth`): case-insensitive.
- **Resolution** uses the registry's own `normalize_name` plus the case policy, for NER mentions and matcher spans
  alike: one brand → `linked` (`exact_name` if it was the brand name, else `alias`); several brands → `ambiguous`
  with `candidate_brand_ids`, **no link**; none → `unresolved`.
- **Evidence**: the first linked mention (title before summary, by offset) becomes `article_brands.evidence_entity_id`.
- No confidence scores are stored: neither spaCy's NER nor the matcher produces calibrated probabilities.
- Observed with `en_core_web_sm`: it often labels brand names as **PERSON** (`Mamaearth`, `Zivame`) or splits them
  (`boAt Lifestyle` → `Lifestyle`/PERSON). The deterministic matcher, not NER, is what reliably finds registered brands.

### Event candidates

Per linked brand of an article X (window `EVENT_WINDOW_HOURS` = 72, threshold `EVENT_SIMILARITY_THRESHOLD` = 0.75):
1. **Join** the existing event of that brand whose **representative article** is within the window and has cosine ≥
   threshold with X (the best one if several). Only the representative is compared, so chains of weak similarity
   (A~B, B~C, A≁C) cannot merge unrelated announcements.
2. Otherwise **create** an event only with the most similar **not-yet-grouped** article of the same brand passing the
   same tests; the earlier article is the representative. A lone article never becomes an event, and sharing a brand
   inside the window is never enough on its own.
3. `name` = representative title, `description` = representative summary, both **verbatim** (no generated text).
   `status` is always `candidate`: unverified, **not a sponsorship opportunity**.

**Threshold calibration (required before relying on events):** on a small synthetic set with the real model,
rewrites of the same launch scored 0.75–0.94; different announcements of the same brand (launch vs earnings vs
store opening) scored ≤ 0.52; a syndicated copy with one changed word scored 0.97 and an independent rewrite 0.94
(so 0.95 separates "copy" from "same story, different outlet"). None of this was measured on real articles:
calibrate on labelled real pairs once enough brand-linked articles exist.

### Worker lifecycle, retries and recovery

- **Claiming**: `FOR UPDATE SKIP LOCKED` + status update in one short transaction; concurrent workers never claim the
  same article. A claim is stamped (`processing_claimed_at`); a worker writes results **only if its stamp is still on
  the row** (`SELECT … FOR UPDATE` in the persist transaction), otherwise it drops them (`claim_lost`).
- **Persist serialization**: `pg_advisory_xact_lock(0x5349_5250_0002)` per article transaction, so duplicate and event
  decisions always see every previously committed article; model inference stays parallel and lock-free.
- **Failures**: the article's transaction rolls back completely; status `failed`, sanitized `processing_error`.
  Retried after `PROCESSING_RETRY_BACKOFF_SECONDS × 2^(attempts−1)`, in a **later** cycle (never twice in one cycle),
  up to `PROCESSING_MAX_ATTEMPTS`; then it stays `failed` until `--retry-failed`. A model failure fails the whole batch
  (each article is retried later).
- **Interrupted workers**: rows left `processing` longer than `PROCESSING_STALE_AFTER_SECONDS` are marked `failed`
  ("interrupted") and retried like any failure.
- **SIGTERM/SIGINT**: the article in its persist transaction finishes; the rest of the claimed batch is released to
  `pending` without consuming an attempt; sleeps wake immediately. `stop_grace_period: 60s`.
- **Idempotency**: embeddings upsert on (article, model, revision); entities upsert on their mention key and mentions
  no longer produced are deleted (their brand links cascade); brand links upsert on (article, brand); duplicate links
  insert-if-absent per pair; event membership insert-if-absent per (brand, article). Re-running an article
  (`UPDATE articles SET processing_status='pending'`) yields the same rows.

```bash
docker compose logs -f article-processor
docker compose exec article-processor python -m app.workers.article_processor --once                  # drain the queue now
docker compose exec article-processor python -m app.workers.article_processor --once --max-batches 1  # one batch
docker compose exec article-processor python -m app.workers.article_processor --once --retry-failed   # re-queue failed
docker compose exec article-processor python -m app.workers.article_processor --once --reprocess-stale # after a model change
docker compose restart article-processor     # after code changes (no auto-reload)
```

Log events (key=value, no article bodies): `processing.batch.claimed`, `processing.embeddings.generated`,
`processing.duplicate`, `processing.entity.ambiguous` (`processing.entity.unresolved` at DEBUG),
`processing.brand.linked`, `processing.event.created|joined`, `processing.article.completed|failed|claim_lost`,
`processing.recovered`, `processing.released`, `processing.batch.finish` (counts + `duration_ms`),
`processing.cycle.finish`. Article text is untrusted data: it is tokenized, embedded and pattern-matched, never
executed or interpreted as instructions.

### Inspecting results

```sql
-- Queue state
SELECT processing_status, count(*), max(processing_attempts) FROM articles GROUP BY 1;
SELECT id, processing_attempts, processing_error FROM articles WHERE processing_status = 'failed';

-- Embeddings (metadata; the vector itself is 384 floats)
SELECT model_name, model_revision, dimensions, count(*), min(created_at), max(created_at)
FROM article_embeddings GROUP BY 1, 2, 3;

-- Nearest neighbours of one article (exact cosine; same model and revision only)
SELECT b.title, round((1 - (eb.embedding <=> ea.embedding))::numeric, 3) AS cosine
FROM article_embeddings ea
JOIN article_embeddings eb ON eb.model_name = ea.model_name AND eb.model_revision = ea.model_revision
                          AND eb.article_id <> ea.article_id
JOIN articles b ON b.id = eb.article_id
WHERE ea.article_id = '<article-id>'
ORDER BY eb.embedding <=> ea.embedding LIMIT 5;

-- Duplicate links
SELECT l.match_type, round(l.similarity_score::numeric, 3) AS cosine, a.title, r.title AS related_title
FROM article_duplicate_links l JOIN articles a ON a.id = l.article_id JOIN articles r ON r.id = l.related_article_id
ORDER BY l.created_at DESC;

-- Most frequent unresolved organizations (future discovery input)
SELECT normalized_name, entity_type, count(*) FROM article_entities
WHERE resolution = 'unresolved' GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 20;

-- Brand links with their evidence text
SELECT b.name AS brand, ab.link_method, en.extraction_method, en.source_field, en.name AS mention,
       en.start_offset, en.end_offset, a.title
FROM article_brands ab JOIN brands b ON b.id = ab.brand_id
JOIN article_entities en ON en.id = ab.evidence_entity_id JOIN articles a ON a.id = ab.article_id;

-- Ambiguous mentions awaiting a decision
SELECT name, candidate_brand_ids, article_id FROM article_entities WHERE resolution = 'ambiguous';

-- Event candidates and their supporting articles
SELECT e.name, b.name AS brand, e.status, e.first_seen_at, e.last_seen_at, ea.is_representative,
       round(ea.similarity_to_representative::numeric, 3) AS sim, a.title, s.name AS source
FROM events e JOIN brands b ON b.id = e.brand_id
JOIN event_articles ea ON ea.event_id = e.id JOIN articles a ON a.id = ea.article_id
JOIN sources s ON s.id = a.source_id ORDER BY e.first_seen_at, ea.is_representative DESC;
```

### Tests

- **Deterministic, in the default suite and CI** (no downloads, no network): `tests/processing_helpers.py` provides a
  hashing bag-of-words embedder (test double, 384-d) and a blank spaCy English pipeline whose `EntityRuler` plays the
  NER role; spaCy's tokenizer and `PhraseMatcher`, pgvector and all SQL are real.
  `test_processing_units.py` (input building/truncation, vector validation, case policy, matcher boundaries, offsets),
  `test_processing_pipeline.py` (embedding metadata, empty/long input, exact/title/semantic duplicates, windows, model
  isolation, schema guards, name/alias/multi-brand links, evidence, ambiguity, generic words, inactive brands, unknown
  orgs, events grouped/separate/no chaining/joining/per brand, idempotency, requeue, model and persist failures,
  retry, backoff, max attempts, stale recovery and lost claims, concurrent claiming and workers, graceful release),
  `test_article_processor_worker.py`.
- **Real models (opt-in)**: `tests/test_processing_models.py`, skipped unless `RUN_MODEL_TESTS=1`; runs offline from the
  cache: `docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -v tests/test_processing_models.py`.
- All test brands and articles are **synthetic** (`fixtures.example.com`) and confined to the `_test` database.

### Verification (2026-12-17)

**Real collected articles** (dev database, Social Samosa + The Hindu: Business, from Phase 5):

| Check | Result |
|---|---|
| Migration `0005` on the populated DB | 112 existing articles became `pending`; nothing else changed |
| First cycle | 4 batches (32/32/32/16), **112 completed, 0 failed**, ≈ 12 s after model load; 46 inputs had their summary truncated to fit 254 tokens |
| Embeddings | 112 × 384-d, `sentence-transformers/all-MiniLM-L6-v2` @ `1110a243fdf4` |
| Duplicates | **0 links**: no shared content hash or title; the closest pair (two different daily rupee reports) scored 0.891, below 0.95 |
| Entities | **551** (539 organization, 12 product), all `unresolved`: real companies (Canva 14, Meta 11, Google 10, Flipkart 6, Omnicom, OpenAI, Taco Bell, YouTube, Adobe…) and NER noise (`AI` 24, `EU`, `CMO`, `Rupee`, `Time`) |
| Brand links / events | **0 / 0**: none of the 112 real articles mentions Mamaearth, boAt or Zivame |
| Re-processing all 112 (offline, `HF_HUB_OFFLINE=1`) | fingerprints (ids, hashes, vectors) of every derived table **identical** |

Calibration note from the real data: templated daily reports (rupee, Sensex) score 0.72–0.89 against each other.
For a brand with similar recurring coverage, the 0.75 event threshold could group different days' reports; raise
it or narrow `EVENT_WINDOW_HOURS` if that shows up.

**Synthetic fixtures with the real models** (`tests/test_processing_models.py`, `_test` database only; invented
text, not real announcements): `boAt and Zivame partner with Flipkart…` linked to **boAt, Zivame (title) and
Mamaearth (summary)** with exact offsets; a one-word title variant linked as `semantic_candidate` (0.961); the event
candidate "Mamaearth launches new vitamin C sunscreen range for summer" grouped the original, the variant (0.961) and
a rewrite (0.936), while the same-brand earnings article stayed out; "Boat capsizes near Kochi" linked nothing;
Flipkart and Honasa Consumer stored as unresolved organizations; a second run changed nothing.

