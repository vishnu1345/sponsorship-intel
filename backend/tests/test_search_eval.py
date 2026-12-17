"""Deterministic (CI) run of the labelled relevance evaluation with the hashing test embedder.

The hashing embedder is a bag-of-words test double, so the 'semantic' numbers here measure nothing about real
models; this test checks the evaluation harness and the keyword/hybrid guarantees (exact brand match first, FTS
recall). Real-model numbers come from test_search_eval_models.py (opt-in)."""

from tests.processing_helpers import HashingEmbeddingProvider
from tests.search_eval import evaluate, load_corpus
from tests.search_helpers import service


def test_evaluation_harness_and_keyword_guarantees():
    corpus = load_corpus(HashingEmbeddingProvider())
    report = evaluate(service(), corpus, languages=("en",))
    keyword, hybrid = report["keyword"], report["hybrid"]
    assert set(report) == {"keyword", "semantic", "hybrid"}
    assert keyword["articles"]["queries"] == 10 and keyword["brands"]["queries"] == 9
    # English queries share words with their relevant articles: full-text search finds most of them
    assert keyword["articles"]["mrr"] >= 0.7
    # exact brand-name query ranks the brand first in every mode that uses keywords
    r = service().search("Mamaearth", mode="hybrid")
    assert r.brands[0]["name"] == "Mamaearth" and r.articles[0]["title"].startswith("Mamaearth")
    assert hybrid["brands"]["mrr"] >= keyword["brands"]["mrr"] - 0.15
    assert all(0 <= report[m]["articles"]["p@5"] <= 1 for m in report)
