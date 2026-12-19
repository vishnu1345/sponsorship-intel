"""Brand discovery lifecycle (Phase 15A): unresolved mentions -> candidates -> deterministic assessment -> identity
resolution -> automatic registration -> enrichment / website verification -> incremental relinking.

Runs inside the article-processor loop after every processing cycle (and as the `brand_discovery` admin job), so every
newly processed article enters the lifecycle with no manual step. Also usable from the CLI (`python -m
app.brand_discovery run`). All state lives in PostgreSQL:
  * brand_candidate_mentions: which mentions were aggregated (UNIQUE entity_id -> ingestion is idempotent);
  * brand_candidates.needs_evaluation / attempts / next_attempt_at: the work queue with bounded retries and backoff;
  * policy_version: a policy change re-queues every unresolved candidate automatically;
  * pipeline_state['brand_relink']: the registry fingerprint last relinked.
Concurrency: one cycle at a time cluster-wide (session advisory lock; a second caller returns `busy`). Candidate rows
are additionally locked FOR UPDATE SKIP LOCKED; brand identity is protected by the uq_brands_identity index.
Each candidate is decided in its own short transaction: a failure rolls back only that candidate (attempts+1, backoff).
Network/model calls (search, homepage fetch, LLM) run with no transaction open and are bounded per cycle.
Registration NEVER creates a website/domain that was not verified, never reactivates a brand an administrator
deactivated, and never merges different names except legal-form/regional variants ("TVS Motor Company" ~ "TVS Motor")
of an auto-discovered brand.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.brand_discovery import enrich
from app.brand_discovery.config import BrandDiscoverySettings
from app.brand_discovery.rules import Assessment, MentionEvidence, assess, identity_base, normalize_name, strip_the
from app.crawler.logfmt import kv
from app.jobs import sanitize
from app.models import Brand, BrandAlias, BrandCandidate, BrandNiche, BrandTaxonomyTerm
from app.processing.entities import BrandLexicon
from app.processing.linking import RelinkResult, relink
from app.registry_service import ensure_no_brand_conflict, set_brand_name, set_brand_website, RegistryConflict

logger = logging.getLogger("app.brand_discovery")
DISCOVERY_LOCK_KEY = 0x5349_5250_0015
UNRESOLVED_STATUSES = ("pending", "uncertain", "rejected", "ambiguous")


@dataclass
class CycleReport:
    status: str = "ok"  # ok | busy | disabled
    policy_version: str = ""
    requeued_for_policy: int = 0
    mentions_ingested: int = 0
    candidates_touched: int = 0
    evaluated: int = 0
    outcomes: dict = field(default_factory=dict)
    registered: list = field(default_factory=list)
    matched_existing: int = 0
    aliases_added: int = 0
    failures: int = 0
    enriched: int = 0
    llm_calls: int = 0
    llm_failures: int = 0
    website_checks: int = 0
    websites_verified: int = 0
    relink: dict = field(default_factory=dict)
    duration_ms: int = 0

    def as_dict(self) -> dict:
        d = asdict(self)
        d["registered"] = len(self.registered)
        d["registered_names"] = self.registered[:20]
        return d


class BrandDiscoveryService:
    def __init__(self, session_factory: sessionmaker[Session], settings: BrandDiscoverySettings, *,
                 llm=None, search=None, fetcher_factory=None, event_window_hours: float = 72,
                 stop: threading.Event | None = None) -> None:
        self.sessions = session_factory
        self.settings = settings
        self.policy = settings.policy
        self.llm = llm  # None -> built lazily from settings (off -> never)
        self.search = search
        self.fetcher_factory = fetcher_factory
        self.event_window_hours = event_window_hours
        self.stop = stop or threading.Event()
        self._fetcher = None
        self._robots = None

    # ------------------------------------------------------------------ public entry point
    def run_cycle(self, *, reconsider: bool = False) -> CycleReport:
        report = CycleReport(policy_version=self.policy.version)
        if not self.settings.brand_discovery_enabled:
            report.status = "disabled"
            return report
        started = time.monotonic()
        engine = self.sessions.kw["bind"]
        with engine.connect() as lock_conn:
            if not lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": DISCOVERY_LOCK_KEY}).scalar():
                report.status = "busy"
                return report
            try:
                report.requeued_for_policy = self.requeue(all_unresolved=reconsider)
                report.mentions_ingested, report.candidates_touched = self.ingest_mentions()
                self.evaluate_pending(report)
                self.enrich_pending(report)
                report.relink = self.relink().as_dict()
            finally:
                lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": DISCOVERY_LOCK_KEY})
                lock_conn.commit()
                self._close()
        report.duration_ms = int((time.monotonic() - started) * 1000)
        self._save_state(report)
        if report.mentions_ingested or report.evaluated or report.relink.get("articles_changed") or report.enriched:
            logger.info(kv("brand_discovery.cycle", **{k: v for k, v in report.as_dict().items()
                                                       if not isinstance(v, (dict, list))}))
        return report

    def relink(self) -> RelinkResult:
        return relink(self.sessions, max_articles=self.settings.brand_discovery_relink_batch,
                      event_window_hours=self.event_window_hours, stop=self.stop)

    # ------------------------------------------------------------------ 1. queue maintenance
    def requeue(self, *, all_unresolved: bool = False) -> int:
        with self.sessions() as s, s.begin():
            return s.execute(text("""
                UPDATE brand_candidates SET needs_evaluation = true, attempts = 0, next_attempt_at = NULL
                WHERE status = ANY(CAST(:st AS text[]))
                  AND (:all OR (policy_version IS NOT NULL AND policy_version <> :v))
                  AND NOT reasons @> '["admin_rejected"]'::jsonb
            """), {"st": list(UNRESOLVED_STATUSES), "all": all_unresolved, "v": self.policy.version}).rowcount or 0

    # ------------------------------------------------------------------ 2. ingestion
    def ingest_mentions(self) -> tuple[int, int]:
        """Aggregate unresolved NER mentions not yet attached to a candidate. Idempotent (UNIQUE entity_id)."""
        with self.sessions() as s, s.begin():
            rows = s.execute(text("""
                SELECT e.id, e.article_id, e.name, e.normalized_name, e.entity_type,
                       COALESCE(a.published_at, a.fetched_at) AS seen_at
                FROM article_entities e
                JOIN articles a ON a.id = e.article_id
                WHERE e.resolution = 'unresolved' AND e.extraction_method IN ('spacy_ner', 'agent_evidence')
                  AND NOT EXISTS (SELECT 1 FROM brand_candidate_mentions m WHERE m.entity_id = e.id)
                ORDER BY e.created_at, e.id
                LIMIT :n
            """), {"n": self.settings.brand_discovery_ingest_batch}).all()
            if not rows:
                return 0, 0
            by_name: dict[str, list] = {}
            for r in rows:
                if 1 <= len(r.normalized_name) <= 200:
                    by_name.setdefault(r.normalized_name, []).append(r)
            touched: list[uuid.UUID] = []
            for norm, mentions in by_name.items():
                first, last = min(m.seen_at for m in mentions), max(m.seen_at for m in mentions)
                cid = s.execute(text("""
                    INSERT INTO brand_candidates (id, normalized_name, display_name, entity_type, first_seen_at,
                                                  last_seen_at, provenance)
                    VALUES (:id, :n, :d, :t, :f, :l, ARRAY['article_ner'])
                    ON CONFLICT ON CONSTRAINT uq_brand_candidates_normalized_name DO UPDATE SET
                        needs_evaluation = brand_candidates.status = ANY(CAST(:unres AS text[]))
                            AND NOT brand_candidates.reasons @> '["admin_rejected"]'::jsonb,
                        attempts = 0, next_attempt_at = NULL,
                        first_seen_at = LEAST(brand_candidates.first_seen_at, EXCLUDED.first_seen_at),
                        last_seen_at = GREATEST(brand_candidates.last_seen_at, EXCLUDED.last_seen_at),
                        updated_at = now()
                    RETURNING id
                """), {"id": uuid.uuid4(), "n": norm, "d": mentions[0].name[:200], "t": mentions[0].entity_type,
                       "f": first, "l": last, "unres": list(UNRESOLVED_STATUSES)}).scalar_one()
                for m in mentions:
                    s.execute(text("""
                        INSERT INTO brand_candidate_mentions (id, candidate_id, entity_id, article_id)
                        VALUES (:id, :c, :e, :a) ON CONFLICT ON CONSTRAINT uq_brand_candidate_mentions_entity DO NOTHING
                    """), {"id": uuid.uuid4(), "c": cid, "e": m.id, "a": m.article_id})
                touched.append(cid)
            self._refresh_aggregates(s, touched)
        return len(rows), len(touched)

    @staticmethod
    def _refresh_aggregates(s: Session, ids: list[uuid.UUID]) -> None:
        s.execute(text("""
            UPDATE brand_candidates c SET mention_count = x.mentions, article_count = x.articles,
                   source_count = x.sources,
                   display_name = COALESCE(x.display, c.display_name)
            FROM (
                SELECT m.candidate_id, count(*) AS mentions, count(DISTINCT m.article_id) AS articles,
                       count(DISTINCT a.source_id) AS sources,
                       mode() WITHIN GROUP (ORDER BY e.name) AS display
                FROM brand_candidate_mentions m
                JOIN article_entities e ON e.id = m.entity_id
                JOIN articles a ON a.id = m.article_id
                WHERE m.candidate_id = ANY(CAST(:ids AS uuid[]))
                GROUP BY m.candidate_id
            ) x
            WHERE c.id = x.candidate_id
        """), {"ids": [str(i) for i in ids]})

    # ------------------------------------------------------------------ 3. evaluation + registration
    def evaluate_pending(self, report: CycleReport) -> None:
        with self.sessions() as s:
            ids = s.execute(text("""
                SELECT id FROM brand_candidates
                WHERE needs_evaluation AND (next_attempt_at IS NULL OR next_attempt_at <= now())
                ORDER BY article_count DESC, last_seen_at DESC NULLS LAST, id
                LIMIT :n
            """), {"n": self.settings.brand_discovery_evaluate_batch}).scalars().all()
            publishers = self._publishers(s)
        for cid in ids:
            if self.stop.is_set():
                break
            try:
                with self.sessions() as s, s.begin():
                    outcome = self._evaluate_one(s, cid, publishers, report)
                if outcome:
                    report.evaluated += 1
                    report.outcomes[outcome] = report.outcomes.get(outcome, 0) + 1
            except Exception as exc:  # per-candidate isolation; retried with backoff
                report.failures += 1
                self._record_failure(cid, exc)

    def _evaluate_one(self, s: Session, cid: uuid.UUID, publishers: set[str], report: CycleReport) -> str | None:
        cand = s.execute(select(BrandCandidate).where(BrandCandidate.id == cid, BrandCandidate.needs_evaluation)
                         .with_for_update(skip_locked=True)).scalar_one_or_none()
        if cand is None:
            return None
        self._refresh_aggregates(s, [cid])
        s.refresh(cand)
        mentions = [MentionEvidence(str(r.entity_id), str(r.article_id), str(r.source_id) if r.source_id else None,
                                    r.name, r.source_field, r.start_offset, r.end_offset, r.field_text or "")
                    for r in s.execute(text("""
                        SELECT e.id AS entity_id, e.article_id, a.source_id, e.name, e.source_field, e.start_offset,
                               e.end_offset,
                               CASE e.source_field WHEN 'title' THEN a.title ELSE a.summary END AS field_text
                        FROM brand_candidate_mentions m
                        JOIN article_entities e ON e.id = m.entity_id
                        JOIN articles a ON a.id = m.article_id
                        WHERE m.candidate_id = :c
                        ORDER BY COALESCE(a.published_at, a.fetched_at), e.id
                    """), {"c": cid})]
        longer = self._longer_org_names(s, cand.normalized_name)
        a = assess(cand.display_name, cand.normalized_name, mentions, publishers=publishers, longer_org_names=longer,
                   policy=self.policy)
        status, reasons, brand_id = a.outcome, list(a.reasons), cand.brand_id
        if a.outcome == "accept":
            status, brand_id, extra = self._resolve_and_register(s, cand, a, report)
            reasons += extra
        self._apply(s, cand, status, a, reasons, brand_id)
        return status

    def _longer_org_names(self, s: Session, norm: str) -> int:
        """Distinct subsidiary-like names extending this one-word name ('tata' -> 'tata motors', 'tata electronics'):
        the extra words must include an organization word (Motors, Bank, Electronics...). Product names
        ('google maps') and noise do not count."""
        from app.brand_discovery.rules import ORG_SUFFIX_TOKENS, hard_rule

        base = strip_the(norm)
        if " " in base:
            return 0
        like = base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + " %"
        names = s.execute(text("""
            SELECT normalized_name FROM brand_candidates WHERE regexp_replace(normalized_name, '^the ', '') LIKE :p
            UNION SELECT normalized_name FROM brands WHERE regexp_replace(normalized_name, '^the ', '') LIKE :p
        """),
            {"p": like}).scalars().all()
        count = 0
        for n in set(names):
            extra = strip_the(n)[len(base) + 1:].split()
            if hard_rule(n, n, set()) is None and any(t in ORG_SUFFIX_TOKENS and t != "india" for t in extra):
                count += 1
        return count

    def _resolve_and_register(self, s: Session, cand: BrandCandidate, a: Assessment,
                              report: CycleReport) -> tuple[str, uuid.UUID | None, list[str]]:
        """Identity resolution against the registry, reusing its rules (normalizer, case policy, aliases, identity
        index). Returns (status, brand_id, extra reasons)."""
        lexicon = BrandLexicon.load(s)
        res = lexicon.resolve(cand.display_name)
        if res.resolution == "linked":
            report.matched_existing += 1
            return "matched_existing", res.brand_id, [f"resolves_to_registered_brand_{res.link_method}"]
        if res.resolution == "ambiguous":
            return "ambiguous", None, ["matches_several_registered_brands"]
        norm = cand.normalized_name
        same = s.execute(select(Brand).where(Brand.normalized_name == norm)).scalars().all()
        alias_owner = s.execute(select(Brand).join(BrandAlias).where(BrandAlias.normalized_alias == norm)).scalars().all()
        if any(not b.is_active for b in same + alias_owner):
            return "ambiguous", None, ["matches_inactive_brand"]
        if same or alias_owner:
            return "ambiguous", None, ["registry_spelling_conflict"]
        base = identity_base(norm)
        variants = [b for b in s.execute(select(Brand)).scalars()
                    if identity_base(b.normalized_name) == base
                    or any(identity_base(al.normalized_alias) == base for al in b.aliases)]
        if variants:
            if len(variants) == 1 and variants[0].discovery_method == "auto" and variants[0].is_active:
                brand = variants[0]
                if all(al.normalized_alias != norm for al in brand.aliases) and brand.normalized_name != norm:
                    brand.aliases.append(BrandAlias(alias=cand.display_name, normalized_alias=norm))
                    self._enrichment(s, brand.id, "alias", cand.display_name, "legal_suffix", "inferred",
                                     {"candidate_id": str(cand.id), "base": base})
                    report.aliases_added += 1
                report.matched_existing += 1
                return "matched_existing", brand.id, ["legal_or_regional_variant_alias_added"]
            return "ambiguous", None, ["possible_variant_of_registered_brand"]
        # Register (same identity rules as the admin API: normalized name + domain-or-empty is unique).
        brand = Brand(discovery_method="auto", verification_state="provisional", is_active=True)
        set_brand_name(brand, cand.display_name[:200])
        set_brand_website(brand, None)
        try:
            ensure_no_brand_conflict(s, brand)
            with s.begin_nested():
                s.add(brand)
                s.flush()
        except (RegistryConflict, IntegrityError):
            return "ambiguous", None, ["registry_identity_conflict"]
        report.registered.append(brand.name)
        logger.info(kv("brand_discovery.registered", brand_id=brand.id, name=brand.name[:80], score=a.score))
        return "registered", brand.id, []

    def _apply(self, s: Session, cand: BrandCandidate, status: str, a: Assessment, reasons: list[str],
               brand_id: uuid.UUID | None) -> None:
        changed = (cand.status != status or cand.reasons != reasons or cand.policy_version != self.policy.version
                   or cand.brand_id != brand_id)
        if changed:
            s.execute(text("""
                INSERT INTO brand_discovery_decisions (id, candidate_id, from_status, to_status, policy_version, score,
                                                       reasons, evidence, brand_id, actor)
                VALUES (:id, :c, :f, :t, :p, :sc, CAST(:r AS jsonb), CAST(:ev AS jsonb), :b, 'pipeline')
            """), {"id": uuid.uuid4(), "c": cand.id, "f": cand.status, "t": status, "p": self.policy.version,
                   "sc": a.score, "r": json.dumps(reasons), "b": brand_id,
                   "ev": json.dumps({"policy": self.policy.as_dict(), "features": a.features, "quotes": a.evidence})})
        cand.status, cand.reasons, cand.score, cand.features = status, reasons, a.score, {**a.features,
                                                                                       "evidence": a.evidence}
        cand.policy_version, cand.brand_id = self.policy.version, brand_id
        cand.identity_verification = a.identity_verification if status in ("registered", "matched_existing") \
            else ("unverified" if status == "rejected" else a.identity_verification)
        cand.needs_evaluation, cand.attempts, cand.next_attempt_at, cand.last_error = False, 0, None, None
        cand.evaluated_at = datetime.now(UTC)

    def _record_failure(self, cid: uuid.UUID, exc: BaseException) -> None:
        logger.error(kv("brand_discovery.candidate.failed", candidate_id=cid, error=type(exc).__name__))
        with self.sessions() as s, s.begin():
            s.execute(text("""
                UPDATE brand_candidates SET attempts = attempts + 1, last_error = :e,
                    next_attempt_at = now() + make_interval(secs => :b * power(2, attempts)),
                    needs_evaluation = (attempts + 1) < :max
                WHERE id = :id
            """), {"id": cid, "e": sanitize(f"{type(exc).__name__}: {exc}"),
                   "b": self.settings.brand_discovery_retry_backoff_seconds,
                   "max": self.settings.brand_discovery_max_attempts})

    @staticmethod
    def _publishers(s: Session) -> set[str]:
        out: set[str] = set()
        for (name,) in s.execute(text("SELECT name FROM sources")):
            for part in (name, name.split(":")[0]):
                n = normalize_name(part)
                out |= {n, strip_the(n)}
        return out

    # ------------------------------------------------------------------ 4. enrichment + website verification
    def enrich_pending(self, report: CycleReport) -> None:
        with self.sessions() as s:
            rows = s.execute(text("""
                SELECT c.id, c.brand_id, c.display_name, c.features FROM brand_candidates c
                JOIN brands b ON b.id = c.brand_id
                WHERE c.status = 'registered' AND b.discovery_method = 'auto'
                  AND (c.enriched_at IS NULL OR COALESCE(c.features->>'enrichment_version', '') <> :ev)
                ORDER BY c.enriched_at NULLS FIRST, c.evaluated_at, c.id LIMIT :n
            """), {"n": self.settings.brand_discovery_evaluate_batch, "ev": enrich.ENRICHMENT_VERSION}).all()
            niches = [(slug, list(kw or []) + [name]) for slug, name, kw in
                      s.execute(text("SELECT slug, name, keywords FROM niches WHERE is_active"))]
            industries = [k for (k,) in s.execute(text(
                "SELECT key FROM brand_taxonomy_terms WHERE classification_type = 'industry' AND is_active "
                "AND key <> 'other' ORDER BY sort_order, key"))]
        for row in rows:
            if self.stop.is_set():
                break
            try:
                if self._enrich_one(row, niches, industries, report):
                    report.enriched += 1
            except Exception as exc:  # isolated; retried next cycle
                logger.error(kv("brand_discovery.enrich.failed", candidate_id=row.id, error=type(exc).__name__))

    def _contexts(self, candidate_id: uuid.UUID) -> list[str]:
        """Stored title and summary of the articles that mention the candidate (most recent first, bounded)."""
        with self.sessions() as s:
            rows = s.execute(text("""
                SELECT a.title, a.summary FROM articles a
                WHERE a.id IN (SELECT article_id FROM brand_candidate_mentions WHERE candidate_id = :c)
                ORDER BY COALESCE(a.published_at, a.fetched_at) DESC, a.id LIMIT 5
            """), {"c": candidate_id}).all()
        return [t for r in rows for t in (r.title, r.summary) if t]

    def _enrich_one(self, row, niches, industries, report: CycleReport) -> bool:
        features = dict(row.features or {})
        contexts = self._contexts(row.id)
        inferred: list[enrich.Inference] = []
        industry, detail = enrich.infer_industry(row.display_name, contexts)
        llm_state = features.get("llm_industry")
        if industry is None and llm_state is None:
            llm_state = self._llm_industry(row.display_name, contexts, industries, report)
            if llm_state.get("status") == "deferred":
                return False  # quota: retried on a later cycle, no attempt counted
            if llm_state.get("status") == "error":
                attempts = int(features.get("enrichment_attempts", 0)) + 1
                features["enrichment_attempts"] = attempts
                if attempts < self.settings.brand_enrichment_max_attempts:
                    self._save_features(row.id, features)
                    return False  # retried next cycle (LLM unavailable/budget)
            features["llm_industry"] = llm_state
        if industry is None and llm_state and llm_state.get("industry") not in (None, "unknown"):
            industry = enrich.Inference("industry", llm_state["industry"], "llm",
                                        {"model": llm_state.get("model"), "cache_key": llm_state.get("cache_key")})
        if industry:
            inferred.append(industry)
        inferred += enrich.infer_business_models(contexts)
        inferred += enrich.infer_niches(row.display_name, contexts, niches)
        website = self._verify_website(row.display_name, report)
        with self.sessions() as s, s.begin():
            brand = s.get(Brand, row.brand_id, with_for_update=True)
            if brand is None or brand.discovery_method != "auto":
                return False
            self._clear_inferred(s, brand)  # re-enrichment replaces only what this pipeline inferred before
            for inf in inferred:
                self._apply_inference(s, brand, inf)
            features["industry_rule_scores"] = detail.get("scores", {})
            features["enrichment_version"] = enrich.ENRICHMENT_VERSION
            cand = s.get(BrandCandidate, row.id)
            if website is not None:
                cand.website_verification = website.status
                cand.website_evidence = website.evidence
                if website.status == "verified" and website.website and not brand.website:
                    previous = brand.canonical_domain
                    set_brand_website(brand, website.website)
                    try:
                        ensure_no_brand_conflict(s, brand)
                    except RegistryConflict:
                        set_brand_website(brand, None)
                        brand.canonical_domain = previous
                        cand.website_verification = "failed"
                        cand.website_evidence = {**(website.evidence or {}), "conflict": "identity"}
                    else:
                        cand.website = website.website
                        brand.verification_state = "website_verified"
                        report.websites_verified += 1
                        self._enrichment(s, brand.id, "website", website.website, "website", "verified",
                                         website.evidence or {})
                        desc = (website.evidence or {}).get("description")
                        if desc and not brand.description:
                            brand.description = desc[:500]
                            self._enrichment(s, brand.id, "description", desc[:500], "website", "verified",
                                             {"domain": (website.evidence or {}).get("domain")})
            cand.features = {**(cand.features or {}), **features}
            cand.enriched_at = datetime.now(UTC)
        return True

    def _clear_inferred(self, s: Session, brand: Brand) -> None:
        rows = s.execute(text("""
            DELETE FROM brand_enrichments WHERE brand_id = :b AND status = 'inferred' AND method IN ('rule', 'llm')
              AND attribute IN ('industry', 'business_model', 'niche')
            RETURNING attribute, value
        """), {"b": brand.id}).all()
        terms = {(a, v) for a, v in rows if a in ("industry", "business_model")}
        if terms:
            brand.terms = [t for t in brand.terms if (t.classification_type, t.key) not in terms]
        niches = [v for a, v in rows if a == "niche"]
        if niches:
            s.execute(text("""
                DELETE FROM brand_niches WHERE brand_id = :b AND assignment_method = 'auto_inferred'
                  AND niche_id IN (SELECT id FROM niches WHERE slug = ANY(CAST(:n AS text[])))
            """), {"b": brand.id, "n": niches})

    def _save_features(self, cid: uuid.UUID, features: dict) -> None:
        with self.sessions() as s, s.begin():
            cand = s.get(BrandCandidate, cid)
            cand.features = {**(cand.features or {}), **features}

    def _apply_inference(self, s: Session, brand: Brand, inf: enrich.Inference) -> None:
        if inf.attribute in ("industry", "business_model"):
            term = s.execute(select(BrandTaxonomyTerm).where(BrandTaxonomyTerm.classification_type == inf.attribute,
                                                            BrandTaxonomyTerm.key == inf.value,
                                                            BrandTaxonomyTerm.is_active)).scalar_one_or_none()
            if term is None:
                return
            if term not in brand.terms:
                brand.terms.append(term)
        elif inf.attribute == "niche":
            niche_id = s.execute(text("SELECT id FROM niches WHERE slug = :s AND is_active"), {"s": inf.value}).scalar()
            if niche_id is None:
                return
            s.execute(text("""
                INSERT INTO brand_niches (brand_id, niche_id, assignment_method) VALUES (:b, :n, 'auto_inferred')
                ON CONFLICT DO NOTHING
            """), {"b": brand.id, "n": niche_id})
        self._enrichment(s, brand.id, inf.attribute, inf.value, inf.method, "inferred", inf.evidence)

    def _enrichment(self, s: Session, brand_id, attribute: str, value: str, method: str, status: str,
                    evidence: dict) -> None:
        s.execute(text("""
            INSERT INTO brand_enrichments (id, brand_id, attribute, value, method, status, evidence, policy_version)
            VALUES (:id, :b, :a, :v, :m, :st, CAST(:ev AS jsonb), :p)
            ON CONFLICT ON CONSTRAINT uq_brand_enrichments_value DO NOTHING
        """), {"id": uuid.uuid4(), "b": brand_id, "a": attribute, "v": value[:500], "m": method, "st": status,
               "ev": json.dumps(evidence, default=str), "p": self.policy.version})

    def _llm_industry(self, name: str, contexts: list[str], industries: list[str], report: CycleReport) -> dict:
        provider = self._llm_provider()
        if provider is None:
            return {"status": "disabled"}
        key = enrich.llm_cache_key(provider.model, name, contexts[:3])
        with self.sessions() as s:
            cached = s.execute(text("SELECT result FROM inference_cache WHERE cache_key = :k"), {"k": key}).scalar()
        if cached is not None:
            return {**cached, "cache_key": key, "cached": True}
        if report.llm_calls >= self.settings.brand_enrichment_llm_max_calls:
            return {"status": "error", "error": "budget_exhausted"}
        from app.agents.llm import LLMError, OutboundRefused, QuotaExhausted
        from app.agents.llm.factory import gate_name
        from app.providers import gate, is_provider_failure

        g = gate(gate_name(provider))
        if not g.allow():  # Phase 15D: provider down/cooling down: retried next cycle, no failing call
            return {"status": "error", "error": "provider_unavailable"}
        report.llm_calls += 1
        try:
            value = enrich.llm_industry(provider, name, contexts, industries,
                                        self.settings.brand_enrichment_llm_timeout_seconds)
        except QuotaExhausted as exc:  # Phase 15E: daily limit: defer without using an enrichment attempt
            if "429" in exc.message:
                g.failure(exc.message)
            return {"status": "deferred", "error": "quota_exhausted"}
        except OutboundRefused:
            return {"status": "error", "error": "outbound_refused"}
        except LLMError as exc:
            report.llm_failures += 1
            if is_provider_failure(exc):
                g.failure(exc.message)
            return {"status": "error", "error": sanitize(exc.message, 120)}
        g.success()
        result = {"status": "ok", "industry": value, "model": provider.model}
        with self.sessions() as s, s.begin():
            s.execute(text("""
                INSERT INTO inference_cache (cache_key, task, model, result) VALUES (:k, :t, :m, CAST(:r AS jsonb))
                ON CONFLICT (cache_key) DO NOTHING
            """), {"k": key, "t": enrich.LLM_TASK, "m": provider.model, "r": json.dumps(result)})
        return {**result, "cache_key": key}

    def _llm_provider(self):
        if self.llm is None and self.settings.brand_enrichment_llm_provider == "gemini":
            from app.agents.llm import LLMError
            from app.agents.llm.factory import build_gemini

            try:
                self.llm = build_gemini("enrichment", sessions=self.sessions)
            except LLMError:
                self.llm = False
        if self.llm is None and self.settings.brand_enrichment_llm_provider == "ollama":
            from app.agents.llm.ollama import OllamaProvider

            self.llm = OllamaProvider(self.settings.ollama_base_url, self.settings.ollama_model,
                                      num_ctx=self.settings.brand_enrichment_num_ctx, keep_alive="2m",
                                      timeout=self.settings.brand_enrichment_llm_timeout_seconds)
        return self.llm if self.llm is not False else None

    def _verify_website(self, name: str, report: CycleReport):
        from app.brand_discovery.website import WebsiteResult, verify_website

        search = self._search_provider()
        if search is None:
            return WebsiteResult("unavailable")
        if report.website_checks >= self.settings.brand_website_checks_per_cycle:
            return None  # budget: leave website state unchanged
        report.website_checks += 1
        fetcher, robots = self._web()
        return verify_website(name, search, fetcher, robots, max_bytes=self.settings.brand_verifier_max_bytes)

    def _search_provider(self):
        if self.search is None:
            if self.settings.search_provider == "disabled":
                self.search = False
            else:
                from app.agents.search import build_search_provider

                self.search = build_search_provider(self.settings, sessions=self.sessions)
        return self.search or None

    def _web(self):
        if self._fetcher is None:
            if self.fetcher_factory is not None:
                self._fetcher, self._robots = self.fetcher_factory()
            else:
                from app.crawler.config import CrawlerSettings
                from app.crawler.fetch import FeedFetcher
                from app.crawler.robots import RobotsPolicy

                cs = CrawlerSettings(database_url=self.settings.database_url,
                                     rss_user_agent=self.settings.brand_verifier_user_agent, rss_max_retries=1,
                                     rss_max_response_bytes=self.settings.brand_verifier_max_bytes)
                self._fetcher = FeedFetcher(cs)
                self._robots = RobotsPolicy(self._fetcher, self.settings.brand_verifier_user_agent)
        return self._fetcher, self._robots

    def _close(self) -> None:
        if self._fetcher is not None and hasattr(self._fetcher, "close"):
            self._fetcher.close()
        self._fetcher = self._robots = None

    def _save_state(self, report: CycleReport) -> None:
        with self.sessions() as s, s.begin():
            s.execute(text("""
                INSERT INTO pipeline_state (key, value, updated_at) VALUES ('brand_discovery_last_cycle',
                    CAST(:v AS jsonb), now())
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
            """), {"v": json.dumps({**report.as_dict(), "finished_at": datetime.now(UTC).isoformat()}, default=str)})


def admin_override(s: Session, candidate_id: uuid.UUID, action: str, actor: str, policy_version: str) -> BrandCandidate:
    """Administrator action (audited by the caller): `reconsider` re-queues a candidate (also lifts an admin rejection);
    `reject` blocks it (status rejected, reason admin_rejected): neither new evidence nor a policy change re-queues it.
    Neither action touches a brand: deactivating a registered brand stays in the admin brand console."""
    cand = s.get(BrandCandidate, candidate_id, with_for_update=True)
    if cand is None:
        raise LookupError(candidate_id)
    if action == "reconsider":
        cand.needs_evaluation, cand.attempts, cand.next_attempt_at = True, 0, None
        to, reasons = cand.status, [r for r in (cand.reasons or []) if r != "admin_rejected"]
        cand.reasons = reasons
    else:
        to, reasons = "rejected", ["admin_rejected"]
        cand.needs_evaluation = False
    s.execute(text("""
        INSERT INTO brand_discovery_decisions (id, candidate_id, from_status, to_status, policy_version, score, reasons,
                                               evidence, brand_id, actor)
        VALUES (:id, :c, :f, :t, :p, :sc, CAST(:r AS jsonb), '{}'::jsonb, :b, :actor)
    """), {"id": uuid.uuid4(), "c": cand.id, "f": cand.status, "t": to, "p": policy_version, "sc": cand.score,
           "r": json.dumps([f"admin_{action}"]), "b": cand.brand_id, "actor": actor})
    if action == "reject":
        cand.status, cand.reasons = "rejected", reasons
        cand.policy_version = policy_version
    return cand

