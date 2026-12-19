"""Continuous signal pipeline (Phase 15B), run by the article-processor after brand discovery every cycle:

  1. sync        every linked (article, brand) pair gets an article_signals row; unlinked pairs are removed;
                 a changed classification version or a changed set of brands in an article re-queues rows
  2. classify    bounded batch, per article (roles depend on the other linked brands): deterministic rules,
                 then a bounded local-LLM pass for uncertain pairs (validated, cached, never above 'moderate')
  3. events      a meaningful signal (responsible brand, moderate+) joins the brand's existing event for the same
                 story (duplicate links / content hash / embedding similarity) or establishes one on its own
  4. eligibility events whose evidence changed (or whose policy version is outdated, or accepted ones due for a
                 freshness re-check) are decided by app.signals.eligibility; manual decisions are never touched
  5. matching    when the set of accepted events changes, a 'rescore' admin job is queued for the matching worker

Restart-safe and idempotent: all state is in Postgres (needs_classification / needs_evaluation flags, attempts with
backoff), event membership is unique per (brand, article), decisions are only logged when they change, and one
cycle runs at a time cluster-wide (session advisory lock).
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.brand_discovery.rules import compact, identity_base
from app.crawler.logfmt import kv
from app.jobs import sanitize
from app.matching.facts import _story_keys
from app.normalization import normalize_name
from app.processing.service import PROCESSING_LOCK_KEY
from app.signals import llm as signal_llm
from app.signals.config import SignalSettings
from app.signals.eligibility import Decision, EventEvidence, MemberEvidence, decide
from app.signals.rules import (
    BrandForms, Classification, Pattern, assess, classify, input_hash, resolve_article_roles,
)

logger = logging.getLogger("app.signals")

SIGNALS_LOCK_KEY = 0x5349_5250_0016
STATE_KEY = "signals_last_cycle"


@dataclass
class SignalCycleReport:
    status: str = "ok"
    classification_version: str = ""
    policy_version: str = ""
    pairs_added: int = 0
    pairs_removed: int = 0
    requeued: int = 0
    classified: int = 0
    meaningful: int = 0
    llm_calls: int = 0
    llm_failures: int = 0
    llm_cache_hits: int = 0
    classify_failures: int = 0
    events_created: int = 0
    events_joined: int = 0
    events_skipped_no_vector: int = 0
    evaluated: int = 0
    accepted: int = 0
    pending: int = 0
    rejected: int = 0
    decisions_changed: int = 0
    accepted_changed: int = 0
    rescore_queued: bool = False
    duration_ms: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


class SignalService:
    def __init__(self, session_factory: sessionmaker[Session], settings: SignalSettings, *, llm=None,
                 event_window_hours: float = 72.0, stop: threading.Event | None = None) -> None:
        self.sessions = session_factory
        self.settings = settings
        self.policy = settings.policy
        self.version = settings.classification_version
        self.llm = llm  # None = build from settings; False = disabled; else a provider (tests)
        self.event_window_hours = event_window_hours
        self.stop = stop or threading.Event()

    # ------------------------------------------------------------------------------------- cycle
    def run_cycle(self, *, reclassify: bool = False, now: datetime | None = None) -> SignalCycleReport:
        report = SignalCycleReport(classification_version=self.version, policy_version=self.policy.version)
        if not self.settings.signals_enabled:
            report.status = "disabled"
            return report
        started = time.monotonic()
        now = now or datetime.now(UTC)
        engine = self.sessions.kw["bind"]
        with engine.connect() as lock_conn:
            if not lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": SIGNALS_LOCK_KEY}).scalar():
                report.status = "busy"
                return report
            try:
                self.sync(report, reclassify=reclassify, now=now)
                self.classify_pending(report, datetime.now(UTC))  # retry backoff runs on the real clock
                self.generate_events(report)
                self.evaluate_events(report, now)
                if report.accepted_changed:  # an event became / stopped being / changed while accepted
                    report.rescore_queued = self._queue_rescore()
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SIGNALS_LOCK_KEY})
                lock_conn.commit()
                self._close()
        report.duration_ms = int((time.monotonic() - started) * 1000)
        self._save_state(report)
        if report.classified or report.evaluated or report.pairs_added or report.pairs_removed:
            logger.info(kv("signals.cycle", **{k: v for k, v in report.as_dict().items() if not isinstance(v, list)}))
        return report

    # --------------------------------------------------------------------------------- 1. sync
    def sync(self, report: SignalCycleReport, *, reclassify: bool, now: datetime) -> None:
        with self.sessions() as s, s.begin():
            added = s.execute(text("""
                INSERT INTO article_signals (id, article_id, brand_id)
                SELECT gen_random_uuid(), ab.article_id, ab.brand_id FROM article_brands ab
                WHERE NOT EXISTS (SELECT 1 FROM article_signals x
                                  WHERE x.article_id = ab.article_id AND x.brand_id = ab.brand_id)
                ON CONFLICT (article_id, brand_id) DO NOTHING
                RETURNING article_id
            """)).scalars().all()
            removed = s.execute(text("""
                DELETE FROM article_signals x
                WHERE NOT EXISTS (SELECT 1 FROM article_brands ab
                                  WHERE ab.article_id = x.article_id AND ab.brand_id = x.brand_id)
                RETURNING article_id, brand_id
            """)).all()
            report.pairs_added, report.pairs_removed = len(added), len(removed)
            touched = list({str(a) for a in added} | {str(a) for a, _ in removed})
            if touched:  # roles depend on the other brands of the article: re-classify its remaining pairs
                s.execute(text("""UPDATE article_signals SET needs_classification = true
                                  WHERE article_id = ANY(CAST(:a AS uuid[]))"""), {"a": touched})
            for article_id, brand_id in removed:
                s.execute(text("""UPDATE events SET needs_evaluation = true WHERE id IN (
                                  SELECT event_id FROM event_articles WHERE article_id = :a AND brand_id = :b)"""),
                          {"a": article_id, "b": brand_id})
            report.requeued = s.execute(text("""
                UPDATE article_signals SET needs_classification = true, attempts = 0, next_attempt_at = NULL
                WHERE NOT needs_classification AND (:all OR policy_version IS DISTINCT FROM :v)
            """), {"all": reclassify, "v": self.version}).rowcount
            s.execute(text("""
                UPDATE events SET needs_evaluation = true
                WHERE NOT needs_evaluation AND COALESCE(review_source, '') NOT IN ('manual', 'discovery_candidate')
                  AND (policy_version IS DISTINCT FROM :pv
                       OR (status = 'accepted' AND evaluated_at < :due))
            """), {"pv": self.policy.version, "due": now - timedelta(hours=self.settings.signals_reevaluate_hours)})

    # ----------------------------------------------------------------------------- 2. classify
    def classify_pending(self, report: SignalCycleReport, now: datetime) -> None:
        with self.sessions() as s:
            articles = s.execute(text("""
                SELECT x.article_id, max(COALESCE(a.published_at, a.fetched_at)) AS eff
                FROM article_signals x JOIN articles a ON a.id = x.article_id
                WHERE x.needs_classification AND (x.next_attempt_at IS NULL OR x.next_attempt_at <= :now)
                GROUP BY x.article_id ORDER BY eff DESC, x.article_id LIMIT :n
            """), {"now": now, "n": self.settings.signals_classify_batch}).scalars().all()
        for article_id in articles:
            if self.stop.is_set():
                return
            try:
                self._classify_article(article_id, report)
            except Exception as exc:  # one article never stops the cycle
                report.classify_failures += 1
                report.errors.append(f"classify: {type(exc).__name__}"[:200])
                self._record_failure(article_id, exc)

    def _brand_forms(self, s: Session, brand_ids: list[uuid.UUID]) -> dict[uuid.UUID, BrandForms]:
        forms: dict = defaultdict(set)
        names: dict = {}
        for bid, name in s.execute(text("SELECT id, name FROM brands WHERE id = ANY(CAST(:b AS uuid[]))"),
                                   {"b": [str(b) for b in brand_ids]}):
            names[bid] = name
            forms[bid].add(name)
        for bid, alias in s.execute(text("SELECT brand_id, alias FROM brand_aliases WHERE brand_id = ANY(CAST(:b AS uuid[]))"),
                                    {"b": [str(b) for b in brand_ids]}):
            forms[bid].add(alias)
        return {b: BrandForms(names[b], tuple(sorted(forms[b]))) for b in names}

    def _classify_article(self, article_id: uuid.UUID, report: SignalCycleReport) -> None:
        with self.sessions() as s:
            art = s.execute(text("""
                SELECT a.title, a.summary, a.published_at, src.name AS source, c.text AS content,
                       c.content_hash FROM articles a
                JOIN sources src ON src.id = a.source_id
                LEFT JOIN article_contents c ON c.article_id = a.id AND c.status = 'fetched'
                WHERE a.id = :a"""), {"a": article_id}).one()
            rows = s.execute(text("SELECT id, brand_id, needs_classification, signal_type, strength, brand_role, "
                                  "quote, features FROM article_signals WHERE article_id = :a"),
                             {"a": article_id}).all()
            brand_ids = [r.brand_id for r in rows]
            forms = self._brand_forms(s, brand_ids)
            spans: dict = defaultdict(lambda: defaultdict(list))
            for bid, fld, start, end in s.execute(text("""
                    SELECT brand_id, source_field, start_offset, end_offset FROM article_entities
                    WHERE article_id = :a AND resolution = 'linked' AND start_offset IS NOT NULL"""), {"a": article_id}):
                spans[bid][fld].append((start, end))
        results: dict[uuid.UUID, Classification] = {}
        hashes: dict[uuid.UUID, str] = {}
        for bid in brand_ids:
            if bid not in forms:
                continue
            others = [forms[o] for o in brand_ids if o != bid and o in forms]
            hashes[bid] = input_hash(art.title, art.summary, forms[bid], others, art.source, art.published_at,
                                     self.version, art.content_hash)
            results[bid] = classify(art.title, art.summary, forms[bid], others, source_name=art.source,
                                    published_at=art.published_at, mention_spans=spans.get(bid), content=art.content)
        resolve_article_roles(results)
        retry_llm = False
        for bid, c in results.items():
            if c.uncertain and c.signal_type is None:
                state = self._llm_classify(forms[bid], art.title, art.summary, report)
                c.features["llm"] = {k: v for k, v in state.items() if k not in ("quote",)}
                if state.get("status") == "error":
                    prev = next(r for r in rows if r.brand_id == bid).features or {}
                    attempts = int((prev.get("llm") or {}).get("attempts", 0)) + 1
                    c.features["llm"]["attempts"] = attempts
                    retry_llm = retry_llm or attempts < self.settings.signals_llm_max_attempts
                elif state.get("error") == "quota_exhausted":  # Phase 15E: retried after the backoff, attempts kept
                    prev = next(r for r in rows if r.brand_id == bid).features or {}
                    c.features["llm"]["attempts"] = int((prev.get("llm") or {}).get("attempts", 0))
                    retry_llm = True
                elif state.get("signal_type"):
                    c.signal_type, c.subtype, c.method = state["signal_type"], "llm", "llm"
                    c.brand_role = "primary" if state["brand_role"] == "primary" else state["brand_role"]
                    c.strength = "moderate"
                    c.quote, c.quote_field, c.quote_start = state["quote"], state["quote_field"], state["quote_start"]
                    c.explicit_open_call = state["explicit_open_call"]
                    c.reasons = [f"{c.signal_type}:llm"]
                    audience, relevance, cues = assess(art.title, art.summary, art.content, c.quote or "",
                                                       Pattern(c.signal_type, "llm", None), c.explicit_open_call)
                    c.features.update({"audience": audience, "marketing_relevance": relevance,
                                       "relevance_cues": cues})
        with self.sessions() as s, s.begin():
            for r in rows:
                c = results.get(r.brand_id)
                if c is None:
                    continue
                prev = r.features or {}
                changed = (r.signal_type, r.strength, r.brand_role, r.quote, prev.get("audience"),
                           prev.get("marketing_relevance")) != \
                          (c.signal_type, c.strength, c.brand_role, c.quote, c.features.get("audience"),
                           c.features.get("marketing_relevance"))
                s.execute(text("""
                    UPDATE article_signals SET signal_type = :st, signal_subtype = :sub, strength = :strength,
                        brand_role = :role, method = :method, explicit_open_call = :open, quote = :quote,
                        quote_field = :qf, quote_start = :qs, event_date = :ed, expires_at = :ex,
                        reasons = CAST(:reasons AS jsonb), features = CAST(:features AS jsonb), policy_version = :v,
                        input_hash = :h, classified_at = now(), last_error = NULL, attempts = 0,
                        needs_classification = :retry, next_attempt_at = :next
                    WHERE id = :id
                """), {"id": r.id, "st": c.signal_type, "sub": c.subtype, "strength": c.strength,
                       "role": c.brand_role, "method": c.method, "open": c.explicit_open_call, "quote": c.quote,
                       "qf": c.quote_field, "qs": c.quote_start, "ed": c.event_date, "ex": c.expires_at,
                       "reasons": json.dumps(c.reasons), "features": json.dumps(c.features, default=str),
                       "v": self.version, "h": hashes.get(r.brand_id),
                       "retry": retry_llm and c.uncertain and c.signal_type is None,
                       "next": (datetime.now(UTC) + timedelta(seconds=self.settings.signals_retry_backoff_seconds))
                       if retry_llm and c.uncertain and c.signal_type is None else None})
                report.classified += 1
                report.meaningful += c.meaningful
                if changed:
                    s.execute(text("""UPDATE events SET needs_evaluation = true WHERE id IN (
                                      SELECT event_id FROM event_articles WHERE article_id = :a AND brand_id = :b)"""),
                              {"a": article_id, "b": r.brand_id})

    def _record_failure(self, article_id: uuid.UUID, exc: BaseException) -> None:
        logger.error(kv("signals.classify.failed", article_id=article_id, error=type(exc).__name__))
        with self.sessions() as s, s.begin():
            s.execute(text("""
                UPDATE article_signals SET attempts = attempts + 1, last_error = :e,
                    next_attempt_at = now() + make_interval(secs => :b * power(2, attempts)),
                    needs_classification = (attempts + 1) < :max
                WHERE article_id = :a AND needs_classification
            """), {"a": article_id, "e": sanitize(f"{type(exc).__name__}: {exc}"),
                   "b": self.settings.signals_retry_backoff_seconds, "max": self.settings.signals_max_attempts})

    def _llm_classify(self, forms: BrandForms, title: str, summary: str | None, report: SignalCycleReport) -> dict:
        provider = self._llm_provider()
        if provider is None:
            return {"status": "disabled"}
        key = signal_llm.cache_key(provider.model, forms.name, title, summary)
        with self.sessions() as s:
            cached = s.execute(text("SELECT result FROM inference_cache WHERE cache_key = :k"), {"k": key}).scalar()
        if cached is not None:
            report.llm_cache_hits += 1
            return {**cached, "cached": True}
        if report.llm_calls >= self.settings.signals_llm_max_calls:
            return {"status": "deferred", "error": "budget_exhausted"}
        from app.agents.llm import LLMError, OutboundRefused, QuotaExhausted
        from app.agents.llm.factory import gate_name
        from app.providers import gate, is_provider_failure

        g = gate(gate_name(provider))
        if not g.allow():  # Phase 15D: provider down/cooling down: defer without a call (no attempt is used)
            return {"status": "deferred", "error": "provider_unavailable"}
        report.llm_calls += 1
        try:
            result = signal_llm.classify_with_llm(provider, forms.name, forms.forms, title, summary,
                                                  self.settings.signals_llm_timeout_seconds)
        except QuotaExhausted as exc:  # Phase 15E: daily limit: defer, no attempt used
            if "429" in exc.message:  # the provider's own quota: stop calling it (gate), not just this cycle
                g.failure(exc.message)
            else:
                report.llm_calls -= 1  # local limit: nothing was sent
            return {"status": "deferred", "error": "quota_exhausted"}
        except OutboundRefused:
            return {"status": "error", "error": "outbound_refused"}
        except LLMError as exc:
            report.llm_failures += 1
            if is_provider_failure(exc):
                g.failure(exc.message)
            return {"status": "error", "error": sanitize(exc.message, 120)}
        g.success()
        result = {"status": "ok", "model": provider.model, **result}
        with self.sessions() as s, s.begin():
            s.execute(text("""
                INSERT INTO inference_cache (cache_key, task, model, result) VALUES (:k, :t, :m, CAST(:r AS jsonb))
                ON CONFLICT (cache_key) DO NOTHING
            """), {"k": key, "t": signal_llm.LLM_TASK, "m": provider.model, "r": json.dumps(result)})
        return result

    def _llm_provider(self):
        if self.llm is None and self.settings.signals_llm_provider == "gemini":
            from app.agents.llm import LLMError
            from app.agents.llm.factory import build_gemini

            try:
                self.llm = build_gemini("signals", sessions=self.sessions)
            except LLMError:  # no key / model configured: rules only, never a failing call
                self.llm = False
        if self.llm is None and self.settings.signals_llm_provider == "ollama":
            from app.agents.llm.ollama import OllamaProvider

            self.llm = OllamaProvider(self.settings.ollama_base_url, self.settings.ollama_model,
                                      num_ctx=self.settings.signals_llm_num_ctx, keep_alive="2m",
                                      timeout=self.settings.signals_llm_timeout_seconds)
        return self.llm if self.llm not in (None, False) else None

    # ------------------------------------------------------------------------------- 3. events
    def generate_events(self, report: SignalCycleReport) -> None:
        from app.processing.events import _add_member, assign_event

        with self.sessions() as s:
            pending = s.execute(text("""
                SELECT x.article_id, x.brand_id FROM article_signals x JOIN articles a ON a.id = x.article_id
                WHERE NOT x.needs_classification AND x.signal_type IS NOT NULL
                  AND x.brand_role IN ('primary', 'co_primary') AND x.strength IN ('strong', 'moderate')
                  AND NOT EXISTS (SELECT 1 FROM event_articles ea
                                  WHERE ea.brand_id = x.brand_id AND ea.article_id = x.article_id)
                ORDER BY COALESCE(a.published_at, a.fetched_at), x.article_id LIMIT :n
            """), {"n": self.settings.signals_evaluate_batch}).all()
        for article_id, brand_id in pending:
            if self.stop.is_set():
                return
            with self.sessions() as s, s.begin():
                s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PROCESSING_LOCK_KEY})
                if s.execute(text("SELECT 1 FROM event_articles WHERE brand_id = :b AND article_id = :a"),
                             {"b": brand_id, "a": article_id}).first():
                    continue
                # same story already in an event of this brand (syndicated copy / duplicate): join it
                same_story = s.execute(text("""
                    SELECT ea.event_id FROM event_articles ea
                    JOIN articles m ON m.id = ea.article_id JOIN articles me ON me.id = :a
                    WHERE ea.brand_id = :b AND (
                        (m.content_hash IS NOT NULL AND m.content_hash = me.content_hash)
                        OR EXISTS (SELECT 1 FROM article_duplicate_links d
                                   WHERE (d.article_id = :a AND d.related_article_id = m.id)
                                      OR (d.related_article_id = :a AND d.article_id = m.id)))
                    ORDER BY ea.created_at LIMIT 1
                """), {"a": article_id, "b": brand_id}).scalar()
                if same_story is not None:
                    _add_member(s, same_story, article_id, brand_id, False, None)
                    s.execute(text("""UPDATE events SET needs_evaluation = true, updated_at = now(),
                                      last_seen_at = GREATEST(last_seen_at, (SELECT COALESCE(published_at, fetched_at)
                                                                             FROM articles WHERE id = :a))
                                      WHERE id = :e"""), {"e": same_story, "a": article_id})
                    report.events_joined += 1
                    continue
                row = s.execute(text("""
                    SELECT ae.embedding::text AS vec, v.model_name, v.model_revision, v.event_similarity_threshold,
                           COALESCE(a.published_at, a.fetched_at) AS eff
                    FROM articles a JOIN embedding_versions v ON v.status = 'active'
                    JOIN article_embeddings ae ON ae.article_id = a.id AND ae.embedding_version_id = v.id
                    WHERE a.id = :a"""), {"a": article_id}).first()
                if row is None or row.event_similarity_threshold is None:
                    report.events_skipped_no_vector += 1
                    continue
                action = assign_event(s, article_id=article_id, brand_id=brand_id, effective_at=row.eff,
                                      vector=row.vec, model_name=row.model_name, model_revision=row.model_revision,
                                      window_hours=self.event_window_hours,
                                      threshold=row.event_similarity_threshold, allow_single=True)
                if action is not None:
                    report.events_created += action.action == "created"
                    report.events_joined += action.action == "joined"
                    s.execute(text("UPDATE events SET needs_evaluation = true WHERE id = :e"), {"e": action.event_id})

    # -------------------------------------------------------------------------- 4. eligibility
    def evaluate_events(self, report: SignalCycleReport, now: datetime) -> None:
        with self.sessions() as s, s.begin():  # manual / reviewed-candidate decisions only lose their flag
            s.execute(text("""UPDATE events SET needs_evaluation = false
                              WHERE needs_evaluation AND review_source IN ('manual', 'discovery_candidate')"""))
        with self.sessions() as s:
            ids = s.execute(text("""SELECT id FROM events WHERE needs_evaluation ORDER BY first_seen_at, id
                                    LIMIT :n"""), {"n": self.settings.signals_evaluate_batch}).scalars().all()
        for event_id in ids:
            if self.stop.is_set():
                return
            try:
                with self.sessions() as s, s.begin():
                    event = s.execute(text("""SELECT id, brand_id, status, review_source, signal_type, decision_reasons,
                                                     evidence_confidence, policy_version, event_date_source,
                                                     audience, marketing_relevance
                                              FROM events WHERE id = :e AND needs_evaluation
                                              FOR UPDATE SKIP LOCKED"""), {"e": event_id}).first()
                    if event is None or event.review_source in ("manual", "discovery_candidate"):
                        continue
                    evidence = self._event_evidence(s, event.id, event.brand_id)
                    decision = decide(evidence, self.policy, now)
                    if decision is None:
                        continue  # a supporting article is not classified yet
                    self._apply(s, event, decision, now, report)
            except Exception as exc:
                report.errors.append(f"evaluate: {type(exc).__name__}"[:200])
                logger.error(kv("signals.evaluate.failed", event_id=event_id, error=type(exc).__name__))

    def _event_evidence(self, s: Session, event_id: uuid.UUID, brand_id: uuid.UUID) -> EventEvidence:
        brand = s.execute(text("SELECT name, is_active, verification_state FROM brands WHERE id = :b"),
                          {"b": brand_id}).one()
        forms = self._brand_forms(s, [brand_id]).get(brand_id)
        rows = s.execute(text("""
            SELECT a.id, a.published_at, a.title, a.source_id, x.id IS NOT NULL AS linked,
                   COALESCE(NOT x.needs_classification AND x.classified_at IS NOT NULL, false) AS classified,
                   x.signal_type, x.strength, x.brand_role, x.method, x.quote, x.quote_field, x.explicit_open_call,
                   x.event_date, x.expires_at, x.reasons, x.features->>'audience' AS audience,
                   x.features->>'marketing_relevance' AS relevance, x.features->'relevance_cues' AS cues
            FROM event_articles ea JOIN articles a ON a.id = ea.article_id
            LEFT JOIN article_signals x ON x.article_id = ea.article_id AND x.brand_id = ea.brand_id
            WHERE ea.event_id = :e
        """), {"e": event_id}).all()
        rows = [r for r in rows if r.linked]  # unlinked articles (brand deactivated / relinked) are not evidence
        stories = _story_keys(s, [r.id for r in rows])
        pattern = forms.pattern() if forms else None
        members = tuple(MemberEvidence(
            r.id, r.published_at, stories.get(r.id, f"article:{r.id}"), f"source:{r.source_id}", r.classified,
            r.signal_type, r.strength or "none", r.brand_role or "incidental", r.method or "rule", r.quote,
            r.quote_field, bool(r.explicit_open_call),
            bool(pattern and (pattern.search(r.quote or "") or pattern.search(r.title or ""))),
            r.event_date, r.expires_at, tuple(r.reasons or ()), r.audience, r.relevance, r.cues or {}) for r in rows)
        return EventEvidence(event_id, brand.is_active, brand.verification_state == "provisional",
                             tuple(self._identity_conflicts(s, brand_id, brand.name, [r.id for r in rows])), members)

    @staticmethod
    def _identity_conflicts(s: Session, brand_id: uuid.UUID, name: str, article_ids: list[uuid.UUID]) -> list[str]:
        """Other active brands linked to the same articles whose compact identity is a prefix of ours (or vice
        versa): probably one organization registered twice ("Hungama" / "Hungama Digital Media Entertainment")."""
        if not article_ids:
            return []
        mine = compact(identity_base(normalize_name(name)))
        out = []
        for other in s.execute(text("""
                SELECT DISTINCT b.name FROM article_brands ab JOIN brands b ON b.id = ab.brand_id
                WHERE ab.article_id = ANY(CAST(:a AS uuid[])) AND ab.brand_id <> :b AND b.is_active"""),
                {"a": [str(a) for a in article_ids], "b": brand_id}).scalars():
            theirs = compact(identity_base(normalize_name(other)))
            if min(len(mine), len(theirs)) >= 4 and (mine.startswith(theirs) or theirs.startswith(mine)):
                out.append(other[:80])
        return sorted(out)

    def _apply(self, s: Session, event, d: Decision, now: datetime, report: SignalCycleReport) -> None:
        best = d.best
        signal = best.signal_type if best else event.signal_type
        reasons = d.reasons
        changed = (event.status, event.decision_reasons, event.evidence_confidence, event.policy_version,
                   event.audience, event.marketing_relevance) != \
                  (d.status, reasons, d.confidence, self.policy.version, d.audience, d.marketing_relevance) \
            or event.review_source != "auto_policy"
        params = {"e": event.id, "st": d.status, "sig": signal, "conf": d.confidence, "reasons": json.dumps(reasons),
                  "pv": self.policy.version, "fact": best.quote if best else None,
                  "role": best.brand_role if best else None, "method": best.method if best else None,
                  "open": bool(best and best.explicit_open_call), "now": now,
                  "notes": f"automatic decision (policy {self.policy.version})",
                  "ed": best.event_date if best else None, "ex": best.expires_at if best else None,
                  "aud": d.audience, "rel": d.marketing_relevance, "relr": json.dumps(d.relevance_reasons)}
        s.execute(text("""
            UPDATE events SET status = :st, signal_type = COALESCE(:sig, signal_type), evidence_confidence = :conf,
                decision_reasons = CAST(:reasons AS jsonb), policy_version = :pv, observed_fact = :fact,
                brand_role = :role, classification_method = :method, explicit_open_call = :open,
                audience = :aud, marketing_relevance = :rel, relevance_reasons = CAST(:relr AS jsonb),
                review_source = 'auto_policy', needs_evaluation = false, evaluated_at = :now,
                reviewed_at = CASE WHEN :st = 'accepted' THEN COALESCE(reviewed_at, :now) ELSE reviewed_at END,
                review_notes = :notes,
                event_date = CASE WHEN event_date_source IS NULL OR event_date_source = 'article_evidence'
                                  THEN CAST(:ed AS timestamptz) ELSE event_date END,
                event_date_source = CASE WHEN event_date_source IS NULL OR event_date_source = 'article_evidence'
                                         THEN CASE WHEN CAST(:ed AS timestamptz) IS NULL THEN NULL
                                                   ELSE 'article_evidence' END
                                         ELSE event_date_source END,
                expires_at = CASE WHEN event_date_source = 'reviewer' THEN expires_at
                                  ELSE COALESCE(CAST(:ex AS timestamptz), expires_at) END,
                updated_at = now()
            WHERE id = :e
        """), params)
        report.evaluated += 1
        report.accepted += d.status == "accepted"
        report.pending += d.status == "candidate"
        report.rejected += d.status == "rejected"
        if changed:
            report.decisions_changed += 1
            report.accepted_changed += "accepted" in (d.status, event.status)
            s.execute(text("""
                INSERT INTO event_decisions (id, event_id, previous_status, status, signal_type, evidence_confidence,
                                             reasons, policy_version, actor)
                VALUES (gen_random_uuid(), :e, :prev, :st, :sig, :conf, CAST(:reasons AS jsonb), :pv, 'pipeline')
            """), params | {"prev": event.status})

    # -------------------------------------------------------------------------------- helpers
    def _queue_rescore(self) -> bool:
        if not self.settings.signals_trigger_rescore:
            return False
        with self.sessions() as s, s.begin():
            inserted = s.execute(text("""
                INSERT INTO admin_jobs (id, kind, params) VALUES (gen_random_uuid(), 'rescore', CAST(:p AS jsonb))
                ON CONFLICT DO NOTHING RETURNING id
            """), {"p": json.dumps({"trigger": "event_signals"})}).first()
        return inserted is not None

    def _close(self) -> None:
        close = getattr(self.llm, "close", None)
        if close:
            close()
        self.llm = None if self.llm is not False else False

    def _save_state(self, report: SignalCycleReport) -> None:
        with self.sessions() as s, s.begin():
            s.execute(text("""
                INSERT INTO pipeline_state (key, value, updated_at) VALUES (:k, CAST(:v AS jsonb), now())
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
            """), {"k": STATE_KEY, "v": json.dumps(report.as_dict())})


def override_event(s: Session, event_id: uuid.UUID, action: str, actor: str, *, signal_type: str | None = None,
                   notes: str | None = None, now: datetime | None = None) -> None:
    """Admin decision (accept / reject / reconsider), not committed here. accept/reject become sticky manual
    decisions; reconsider hands the event back to the automatic policy."""
    from app.matching.review import ReviewError, accept_event, reject_event

    now = now or datetime.now(UTC)
    row = s.execute(text("SELECT status, signal_type FROM events WHERE id = :e FOR UPDATE"), {"e": event_id}).first()
    if row is None:
        raise ReviewError("event not found")
    if action == "accept":
        accept_event(s, event_id, signal_type=signal_type or row.signal_type or "", notes=notes, now=now, commit=False,
                     actor=actor)
    elif action == "reject":
        reject_event(s, event_id, notes=notes, now=now, commit=False, actor=actor)
    elif action == "reconsider":
        s.execute(text("""UPDATE events SET review_source = NULL, needs_evaluation = true, updated_at = now()
                          WHERE id = :e"""), {"e": event_id})
        s.execute(text("""INSERT INTO event_decisions (id, event_id, previous_status, status, signal_type, reasons, actor)
                          VALUES (gen_random_uuid(), :e, :st, :st, :sig, '["returned_to_automatic_policy"]', :actor)"""),
                  {"e": event_id, "st": row.status, "sig": row.signal_type, "actor": actor[:100]})
    else:
        raise ReviewError("unknown action")
    # the matching worker re-scores soon (leads of a rejected event are withdrawn, never deleted)
    s.execute(text("INSERT INTO admin_jobs (id, kind, params) VALUES (gen_random_uuid(), 'rescore', CAST(:p AS jsonb)) "
                   "ON CONFLICT DO NOTHING"),
              {"p": json.dumps({"trigger": "event_override"})})
