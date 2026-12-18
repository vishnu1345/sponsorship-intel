"""Phase 15A live check with REAL models (spaCy + the active embedding model) in an ISOLATED database.

    docker compose exec article-processor python -m tests.brand_discovery_live_check

Uses <POSTGRES_DB>_bd_live_test (created/migrated here, wiped at start), never the dev data. A SYNTHETIC brand
("Lumetra Naturals", example.com URLs) goes through the normal ingestion path: RssCrawler (feed parsing, normalization,
dedupe, insert; only the HTTP transport is mocked because synthetic feeds cannot be served from a public HTTPS host)
-> article-processor worker `run(--once)` (real NER/embeddings) -> brand discovery -> registration -> linking.
No brand is created manually and no backfill is run. Each worker run is a fresh `run()` (simulated restart).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from urllib.parse import urlsplit

DEV_URL = os.environ["DATABASE_URL"]
parts = urlsplit(DEV_URL)
LIVE_URL = parts._replace(path=parts.path.rstrip("/") + "_bd_live_test").geturl()
assert LIVE_URL.endswith("_test")
os.environ["DATABASE_URL"] = LIVE_URL  # everything below (app.db, settings) uses the isolated database
if not os.environ.get("JWT_SECRET"):  # app.db loads the web settings; no token is ever issued by this script
    import secrets

    os.environ["JWT_SECRET"] = secrets.token_hex(32)

import httpx  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

FEED = "https://feeds.synthetic-news.example/marketing.xml"
ITEM = ("<item><title>{t}</title><link>https://synthetic-news.example/{slug}</link><guid>{slug}</guid>"
        "<pubDate>{d}</pubDate><description>{s}</description></item>")
ARTICLES = [
    ("Lumetra Naturals launches vegan haircare range with creator-led campaign", "lumetra-1",
     "Wed, 16 Dec 2026 09:00:00 +0530",
     "The D2C beauty brand said the campaign will feature haircare creators across Instagram."),
    ("Lumetra Naturals ropes in fitness creators for its first influencer campaign", "lumetra-2",
     "Thu, 17 Dec 2026 10:00:00 +0530",
     "Lumetra Naturals will work with ten creators on its new campaign."),
]


def feed(n: int) -> bytes:
    items = "".join(ITEM.format(t=t, slug=slug, d=d, s=s) for t, slug, d, s in ARTICLES[:n])
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>Synthetic</title>{items}</channel></rss>'.encode()


def setup() -> None:
    admin = create_engine(parts._replace(path="/postgres").geturl().replace("postgresql://", "postgresql+psycopg://"),
                          isolation_level="AUTOCOMMIT")
    name = urlsplit(LIVE_URL).path.lstrip("/")
    with admin.connect() as c:
        if not c.scalar(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}):
            c.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    cfg = Config(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "alembic.ini"))
    cfg.attributes["database_url"] = LIVE_URL
    command.upgrade(cfg, "head")
    from app.db import normalize_database_url

    dev = create_engine(normalize_database_url(DEV_URL))
    with dev.connect() as c:  # read-only: mirror the dev ACTIVE embedding version and its calibrated thresholds
        v = c.execute(text("SELECT key, duplicate_similarity_threshold, event_similarity_threshold "
                           "FROM embedding_versions WHERE status = 'active'")).one()
    dev.dispose()
    from app.db import get_engine
    from tests.db_reset import reset_database

    reset_database(get_engine())
    with get_engine().begin() as c:
        c.execute(text("UPDATE embedding_versions SET status = 'retired', retired_at = now() WHERE status = 'active'"))
        c.execute(text("UPDATE embedding_versions SET status = 'active', activated_at = now(), retired_at = NULL, "
                       "duplicate_similarity_threshold = :d, event_similarity_threshold = :e WHERE key = :k"),
                  {"k": v.key, "d": v.duplicate_similarity_threshold, "e": v.event_similarity_threshold})
    from tests.crawler_helpers import add_source

    add_source("SYNTHETIC live-check feed", FEED)


def crawl(n: int) -> dict:
    from app.crawler.service import RssCrawler
    from app.db import get_sessionmaker
    from tests.crawler_helpers import crawler_settings, make_fetcher

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == FEED:
            return httpx.Response(200, content=feed(n), headers={"Content-Type": "application/rss+xml"})
        return httpx.Response(404)

    s = crawler_settings()
    result = RssCrawler(get_sessionmaker(), s, fetcher=make_fetcher(handler, s)).run_cycle(force=True)
    r = result.results[0]
    return {"status": r.status, "entries_found": r.entries_found, "articles_inserted": r.articles_inserted,
            "duplicates_skipped": r.duplicates_skipped}


def worker_run() -> float:
    """A fresh worker process equivalent: new engine, models loaded, one drain (`--once`), then exit."""
    from app.brand_discovery.config import BrandDiscoverySettings
    from app.processing.config import ProcessingSettings
    from app.workers import article_processor

    started = time.monotonic()
    code = article_processor.run(ProcessingSettings(database_url=LIVE_URL, query_embedding_port=0), once=True,
                                 stop=threading.Event(),
                                 discovery_settings=BrandDiscoverySettings(database_url=LIVE_URL))
    assert code == 0, code
    return round(time.monotonic() - started, 1)


def counts() -> dict:
    from app.db import get_engine

    with get_engine().connect() as c:
        one = lambda sql: c.execute(text(sql)).scalar()  # noqa: E731
        return {"articles": one("SELECT count(*) FROM articles"),
                "brands": one("SELECT count(*) FROM brands"),
                "auto_brands": c.execute(text("SELECT name, verification_state FROM brands "
                                              "WHERE discovery_method = 'auto'")).all().__repr__(),
                "article_brands": one("SELECT count(*) FROM article_brands"),
                "linked_mentions": one("SELECT count(*) FROM article_entities WHERE resolution = 'linked'"),
                "candidates": dict(c.execute(text("SELECT status, count(*) FROM brand_candidates GROUP BY 1")).all()),
                "decisions": one("SELECT count(*) FROM brand_discovery_decisions"),
                "enrichments": c.execute(text("SELECT attribute, value, method, status FROM brand_enrichments "
                                              "ORDER BY 1, 2")).all().__repr__(),
                "events": one("SELECT count(*) FROM events")}


def main() -> int:
    setup()
    report: dict = {"database": urlsplit(LIVE_URL).path.lstrip("/")}
    report["crawl_1"] = crawl(1)
    report["worker_1_seconds"] = worker_run()
    report["after_article_1"] = after1 = counts()
    assert "Lumetra Naturals" in after1["auto_brands"] and after1["article_brands"] == 1, after1
    report["crawl_2"] = crawl(2)
    report["worker_2_seconds"] = worker_run()  # restarted worker
    report["after_article_2"] = after2 = counts()
    assert after2["brands"] == 1 and after2["article_brands"] == 2, after2
    report["worker_3_seconds"] = worker_run()  # restart with nothing new: must change nothing
    report["after_restart"] = after3 = counts()
    assert after3 == after2, (after2, after3)
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
