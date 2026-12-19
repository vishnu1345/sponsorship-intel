"""Read-only official API transport. The key is sent in a header to a fixed origin."""

import json
import time
from typing import Protocol

import httpx
from sqlalchemy.dialects.postgresql import insert

from app.agents.llm.usage import quota_day
from app.crawler.netsafe import PinnedTransport
from app.evidence.adapters.base import QuotaExceeded
from app.models import YouTubeQuota

COSTS = {"search": ("search", 1), "videos": ("read", 1), "channels": ("read", 1), "playlistItems": ("read", 1)}
MAX_BODY = 2_000_000


class ProviderError(Exception):
    pass


class ProviderQuota(QuotaExceeded):
    pass


class Provider(Protocol):
    def list(self, endpoint: str, **params) -> list[dict]: ...


class DataAPI:
    def __init__(self, settings, sessions, *, client=None, sleep=time.sleep):
        self.settings, self.sessions, self.sleep = settings, sessions, sleep
        self.client = client or httpx.Client(
            transport=PinnedTransport(), timeout=10, trust_env=False, follow_redirects=False,
        )
        self.used = {"search": 0, "read": 0}
        self.cache = {}

    def close(self):
        self.client.close()

    def _reserve(self, endpoint):
        pool, cost = COSTS[endpoint]
        st = self.settings
        run_cap = st.youtube_searches_per_run if pool == "search" else st.youtube_units_per_run
        day_cap = st.youtube_daily_searches if pool == "search" else st.youtube_daily_units
        if self.used[pool] + cost > run_cap or day_cap < cost:
            raise QuotaExceeded("local YouTube run or daily quota")
        day = quota_day()
        insert_usage = insert(YouTubeQuota).values(day=day, pool=pool, used=cost)
        with self.sessions() as s, s.begin():
            value = s.execute(insert_usage.on_conflict_do_update(
                index_elements=["day", "pool"], set_={"used": YouTubeQuota.used + cost},
                where=YouTubeQuota.used + cost <= day_cap,
            ).returning(YouTubeQuota.used)).scalar()
            if value is None:
                raise QuotaExceeded("local YouTube daily quota")
        self.used[pool] += cost

    def list(self, endpoint, **params):
        if endpoint not in COSTS:
            raise ValueError("unsupported endpoint")
        st = self.settings
        if not st.youtube_use_approved or not st.youtube_api_key.get_secret_value():
            raise ProviderError("YouTube API key and approved use required")
        key = (endpoint, tuple(sorted(params.items())))
        if key in self.cache:
            return self.cache[key]
        for attempt in range(2):
            self._reserve(endpoint)
            try:
                with self.client.stream(
                    "GET", f"https://youtube.googleapis.com/youtube/v3/{endpoint}", params=params,
                    headers={"X-Goog-Api-Key": st.youtube_api_key.get_secret_value()},
                ) as resp:
                    status = resp.status_code
                    retry_after = resp.headers.get("retry-after")
                    body = bytearray()
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        body.extend(chunk)
                        if len(body) > MAX_BODY:
                            raise ProviderError("YouTube response too large")
            except httpx.TransportError:
                status, retry_after, body = 503, None, b""
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                data = {}
            if status == 200 and isinstance(data, dict) and isinstance(data.get("items"), list):
                items = [row for row in data["items"][:50] if isinstance(row, dict)]
                self.cache[key] = items
                return items
            quota_reasons = (b'"quotaExceeded"', b'"dailyLimitExceeded"', b'"rateLimitExceeded"', b'"userRateLimitExceeded"')
            if status == 429 or (status == 403 and any(reason in body for reason in quota_reasons)):
                raise ProviderQuota("YouTube provider quota or rate limit")
            if status >= 500 and attempt == 0 and retry_after is None:
                self.sleep(1)
                continue
            raise ProviderError(f"YouTube response HTTP {status}")
        raise ProviderError("YouTube retry exhausted")
