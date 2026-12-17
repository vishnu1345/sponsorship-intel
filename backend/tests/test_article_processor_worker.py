"""Worker entry point: readiness, model loading once, --once, scheduled loop, errors."""

import threading

import pytest
from sqlalchemy import text

from app.workers import article_processor
from tests.processing_helpers import (
    HashingEmbeddingProvider,
    add_article,
    fixture_source,
    make_extractor,
    session,
    settings,
)


def fake_loader(calls):
    def load(_settings, _version):
        calls.append(1)
        return HashingEmbeddingProvider(), make_extractor()
    return load


def statuses():
    with session()() as s:
        return [r[0] for r in s.execute(text("SELECT processing_status FROM articles ORDER BY title"))]


def test_once_processes_pending_articles_and_loads_models_once():
    src = fixture_source()
    for i in range(5):
        add_article(src, f"Synthetic worker article {i}", None, hours=i)
    calls: list[int] = []
    code = article_processor.run(settings(processing_batch_size=2), once=True, stop=threading.Event(),
                                 model_loader=fake_loader(calls))
    assert code == 0 and calls == [1]
    assert statuses() == ["completed"] * 5


def test_max_batches_bounds_a_cycle():
    src = fixture_source()
    for i in range(5):
        add_article(src, f"Synthetic worker article {i}", None, hours=i)
    article_processor.run(settings(processing_batch_size=2), once=True, stop=threading.Event(), max_batches=1,
                          model_loader=fake_loader([]))
    assert statuses().count("completed") == 2 and statuses().count("pending") == 3


def test_model_load_failure_exits_1():
    def broken(_settings, _version):
        raise OSError("model files missing")

    assert article_processor.run(settings(), once=True, stop=threading.Event(), model_loader=broken) == 1


def test_scheduled_loop_processes_then_stops_on_signal_flag():
    src = fixture_source()
    add_article(src, "Synthetic article for scheduled run", None)
    stop, loaded = threading.Event(), threading.Event()
    calls: list[int] = []

    def loader(s, v):
        result = fake_loader(calls)(s, v)
        loaded.set()
        return result

    worker = threading.Thread(target=article_processor.run, args=(settings(processing_interval_seconds=3600),),
                              kwargs={"once": False, "stop": stop, "model_loader": loader})
    worker.start()
    assert loaded.wait(timeout=10)
    for _ in range(100):  # first cycle runs immediately after loading
        if statuses() == ["completed"]:
            break
        threading.Event().wait(0.05)
    assert statuses() == ["completed"]
    stop.set()  # interrupts the 1 h sleep immediately
    worker.join(timeout=10)
    assert not worker.is_alive() and calls == [1]


def test_stop_before_ready_exits_without_loading_models():
    stop = threading.Event()
    stop.set()
    calls: list[int] = []
    assert article_processor.run(settings(), once=True, stop=stop, model_loader=fake_loader(calls)) == 0
    assert calls == []


def test_cli_rejects_invalid_max_batches():
    with pytest.raises(SystemExit):
        article_processor.main(["--once", "--max-batches", "0"])
