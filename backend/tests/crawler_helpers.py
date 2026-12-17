"""Shared helpers for crawler tests: feed fixtures, fake DNS, mocked HTTP, source rows.
No test touches the network: HTTP goes through httpx.MockTransport and DNS through fakes."""

import os
import uuid
from collections.abc import Callable

import httpx

from app.crawler.config import CrawlerSettings
from app.crawler.fetch import FeedFetcher
from app.crawler.netsafe import UnsafeDestination
from app.db import get_sessionmaker
from app.models import Source
from app.normalization import source_identity_url

PUBLIC_IP = "93.184.215.14"

RSS_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>Example Business</title><link>https://news.example.com/</link>
  <item>
    <title>  Brand  X launches &lt;b&gt;new&lt;/b&gt; campaign &amp;amp; contest </title>
    <link>https://news.example.com/2026/brand-x?utm_source=rss&amp;id=42#top</link>
    <guid isPermaLink="false">bx-42</guid>
    <pubDate>Tue, 15 Dec 2026 10:00:00 +0530</pubDate>
    <description><![CDATA[<p>Brand X&nbsp;announced a <a href="/x">creator</a>   programme.</p><script>alert(1)</script>]]></description>
  </item>
  <item>
    <title>Relative link story</title>
    <link>/2026/relative-story</link>
    <pubDate>not a date</pubDate>
  </item>
  <item>
    <title></title>
    <link>https://news.example.com/2026/no-title</link>
  </item>
  <item>
    <title>No link at all</title>
  </item>
</channel></rss>"""

ATOM_FEED = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Example Atom</title><id>urn:uuid:feed</id><updated>2026-12-16T08:00:00Z</updated>
  <entry>
    <title type="html">Atom &lt;em&gt;entry&lt;/em&gt; one</title>
    <link rel="alternate" href="https://atom.example.org/posts/1"/>
    <id>urn:uuid:entry-1</id>
    <published>2026-12-16T07:30:00+02:00</published>
    <updated>2026-12-16T08:00:00Z</updated>
    <summary>First   summary</summary>
  </entry>
  <entry>
    <title>Atom entry two</title>
    <link href="posts/2"/>
    <id>urn:uuid:entry-2</id>
    <updated>2026-12-16T09:00:00Z</updated>
  </entry>
</feed>"""

EMPTY_RSS = b'<?xml version="1.0"?><rss version="2.0"><channel><title>Empty</title></channel></rss>'


def rss_with_items(*links: str) -> bytes:
    items = "".join(f"<item><title>Story {i}</title><link>{link}</link></item>" for i, link in enumerate(links))
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{items}</channel></rss>'.encode()


def crawler_settings(**overrides) -> CrawlerSettings:
    values = dict(
        database_url=os.environ["DATABASE_URL"],
        rss_per_host_delay_seconds=0,
        rss_retry_backoff_seconds=1,
        rss_max_retries=2,
        rss_respect_robots_txt=False,
        rss_min_source_interval_seconds=900,
    )
    values.update(overrides)
    return CrawlerSettings(**values)


class FakeResolver:
    """Host -> list of IPs. Unknown hosts resolve to a public address. Mirrors the real
    resolver's policy check so redirect/SSRF logic is exercised without DNS."""

    def __init__(self, mapping: dict[str, list[str]] | None = None) -> None:
        self.mapping = mapping or {}
        self.calls: list[str] = []

    def __call__(self, host: str, port: int) -> list[str]:
        import ipaddress

        from app.crawler.netsafe import is_public_address

        self.calls.append(host)
        addresses = self.mapping.get(host, [PUBLIC_IP])
        if any(not is_public_address(ipaddress.ip_address(a)) for a in addresses):
            raise UnsafeDestination("host resolves to a non-public address")
        return addresses


class Sleeps(list):
    def __call__(self, seconds: float) -> None:
        self.append(seconds)


def make_fetcher(handler: Callable[[httpx.Request], httpx.Response], settings: CrawlerSettings | None = None,
                 resolver: FakeResolver | None = None, sleeps: Sleeps | None = None) -> FeedFetcher:
    settings = settings or crawler_settings()
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False,
                          headers={"User-Agent": settings.rss_user_agent})
    return FeedFetcher(settings, client=client, resolver=resolver or FakeResolver(),
                       sleep=sleeps if sleeps is not None else Sleeps(), rng=lambda: 0.0)


def add_source(name: str, url: str, *, source_type: str = "rss", priority: int = 50, active: bool = True) -> uuid.UUID:
    with get_sessionmaker()() as s:
        src = Source(name=name, homepage_url="https://news.example.com/", source_type=source_type, source_url=url,
                     normalized_source_url=source_identity_url(url), priority=priority, is_active=active,
                     language="en", origin="manual")
        s.add(src)
        s.commit()
        return src.id
