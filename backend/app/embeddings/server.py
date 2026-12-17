"""Query-embedding endpoint, served by the article-processor (the only container with the model loaded).

    POST /embed   {"text": "..."}  ->  {"model", "revision", "dimensions", "vector": [...]}
    POST /embed-documents {"texts": [...]} -> {"model", "revision", "dimensions", "vectors": [[...]], "truncated": [...]}
                  (Phase 9: creator profile and event embeddings for the matching worker; <= 16 texts of
                  <= 2000 chars, each cut to the model's token limit)
    GET  /health                   ->  {"status": "ok", "model", "revision"} (503 while no model is loaded)

Internal only: it listens on the Compose network (no published port) and returns nothing but a vector for
the text it was given. Bounded: body <= 4 KB, text <= QUERY_MAX_CHARS, at most QUERY_CONCURRENCY inferences
at a time (others wait up to QUERY_WAIT_SECONDS, then get 503). Threaded stdlib server: no extra dependency.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.crawler.logfmt import kv
from app.processing.embeddings import EmbeddingProvider

logger = logging.getLogger("app.embeddings.server")

QUERY_MAX_CHARS = 500
MAX_BODY_BYTES = 4096
DOC_MAX_TEXTS = 16
DOC_MAX_CHARS = 2000
DOC_MAX_BODY_BYTES = 128 * 1024


@dataclass
class ProviderHolder:
    """The processor swaps the provider when the active version changes; requests read it once."""
    provider: EmbeddingProvider | None = None


class _Handler(BaseHTTPRequestHandler):
    server: QueryEmbeddingServer  # type: ignore[assignment]
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # no request lines (they would contain nothing useful anyway)
        return

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        if code in (400, 413):  # the request body may not have been read: never parse it as a next request
            self.send_header("Connection", "close")
            self.close_connection = True
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        provider = self.server.holder.provider
        if self.path != "/health":
            return self._send(404, {"detail": "not found"})
        if provider is None:
            return self._send(503, {"status": "loading"})
        return self._send(200, {"status": "ok", "model": provider.model_name, "revision": provider.model_revision})

    def do_POST(self):
        if self.path == "/embed-documents":
            return self._documents()
        if self.path != "/embed":
            return self._send(404, {"detail": "not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length <= 0 or length > MAX_BODY_BYTES:
            return self._send(413 if length > MAX_BODY_BYTES else 400, {"detail": "invalid body size"})
        try:
            data = json.loads(self.rfile.read(length))
            query = data["text"]
            if not isinstance(query, str) or not query.strip() or len(query) > QUERY_MAX_CHARS:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self._send(400, {"detail": f"body must be {{\"text\": <1-{QUERY_MAX_CHARS} chars>}}"})
        provider = self.server.holder.provider
        if provider is None:
            return self._send(503, {"detail": "model not loaded"})
        if not self.server.slots.acquire(timeout=self.server.wait_seconds):
            return self._send(503, {"detail": "busy"})
        try:
            cut = provider.truncate_to_tokens(query.strip(), provider.max_input_tokens)
            vector = provider.embed([cut])[0]
        except Exception as exc:
            logger.error(kv("embeddings.server.error", error=type(exc).__name__))
            return self._send(500, {"detail": "embedding failed"})
        finally:
            self.server.slots.release()
        return self._send(200, {"model": provider.model_name, "revision": provider.model_revision,
                                "dimensions": len(vector), "vector": vector})


    def _documents(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length <= 0 or length > DOC_MAX_BODY_BYTES:
            return self._send(413 if length > DOC_MAX_BODY_BYTES else 400, {"detail": "invalid body size"})
        try:
            texts = json.loads(self.rfile.read(length))["texts"]
            if (not isinstance(texts, list) or not 1 <= len(texts) <= DOC_MAX_TEXTS
                    or not all(isinstance(t, str) and t.strip() and len(t) <= DOC_MAX_CHARS for t in texts)):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self._send(400, {"detail": f"body must be {{\"texts\": [1-{DOC_MAX_TEXTS} strings of "
                                              f"1-{DOC_MAX_CHARS} chars]}}"})
        provider = self.server.holder.provider
        if provider is None:
            return self._send(503, {"detail": "model not loaded"})
        if not self.server.slots.acquire(timeout=self.server.wait_seconds):
            return self._send(503, {"detail": "busy"})
        try:
            cuts = [provider.truncate_to_tokens(t.strip(), provider.max_input_tokens) for t in texts]
            vectors = provider.embed(cuts)
        except Exception as exc:
            logger.error(kv("embeddings.server.error", error=type(exc).__name__, endpoint="documents"))
            return self._send(500, {"detail": "embedding failed"})
        finally:
            self.server.slots.release()
        return self._send(200, {"model": provider.model_name, "revision": provider.model_revision,
                                "dimensions": len(vectors[0]), "vectors": vectors,
                                "truncated": [c != t.strip() for c, t in zip(cuts, texts, strict=True)]})


class QueryEmbeddingServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], holder: ProviderHolder, *, concurrency: int = 2,
                 wait_seconds: float = 2.0) -> None:
        super().__init__(address, _Handler)
        self.holder = holder
        self.slots = threading.BoundedSemaphore(concurrency)
        self.wait_seconds = wait_seconds

    def start_background(self) -> threading.Thread:
        thread = threading.Thread(target=self.serve_forever, name="query-embedding-server", daemon=True)
        thread.start()
        logger.info(kv("embeddings.server.started", port=self.server_address[1]))
        return thread
