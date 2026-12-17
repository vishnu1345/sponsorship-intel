"""Lightweight in-memory sliding-window rate limiter for auth endpoints.

Single-process only: counters are not shared between workers or replicas and reset
on restart. A distributed limiter (e.g. Redis-backed) is a documented future step.
"""

import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from app.config import get_settings


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: int) -> int | None:
        """Record a hit. Returns seconds to wait if over the limit, else None."""
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= now - window:
                hits.popleft()
            if len(hits) >= limit:
                return max(1, int(hits[0] + window - now) + 1)
            hits.append(now)
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = SlidingWindowLimiter()


def client_ip(request: Request) -> str:
    """Client address for rate limiting.

    Default: the socket peer address. Only enable TRUST_PROXY_HEADERS behind a reverse
    proxy that *overwrites/appends* X-Forwarded-For with the real client address (e.g.
    nginx `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for`); then the
    right-most entry is the one that proxy added. The Next.js dev proxy forwards the
    client's header unchanged, so it must not be trusted.
    """
    if get_settings().trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def enforce_rate_limit(key: str) -> None:
    settings = get_settings()
    if settings.auth_rate_limit_max == 0:
        return
    retry_after = limiter.hit(
        key, settings.auth_rate_limit_max, settings.auth_rate_limit_window_seconds
    )
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )


def auth_rate_limit(request: Request) -> None:
    """Per client address, per endpoint."""
    enforce_rate_limit(f"ip|{request.url.path}|{client_ip(request)}")
