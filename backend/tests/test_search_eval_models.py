"""Opt-in REAL-model relevance evaluation (Phase 8): MiniLM-L6 (version 1) vs multilingual MiniLM-L12 (version 2)
on the labelled SYNTHETIC set, keyword / semantic / hybrid, exact vs HNSW, plus labelled-pair similarities for
threshold calibration. Offline: weights must already be in the cache (run a backfill first).

    docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -s tests/test_search_eval_models.py

Results are printed and written to $SEARCH_EVAL_OUT (default /tmp/search_eval.json)."""

import json
import os

import pytest

if os.environ.get("RUN_MODEL_TESTS") != "1":
    pytest.skip("set RUN_MODEL_TESTS=1 to run the real-model evaluation", allow_module_level=True)
os.environ["HF_HUB_OFFLINE"] = "1"
pytest.importorskip("sentence_transformers")

from app.embeddings.versions import MINILM, MULTILINGUAL  # noqa: E402
from app.processing.embeddings import SentenceTransformerProvider  # noqa: E402
from tests.processing_helpers import activate_version_id  # noqa: E402
from tests.search_eval import evaluate, load_corpus, pair_similarities  # noqa: E402
from tests.search_helpers import LocalQueryEmbedder, service  # noqa: E402

OUT = os.environ.get("SEARCH_EVAL_OUT", "/tmp/search_eval.json")  # noqa: S108
RESULTS: dict = {}


@pytest.fixture(scope="module", params=[(1, MINILM), (2, MULTILINGUAL)], ids=["minilm-l6-v2", "multilingual-l12-v2"])
def model(request):
    version_id, (name, revision) = request.param
    return version_id, SentenceTransformerProvider(name, revision)


def test_real_model_relevance(model):
    version_id, provider = model
    activate_version_id(version_id)  # thresholds irrelevant here (200 h apart: no duplicate/event candidates)
    corpus = load_corpus(provider)
    svc = service(LocalQueryEmbedder(provider))
    report = {"model": provider.model_name, "revision": provider.model_revision,
              "max_input_tokens": provider.max_input_tokens,
              "exact": evaluate(svc, corpus, vector_scan="exact"),
              "pairs": pair_similarities(provider)}
    if version_id == 2:  # only version 2 has a (partial) HNSW index
        report["hnsw"] = evaluate(svc, corpus, modes=("semantic",), vector_scan="index")
    RESULTS[provider.model_name] = report
    with open(OUT, "w") as fh:
        json.dump(RESULTS, fh, indent=1, ensure_ascii=False)
    print(json.dumps(report, ensure_ascii=False))
    assert report["exact"]["keyword"]["articles"]["queries"] == 14
