"""Article processing worker (embeddings, duplicate links, entities, brand links, event candidates).

    python -m app.workers.article_processor                 # scheduled: drain the queue every PROCESSING_INTERVAL_SECONDS
    python -m app.workers.article_processor --once          # drain the queue once, then exit
    python -m app.workers.article_processor --once --max-batches 1
    python -m app.workers.article_processor --once --retry-failed      # re-queue failed articles first
    python -m app.workers.article_processor --once --reprocess-stale   # re-queue articles from another pipeline version
    python -m app.workers.article_processor --once --reprocess-stale --since-days 14 --limit 300 --unlinked-only

Independent of the RSS worker: the crawler only inserts articles (status 'pending' by default) and
never waits for this worker. Waits for PostgreSQL + the Alembic head, then loads the model of the ACTIVE
embedding version (table embedding_versions) and spaCy ONCE; both are reloaded only when another embedding
version is activated (`python -m app.embeddings activate`), detected at the start of every cycle.
After every cycle it runs the Phase 15A brand discovery lifecycle (app/brand_discovery: candidates, automatic
registration, enrichment, relinking of stored mentions), then the Phase 15B signal pipeline (app/signals:
classification, single-source events, automatic eligibility, rescore trigger) and, between cycles, queued
`brand_discovery` / `event_signals` admin jobs.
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

from app import jobs
from app.brand_discovery.config import BrandDiscoverySettings, get_brand_discovery_settings
from app.brand_discovery.service import BrandDiscoveryService
from app.signals.config import SignalSettings, get_signal_settings
from app.signals.service import SignalService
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
        retry_failed: bool = False, reprocess_stale: bool = False, reprocess_scope: dict | None = None,
        model_loader=load_models, discovery_settings: BrandDiscoverySettings | None = None,
        discovery_factory=BrandDiscoveryService, signal_settings: SignalSettings | None = None,
        signal_factory=SignalService) -> int:
    engine = create_engine(normalize_database_url(settings.database_url), pool_pre_ping=True,
                           hide_parameters=True, pool_size=2, max_overflow=2)
    sessions = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    holder = ProviderHolder()
    server = None
    discovery = None
    if discovery_settings is not None and discovery_settings.brand_discovery_enabled:
        discovery = discovery_factory(sessions, discovery_settings, event_window_hours=settings.event_window_hours,
                                      stop=stop)
    signals = None
    if signal_settings is not None and signal_settings.signals_enabled:
        signals = signal_factory(sessions, signal_settings, event_window_hours=settings.event_window_hours, stop=stop)
    try:
        if not wait_until_ready(engine, stop, settings.processing_startup_timeout_seconds):
            return 0 if stop.is_set() else 1
        from app.providers import register_startup

        register_startup(sessions, "article-processor",
                         ollama=any(getattr(x, attr, "off") == "ollama" for x, attr in (
                             (signal_settings, "signals_llm_provider"),
                             (discovery_settings, "brand_enrichment_llm_provider"))),
                         search=getattr(discovery_settings, "search_provider", "disabled") != "disabled",
                         gemini_purposes=tuple(purpose for x, attr, purpose in (
                             (signal_settings, "signals_llm_provider", "signals"),
                             (discovery_settings, "brand_enrichment_llm_provider", "enrichment"))
                             if getattr(x, attr, "off") == "gemini"))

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
            processor.after_batches = _after_batches(discovery, signals, content=_content_stage(
                sessions, extractor, settings, stop), evidence=_evidence_stage(sessions))
            return processor

        processor = build(_active_version(sessions))
        if processor is None:
            return 1
        if retry_failed or reprocess_stale:
            processor.requeue(stale_versions=reprocess_stale, failed=retry_failed, **(reprocess_scope or {}))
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
            runners = {}  # sleeps in slices; queued admin jobs run between them
            if discovery is not None:
                runners["brand_discovery"] = lambda params: _discovery_job(discovery, params)
            if signals is not None:
                runners["event_signals"] = lambda params: _signals_job(signals, params)
            if runners:
                jobs.wait_and_run(stop, settings.processing_interval_seconds, sessions, runners)
            else:
                stop.wait(settings.processing_interval_seconds)
        return 0
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        engine.dispose()
        logger.info(kv("worker.stopped"))


class _ContentStage:
    """Phase 15C: full-text mentions (article_contents) -> entities + relinking, before discovery/signals."""

    def __init__(self, sessions, extractor, settings, stop) -> None:
        self.sessions, self.extractor, self.settings, self.stop = sessions, extractor, settings, stop

    def run_cycle(self):
        from app.processing.content_stage import process_contents

        return process_contents(self.sessions, self.extractor, limit=25,
                                event_window_hours=self.settings.event_window_hours, stop=self.stop)


def _content_stage(sessions, extractor, settings, stop):
    return _ContentStage(sessions, extractor, settings, stop)


def _evidence_stage(sessions):
    """MS1: mirror stored articles / classified signals into the unified evidence model (read-only on legacy tables;
    disabled with EVIDENCE_MIRROR_ENABLED=false)."""
    from app.evidence.config import get_evidence_settings
    from app.evidence.legacy import EvidenceMirror

    settings = get_evidence_settings()
    return EvidenceMirror(sessions, settings) if settings.evidence_mirror_enabled else None


def _after_batches(discovery, signals, content=None, evidence=None):
    """Content mentions first, then discovery (it registers brands and relinks mentions), then signals (they read
    the links), then the evidence mirror (it reads their output and never feeds back into them)."""
    if discovery is None and signals is None and content is None and evidence is None:
        return None

    def run_stages() -> dict:
        reports = {}
        for name, stage in (("content", content), ("brand_discovery", discovery), ("signals", signals),
                            ("evidence", evidence)):
            if stage is None:
                continue
            try:
                reports[name] = stage.run_cycle()
            except Exception as exc:  # one stage never blocks the other
                logger.error(kv("processing.stage.failed", stage=name, error=type(exc).__name__))
        return reports
    return run_stages


def _signals_job(signals: SignalService, params: dict):
    report = signals.run_cycle(reclassify=bool(params.get("reclassify")))
    if report.status == "busy":
        return None, "busy", None
    return {k: v for k, v in report.as_dict().items() if isinstance(v, (int, str, bool))}, None, None


def _discovery_job(discovery: BrandDiscoveryService, params: dict):
    report = discovery.run_cycle(reconsider=bool(params.get("reconsider")))
    if report.status == "busy":
        return None, "busy", None
    out = report.as_dict()
    out.pop("registered_names", None)
    return {k: v for k, v in out.items() if isinstance(v, (int, str))} | {"outcomes": report.outcomes}, None, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.workers.article_processor",
                                     description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="drain the processing queue once and exit")
    parser.add_argument("--max-batches", type=int, default=None, help="stop a cycle after N batches")
    parser.add_argument("--retry-failed", action="store_true",
                        help="re-queue failed articles (including those that used up their attempts)")
    parser.add_argument("--reprocess-stale", action="store_true",
                        help="re-queue completed articles processed by a different pipeline/model version")
    parser.add_argument("--since-days", type=int, default=None, help="with --reprocess-stale: only recent articles")
    parser.add_argument("--limit", type=int, default=None, help="with --reprocess-stale: at most N (newest first)")
    parser.add_argument("--unlinked-only", action="store_true",
                        help="with --reprocess-stale: only articles with no brand link yet")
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
    try:
        discovery_settings = get_brand_discovery_settings()
        signal_settings = get_signal_settings()
    except Exception as exc:
        logger.error(kv("worker.config_error", error=type(exc).__name__, detail=str(exc).splitlines()[0]))
        return 1
    return run(settings, once=args.once, stop=stop, max_batches=args.max_batches,
               retry_failed=args.retry_failed, reprocess_stale=args.reprocess_stale,
               reprocess_scope={"since_days": args.since_days, "limit": args.limit,
                                "unlinked_only": args.unlinked_only},
               discovery_settings=discovery_settings, signal_settings=signal_settings)


if __name__ == "__main__":
    sys.exit(main())
