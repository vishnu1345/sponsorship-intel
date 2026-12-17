"""Consistent key=value log lines. URLs are logged without query strings or credentials."""

import json
from urllib.parse import urlsplit


def safe_url(url: str | None) -> str:
    """scheme://host[:port]/path - drops userinfo, fragment and the (possibly sensitive) query."""
    if not url:
        return "-"
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return "<invalid-url>"
    query = "?…" if parts.query else ""
    return f"{parts.scheme}://{host}{port}{parts.path or '/'}{query}"


def _fmt(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.3f}"
    text = str(value)
    if not text or any(c in text for c in ' "=\n\t'):
        return json.dumps(text, ensure_ascii=False)
    return text


def kv(event: str, **fields: object) -> str:
    return " ".join([f"event={event}", *(f"{k}={_fmt(v)}" for k, v in fields.items())])
