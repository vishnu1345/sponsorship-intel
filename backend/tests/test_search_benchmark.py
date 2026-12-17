"""Opt-in HNSW vs exact benchmark on a CONTROLLED SYNTHETIC dataset (random clustered unit vectors, no text;
queries are held-out points of the same clusters).

    docker compose exec backend env RUN_BENCHMARKS=1 BENCH_N=20000 pytest -s tests/test_search_benchmark.py

Inserts BENCH_N article embeddings of version 2 (which owns the partial HNSW index) into the _test database,
then measures, for BENCH_QUERIES query vectors, the server-side execution time (EXPLAIN ANALYZE) of the top-10
cosine query with the index forced off (exact) and on (HNSW, ef_search 40/64/100), and recall@10 of HNSW against
exact. Prints JSON. Numbers depend on the machine; they are not a general claim about HNSW."""

import json
import os
import statistics
import time
import uuid

import pytest
from sqlalchemy import text

if os.environ.get("RUN_BENCHMARKS") != "1":
    pytest.skip("set RUN_BENCHMARKS=1 to run the HNSW benchmark", allow_module_level=True)

from app.db import get_sessionmaker  # noqa: E402
from app.processing.embeddings import vector_literal  # noqa: E402
from tests.test_search import _clustered_vectors  # noqa: E402

N = int(os.environ.get("BENCH_N", "20000"))
QUERIES = int(os.environ.get("BENCH_QUERIES", "30"))
TOP = ("SELECT article_id FROM article_embeddings WHERE embedding_version_id = 2 "
       "ORDER BY embedding <=> CAST(:q AS vector) LIMIT 10")


def _load():
    with get_sessionmaker()() as s, s.begin():
        model, rev = s.execute(text("SELECT model_name, model_revision FROM embedding_versions WHERE id = 2")).one()
        src = s.execute(text(
            "INSERT INTO sources (id, name, homepage_url, source_type, source_url, normalized_source_url, language, origin) "
            "VALUES (gen_random_uuid(), 'SYNTHETIC bench', 'https://news.example.com/', 'rss', "
            "'https://fixtures.example.com/bench.xml', 'fixtures.example.com/bench.xml', 'en', 'manual') RETURNING id")).scalar_one()
        vectors = _clustered_vectors(N + QUERIES, clusters=200, seed=11)[:N]
        rows_a, rows_e = [], []
        for i, vec in enumerate(vectors):
            aid = uuid.uuid4()
            rows_a.append({"id": aid, "s": src, "t": f"synthetic {i}", "u": f"https://fixtures.example.com/b/{i}"})
            rows_e.append({"a": aid, "m": model, "r": rev, "v": vector_literal(vec)})
        s.execute(text("INSERT INTO articles (id, source_id, title, url, normalized_url, content_hash, fetched_at, "
                       "published_at, processing_status) VALUES (:id, :s, :t, :u, :u, repeat('0', 64), now(), now(), "
                       "'completed')"), rows_a)
        started = time.perf_counter()
        s.execute(text("INSERT INTO article_embeddings (id, article_id, model_name, model_revision, dimensions, embedding, "
                       "input_hash, embedding_version_id, pipeline_version) VALUES (gen_random_uuid(), :a, :m, :r, 384, "
                       "CAST(:v AS vector), repeat('0', 64), 2, 'a1')"), rows_e)
        insert_s = time.perf_counter() - started
    with get_sessionmaker()() as s:
        s.execute(text("ANALYZE article_embeddings"))
        size = s.execute(text("SELECT pg_relation_size('ix_article_embeddings_hnsw_v2')")).scalar_one()
        s.commit()
    return insert_s, size


def _run(s, q, *, exact, ef=40):
    s.execute(text("SELECT CAST(NULL AS vector)"))
    s.execute(text("SET LOCAL enable_indexscan = off" if exact else "SET LOCAL enable_sort = off"))
    s.execute(text(f"SET LOCAL hnsw.ef_search = {int(ef)}"))
    plan = s.execute(text("EXPLAIN (ANALYZE, FORMAT JSON) " + TOP), {"q": q}).scalar_one()[0]
    ids = [r[0] for r in s.execute(text(TOP), {"q": q})]
    s.rollback()
    return plan["Execution Time"], ids, json.dumps(plan["Plan"])


def test_hnsw_vs_exact_benchmark():
    insert_s, index_bytes = _load()
    # held-out points from the same clusters (not inserted): queries resemble the data, as real queries do
    queries = [vector_literal(v) for v in _clustered_vectors(N + QUERIES, clusters=200, seed=11)[N:]]
    result = {"n_vectors": N, "queries": QUERIES, "insert_with_index_maintenance_s": round(insert_s, 1),
              "hnsw_index_mb": round(index_bytes / 2**20, 1)}
    with get_sessionmaker()() as s:
        exact = [_run(s, q, exact=True) for q in queries]
        assert "ix_article_embeddings_hnsw_v2" not in exact[0][2]
        result["exact_ms"] = {"median": round(statistics.median(e[0] for e in exact), 2),
                              "p95": round(sorted(e[0] for e in exact)[int(0.95 * QUERIES) - 1], 2)}
        for ef in (40, 64, 100):
            approx = [_run(s, q, exact=False, ef=ef) for q in queries]
            assert "ix_article_embeddings_hnsw_v2" in approx[0][2]
            recall = statistics.mean(len(set(a[1]) & set(e[1])) / 10 for a, e in zip(approx, exact, strict=True))
            result[f"hnsw_ef{ef}"] = {"median_ms": round(statistics.median(a[0] for a in approx), 2),
                                      "p95_ms": round(sorted(a[0] for a in approx)[int(0.95 * QUERIES) - 1], 2),
                                      "recall@10": round(recall, 3)}
    print(json.dumps(result))
