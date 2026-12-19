"""robots.txt policy (RFC 9309) for feed URLs, cached per origin for one crawl cycle.

- 2xx: parsed; the crawler User-Agent's rules apply; Crawl-delay raises the host delay (<= 60 s).
- 4xx (incl. 401/403/404): "unavailable" -> no restrictions (RFC 9309 2.3.1.3).
- 5xx / network failure: "unreachable" -> assume complete disallow for this cycle (2.3.1.4).
"""

import logging
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from app.crawler.fetch import FeedFetcher, FetchError
from app.crawler.logfmt import kv

logger = logging.getLogger("app.crawler.robots")

ROBOTS_MAX_BYTES = 512_000


class _Rules:
    def __init__(self, parser: RobotFileParser | None, allow_all: bool) -> None:
        self.parser = parser
        self.allow_all = allow_all


class RobotsPolicy:
    def __init__(self, fetcher: FeedFetcher, user_agent: str, *, strict: bool = False, before_request=None) -> None:
        self._fetcher = fetcher
        self._user_agent = user_agent
        self._strict = strict
        self._before_request = before_request
        self._cache: dict[str, _Rules] = {}

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        rules = self._cache.get(origin)
        if rules is None:
            rules = self._cache[origin] = self._load(origin, parts.hostname or "")
        if rules.allow_all:
            return True
        if rules.parser is None:
            return False
        return rules.parser.can_fetch(self._user_agent, url)

    def sitemaps(self, url: str) -> list[str]:
        """Advertised sitemap URLs from the already-loaded robots policy."""
        parts = urlsplit(url)
        rules = self._cache.get(f"{parts.scheme}://{parts.netloc}")
        return (rules.parser.site_maps() or []) if rules and rules.parser else []

    def _load(self, origin: str, host: str) -> _Rules:
        robots_url = f"{origin}/robots.txt"
        try:
            extra = {"before_request": self._before_request} if self._before_request else {}
            result = self._fetcher.fetch(robots_url, max_bytes=ROBOTS_MAX_BYTES, max_retries=0, accept="text/plain", **extra)
        except FetchError as err:
            if (err.http_status in (404, 410) if self._strict else
                    err.http_status is not None and 400 <= err.http_status < 500):
                logger.info(kv("crawl.robots.unavailable", origin=origin, status=err.http_status))
                return _Rules(None, allow_all=True)
            logger.warning(kv("crawl.robots.unreachable", origin=origin, reason=err.message))
            return _Rules(None, allow_all=False)
        if self._strict and (getattr(result, "content_type", None) or "").lower().startswith("text/html"):
            return _Rules(None, allow_all=False)
        parser = RobotFileParser()
        parser.parse((result.content or b"").decode("utf-8", errors="replace").splitlines())
        delay = parser.crawl_delay(self._user_agent)
        if delay:
            self._fetcher.set_host_delay(host, float(delay))
        return _Rules(parser, allow_all=False)
