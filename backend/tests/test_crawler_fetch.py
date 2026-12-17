"""HTTP fetching behaviour with mocked transports (no network)."""

import httpx
import pytest

from app.crawler.fetch import FetchError, parse_retry_after
from tests.crawler_helpers import RSS_FEED, FakeResolver, Sleeps, crawler_settings, make_fetcher

URL = "https://news.example.com/feed.xml"


def ok(content=RSS_FEED, **headers):
    return httpx.Response(200, content=content, headers=headers)


def test_success_returns_body_and_validators_and_sends_user_agent():
    seen = {}

    def handler(request):
        seen.update(request.headers)
        return ok(etag='"v1"', **{"last-modified": "Tue, 15 Dec 2026 10:00:00 GMT"})

    result = make_fetcher(handler).fetch(URL)
    assert result.content == RSS_FEED and result.http_status == 200 and not result.not_modified
    assert result.etag == '"v1"' and result.last_modified == "Tue, 15 Dec 2026 10:00:00 GMT"
    assert seen["user-agent"].startswith("SponsorshipIntelRSS/")
    assert "if-none-match" not in seen


def test_conditional_request_headers_and_304():
    seen = {}

    def handler(request):
        seen.update(request.headers)
        return httpx.Response(304)

    result = make_fetcher(handler).fetch(URL, etag='"v1"', last_modified="Tue, 15 Dec 2026 10:00:00 GMT")
    assert seen["if-none-match"] == '"v1"'
    assert seen["if-modified-since"] == "Tue, 15 Dec 2026 10:00:00 GMT"
    assert result.not_modified and result.content is None and result.http_status == 304


def test_transient_errors_retried_with_exponential_backoff_then_succeed():
    statuses = iter([503, 502])
    sleeps = Sleeps()

    def handler(request):
        code = next(statuses, 200)
        return ok() if code == 200 else httpx.Response(code)

    result = make_fetcher(handler, sleeps=sleeps).fetch(URL)
    assert result.http_status == 200 and result.attempts == 3
    assert sleeps == [1.0, 2.0]  # backoff 1s * 2^(n-1), jitter disabled in tests


def test_retries_are_bounded():
    calls = []
    sleeps = Sleeps()

    def handler(request):
        calls.append(1)
        return httpx.Response(500)

    with pytest.raises(FetchError) as exc:
        make_fetcher(handler, crawler_settings(rss_max_retries=2), sleeps=sleeps).fetch(URL)
    assert len(calls) == 3 and len(sleeps) == 2
    assert exc.value.http_status == 500 and "gave up after 3 attempts" in exc.value.message


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 451])
def test_permanent_client_errors_not_retried(status):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(status)

    with pytest.raises(FetchError) as exc:
        make_fetcher(handler).fetch(URL)
    assert len(calls) == 1 and exc.value.http_status == status and not exc.value.transient


def test_429_honours_retry_after():
    responses = iter([httpx.Response(429, headers={"Retry-After": "7"}), ok()])
    sleeps = Sleeps()
    result = make_fetcher(lambda r: next(responses), sleeps=sleeps).fetch(URL)
    assert result.http_status == 200 and sleeps == [7.0]


def test_429_with_excessive_retry_after_defers_without_sleeping():
    sleeps = Sleeps()
    handler = lambda r: httpx.Response(429, headers={"Retry-After": "3600"})  # noqa: E731
    with pytest.raises(FetchError) as exc:
        make_fetcher(handler, crawler_settings(rss_max_retry_after_seconds=300), sleeps=sleeps).fetch(URL)
    assert sleeps == [] and exc.value.http_status == 429 and "exceeds" in exc.value.message


def test_retry_after_parsing():
    from datetime import UTC, datetime

    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    assert parse_retry_after("120") == 120.0
    assert parse_retry_after("Thu, 17 Dec 2026 12:01:00 GMT", now) == 60.0
    assert parse_retry_after("Thu, 17 Dec 2026 11:00:00 GMT", now) == 0.0
    assert parse_retry_after("soon") is None and parse_retry_after(None) is None


def test_timeouts_retried_then_reported():
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(FetchError) as exc:
        make_fetcher(handler, crawler_settings(rss_max_retries=1)).fetch(URL)
    assert len(calls) == 2 and exc.value.transient and "timeout (ReadTimeout)" in exc.value.message


def test_connection_errors_retried():
    attempts = iter([httpx.ConnectError("refused"), None])

    def handler(request):
        err = next(attempts)
        if err:
            raise err
        return ok()

    assert make_fetcher(handler).fetch(URL).attempts == 2


def test_oversized_response_rejected_by_content_length():
    settings = crawler_settings(rss_max_response_bytes=2048)
    with pytest.raises(FetchError, match="too large"):
        make_fetcher(lambda r: ok(b"x" * 5000), settings).fetch(URL)


def test_oversized_streamed_response_rejected_without_content_length():
    settings = crawler_settings(rss_max_response_bytes=2048)

    def handler(request):
        return httpx.Response(200, content=iter([b"x" * 1024] * 10))  # chunked, no Content-Length

    with pytest.raises(FetchError, match="too large"):
        make_fetcher(handler, settings).fetch(URL)


def test_safe_redirect_followed_and_final_url_reported():
    def handler(request):
        if request.url.path == "/feed.xml":
            return httpx.Response(301, headers={"Location": "/new-feed.xml"})
        return ok()

    result = make_fetcher(handler).fetch(URL)
    assert result.final_url == "https://news.example.com/new-feed.xml"


@pytest.mark.parametrize(
    ("location", "mapping"),
    [
        ("http://169.254.169.254/latest/meta-data/", {}),  # cloud metadata (IP literal)
        ("http://127.0.0.1:8000/admin", {}),
        ("http://[::1]/", {}),
        ("http://backend:8000/sources", {}),  # internal Docker service name (single label)
        ("http://localhost/", {}),
        ("https://internal.example.com/feed", {"internal.example.com": ["10.0.0.7"]}),  # resolves private
        ("https://mixed.example.com/feed", {"mixed.example.com": ["93.184.215.14", "192.168.1.5"]}),
        ("https://v6.example.com/feed", {"v6.example.com": ["::ffff:127.0.0.1"]}),
        ("file:///etc/passwd", {}),
        ("https://user:pw@news.example.com/feed", {}),
        ("https://news.example.com:6379/", {}),  # non-standard port
    ],
)
def test_unsafe_redirects_rejected_before_connecting(location, mapping):
    """Starts from an http:// feed so the https->http downgrade rule does not mask the SSRF check."""
    start = "http://news.example.com/feed.xml"
    requested = []

    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(302, headers={"Location": location})

    with pytest.raises(FetchError) as exc:
        make_fetcher(handler, resolver=FakeResolver(mapping)).fetch(start)
    assert "unsafe destination" in exc.value.message and not exc.value.transient
    assert requested == [start]  # the unsafe target was never requested


def test_https_to_http_downgrade_refused():
    handler = lambda r: httpx.Response(301, headers={"Location": "http://news.example.com/feed.xml"})  # noqa: E731
    with pytest.raises(FetchError, match="https to http"):
        make_fetcher(handler).fetch(URL)


def test_redirect_loops_bounded():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(302, headers={"Location": f"/hop{len(calls)}"})

    with pytest.raises(FetchError, match="too many redirects"):
        make_fetcher(handler, crawler_settings(rss_max_redirects=3)).fetch(URL)
    assert len(calls) == 4


def test_unsafe_initial_url_rejected():
    with pytest.raises(FetchError, match="unsafe destination"):
        make_fetcher(lambda r: ok(), resolver=FakeResolver({"news.example.com": ["10.1.2.3"]})).fetch(URL)


def test_per_host_politeness_delay():
    sleeps = Sleeps()
    fetcher = make_fetcher(lambda r: ok(), crawler_settings(rss_per_host_delay_seconds=5), sleeps=sleeps)
    fetcher._monotonic = lambda: 100.0  # frozen clock: second request is "immediately" after the first
    fetcher.fetch(URL)
    assert sleeps == []
    fetcher.fetch(URL)
    assert sleeps == [5.0]
    fetcher.fetch("https://other.example.com/feed.xml")  # different host: no wait
    assert sleeps == [5.0]
