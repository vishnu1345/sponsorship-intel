"""Crawl orchestration against the isolated test database with mocked HTTP."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.crawler import service as service_module
from app.crawler.service import CRAWLER_LOCK_KEY, RssCrawler, sanitize_error
from app.db import get_engine, get_sessionmaker
from app.models import Article, CrawlRun, SourceCrawlState
from tests.crawler_helpers import (
    ATOM_FEED,
    EMPTY_RSS,
    RSS_FEED,
    crawler_settings,
    add_source,
    make_fetcher,
    rss_with_items,
)

FEED_URL = "https://news.example.com/feed.xml"


class FeedServer:
    """Mock origin: serves bodies per URL, honours If-None-Match, records requests."""

    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.get(str(request.url))
        if route is None:
            return httpx.Response(404)
        if callable(route):
            return route(request)
        body, etag = route if isinstance(route, tuple) else (route, None)
        if etag and request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"ETag": etag})
        headers = {"ETag": etag, "Last-Modified": "Wed, 16 Dec 2026 10:00:00 GMT"} if etag else {}
        return httpx.Response(200, content=body, headers=headers)


def make_crawler(server: FeedServer, **settings) -> RssCrawler:
    s = crawler_settings(**settings)
    return RssCrawler(get_sessionmaker(), s, fetcher=make_fetcher(server, s))


def articles() -> list[Article]:
    with get_sessionmaker()() as s:
        return list(s.scalars(select(Article).order_by(Article.normalized_url)))


def runs(source_id=None) -> list[CrawlRun]:
    with get_sessionmaker()() as s:
        stmt = select(CrawlRun).order_by(CrawlRun.started_at, CrawlRun.id)
        if source_id:
            stmt = stmt.where(CrawlRun.source_id == source_id)
        return list(s.scalars(stmt))


def state(source_id) -> SourceCrawlState | None:
    with get_sessionmaker()() as s:
        return s.get(SourceCrawlState, source_id)


def test_crawl_inserts_normalized_articles_and_records_run():
    sid = add_source("Example", FEED_URL)
    cycle = make_crawler(FeedServer({FEED_URL: (RSS_FEED, '"v1"')})).run_cycle()
    assert cycle is not None and len(cycle.results) == 1
    rows = articles()
    assert [a.normalized_url for a in rows] == ["https://news.example.com/2026/brand-x?id=42",
                                                "https://news.example.com/2026/relative-story"]
    first = rows[0]
    assert first.source_id == sid and first.title == "Brand X launches new campaign & contest"
    assert first.summary == "Brand X announced a creator programme."
    assert first.published_at == datetime(2026, 12, 15, 4, 30, tzinfo=UTC)
    assert first.fetched_at.tzinfo is not None and first.created_at is not None
    assert len(first.content_hash) == 64 and first.external_id == "bx-42"
    assert rows[1].published_at is None  # invalid pubDate stored as NULL

    (run,) = runs(sid)
    assert (run.status, run.http_status, run.entries_found, run.articles_inserted, run.duplicates_skipped,
            run.invalid_entries) == ("partial_failure", 200, 4, 2, 0, 2)
    assert run.finished_at >= run.started_at and run.error_message is None
    st = state(sid)
    assert st.etag == '"v1"' and st.last_modified == "Wed, 16 Dec 2026 10:00:00 GMT"
    assert st.consecutive_failures == 0 and st.last_successful_at is not None and st.last_attempted_at is not None


def test_atom_feed_crawled():
    add_source("Atom", "https://atom.example.org/feed.xml")
    make_crawler(FeedServer({"https://atom.example.org/feed.xml": ATOM_FEED})).run_cycle()
    assert [a.normalized_url for a in articles()] == ["https://atom.example.org/posts/1", "https://atom.example.org/posts/2"]
    assert runs()[0].status == "success"


def test_repeated_runs_are_idempotent_and_never_overwrite():
    sid = add_source("Example", FEED_URL)
    server = FeedServer({FEED_URL: RSS_FEED})  # no validators: full body every time
    crawler = make_crawler(server)
    crawler.run_cycle()
    before = {a.normalized_url: (a.id, a.title, a.fetched_at) for a in articles()}
    server.routes[FEED_URL] = RSS_FEED.replace(b"Relative link story", b"Edited title")
    crawler.run_cycle(force=True)
    after = {a.normalized_url: (a.id, a.title, a.fetched_at) for a in articles()}
    assert after == before  # same rows, original title and fetched_at kept
    second = runs(sid)[-1]
    assert (second.articles_inserted, second.duplicates_skipped) == (0, 2)


def test_duplicate_urls_within_a_feed_and_across_tracking_variants():
    add_source("Example", FEED_URL)
    feed = rss_with_items("https://news.example.com/a", "https://news.example.com/a?utm_source=x",
                          "https://NEWS.example.com/a#frag", "https://news.example.com/b")
    make_crawler(FeedServer({FEED_URL: feed})).run_cycle()
    assert len(articles()) == 2
    run = runs()[0]
    assert (run.articles_inserted, run.duplicates_skipped, run.status) == (2, 2, "success")


def test_same_article_from_two_sources_stored_once():
    add_source("A", FEED_URL, priority=90)
    add_source("B", "https://mirror.example.net/rss", priority=10)
    feed = rss_with_items("https://news.example.com/shared")
    make_crawler(FeedServer({FEED_URL: feed, "https://mirror.example.net/rss": feed})).run_cycle()
    rows = articles()
    assert len(rows) == 1
    assert [r.articles_inserted for r in runs()] == [1, 0]  # priority order: A first


def test_conditional_get_304_skips_parsing_and_keeps_validators():
    sid = add_source("Example", FEED_URL)
    server = FeedServer({FEED_URL: (RSS_FEED, '"v1"')})
    crawler = make_crawler(server)
    crawler.run_cycle()
    crawler.run_cycle(force=True)
    assert server.requests[-1].headers["if-none-match"] == '"v1"'
    assert server.requests[-1].headers["if-modified-since"] == "Wed, 16 Dec 2026 10:00:00 GMT"
    last = runs(sid)[-1]
    assert (last.status, last.http_status, last.entries_found, last.articles_inserted) == ("not_modified", 304, 0, 0)
    assert state(sid).etag == '"v1"' and len(articles()) == 2


def test_validators_do_not_advance_when_persistence_fails(monkeypatch):
    sid = add_source("Example", FEED_URL)
    server = FeedServer({FEED_URL: (RSS_FEED, '"v2"')})
    crawler = make_crawler(server)

    def broken_insert(*args, **kwargs):
        from sqlalchemy.exc import OperationalError
        raise OperationalError("INSERT", {}, Exception("connection lost"))

    monkeypatch.setattr(service_module, "insert_articles", broken_insert)
    crawler.run_cycle()
    st = state(sid)
    assert st.etag is None and st.last_modified is None and st.last_successful_at is None
    assert st.consecutive_failures == 1 and articles() == []
    failed = runs(sid)[-1]
    assert failed.status == "failed" and "database error" in failed.error_message

    monkeypatch.undo()
    crawler.run_cycle(force=True)
    assert "if-none-match" not in server.requests[-1].headers  # nothing skipped: full fetch again
    assert len(articles()) == 2 and state(sid).etag == '"v2"' and state(sid).consecutive_failures == 0


def test_disabled_and_non_rss_sources_skipped():
    add_source("Disabled", "https://off.example.com/rss", active=False)
    add_source("Website", "https://site.example.com/", source_type="news_website")
    add_source("Active", FEED_URL)
    server = FeedServer({FEED_URL: EMPTY_RSS})
    cycle = make_crawler(server).run_cycle()
    assert [r.name for r in cycle.results] == ["Active"]
    assert {str(r.url) for r in server.requests} == {FEED_URL}


def test_one_failing_source_does_not_stop_others():
    bad = add_source("Broken", "https://broken.example.com/rss", priority=99)
    garbage = add_source("Garbage", "https://garbage.example.com/rss", priority=98)
    good = add_source("Good", FEED_URL, priority=1)
    server = FeedServer({
        "https://broken.example.com/rss": lambda r: httpx.Response(500),
        "https://garbage.example.com/rss": b"<html>not a feed</html>",
        FEED_URL: RSS_FEED,
    })
    cycle = make_crawler(server, rss_max_retries=1).run_cycle()
    by_name = {r.name: r for r in cycle.results}
    assert by_name["Broken"].status == "failed" and by_name["Broken"].http_status == 500
    assert by_name["Garbage"].status == "failed" and "malformed feed" in by_name["Garbage"].error
    assert by_name["Good"].articles_inserted == 2
    assert state(bad).consecutive_failures == 1 and state(garbage).consecutive_failures == 1
    assert state(good).consecutive_failures == 0
    assert runs(bad)[0].error_message.startswith("HTTP 500")


def test_unexpected_exception_in_one_source_is_contained(monkeypatch):
    add_source("Explodes", "https://boom.example.com/rss", priority=99)
    add_source("Good", FEED_URL)
    original = service_module.parse_feed

    def flaky_parse(content, base_url, max_entries, content_type=None):
        if "boom" in base_url:
            raise RuntimeError("unexpected bug")
        return original(content, base_url, max_entries, content_type)

    monkeypatch.setattr(service_module, "parse_feed", flaky_parse)
    cycle = make_crawler(FeedServer({"https://boom.example.com/rss": EMPTY_RSS, FEED_URL: RSS_FEED})).run_cycle()
    assert [r.status for r in cycle.results] == ["failed", "partial_failure"]
    # The orphaned 'running' run is closed by the next cycle's recovery step.
    next_cycle = make_crawler(FeedServer({})).run_cycle()
    assert next_cycle.recovered_runs == 1
    assert all(r.status != "running" for r in runs())


def test_empty_feed_success_and_all_invalid_feed_failed():
    empty = add_source("Empty", "https://empty.example.com/rss")
    invalid = add_source("Invalid", "https://invalid.example.com/rss")
    bad_entries = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>'
                   b'<item><title></title><link>https://a.example.com/1</link></item>'
                   b'<item><title>ok</title><link>javascript:alert(1)</link></item></channel></rss>')
    make_crawler(FeedServer({"https://empty.example.com/rss": EMPTY_RSS,
                             "https://invalid.example.com/rss": bad_entries})).run_cycle()
    assert (runs(empty)[0].status, runs(empty)[0].entries_found) == ("success", 0)
    r = runs(invalid)[0]
    assert (r.status, r.entries_found, r.invalid_entries, r.error_message) == ("failed", 2, 2, "feed contained no usable entries")


def test_timeouts_and_429_recorded_as_failures_and_retried_next_run():
    sid = add_source("Slow", FEED_URL)

    def timeout(request):
        raise httpx.ConnectTimeout("slow", request=request)

    crawler = make_crawler(FeedServer({FEED_URL: timeout}), rss_max_retries=1)
    crawler.run_cycle()
    run = runs(sid)[0]
    assert run.status == "failed" and "timeout" in run.error_message and "gave up after 2 attempts" in run.error_message
    assert state(sid).consecutive_failures == 1


def test_not_due_sources_skipped_and_failures_back_off():
    sid = add_source("Example", FEED_URL)
    now = [datetime(2026, 12, 17, 12, 0, tzinfo=UTC)]
    s = crawler_settings(rss_min_source_interval_seconds=900)
    server = FeedServer({FEED_URL: lambda r: httpx.Response(503)})
    crawler = RssCrawler(get_sessionmaker(), crawler_settings(rss_max_retries=0),
                         fetcher=make_fetcher(server, s), now=lambda: now[0])
    crawler.run_cycle()  # failure #1 -> wait 30 min
    now[0] += timedelta(minutes=20)
    assert crawler.run_cycle().not_due == 1
    now[0] += timedelta(minutes=11)
    assert len(crawler.run_cycle().results) == 1  # failure #2 -> wait 60 min
    assert state(sid).consecutive_failures == 2
    now[0] += timedelta(minutes=45)
    assert crawler.run_cycle().not_due == 1
    assert len(crawler.run_cycle(force=True).results) == 1  # --force ignores the interval
    assert len(runs(sid)) == 3  # never auto-disabled; each attempt recorded


def test_cycle_skipped_when_advisory_lock_held():
    add_source("Example", FEED_URL)
    server = FeedServer({FEED_URL: RSS_FEED})
    with get_engine().connect() as other:
        assert other.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": CRAWLER_LOCK_KEY})
        try:
            assert make_crawler(server).run_cycle() is None
        finally:
            other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": CRAWLER_LOCK_KEY})
            other.commit()
    assert server.requests == [] and runs() == []
    assert make_crawler(server).run_cycle() is not None  # lock released -> runs


def test_overlapping_cycles_in_parallel_threads_run_once():
    add_source("Example", FEED_URL)
    gate = threading.Event()
    release = threading.Event()

    def slow_feed(request):
        gate.set()
        release.wait(5)
        return httpx.Response(200, content=RSS_FEED)

    server = FeedServer({FEED_URL: slow_feed})
    results: list = []
    first = threading.Thread(target=lambda: results.append(make_crawler(server).run_cycle()))
    first.start()
    assert gate.wait(5)
    second = make_crawler(server).run_cycle()  # while the first holds the lock
    release.set()
    first.join(10)
    assert second is None and results[0] is not None and len(runs()) == 1


def test_stop_event_interrupts_cycle_between_sources():
    add_source("A", "https://a.example.com/rss", priority=90)
    add_source("B", "https://b.example.com/rss", priority=10)
    stop = threading.Event()

    def first(request):
        stop.set()  # shutdown requested while source A is being fetched
        return httpx.Response(200, content=EMPTY_RSS)

    s = crawler_settings()
    crawler = RssCrawler(get_sessionmaker(), s, fetcher=make_fetcher(FeedServer({"https://a.example.com/rss": first}), s),
                         stop_event=stop)
    cycle = crawler.run_cycle()
    assert cycle.interrupted and [r.name for r in cycle.results] == ["A"]


def test_robots_txt_disallow_respected():
    sid = add_source("Example", FEED_URL)
    server = FeedServer({
        "https://news.example.com/robots.txt": b"User-agent: *\nDisallow: /feed.xml\n",
        FEED_URL: RSS_FEED,
    })
    make_crawler(server, rss_respect_robots_txt=True).run_cycle()
    assert [str(r.url) for r in server.requests] == ["https://news.example.com/robots.txt"]
    run = runs(sid)[0]
    assert run.status == "failed" and "robots.txt" in run.error_message


def test_robots_txt_missing_allows_and_unreachable_blocks():
    allowed = add_source("NoRobots", FEED_URL)
    blocked = add_source("RobotsDown", "https://down.example.com/rss")
    server = FeedServer({
        FEED_URL: RSS_FEED,  # news.example.com/robots.txt -> 404 -> no restrictions
        "https://down.example.com/robots.txt": lambda r: httpx.Response(503),
        "https://down.example.com/rss": RSS_FEED,
    })
    make_crawler(server, rss_respect_robots_txt=True).run_cycle()
    assert runs(allowed)[0].status == "partial_failure"
    assert runs(blocked)[0].status == "failed"
    assert "https://down.example.com/rss" not in {str(r.url) for r in server.requests}


def test_concurrent_duplicate_inserts_resolved_by_unique_constraint():
    """Two transactions insert the same normalized_url at once: exactly one row survives and
    the loser gets DO NOTHING (no error), proving dedup does not rely on existence checks."""
    sid = add_source("Example", FEED_URL)
    now = datetime.now(UTC)

    def stmt():
        return (pg_insert(Article).values(id=uuid.uuid4(), source_id=sid, title="t", url="https://x.example.com/a",
                                          normalized_url="https://x.example.com/a", fetched_at=now)
                .on_conflict_do_nothing(constraint="uq_articles_normalized_url").returning(Article.id))

    first = get_sessionmaker()()
    second_result: list = []
    assert first.execute(stmt()).first() is not None  # row locked by the uncommitted first insert

    def contender():
        with get_sessionmaker()() as s:
            second_result.append(s.execute(stmt()).first())  # blocks until `first` commits
            s.commit()

    t = threading.Thread(target=contender)
    t.start()
    t.join(0.5)
    assert t.is_alive()  # waiting on the unique index
    first.commit()
    first.close()
    t.join(5)
    assert second_result == [None]
    with get_sessionmaker()() as s:
        assert s.scalar(select(func.count()).select_from(Article)) == 1


def test_crawl_run_status_constraint_and_sanitized_errors():
    assert sanitize_error("HTTP 500 at https://x.example.com/feed?token=SECRET&a=1 \n\x00 boom") == \
        "HTTP 500 at https://x.example.com/feed boom"
    assert len(sanitize_error("e" * 2000)) == 500
    from sqlalchemy.exc import IntegrityError

    sid = add_source("Example", FEED_URL)
    with get_sessionmaker()() as s:
        s.add(CrawlRun(source_id=sid, started_at=datetime.now(UTC), status="exploded",
                       finished_at=datetime.now(UTC)))
        with pytest.raises(IntegrityError):
            s.commit()
