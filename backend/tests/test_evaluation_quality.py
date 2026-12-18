"""The offline evaluation runs reproducibly and keeps its safety-critical properties (no DB needed)."""
from app.evaluation.quality import DEFAULT_DATASET, run


def test_quality_evaluation_runs_and_reports_metrics():
    rep = run(DEFAULT_DATASET)
    assert rep["cases"] >= 60
    s = rep["signals"]
    assert s["n"] >= 30 and s["opportunity"]["precision"] is not None
    # hard negatives (operational / industrial / corporate news) must never become opportunities
    assert s["opportunity_accuracy_by_tag"]["hard_negative"]["accuracy"] == 1.0
    # automatic identity merges must be precise: similarity alone never merges
    assert rep["identity"]["automatic_merge"]["fp"] == 0
    assert rep["compatibility"]["eligibility"]["fp"] == 0
    assert "limitations" in rep and rep["limitations"]


def test_run_is_deterministic():
    assert run(DEFAULT_DATASET) == run(DEFAULT_DATASET)
