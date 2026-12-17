"""Opt-in REAL-model matching evaluation (multilingual MiniLM-L12, embedding version 2) on the labelled SYNTHETIC
set, against the category-only baseline. Offline: weights must already be cached.

    docker compose exec article-processor env RUN_MODEL_TESTS=1 pytest -s tests/test_matching_eval_models.py
"""

import json
import os

import pytest

if os.environ.get("RUN_MODEL_TESTS") != "1":
    pytest.skip("set RUN_MODEL_TESTS=1 to run the real-model evaluation", allow_module_level=True)
os.environ["HF_HUB_OFFLINE"] = "1"
pytest.importorskip("sentence_transformers")

from app.embeddings.versions import MULTILINGUAL  # noqa: E402
from app.processing.embeddings import SentenceTransformerProvider  # noqa: E402
from tests.matching_eval import evaluate  # noqa: E402
from tests.processing_helpers import activate_version_id  # noqa: E402


def test_real_model_matching_eval():
    activate_version_id(2)
    provider = SentenceTransformerProvider(*MULTILINGUAL)
    r = evaluate(provider)
    out = {k: r[k] for k in ("metrics", "retrieval_recall", "job_seconds", "candidate_limit", "examples")}
    out["model"] = f"{provider.model_name}@{provider.model_revision[:12]}"
    print(json.dumps(out, indent=1))
    with open(os.environ.get("MATCHING_EVAL_OUT", "/tmp/matching_eval.json"), "w") as fh:  # noqa: S108
        json.dump(out, fh, indent=1)
    beauty = [r["by_id"][e.event_id] for e in r["bounded"].evaluations[r["world"]["creators"]["beauty"]]]
    assert "ledgerly_recruit" not in beauty
