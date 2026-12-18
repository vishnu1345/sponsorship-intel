"""Phase 15B live check with REAL models (spaCy + the active embedding model) in an ISOLATED database.

    docker compose exec article-processor python -m tests.signals_live_check

Uses <POSTGRES_DB>_sig_live_test (created/migrated here, wiped at start), never the dev data. An article about an
UNSEEN SYNTHETIC brand ("Velvane Botanics", example.com URLs) goes through normal ingestion (RssCrawler; only the
HTTP transport is mocked) -> article-processor `run(--once)` (NER, embeddings, discovery, linking, signals, event,
eligibility; the LLM is off) -> the queued rescore job is run by the matching service with the same real embedder.
Two synthetic creators: a beauty creator (relevant) and a finance creator (irrelevant). No brand, event or lead is
created by hand; no email is sent (no digest worker runs here). Repeated worker runs = simulated restarts.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from urllib.parse import urlsplit

import tests.brand_discovery_live_check as bd  # noqa: E402  (isolated-DB setup + mocked-transport crawl)

DEV_URL = bd.DEV_URL
parts = urlsplit(DEV_URL)
LIVE_URL = parts._replace(path=parts.path.rstrip("/") + "_sig_live_test").geturl()
assert LIVE_URL.endswith("_test")
os.environ["DATABASE_URL"] = LIVE_URL  # everything below (app.db, settings) uses the isolated database
if not os.environ.get("JWT_SECRET"):  # app.db loads the web settings; no token is ever issued by this script
    import secrets

    os.environ["JWT_SECRET"] = secrets.token_hex(32)

from sqlalchemy import text  # noqa: E402

bd.LIVE_URL = LIVE_URL
bd.ARTICLES[:] = [
    ("Velvane Botanics ropes in actor Tara Mehra as brand ambassador for its skincare range", "velvane-1",
     "Thu, 17 Dec 2026 09:00:00 +0530",
     "The D2C skincare brand Velvane Botanics said the actor will front its new vitamin C serum campaign."),
    ("Velvane Botanics ropes in actor Tara Mehra as brand ambassador for its skincare range", "velvane-1-copy",
     "Thu, 17 Dec 2026 11:00:00 +0530",
     "The D2C skincare brand Velvane Botanics said the actor will front its new vitamin C serum campaign."),
]
CAPTURED: dict = {}


def worker_run() -> float:
    from app.brand_discovery.config import BrandDiscoverySettings
    from app.processing.config import ProcessingSettings
    from app.signals.config import SignalSettings
    from app.workers import article_processor

    def loader(settings, version):
        if "models" not in CAPTURED:
            CAPTURED["models"] = article_processor.load_models(settings, version)
        return CAPTURED["models"]

    started = time.monotonic()
    code = article_processor.run(
        ProcessingSettings(database_url=LIVE_URL, query_embedding_port=0), once=True, stop=threading.Event(),
        model_loader=loader,
        discovery_settings=BrandDiscoverySettings(database_url=LIVE_URL, brand_enrichment_llm_provider="off"),
        signal_settings=SignalSettings(database_url=LIVE_URL, signals_llm_provider="off"))
    assert code == 0, code
    return round(time.monotonic() - started, 1)


def run_rescore_jobs() -> list:
    """What the matching worker does with queued rescore jobs, with the same real embedding model."""
    from app.db import get_sessionmaker
    from app.embeddings.client import LocalDocumentEmbedder
    from app.matching.service import MatchingService

    service = MatchingService(get_sessionmaker(), LocalDocumentEmbedder(CAPTURED["models"][0]))
    done = []
    with get_sessionmaker()() as s:
        jobs = s.execute(text("SELECT id FROM admin_jobs WHERE kind = 'rescore' AND status = 'queued'")).scalars().all()
    for job in jobs:
        r = service.run(trigger="manual")
        with get_sessionmaker()() as s, s.begin():
            s.execute(text("UPDATE admin_jobs SET status = 'succeeded', started_at = now(), finished_at = now() "
                           "WHERE id = :j"), {"j": job})
        done.append({"leads_created": r.leads_created, "eligible_events": r.eligible_events})
    return done


def counts(beauty, finance) -> dict:
    from app.db import get_engine

    with get_engine().connect() as c:
        one = lambda sql, **p: c.execute(text(sql), p).scalar()  # noqa: E731
        return {
            "articles": one("SELECT count(*) FROM articles"),
            "brands": c.execute(text("SELECT name, verification_state FROM brands")).all().__repr__(),
            "article_signals": c.execute(text(
                "SELECT signal_type, signal_subtype, strength, brand_role, method FROM article_signals")).all().__repr__(),
            "events": c.execute(text(
                "SELECT status, origin, signal_type, evidence_confidence, decision_reasons::text, "
                "(SELECT count(*) FROM event_articles ea WHERE ea.event_id = e.id) FROM events e")).all().__repr__(),
            "event_decisions": one("SELECT count(*) FROM event_decisions"),
            "beauty_leads": c.execute(text("SELECT status, round(score, 2) FROM leads WHERE creator_id = :c"),
                                      {"c": beauty}).all().__repr__(),
            "finance_leads": one("SELECT count(*) FROM leads WHERE creator_id = :c", c=finance),
            "leads": one("SELECT count(*) FROM leads"),
        }


def main() -> int:
    from tests.matching_helpers import add_creator, seed_niches

    bd.setup()
    crawl = bd.crawl(2)  # before seeding: the seed adds its own feed sources (unreachable via the mocked transport)
    seed_niches()
    beauty = add_creator("synthetic-beauty@example.com", ["beauty"], keywords=["skincare", "serum"],
                         description="Skincare routines and serum reviews")
    finance = add_creator("synthetic-finance@example.com", ["finance"], keywords=["mutual funds"],
                          description="Personal finance explainers")
    report: dict = {"database": urlsplit(LIVE_URL).path.lstrip("/")}
    report["crawl"] = crawl
    report["worker_1_seconds"] = worker_run()
    report["rescore_1"] = run_rescore_jobs()
    report["after_1"] = after1 = counts(beauty, finance)
    assert "Velvane Botanics" in after1["brands"] and "accepted" in after1["events"], after1
    assert "active" in after1["beauty_leads"] and after1["finance_leads"] == 0, after1
    report["worker_2_seconds"] = worker_run()  # restart, nothing new
    report["rescore_2"] = run_rescore_jobs()
    report["after_restart"] = after2 = counts(beauty, finance)
    assert after2 == after1, (after1, after2)
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
