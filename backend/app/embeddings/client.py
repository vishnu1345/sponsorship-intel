"""Query embedders for search. The API and the discovery agent have no model in their image; they ask the
processor's internal endpoint (app.embeddings.server). Tests inject an in-process embedder."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.crawler.logfmt import kv
from app.processing.embeddings import validate_vector

logger = logging.getLogger("app.embeddings.client")


class QueryEmbeddingUnavailable(Exception):
    """No query vector can be produced right now (model service down, busy, timeout, bad answer)."""


@dataclass(frozen=True)
class QueryEmbedding:
    vector: list[float]
    model_name: str
    model_revision: str


class QueryEmbedder(Protocol):
    def embed_query(self, text: str) -> QueryEmbedding: ...


class HttpQueryEmbedder:
    def __init__(self, base_url: str, *, timeout: float = 5.0, concurrency: int = 4, dimensions: int = 384) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.dimensions = dimensions
        self._slots = threading.BoundedSemaphore(concurrency)
        self._client = httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False)

    def embed_query(self, text: str) -> QueryEmbedding:
        if not self._slots.acquire(timeout=self.timeout):
            raise QueryEmbeddingUnavailable("too many concurrent query embeddings")
        try:
            response = self._client.post(f"{self.base_url}/embed", json={"text": text})
        except httpx.HTTPError as exc:
            logger.warning(kv("search.query_embedding.unavailable", error=type(exc).__name__))
            raise QueryEmbeddingUnavailable(f"embedding service unreachable ({type(exc).__name__})") from exc
        finally:
            self._slots.release()
        if response.status_code != 200:
            raise QueryEmbeddingUnavailable(f"embedding service answered HTTP {response.status_code}")
        try:
            data = response.json()
            vector = validate_vector(data["vector"], self.dimensions)
            return QueryEmbedding(vector, str(data["model"]), str(data["revision"]))
        except (ValueError, KeyError, TypeError) as exc:
            raise QueryEmbeddingUnavailable("embedding service returned an invalid vector") from exc

    def close(self) -> None:
        self._client.close()
