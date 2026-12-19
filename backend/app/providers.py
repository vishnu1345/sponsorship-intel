"""Phase 15D: provider health (startup probes) and circuit breakers for optional local providers.

Providers: `ollama` (local LLM: signals and brand-enrichment fallback, research agent), `search` (private SearXNG),
`embeddings` (article-processor /embed-documents), `email` (console simulator by default). All are optional: with a
provider disabled or down, the deterministic pipeline keeps running.

`ProviderGate` stops repeated failing calls: after FAILURE_THRESHOLD consecutive provider failures (timeouts,
connection errors, 5xx, rate limits; not invalid model output) the gate opens for a cooldown that doubles on each
further failure (capped). While open, callers skip the provider and defer the work; after the cooldown one trial call
is allowed (half-open). State is per process and mirrored to `pipeline_state` (`provider:<name>:<component>`) so the
admin health page can show it. Probes call only operator-configured internal URLs (Compose service names), never
content-derived URLs, and record no secrets.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime

import httpx
from sqlalchemy import text

from app.crawler.logfmt import kv

logger = logging.getLogger("app.providers")

FAILURE_THRESHOLD = 2
BASE_COOLDOWN_SECONDS = 60.0
MAX_COOLDOWN_SECONDS = 1800.0

_registry: dict[str, ProviderGate] = {}
_lock = threading.Lock()
_context: dict = {"sessions": None, "component": "unknown"}


def configure(sessions, component: str) -> None:
    """Worker start-up: where to mirror gate state (optional) and which component this process is."""
    _context["sessions"], _context["component"] = sessions, component


class ProviderGate:
    def __init__(self, name: str, *, threshold: int = FAILURE_THRESHOLD, base_cooldown: float = BASE_COOLDOWN_SECONDS,
                 max_cooldown: float = MAX_COOLDOWN_SECONDS, monotonic=time.monotonic) -> None:
        self.name = name
        self.threshold = max(1, threshold)
        self.base_cooldown = base_cooldown
        self.max_cooldown = max_cooldown
        self.monotonic = monotonic
        self.failures = 0
        self.cooldown = base_cooldown
        self.open_until: float | None = None
        self.last_error: str | None = None
        self.skipped = 0
        self.configured = True
        self.probe: dict = {}
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        if not self.configured:
            return "disabled"
        if self.open_until is None:
            return "closed" if self.failures == 0 else "degraded"
        return "open" if self.monotonic() < self.open_until else "half_open"

    def allow(self) -> bool:
        with self._lock:
            if not self.configured:
                self.skipped += 1
                return False
            if self.open_until is not None and self.monotonic() < self.open_until:
                self.skipped += 1
                return False
            return True

    def success(self) -> None:
        with self._lock:
            changed = self.failures > 0 or self.open_until is not None
            self.failures, self.open_until, self.cooldown, self.last_error = 0, None, self.base_cooldown, None
        if changed:
            logger.info(kv("provider.recovered", provider=self.name))
            self.persist()

    def failure(self, code: str) -> None:
        with self._lock:
            self.failures += 1
            self.last_error = str(code)[:120]
            opened = self.failures >= self.threshold
            if opened:
                self.open_until = self.monotonic() + self.cooldown
                cooldown, self.cooldown = self.cooldown, min(self.cooldown * 2, self.max_cooldown)
        if opened:
            logger.warning(kv("provider.circuit_open", provider=self.name, failures=self.failures,
                              cooldown_s=round(cooldown), error=self.last_error))
            self.persist()

    def snapshot(self) -> dict:
        remaining = None if self.open_until is None else max(0.0, self.open_until - self.monotonic())
        return {"provider": self.name, "state": self.state, "configured": self.configured,
                "consecutive_failures": self.failures, "last_error": self.last_error,
                "retry_in_seconds": None if remaining is None else round(remaining),
                "skipped_calls": self.skipped, "probe": self.probe}

    def persist(self) -> None:
        sessions = _context["sessions"]
        if sessions is None:
            return
        try:
            with sessions() as s, s.begin():
                s.execute(text("""
                    INSERT INTO pipeline_state (key, value, updated_at) VALUES (:k, CAST(:v AS jsonb), now())
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"""),
                          {"k": f"provider:{self.name}:{_context['component']}",
                           "v": json.dumps({**self.snapshot(), "component": _context["component"],
                                            "at": datetime.now(UTC).isoformat()})})
        except Exception:  # noqa: BLE001: visibility only; never breaks the caller
            logger.debug("provider state not persisted", exc_info=True)


def gate(name: str) -> ProviderGate:
    with _lock:
        if name not in _registry:
            _registry[name] = ProviderGate(name)
        return _registry[name]


def reset_gates() -> None:  # tests
    with _lock:
        _registry.clear()


# ------------------------------------------------------------------------------------------- probes
def _get(url: str, timeout: float) -> httpx.Response:
    with httpx.Client(timeout=timeout, trust_env=False) as c:
        return c.get(url)


def probe_ollama(base_url: str | None, model: str | None, timeout: float = 5.0, get=_get) -> dict:
    if not base_url:
        return {"status": "not_configured"}
    try:
        r = get(f"{base_url.rstrip('/')}/api/tags", timeout)
    except httpx.HTTPError as exc:
        return {"status": "unreachable", "error": type(exc).__name__}
    if r.status_code != 200:
        return {"status": "error", "http_status": r.status_code}
    names = {m.get("name") for m in (r.json().get("models") or []) if isinstance(m, dict)}
    if model and model not in names and f"{model}:latest" not in names:
        return {"status": "model_missing", "model": model}
    return {"status": "ok", "model": model}


def probe_http_health(base_url: str | None, path: str, timeout: float = 5.0, get=_get) -> dict:
    if not base_url:
        return {"status": "not_configured"}
    try:
        r = get(f"{base_url.rstrip('/')}{path}", timeout)
    except httpx.HTTPError as exc:
        return {"status": "unreachable", "error": type(exc).__name__}
    return {"status": "ok"} if r.status_code == 200 else {"status": "error", "http_status": r.status_code}


def register(name: str, *, configured: bool, probe: dict | None = None, detail: dict | None = None) -> ProviderGate:
    """Record a provider's configuration and start-up probe. A configured provider whose probe fails starts with
    its gate open (no failing calls until the cooldown passes)."""
    g = gate(name)
    g.configured = configured
    g.probe = {**(probe or {}), **(detail or {}), "checked_at": datetime.now(UTC).isoformat()}
    if configured and probe and probe.get("status") not in ("ok", None):
        for _ in range(g.threshold):
            g.failure(f"startup probe: {probe.get('status')}")
    logger.info(kv("provider.status", provider=name, configured=configured,
                   probe=(probe or {}).get("status", "skipped"), state=g.state))
    g.persist()
    return g


def is_provider_failure(exc: Exception) -> bool:
    """Failures that say the PROVIDER is unwell (worth backing off), not that one input was bad."""
    if getattr(exc, "transient", False):
        return True
    message = str(getattr(exc, "message", exc)).lower()
    return any(t in message for t in ("429", "rate limit", "unavailable", "blocked", "unresponsive"))


def provider_states(s) -> list[dict]:
    rows = s.execute(text("SELECT key, value, updated_at FROM pipeline_state WHERE key LIKE 'provider:%' "
                          "ORDER BY key")).all()
    return [{**(r.value or {}), "key": r.key, "updated_at": r.updated_at.isoformat()} for r in rows]


def probe_gemini(purposes) -> dict:
    """Phase 15E: confirms the key and each purpose's model (GET models/{model}; no generation, no quota use)."""
    from app.agents.llm import LLMError
    from app.agents.llm.factory import get_gemini_settings
    from app.agents.llm.gemini import GeminiProvider

    st = get_gemini_settings()
    if not st.configured:
        return {"status": "no_api_key"}
    models = sorted({st.model_for(p) for p in purposes})
    if not all(models):
        return {"status": "no_model"}
    results = {}
    for model in models:
        try:
            provider = GeminiProvider(st.gemini_api_key.get_secret_value(), model, base_url=st.gemini_base_url)
        except LLMError:
            return {"status": "misconfigured"}
        try:
            results[model] = provider.probe()["status"]
        finally:
            provider.close()
    status = "ok" if all(v == "ok" for v in results.values()) else next(v for v in results.values() if v != "ok")
    return {"status": status, "models": results}


def register_startup(sessions, component: str, *, ollama: bool = False, search: bool = False,
                     embeddings_url: str | None = None, email_provider: str | None = None,
                     gemini_purposes: tuple[str, ...] = ()) -> None:
    """One call per worker at start-up: which optional providers this component uses, and whether they answer.
    Never raises (visibility must not stop a worker)."""
    import os

    try:
        configure(sessions, component)
        base = os.environ.get("OLLAMA_BASE_URL", "http://ollama:11434")
        model = os.environ.get("OLLAMA_MODEL", "qwen3:1.7b")
        register("ollama", configured=ollama, probe=probe_ollama(base, model) if ollama else None)
        if gemini_purposes:
            register("gemini", configured=True, probe=probe_gemini(gemini_purposes),
                     detail={"purposes": list(gemini_purposes)})
        searx = os.environ.get("SEARXNG_BASE_URL") or None
        register("search", configured=search, probe=probe_http_health(searx, "/healthz") if search else None,
                 detail={"provider": os.environ.get("SEARCH_PROVIDER", "disabled")})
        if embeddings_url is not None:
            register("embeddings", configured=bool(embeddings_url),
                     probe=probe_http_health(embeddings_url, "/health") if embeddings_url else None)
        if email_provider is not None:
            register("email", configured=True, detail={"provider": email_provider,
                                                       "simulated": email_provider == "console"})
    except Exception:  # noqa: BLE001
        logger.warning(kv("provider.startup_check_failed", component=component), exc_info=True)
