"""Adapter registry: adapters register by key. Operators enable them in `adapter_state`; `EVIDENCE_DISABLED_ADAPTERS` and
the master switch override that (a disabled provider is never run, whatever the database says)."""

from __future__ import annotations

from app.evidence.adapters.base import AdapterSpec, SourceAdapter

_ADAPTERS: dict[str, SourceAdapter] = {}


def register(adapter: SourceAdapter) -> SourceAdapter:
    key = adapter.spec.key
    if key in _ADAPTERS and _ADAPTERS[key] is not adapter:
        raise ValueError(f"adapter {key!r} already registered")
    _ADAPTERS[key] = adapter
    return adapter


def unregister(key: str) -> None:
    _ADAPTERS.pop(key, None)


def get(key: str) -> SourceAdapter:
    try:
        return _ADAPTERS[key]
    except KeyError:
        raise KeyError(f"unknown adapter {key!r}") from None


def specs() -> list[AdapterSpec]:
    return [a.spec for a in _ADAPTERS.values()]
