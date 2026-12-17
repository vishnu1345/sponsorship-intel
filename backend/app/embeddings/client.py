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


# ------------------------------------------------------------------------- document embeddings (Phase 9)
@dataclass(frozen=True)
class DocumentEmbeddings:
    vectors: list[list[float]]
    truncated: list[bool]
    model_name: str
    model_revision: str


class DocumentEmbedder(Protocol):
    max_batch: int

    def embed_documents(self, texts: list[str]) -> DocumentEmbeddings: ...


class HttpDocumentEmbedder:
    """Creator/event embeddings through the article-processor's /embed-documents (no model in this process)."""

    max_batch = 16

    def __init__(self, base_url: str, *, timeout: float = 60.0, dimensions: int = 384) -> None:
        self.base_url = base_url.rstrip("/")
        self.dimensions = dimensions
        self._client = httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False)

    def embed_documents(self, texts: list[str]) -> DocumentEmbeddings:
        try:
            response = self._client.post(f"{self.base_url}/embed-documents", json={"texts": texts})
        except httpx.HTTPError as exc:
            raise QueryEmbeddingUnavailable(f"embedding service unreachable ({type(exc).__name__})") from exc
        if response.status_code != 200:
            raise QueryEmbeddingUnavailable(f"embedding service answered HTTP {response.status_code}")
        try:
            data = response.json()
            vectors = [validate_vector(v, self.dimensions) for v in data["vectors"]]
            truncated = [bool(t) for t in data["truncated"]]
            if len(vectors) != len(texts) or len(truncated) != len(texts):
                raise ValueError("count mismatch")
            return DocumentEmbeddings(vectors, truncated, str(data["model"]), str(data["revision"]))
        except (ValueError, KeyError, TypeError) as exc:
            raise QueryEmbeddingUnavailable("embedding service returned invalid vectors") from exc

    def close(self) -> None:
        self._client.close()


class LocalDocumentEmbedder:
    """In-process embedder around an EmbeddingProvider (tests; or a process that already holds the model)."""

    max_batch = 64

    def __init__(self, provider) -> None:
        self.provider = provider

    def embed_documents(self, texts: list[str]) -> DocumentEmbeddings:
        p = self.provider
        cuts = [p.truncate_to_tokens(t.strip(), p.max_input_tokens) for t in texts]
        return DocumentEmbeddings(p.embed(cuts), [c != t.strip() for c, t in zip(cuts, texts, strict=True)],
                                  p.model_name, p.model_revision)
