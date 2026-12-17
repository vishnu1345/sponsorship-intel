"""Article processing worker (embeddings, duplicate links, entities, brand links, event candidates).

    python -m app.workers.article_processor                 # scheduled: drain the queue every PROCESSING_INTERVAL_SECONDS
    python -m app.workers.article_processor --once          # drain the queue once, then exit
    python -m app.workers.article_processor --once --max-batches 1
    python -m app.workers.article_processor --once --retry-failed      # re-queue failed articles first
    python -m app.workers.article_processor --once --reprocess-stale   # re-queue articles from another pipeline version

Independent of the RSS worker: the crawler only inserts articles (status 'pending' by default) and
never waits for this worker. Waits for PostgreSQL + the Alembic head, then loads the model of the ACTIVE
embedding version (table embedding_versions) and spaCy ONCE; both are reloaded only when another embedding
version is activated (`python -m app.embeddings activate`), detected at the start of every cycle.
In scheduled mode it also serves query embeddings for search on QUERY_EMBEDDING_PORT (internal network). SIGTERM/SIGINT: the article being persisted finishes, the rest of the claimed
batch is released to 'pending', sleeps are interrupted.
Exit codes: 0 ok, 1 startup failure (config, database or model loading).
"""

import argparse
import logging
import sys
import threading
import time

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.crawler.logfmt import kv
from app.db import normalize_database_url
from app.embeddings.server import ProviderHolder, QueryEmbeddingServer
from app.embeddings.versions import EmbeddingVersionInfo, get_active
from app.processing.config import ProcessingSettings, get_processing_settings
from app.processing.embeddings import EmbeddingProvider, SentenceTransformerProvider
from app.processing.entities import EntityExtractor
from app.processing.service import ArticleProcessor
from app.workers.rss_worker import configure_logging, install_signal_handlers, wait_until_ready

logger = logging.getLogger("app.workers.article_processor")


def load_models(settings: ProcessingSettings, version: EmbeddingVersionInfo) -> tuple[EmbeddingProvider, EntityExtractor]:
    started = time.monotonic()
    embedder = SentenceTransformerProvider(version.model_name, version.model_revision,
                                           device=settings.embedding_device, batch_size=settings.embedding_batch_size)
    extractor = EntityExtractor.load(settings.spacy_model)
    logger.info(kv("worker.models_loaded", embedding_version=version.key, embedding_model=embedder.model_name,
                   revision=embedder.model_revision[:12], dimensions=embedder.dimensions,
                   max_input_tokens=embedder.max_input_tokens, device=settings.embedding_device,
                   spacy_model=extractor.model_id, load_s=round(time.monotonic() - started, 1)))
    return embedder, extractor


def _active_version(sessions) -> EmbeddingVersionInfo | None:
    with sessions() as session:
        return get_active(session)


def run(settings: ProcessingSettings, *, once: bool, stop: threading.Event, max_batches: int | None = None,
        retry_failed: bool = False, reprocess_stale: bool = False,
        model_loader=load_models) -> int:
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True,
                           hide_parameters=True, pool_size=2, max_overflow=2)
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    holder = ProviderHolder()
    server = None
    try:
        if not wait_until_ready(engine, stop, settings.processing_startup_timeout_seconds):
            return 0 if stop.is_set() else 1

        def build(version: EmbeddingVersionInfo | None) -> ArticleProcessor | None:
            if version is None:
                logger.error(kv("worker.no_active_embedding_version"))
                return None
            try:
                embedder, extractor = model_loader(settings, version)
                processor = ArticleProcessor(sessions, settings, embedder, extractor, version=version, stop_event=stop)
            except Exception as exc:
                logger.error(kv("worker.model_load_failed", version=version.key, error=type(exc).__name__,
                                detail=str(exc)[:300]))
                return None
            holder.provider = embedder
            return processor

        processor = build(_active_version(sessions))
        if processor is None:
            return 1
        if retry_failed or reprocess_stale:
            processor.requeue(stale_versions=reprocess_stale, failed=retry_failed)
        if not once and settings.query_embedding_port:
            server = QueryEmbeddingServer(("0.0.0.0", settings.query_embedding_port), holder,
                                          concurrency=settings.query_embedding_concurrency)
            server.start_background()

        def cycle(current: ArticleProcessor) -> ArticleProcessor | None:
            active = _active_version(sessions)
            if active is None or active.id != current.embedding_version.id:
                logger.warning(kv("worker.embedding_version_switch", old=current.embedding_version.key,
                                  new=active.key if active else None))
                holder.provider = None
                current = build(active)
                if current is None:
                    return None
            result = current.run_cycle(max_batches=max_batches)
            if result.version_changed and not stop.is_set():
                return cycle(current)
            return current

        if once:
            return 0 if cycle(processor) is not None else 1
        logger.info(kv("worker.scheduled", interval_s=settings.processing_interval_seconds))
        while not stop.is_set():
            try:
                processor = cycle(processor) or processor
            except Exception:  # e.g. database briefly unavailable: log, retry next interval
                logger.exception(kv("processing.cycle.error"))
            stop.wait(settings.processing_interval_seconds)
        return 0
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        engine.dispose()
        logger.info(kv("worker.stopped"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.workers.article_processor",
                                     description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="drain the processing queue once and exit")
    parser.add_argument("--max-batches", type=int, default=None, help="stop a cycle after N batches")
    parser.add_argument("--retry-failed", action="store_true",
                        help="re-queue failed articles (including those that used up their attempts)")
    parser.add_argument("--reprocess-stale", action="store_true",
                        help="re-queue completed articles processed by a different pipeline/model version")
    args = parser.parse_args(argv)
    if args.max_batches is not None and args.max_batches < 1:
        parser.error("--max-batches must be >= 1")
    configure_logging()
    # httpx2 (used by huggingface_hub) logs full request URLs incl. query strings at INFO.
    for noisy in ("sentence_transformers", "transformers", "huggingface_hub", "filelock", "urllib3", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    stop = threading.Event()
    install_signal_handlers(stop)
    try:
        settings = get_processing_settings()
    except Exception as exc:  # pydantic ValidationError: field names only, never values
        logger.error(kv("worker.config_error", error=type(exc).__name__, detail=str(exc).splitlines()[0]))
        return 1
    return run(settings, once=args.once, stop=stop, max_batches=args.max_batches,
               retry_failed=args.retry_failed, reprocess_stale=args.reprocess_stale)


if __name__ == "__main__":
    sys.exit(main())
