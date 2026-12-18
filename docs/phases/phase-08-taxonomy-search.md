# Phase 8: taxonomy, embeddings, search

_Moved verbatim from the former CLAUDE.md. Read only when working on this area._


Adds a curated **hierarchical niche taxonomy**, **versioned** embeddings (a multilingual model next to the Phase 6
English model, with explicit activation and rollback), brand and niche embeddings, partial **HNSW** indexes, one
central **search service** (keyword, semantic, hybrid) behind `GET /search`, and moves the agent's search tools onto
it. **Not** in this phase: creator onboarding changes, personalized creator–brand matching, automated niche
classification, sponsorship probability, outreach, negotiation, contracts, payments.

### Taxonomy: what is (and is not) a niche

| Concept | Where it lives | Examples |
|---|---|---|
| Creator content category | `app/taxonomy.py` (Phase 3) | `beauty`, `gaming` |
| Industry / business model | `brand_taxonomy_terms` (Phase 4) | `beauty_personal_care` / `d2c` (D2C is a business model, not an industry) |
| **Niche** (topic a brand or creator can be about) | **`niches`** (hierarchical) | Beauty and Personal Care › Skincare › Organic Skincare |
| Seasonal context | not modelled (search text only) | Diwali, Holi: **not niches** |
| Signal type | `app/agents/signals.py` (Phase 7) | `seasonal_promotion` |

**`niches`** (migration `0007`): `id`, `name` (1–100), `slug` (UNIQUE, `^[a-z0-9]+(-[a-z0-9]+)*$`, ≤ 80),
`description` (≤ 1000), `parent_id` (self-FK, RESTRICT), `keywords text[]` (≤ 30, cleaned and de-duplicated by the
service), `is_active`, timestamps. Rules: no self-parent (CHECK), **no cycles** (service check *and* trigger
`trg_niches_no_cycle` → `check_violation`), depth ≤ 10, duplicate slugs refused (service + unique constraint).
Code: `app/niches.py` (rules), `app/routers/niches.py`.

**`brand_niches`**: PK (brand, niche), `assignment_method` **`manual|seed` only** (CHECK): links are curated. Nothing
assigns niches from embedding similarity, and similarity between a brand and a niche is never stored as a link.

**Seed** (`python -m app.seed`, idempotent): 28 niches in 6 roots (beauty, technology, fitness, fashion, food,
finance; includes Hindi keywords such as निवेश, BGMI) and 4 brand links (Mamaearth → Skincare, Haircare; boAt → Audio
and Wearables; Zivame → Lingerie and Innerwear). Matched by slug; existing niches are never overwritten
(`kept_existing`), so admin edits survive.

API: `GET /niches` (creator or admin; `include_inactive` admin only), `POST /niches`, `PATCH /niches/{id}` (admin;
422 on cycles/duplicates), `GET /brands/{id}/niches` (creator or admin), `PUT /brands/{id}/niches` (admin, replaces
the set, method `manual`).

### Embedding model evaluation

Facts checked against the Hugging Face API (model card, `config.json`, `sentence_bert_config.json`, file sizes):

| | all-MiniLM-L6-v2 (Phase 6, version 1) | **paraphrase-multilingual-MiniLM-L12-v2** (version 2) |
|---|---|---|
| Revision | `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` | `e8f8c211226b894fcb81acc59f3b34ba3efd5f42` |
| License | Apache-2.0 | Apache-2.0 |
| Dimensions / pooling | 384 / mean | 384 / mean (no Normalize module: the provider L2-normalizes) |
| Languages | English | 50+, incl. Hindi, Marathi, Gujarati, Urdu |
| Max input | 256 tokens (254 content) | **128 tokens** (126 content): titles + shorter summary slices |
| Architecture / weights | 6 layers, ~90 MB | 12 layers, 250k vocab, **471 MB** safetensors |
| Interface | `SentenceTransformerProvider` (unchanged) | same provider, same `EmbeddingProvider` protocol |
| CPU (Docker, M1) | load ≈ 5 s cached | download+load 143 s first time, ≈ 5 s cached; 113 articles in 3.5 s |

Same dimension does **not** mean compatible vectors: the two spaces are never compared (see below).

### Versioned embeddings (`embedding_versions`)

| Column | Notes |
|---|---|
| `id`, `key` (unique, e.g. `multilingual-minilm-l12-v2`), `model_name`, `model_revision` (unique pair), `dimensions` (= 384) | identity |
| `status` `candidate|active|retired`, `activated_at`, `retired_at`, `notes` | **exactly one active** (partial unique index) |
| `duplicate_similarity_threshold`, `event_similarity_threshold` | per model; required to be active; never copied from another version |

Embedding rows (`article_embeddings`, new `brand_embeddings`, `niche_embeddings`) carry `embedding_version_id`
(FK RESTRICT), `model_name`, `model_revision`, `dimensions`, `input_hash` (sha256 of model, revision and exact input),
`pipeline_version` (`a1` articles, `b1` brands, `n1` niches: bump when the input recipe changes), `created_at`;
brand/niche rows also store `input_text` and `truncated`. Unique per (owner, version). Migration `0007` registers
version 1 (active, thresholds 0.95/0.75 from Phase 6) and version 2 (candidate, no thresholds) and tags the 113
existing article embeddings as version 1 / `a1`. Downgrade deletes only non-version-1 vectors.

**Rules in code:** every vector query filters on `embedding_version_id` (search) or on model + revision (Phase 6
duplicate/event code, unchanged); the processor loads the **active** version's model from the database (no
`EMBEDDING_MODEL` env any more) and refuses a provider that does not match its version; query vectors are checked
against the active version's model and revision before any comparison (mismatch → semantic disabled).

**Inputs** (`app/embeddings/inputs.py`):
- **articles**: unchanged Phase 6 input (`title \n summary`, summary cut at a token boundary), no full-text fetch;
- **brands**: `Brand: <name>. Also known as: <aliases>. Industry: <labels>. Business model: <labels>. Niches:
  <curated niche names>. Description: <registry description, ≤ 600 chars>`; a missing description is simply left
  out (nothing is generated);
- **niches**: `<root> > … > <niche>. <description>. Related terms: <keywords>`.

A brand/niche embedding is **stale** when the current input hash differs (any of those fields changed); the
article-processor refreshes stale/missing brand and niche embeddings of the active version every cycle
(`REFRESH_ENTITY_EMBEDDINGS`, default true), and new articles are embedded with the active version.

### Migration procedure (controlled, non-destructive)

```bash
docker compose exec backend python -m app.embeddings versions             # list, status, thresholds
docker compose exec backend python -m app.embeddings coverage --version multilingual-minilm-l12-v2
# 1. backfill (runs the model: use the article-processor container; bounded batches, retried, idempotent)
docker compose exec article-processor python -m app.embeddings backfill --version multilingual-minilm-l12-v2
#    --kind articles|brands|niches, --batch-size, --limit; `rebuild` re-embeds everything of that version
# 2. calibrate: nearest-neighbour distribution on real articles + re-scored Phase 6 links (never sets thresholds)
docker compose exec backend python -m app.embeddings calibrate --version multilingual-minilm-l12-v2
# 3. activate: refused unless coverage is 100 % (articles, brands, niches), all vectors unit length, thresholds set
docker compose exec backend python -m app.embeddings activate multilingual-minilm-l12-v2 \
    --duplicate-threshold 0.95 --event-threshold 0.75
```

- Old vectors stay until purged; a failed or interrupted backfill leaves every existing embedding untouched (no
  transaction is open during inference; each batch commits its own upserts) and can simply be re-run.
- **Activation** takes the processing advisory lock, so no article is persisted half-way through the switch. A
  running processor notices the new active version at its next persist (`VersionChanged`: releases its batch) or
  cycle and reloads the model; nothing needs a restart.
- **Rollback**: `activate minilm-l6-v2` (its vectors are kept; backfill first if articles arrived meanwhile:
  activation refuses incomplete coverage). `purge <key> --yes` deletes the vectors of a **retired** version only.
- Phase 6 duplicate links and event memberships are kept as they are (their scores were computed with the model
  recorded on the event); new links use the active version and its thresholds.

**Threshold calibration for version 2 (2026-12-17).** Labelled synthetic pairs (`tests/search_eval_data.py`):
copies 0.974–0.997, rewrites of the same story 0.713–0.851, different announcements of the same brand 0.194–0.637,
English↔Hindi translations 0.409 and 0.846 (MiniLM-L6: 0.158 and −0.053). Real articles (113): nearest neighbour
within 72 h p50 0.479, p90 0.710, p99 0.834, max 0.838; the Phase 6 data has no duplicate links or events to
re-score. Chosen: **duplicate 0.95** (above every rewrite, below every copy) and **event 0.75** (above every
"different" pair; misses the weakest rewrite at 0.713; kept conservative because 10 % of real nearest neighbours
already exceed 0.71). Both remain experimental until labelled real pairs exist.

### Search (`app/search/`, `GET /search`)

```
GET /search ─► SearchService.search(query, types, mode, limit, filters)
   ├─ query vector: HttpQueryEmbedder ──POST /embed──► article-processor:8001 (internal; same loaded model)
   │      unavailable / wrong model → hybrid degrades to keyword; mode=semantic → 503
   ├─ per type, separately: keyword pool (≤ 50) + semantic pool (≤ 50, active version only)
   ├─ fusion: exact name/alias matches first, then RRF  Σ 1/(60 + rank)  (no raw-score addition)
   └─ hydrate: articles (source, all linked brands), brands (industries, business models, niches), niches (parent, path)
```

- **Query embeddings** come from the article-processor, which already holds the model (the API image has no torch;
  memory is tight). `ThreadingHTTPServer` on the Compose network only (no published port), ≤ 500 characters,
  4 KB bodies, concurrency 2 (`QUERY_EMBEDDING_CONCURRENCY`), timeout 3 s from the API. The agent uses the same
  endpoint.
- **Keyword**: articles: `websearch_to_tsquery('english', 'w1 or w2 …')` over the Phase 7 GIN index
  `ix_articles_fts`, plus articles linked to an exactly named brand first; brands: exact normalized name/alias
  (tier 3), substring (2), domain/industry key (1), then `'simple'` FTS on name + description (new GIN
  `ix_brands_fts`); niches: exact/partial normalized name, slug or keyword, then `'simple'` FTS. `english` stems
  English; `simple` (no stemming, no stop words) suits mixed-language registry text. Devanagari words are tokenized
  whole by both configs, so Hindi keyword search matches **exact words only**; multilingual recall comes from the
  semantic side.
- **Semantic**: cosine `1 - (embedding <=> q)` over the active version, re-sorted exactly after the index scan.
- **Hybrid**: Reciprocal Rank Fusion, `k = 60` (Cormack et al. 2009), over bounded pools; exact brand-name/alias
  matches are pinned first so a brand query always finds the brand. Scores returned per item: `semantic_similarity`,
  `semantic_rank`, `keyword_score`, `keyword_rank`, `rrf_score`, `exact_match`. **Cosine is not a probability** of
  relevance or sponsorship intent, and the three entity types are never merged into one ranking.
- **Filters**: `brand_id`, `source_id`, `industry` (articles via linked brands, brands via classification),
  `published_after` / `published_before` (articles with a publication date; dates = UTC days). Active sources and
  active brands/niches only.

`GET /search` (creator cookie/Bearer or admin key): `q` (1–200 chars), `type` `all|articles|brands|niches`, `mode`
`hybrid` (default) `|keyword|semantic`, `limit` 1–20 (default 5, per type), filters above; unknown parameters → 422.
Per-user rate limit 60/min (`SEARCH_RATE_LIMIT_*`, 429). The handler is synchronous (FastAPI thread pool: the event
loop never blocks), queries run with `statement_timeout` 5 s; DB errors → 503. Response: `query`, `mode` (actually
used), `requested_mode`, `types`, `limit`, `embedding {version, model, revision}`, `semantic_available`,
`degraded_reason`, `ranking`, `took_ms`, `articles`, `brands`, `niches`. Only shared platform data is searched: no
creator profiles, source admin configuration, agent traces or discovery candidates.

**Agent tools** (`app/agents/tools.py`): `search_articles` (query text) and `search_brands` now call the same
`SearchService` (hybrid, keyword if the embedder is unavailable), keep their limits, ledger refs, untrusted-text
handling and output fields, and add `search_mode` and a per-item `match` (`exact_name|keyword|semantic_only`).
`similar_to_ref` (article neighbours) is unchanged except that it now filters on the active embedding version.

### Vector indexes

| Index | Definition | Why |
|---|---|---|
| `ix_article_embeddings_hnsw_v2` | `hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64) WHERE embedding_version_id = 2` | article search of the multilingual version |
| `ix_brand_embeddings_hnsw_v2` | same, on `brand_embeddings` | brand search (small today; grows with the registry) |
| niches | **no vector index** | tens of rows: an exact scan is cheaper |
| `ix_*_embeddings_version` | btree on `embedding_version_id` | coverage, backfill, purge |

Partial indexes contain only compatible vectors (one version); queries inline the integer version id so the planner
can use them. Search sets `hnsw.ef_search = max(64, pool)` and `hnsw.iterative_scan = relaxed_order` (pgvector ≥ 0.8;
keeps returning rows when filters remove candidates) per transaction. A new version needs its own partial index
(migration) before its volume makes exact scans slow. `CREATE INDEX` on a populated table blocks writes to it while
it builds (use `CREATE INDEX CONCURRENTLY` in a non-transactional migration at scale); building needs
`maintenance_work_mem` roughly the size of the index.

**Measurements (2026-12-17, Docker on Apple M1).**
- Real data (113 vectors): the planner chooses a sequential scan + top-N sort (0.83 ms); forcing the index gives
  0.37 ms. Index sizes: articles 240 kB, brands 16 kB, `ix_articles_fts` 216 kB.
- Controlled synthetic benchmark (`tests/test_search_benchmark.py`, 20 000 random clustered unit vectors, 200
  clusters, 30 queries, server execution time): exact top-10 median **11.0 ms** (p95 12.3); HNSW median **0.28–0.35 ms**
  with recall@10 **1.0** at ef_search 40/64/100 when queries are held-out points of the data clusters. With queries
  drawn far from every cluster (new random centres) recall@10 fell to 0.29 / 0.49 / 0.69: HNSW is approximate, and
  recall depends on the data. Index 39 MB for 20 000 vectors; inserting them with index maintenance took 34 s.
- So: HNSW is faster than exact search at 20 000 vectors **on this synthetic workload**; at today's 113 real vectors
  the difference is irrelevant and the planner rightly scans. Re-measure recall on real queries when volume grows.

### Relevance evaluation (labelled synthetic set)

`tests/search_eval_data.py`: 7 invented brands + the 3 seed brands, 28 invented articles (25 English, 3 Hindi),
14 queries (10 English, 4 Hindi) with hand-labelled relevant articles, brands and niches. **All synthetic**, in the
`_test` database only. Real-model run (`tests/test_search_eval_models.py`, exact vector scans; P@5 is capped by the
1–3 relevant items per query):

| Model / mode | Articles P@5 / R@5 / MRR | Brands MRR | Niches MRR | Article MRR en / hi | Median latency |
|---|---|---|---|---|---|
| keyword (model-independent) | 0.271 / 0.667 / 0.786 | 0.583 | 0.727 | 1.00 / 0.25 | 5 ms |
| MiniLM-L6 semantic | 0.357 / 0.810 / 0.899 | 0.927 | 0.725 | 1.00 / 0.65 | 14 ms |
| MiniLM-L6 hybrid | 0.357 / 0.810 / 0.946 | 0.927 | 0.740 | 1.00 / 0.81 | 16 ms |
| **multilingual semantic** | 0.386 / 0.857 / 0.964 | **1.000** | **0.909** | 0.95 / **1.00** | 20 ms |
| **multilingual hybrid** | 0.386 / 0.857 / **1.000** | **1.000** | **0.909** | **1.00 / 1.00** | 23 ms |

Latency includes query embedding in-process (no HTTP). On this small set the multilingual model improves Hindi
queries clearly and English slightly. 14 queries is far too few for statistical claims; re-evaluate on labelled
real queries.

**Real data (dev DB, 113 real articles from Social Samosa and The Hindu: Business, 3 brands, 28 niches; version 2
active):** coverage 100 % for every kind, all vectors 384-d and unit length. Example results (`limit=3`):
- "Mamaearth": keyword and hybrid return the brand first (`exact_match`); no real article mentions it, so semantic
  article results are unrelated people-moves stories (cosine 0.23–0.27).
- "Organic skincare": niche Organic Skincare (0.771, exact) › Skincare › Luxury Skincare; brand Mamaearth (0.444);
  no real article is about skincare (best: a biosimilar story at 0.326, a keyword hit on "organic" growth).
- "Mobile gaming" / "मोबाइल गेमिंग": niche Mobile Gaming (0.711 / 0.653) then Gaming; top article for both the TVS
  Motor esports-clubs story (0.397 / 0.386). Keyword search finds nothing for the Hindi query.
- "Diwali promotions" / "दिवाली ऑफर": no Diwali articles exist; results are weak matches (≤ 0.39). Seasonal
  contexts are not niches, so no niche is relevant.
Semantic search always returns the nearest items, however weak: read `semantic_similarity` before trusting a result.

### Tests

`test_niches.py` (hierarchy, slugs, duplicates, cycles via service and trigger, seed idempotency and preserved edits,
brand links, API), `test_embeddings.py` (brand/niche inputs, metadata, backfill idempotency and rebuild, wrong-model
refusal, failure keeps old vectors, bounded retries, stale detection, processor refresh, activation rules,
version switch in a running processor, purge, query-embedding server/client), `test_search.py` (semantic/keyword/
hybrid per type, RRF, exact name and alias, FTS stemming, Hindi keywords, model mismatch, version isolation,
fallback and 503, filters, bounds, empty results, multiple linked brands, API auth/validation/rate limit, HNSW plan
and recall vs exact, agent tools), `test_search_eval.py` (harness with the hashing embedder). Opt-in:
`test_search_eval_models.py` (`RUN_MODEL_TESTS=1`, real models, offline from cache) and
`test_search_benchmark.py` (`RUN_BENCHMARKS=1`). CI downloads no model and calls no external API.

### Resources

Weights in `model-cache`: +471 MB for version 2. The article-processor holds **one** embedding model (the active
version) plus spaCy; the CLI `backfill` loads a second copy in its own process while it runs. Versions 1 and 2 both
keep their 113 article vectors (≈ 180 kB each) until version 1 is purged.


