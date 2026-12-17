"""Labelled SYNTHETIC evaluation with the deterministic hashing embedder (CI-safe; no model download).
Asserts the special cases; prints the metric table (run with -s). The real-model variant is opt-in:
RUN_MODEL_TESTS=1 in the article-processor image (tests/test_matching_eval_models.py)."""

from __future__ import annotations

import json

from tests.matching_eval import evaluate
from tests.processing_helpers import HashingEmbeddingProvider


def test_labelled_evaluation_hashing_embedder():
    r = evaluate(HashingEmbeddingProvider(max_input_tokens=256))
    print("\nmatching eval (hashing test embedder):", json.dumps({k: r[k] for k in (
        "metrics", "retrieval_recall", "job_seconds", "candidate_limit", "examples")}, indent=1))
    ev, by_id = r["world"]["events"], r["by_id"]
    for cid, evaluations in r["bounded"].evaluations.items():
        keys = {by_id[e.event_id] for e in evaluations}
        # never recommended: unreviewed, rejected, expired, stale
        assert not keys & {"glow_unreviewed", "lumina_rejected", "hueline_expired", "crunchy_old"}
    beauty = [by_id[e.event_id] for e in r["bounded"].evaluations[r["world"]["creators"]["beauty"]]]
    assert "ledgerly_recruit" not in beauty  # strong signal, irrelevant brand
    assert beauty[0] == "glow_recruit"
    sparse = r["bounded"].evaluations[r["world"]["creators"]["sparse"]]
    assert sparse, "an incomplete profile (categories only) still gets recommendations"
    syn = next(e for e in r["bounded"].evaluations[r["world"]["creators"]["beauty"]]
               if e.event_id == ev["glow_syndicated"])
    assert syn.intent.evidence["independent_publishers"] == 1 and syn.intent.evidence["items"] == 5
    m = r["metrics"]
    assert m["system"]["mrr"] >= m["baseline"]["mrr"] and m["system"]["ndcg5"] >= m["baseline"]["ndcg5"]
    assert 0 < r["retrieval_recall"] <= 1
