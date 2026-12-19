"""Recruitment discovery adapter (MS2): finds PUBLIC pages where brands and agencies recruit creators, fetches them through
the shared safe-fetch gateway, extracts structured facts with rules (bounded Gemini only to fill unknowns) and records MS1
evidence + `sponsorship_signals`. Search snippets are only used to choose URLs: nothing is recorded unless the page itself
was fetched and says so. Disabled until enabled in `adapter_state`; never submits applications, logs in, solves CAPTCHAs or
fetches social platforms.

Flow per run: due revalidations first, then planned queries (bounded searches) -> ranked official-looking URLs -> fetch ->
analyse -> evidence/signal. Everything the runner owns (quota, lease, retries, checkpoints) is reused unchanged."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import zip_longest
from urllib.parse import urlsplit

from sqlalchemy import and_, or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.agents.search import SearchError, SearchUnavailable
from app.agents.web import _parse_date
from app.crawler.fetch import FetchError
from app.crawler.normalize import normalize_article_url
from app.evidence import adapters as _a  # noqa: F401
from app.evidence.adapters import registry
from app.evidence.adapters.base import (
    AccessDenied,
    AdapterContext,
    AdapterSpec,
    Capabilities,
    DiscoveredItem,
    Quota,
    RateLimit,
    RawDocument,
    RetryPolicy,
    SignalCandidate,
    SourceAdapter,
)
from app.evidence.service import EvidenceDraft, recompute_signal, refresh_lifecycles
from app.evidence.text import clean_observed_text, quote_in_text
from app.models import EvidenceRecord, SignalEvidence, SponsorshipSignal
from app.recruitment import extract as X
from app.recruitment import llm as L
from app.recruitment import queries as Q
from app.recruitment.config import RecruitmentSettings
from app.recruitment.pagetext import https_url, page_text

KEY = "recruitment_discovery"
VERSION = "1"
SEEN_LIMIT = 3000
PENDING_LIMIT = 250
REJECTED_KEEP = 100
BLOCK_RX = re.compile(r"captcha|verify you are (?:a )?human|access denied|enable javascript|log ?in to (?:continue|view)|"
                      r"sign ?in to (?:continue|view)|checking your browser|just a moment", re.I)
RECRUIT_SOURCE_TYPES = ("creator_recruitment_page", "agency_page", "affiliate_page")
EDITORIAL_REJECTIONS = {"editorial_roundup_or_guide", "editorial_application_reference"}


class Rejected(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def spec_for(s: RecruitmentSettings) -> AdapterSpec:
    return AdapterSpec(
        key=KEY, display_name="Creator recruitment discovery", version=VERSION,
        capabilities=Capabilities(discover=True, fetch=True, extract_signals=True, incremental=True, robots_required=True,
                                  access="public_web", source_types=RECRUIT_SOURCE_TYPES),
        rate_limit=RateLimit(requests_per_minute=10, per_host_delay_seconds=5.0),
        quota=Quota(max_requests_per_day=300, max_items_per_run=s.recruitment_fetches_per_run,
                    max_requests_per_run=s.recruitment_fetches_per_run,
                    max_runtime_seconds=s.recruitment_max_runtime_seconds),
        retry=RetryPolicy(max_attempts=2, run_failure_backoff_seconds=1800), default_enabled=False,
        restriction_note="Public HTTPS pages only; robots.txt respected; no social platforms, logins, CAPTCHAs or form submission.")


def finding_to_json(f: X.Finding) -> dict:
    d = asdict(f)
    d["deadline"] = f.deadline.isoformat() if f.deadline else None
    return d


def finding_from_json(d: dict) -> X.Finding:
    d = dict(d)
    d["deadline"] = datetime.fromisoformat(d["deadline"]) if d.get("deadline") else None
    return X.Finding(**d)


def _h(value: str) -> str:
    return hashlib.sha1(value.encode()).hexdigest()[:16]


def allowed_page(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return bool(https_url(url) and parts.hostname and X.is_official_host(parts.hostname))
    except ValueError:
        return False


@dataclass
class Deps:
    settings: RecruitmentSettings
    sessions: sessionmaker[Session]
    search: object | None = None                       # SearchProvider; None -> built lazily from settings
    llm: object | None = None                          # LLMProvider; None -> built lazily when enabled
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    synthetic: bool = False                            # tests: every record is flagged synthetic
    _llm_failed: bool = field(default=False, repr=False)


class RecruitmentAdapter(SourceAdapter):
    def __init__(self, deps: Deps) -> None:
        self.deps = deps
        self.spec = spec_for(deps.settings)

    # ------------------------------------------------------------------------------------------ discovery
    def close(self) -> None:
        for provider in (self.deps.search, self.deps.llm):
            close = getattr(provider, "close", None)
            if close:
                close()

    def _metrics(self, ctx: AdapterContext) -> dict:
        return ctx.state.setdefault("metrics", {"searches": 0, "search_results": 0, "search_errors": 0, "search_unavailable": 0,
                                                "skipped_seen": 0, "revalidations_due": 0, "queries_planned": 0})

    def _search_provider(self):
        if self.deps.search is None:
            from app.agents.search import build_search_provider

            self.deps.search = build_search_provider(self.deps.settings, sessions=self.deps.sessions)
        return self.deps.search

    def _demand(self) -> list[Q.DemandItem]:
        from app.research.planner import category_demand

        with self.deps.sessions() as s:
            rows = category_demand(s, self.deps.settings.recruitment_demand_min_count, include_small=True)
        return [Q.DemandItem(r["category"], r["creators"] if r["aggregated"] else None) for r in rows]

    def planned_queries(self, coverage, now, demand=None):
        st = self.deps.settings
        return Q.plan(self._demand() if demand is None else demand, st.geographies, coverage,
                      max_queries=st.recruitment_searches_per_run, now=now,
                      cooldown_hours=st.recruitment_query_cooldown_hours, forced_categories=st.categories)

    def _due_revalidations(self, now: datetime) -> list:
        st = self.deps.settings
        with self.deps.sessions() as s, s.begin():
            refresh_lifecycles(s, now=now, recruitment_synthetic=self.deps.synthetic)
            rows = s.execute(text("""
                SELECT g.id, e.canonical_url, e.source_type
                FROM sponsorship_signals g
                JOIN LATERAL (
                    SELECT e.canonical_url, e.source_type FROM signal_evidence l
                    JOIN evidence_records e ON e.id = l.evidence_id
                    WHERE l.signal_id = g.id AND l.role = 'primary' AND e.adapter_key = :adapter
                      AND e.canonical_url IS NOT NULL
                    ORDER BY e.last_observed_at DESC, e.id LIMIT 1
                ) e ON true
                WHERE g.next_validation_at <= :now AND g.is_synthetic = :syn
                  AND g.lifecycle NOT IN ('withdrawn', 'superseded', 'expired')
                ORDER BY g.next_validation_at, g.id LIMIT :n
            """), {"now": now, "syn": self.deps.synthetic, "adapter": KEY,
                    "n": min(st.recruitment_revalidate_per_run, st.recruitment_fetches_per_run)}).all()
        return rows

    def discover(self, ctx: AdapterContext) -> Iterator[DiscoveredItem]:
        st, m = self.deps.settings, self._metrics(ctx)
        now = self.deps.now()
        for sid, url, source_type in self._due_revalidations(now):
            m["revalidations_due"] += 1
            yield DiscoveredItem(url, {"revalidate": sid, "source_type": source_type})
        cov = ctx.checkpoint.setdefault("coverage", {})
        pending = ctx.checkpoint.setdefault("pending", [])
        seen = ctx.checkpoint.setdefault("seen", {})
        if st.recruitment_searches_per_run and len(pending) < PENDING_LIMIT // 2:
            if st.search_provider == "disabled" and self.deps.search is None:
                m["search_unavailable"] += 1
            else:
                self._discover_queries(ctx, now, cov, pending, seen)
        # Work on a snapshot because the persistence hook removes completed URLs.
        for item in list(pending):
            if item["ref"] not in {x["ref"] for x in ctx.checkpoint.get("pending", [])}:
                continue
            yield DiscoveredItem(item["ref"], item["meta"])

    def _discover_queries(self, ctx, now, cov, pending, seen):
        st, m = self.deps.settings, self._metrics(ctx)
        planned = self.planned_queries(cov, now)
        m["queries_planned"] = len(planned)
        m["query_attempts"] = []
        groups = []
        domains: dict[str, int] = {}
        queued = {item["ref"] for item in pending}
        for q in planned:
            attempt = {"query": q.text, "category": q.category, "intent": q.intent}
            m["query_attempts"].append(attempt)
            try:
                results = self._search_provider().search(q.text, st.recruitment_results_per_search)
            except (SearchUnavailable, SearchError) as exc:
                attempt["status"] = ("unavailable" if isinstance(exc, SearchUnavailable) else "error")
                m["search_errors"] += 1
                ctx.state["error"] = "search_provider_unavailable"
                if "rate limit" in str(exc).lower():
                    attempt["status"] = "rate_limited"
                # Cooldown/rotation also applies to attempts the provider rejected.
                row = cov.setdefault(q.key, {"query": q.text, "category": q.category, "runs": 0,
                                             "results": 0, "fetched": 0, "findings": 0})
                row.update(runs=row["runs"] + 1, last_run=now.isoformat())
                if m["search_errors"] >= 2 or isinstance(exc, SearchUnavailable) or attempt["status"] == "rate_limited":
                    break
                continue
            attempt.update(status="ok", results=len(results))
            m["searches"] += 1
            m["search_results"] += len(results)
            row = cov.setdefault(q.key, {"query": q.text, "category": q.category, "runs": 0,
                                         "results": 0, "fetched": 0, "findings": 0})
            row.update(runs=row["runs"] + 1, results=row["results"] + len(results), last_run=now.isoformat())
            group = []
            for rank, url in enumerate(self.rank(results, seen, now, domains, m)):
                if url not in queued:
                    group.append({"ref": url, "meta": {"query": q.text, "qkey": q.key, "rank": rank}})
                    queued.add(url)
            groups.append(group)
        pending.extend(item for group in zip_longest(*groups) for item in group if item is not None)
        del pending[PENDING_LIMIT:]
        if len(cov) > SEEN_LIMIT:
            for key in sorted(cov, key=lambda key: cov[key]["last_run"])[:-SEEN_LIMIT]:
                del cov[key]

    def rank(self, results, seen: dict, now: datetime, per_domain: dict, m: dict) -> list[str]:
        """Rank discovery hints from public HTTPS pages. Snippets never enter evidence."""
        recheck = timedelta(days=self.deps.settings.recruitment_page_recheck_days)
        scored = {}
        for result in results:
            try:
                _, url = normalize_article_url(result.url, result.url)
                parts = urlsplit(url)
            except ValueError:
                continue
            if not allowed_page(url):
                continue
            last = seen.get(_h(url))
            if last and datetime.fromisoformat(last) > now - recheck:
                m["skipped_seen"] += 1
                continue
            blob = f"{result.title} {result.snippet}"
            score = (2 * bool(X.PATH_HINT.search(parts.path)) + 2 * bool(X.CREATOR.search(blob) and X.CALL.search(blob))
                     + parts.hostname.endswith(".in") - (parts.path in ("", "/")))
            scored[url] = max(scored.get(url, score), score)
        out = []
        for url in sorted(scored, key=lambda url: (-scored[url], url)):
            reg = X.registrable(urlsplit(url).hostname or "")
            if per_domain.get(reg, 0) < 2:
                per_domain[reg] = per_domain.get(reg, 0) + 1
                out.append(url)
        return out

    # ------------------------------------------------------------------------------------------ fetch + analyse
    def fetch(self, ctx: AdapterContext, item: DiscoveredItem) -> RawDocument:
        st, now = self.deps.settings, self.deps.now()
        resp = ctx.gateway.get(item.ref, max_bytes=st.recruitment_max_page_bytes, accept="text/html,application/xhtml+xml;q=0.9")
        final = getattr(resp, "final_url", None) or item.ref
        if not allowed_page(final):
            raise Rejected("restricted_destination")
        _, final = normalize_article_url(final, final)
        m = self._metrics(ctx)
        m.setdefault("pages_fetched", []).append(final)
        ctype = (getattr(resp, "content_type", None) or "text/html").lower()
        if "html" not in ctype and not ctype.startswith("text/"):
            raise Rejected("unsupported_content_type")
        qkey = item.meta.get("qkey")
        if qkey and qkey in ctx.checkpoint.get("coverage", {}):
            ctx.checkpoint["coverage"][qkey]["fetched"] += 1
        page = page_text(resp.content or b"", ctype, final)
        if BLOCK_RX.search(page.title or "") or (len(page.text) < 400 and BLOCK_RX.search(page.text)):
            raise Rejected("blocked_or_login_wall")
        pub = _parse_date(page.published, now)
        f = X.analyse(page, final, now, published=pub)
        if not f.recruitment:
            raise Rejected(f.reasons[-1] if f.reasons else "no_recruitment_language")
        if not f.official:
            raise Rejected("non_official_source")
        if not f.subject_name:
            raise Rejected("publisher_identity_missing")
        self._llm_fill(ctx, final, page.title, page.text, f, now)
        if f.deadline and f.availability == "ambiguous":
            f.availability = "active_campaign" if f.deadline > now else "expired"
            f.availability_quote = f.deadline_quote
            f.unknowns = [field for field in f.unknowns if field != "deadline"]
        ref = item.ref if item.meta.get("revalidate") else final
        return RawDocument(ref=ref, content=page.text, fetched_at=now, content_type=ctype,
                           http_status=getattr(resp, "http_status", None),
                           meta={"finding": f, "title": page.title, "published": pub, "item": dict(item.meta)})

    def _llm(self):
        d = self.deps
        if d.llm is not None or d._llm_failed or d.settings.recruitment_llm_provider != "gemini":
            return d.llm
        from dataclasses import replace

        from app.agents.llm import LLMError
        from app.agents.llm.factory import build_gemini, get_gemini_settings

        try:
            gs = get_gemini_settings()
            limits = gs.limits
            capped = replace(limits, purpose_requests={**limits.purpose_requests,
                                                       "recruitment": min(d.settings.recruitment_llm_daily_cap,
                                                                          limits.purpose_requests.get("recruitment", 10**9))})
            provider = build_gemini("recruitment", sessions=d.sessions, settings=gs, model=gs.gemini_model or None)
            provider.limits = capped
            d.llm = provider
        except (LLMError, ValueError):
            d._llm_failed = True
        return d.llm

    def _llm_fill(self, ctx, url: str, title, text_: str, f: X.Finding, now: datetime) -> None:
        want = L.needs_llm(f)
        m = self._metrics(ctx)
        if not want or self.deps.settings.recruitment_llm_provider == "off":
            return
        provider = self._llm()
        if provider is None:
            m["llm_unavailable"] = 1
            return
        if m.get("llm_calls", 0) >= self.deps.settings.recruitment_llm_max_calls_per_run or m.get("llm_stopped"):
            m["llm_deferred"] = m.get("llm_deferred", 0) + 1
            return
        from app.agents.llm import LLMError, OutboundRefused, QuotaExhausted
        from app.agents.llm.factory import gate_name
        from app.providers import gate, is_provider_failure

        key = L.cache_key(provider.model, url, text_)
        with self.deps.sessions() as s:
            cached = s.execute(text("SELECT result FROM inference_cache WHERE cache_key = :k"), {"k": key}).scalar()
        if cached is None:
            g = gate(gate_name(provider))
            if not g.allow():
                m["llm_deferred"] = m.get("llm_deferred", 0) + 1
                return
            m["llm_calls"] = m.get("llm_calls", 0) + 1
            try:
                response = provider.complete(L.request_for(title, text_, want))
                data = json.loads(response.content)
            except QuotaExhausted:
                m["llm_calls"] -= 1
                m["llm_stopped"] = 1
                m["llm_quota_refusals"] = m.get("llm_quota_refusals", 0) + 1
                return
            except OutboundRefused:
                m["llm_failures"] = m.get("llm_failures", 0) + 1
                return
            except LLMError as exc:
                m["llm_failures"] = m.get("llm_failures", 0) + 1
                if is_provider_failure(exc):
                    g.failure(exc.message)
                return
            except ValueError:
                m["llm_failures"] = m.get("llm_failures", 0) + 1
                return
            g.success()
            with self.deps.sessions() as s, s.begin():
                s.execute(text("INSERT INTO inference_cache (cache_key, task, model, result) VALUES (:k, :t, :m, CAST(:r AS jsonb)) "
                               "ON CONFLICT (cache_key) DO NOTHING"),
                          {"k": key, "t": L.LLM_TASK, "m": provider.model, "r": json.dumps(data)})
        else:
            data = cached
            m["llm_cache_hits"] = m.get("llm_cache_hits", 0) + 1
        updates, bad = L.validate(data, text_, f, now, want)
        if updates:
            L.apply(f, updates)
            m["llm_fields_accepted"] = m.get("llm_fields_accepted", 0) + len(updates)
        m["llm_fields_rejected"] = m.get("llm_fields_rejected", 0) + len(bad)

    # ------------------------------------------------------------------------------------------ normalize / extract
    def normalize(self, raw: RawDocument) -> EvidenceDraft:
        f: X.Finding = raw.meta["finding"]
        source_type = ("agency_page" if f.publisher_role == "agency" else
                       "affiliate_page" if f.signal_type == "affiliate_partnership" else "creator_recruitment_page")
        item = raw.meta.get("item", {})
        if item.get("source_type"):
            source_type = item["source_type"]
        else:
            with self.deps.sessions() as s:
                stored_type = s.scalar(select(EvidenceRecord.source_type).where(
                    EvidenceRecord.adapter_key == KEY, EvidenceRecord.is_synthetic == self.deps.synthetic,
                    EvidenceRecord.source_type.in_(RECRUIT_SOURCE_TYPES),
                    EvidenceRecord.identity_key == f"url:{raw.ref}").limit(1))
            source_type = stored_type or source_type
        data = finding_to_json(f)
        for key, value in data.items():
            if isinstance(value, str) and (key.endswith("quote") or key == "quote" or key in ("subject_name", "client_brand_name")):
                data[key] = clean_observed_text(value)
        return EvidenceDraft(
            source_type=source_type, adapter_key=KEY, title=raw.meta.get("title"),
            observed_text=(raw.meta.get("title") or "") + "\n" + raw.content, canonical_url=raw.ref,
            published_at=raw.meta.get("published"), observed_at=raw.fetched_at, is_synthetic=self.deps.synthetic,
            verification_status="verified",
            provenance={"adapter": KEY, "adapter_version": VERSION, "extractor": "recruitment_rules_v1",
                        "search_query": item.get("query"), "search_rank": item.get("rank"),
                        "revalidation": bool(item.get("revalidate")),
                        "http_status": raw.http_status, "llm_filled": any(r.startswith("llm_filled") for r in f.reasons)},
            meta={"recruitment": data, "official_source": f.official})

    def extract(self, draft: EvidenceDraft) -> list[SignalCandidate]:
        f = finding_from_json(draft.meta["recruitment"])
        if not f.recruitment or not f.subject_name:
            return []
        quotes = list(dict.fromkeys(q for q in (f.followers_quote, f.deliverables_quote, f.quote,
                                                f.application_quote) if q))
        qtext = " ".join(quotes)
        req: dict = {}
        if f.min_followers is not None and f.followers_quote:
            req["min_followers"] = f.min_followers
        if f.deliverables and f.deliverables_quote:
            req["deliverables"] = f.deliverables
        for key, rules in (("platforms", X.PLATFORMS), ("countries", X.COUNTRIES), ("categories", X.NICHE_RE)):
            values = [value for value, rx in rules.items() if rx.search(qtext)]
            if values:
                req[key] = values
        if f.application_url and f.application_quote:
            req["application_url"] = f.application_url
        topic = f"ms2:page:{_h(draft.canonical_url or '')}"
        reasons = ["ms2:rules_v1", f"availability:{f.availability}", f"publisher_role:{f.publisher_role}", "official_source",
                   f"name_source:{f.name_source}", *f.reasons, *[f"unknown:{u}" for u in f.unknowns]]
        if f.publisher_role == "agency":
            reasons.append("agency_publisher_is_not_campaign_brand")
        if f.brand_undisclosed:
            reasons.append("agency_led_brand_undisclosed")
        return [SignalCandidate(
            signal_type=f.signal_type, subject_name=f.subject_name, subject_domain=f.subject_domain,
            quote=clean_observed_text(f.quote), country="IN" if f.countries == ["India"] else None,
            categories=tuple(f.categories), platform=f.platforms[0] if len(f.platforms) == 1 else None, compensation_type=f.compensation_type,
            compensation_basis=f.compensation_basis, compensation_quote=f.compensation_quote, topic_key=topic, requirements=req or None,
            requirements_quote=" || ".join(clean_observed_text(q) for q in quotes) if quotes else None,
            expires_at=f.deadline, summary=clean_observed_text(f.quote)[:300], reasons=tuple(reasons))]

    def advance_checkpoint(self, cp: dict, item: DiscoveredItem, draft: EvidenceDraft) -> dict:
        self._mark_seen(cp, item.ref)
        if draft.canonical_url != item.ref:
            self._mark_seen(cp, draft.canonical_url)
        qkey = item.meta.get("qkey")
        if qkey and qkey in cp.get("coverage", {}):
            cp["coverage"][qkey]["findings"] += 1
        return cp

    def _mark_seen(self, cp, url):
        cp["pending"] = [item for item in cp.get("pending", []) if item["ref"] != url]
        seen = cp.setdefault("seen", {})
        seen[_h(url)] = self.deps.now().isoformat()
        for key in sorted(seen, key=seen.get)[:max(0, len(seen) - SEEN_LIMIT)]:
            del seen[key]

    def prepare_candidates(self, session, ctx, draft, evidence, candidates):
        if not candidates:
            return candidates
        candidate = candidates[0]
        origin = evidence.origin_evidence_id or evidence.id
        same_publisher = SponsorshipSignal.subject_domain == candidate.subject_domain
        application = (candidate.requirements or {}).get("application_url")
        same_listing = same_publisher
        if application:
            same_listing = or_(same_publisher, and_(
                EvidenceRecord.content_fingerprint == evidence.content_fingerprint,
                SponsorshipSignal.requirements["application_url"].astext == application,
            ))
        previous = session.execute(select(SponsorshipSignal, SignalEvidence.role, EvidenceRecord.id)
            .join(SignalEvidence, SponsorshipSignal.id == SignalEvidence.signal_id)
            .join(EvidenceRecord, EvidenceRecord.id == SignalEvidence.evidence_id)
            .where(EvidenceRecord.adapter_key == KEY,
                   (EvidenceRecord.id.in_((evidence.id, origin))) | (EvidenceRecord.origin_evidence_id == origin),
                   SponsorshipSignal.signal_type == candidate.signal_type,
                   same_listing,
                   SponsorshipSignal.is_synthetic == evidence.is_synthetic,
                   SponsorshipSignal.lifecycle != "superseded")
            .order_by((EvidenceRecord.id == evidence.id).desc(), SignalEvidence.created_at).limit(1)).first()
        if previous:
            signal, role, prior_evidence_id = previous
            if prior_evidence_id == evidence.id:
                candidate.topic_key, candidate.role = signal.topic_key, role
            elif signal.expires_at == candidate.expires_at:
                candidate = replace(candidate, topic_key=signal.topic_key, role="supporting", requirements=None,
                                    subject_name=signal.subject_name, subject_domain=signal.subject_domain,
                                    country=None, categories=(),
                                    expires_at=None, platform=None, compensation_type=signal.compensation_type,
                                    compensation_basis=signal.compensation_basis)
                candidates = [candidate]
        return candidates

    # ------------------------------------------------------------------------------------------ lifecycle
    def after_persist(self, session, ctx, draft, evidence, signals) -> None:
        f = finding_from_json(draft.meta["recruitment"])
        st, now = self.deps.settings, self.deps.now()
        days = {"active_campaign": st.recruitment_campaign_revalidate_days, "evergreen": st.recruitment_evergreen_revalidate_days,
                "ambiguous": st.recruitment_ambiguous_revalidate_days}.get(f.availability)
        for sig in signals:
            link = session.get(SignalEvidence, (sig.id, evidence.id))
            if link.role != "primary":
                continue
            evidence.meta = draft.meta
            evidence.verification_status = draft.verification_status
            sig.availability, sig.last_validated_at, sig.validation_failures = f.availability, now, 0
            sig.next_validation_at = now + timedelta(days=days) if days else None
            sig.expires_at = f.deadline
            sig.platform = f.platforms[0] if len(f.platforms) == 1 else None
            sig.requirements = {k: v for k, v in sig.requirements.items()
                                if k in (self.extract(draft)[0].requirements or {}) or k == "_quote"}
            if not (set(sig.requirements) - {"_quote"}):
                sig.requirements = {}
            sig.summary = clean_observed_text(f.quote, 300)
            sig.compensation_type, sig.compensation_basis = f.compensation_type, f.compensation_basis
            if f.compensation_type == "paid" and (
                sig.identity_status != "resolved" or sig.signal_class != "sponsorship_signal"
                or not quote_in_text(f.compensation_quote, evidence.observed_text)
            ):
                sig.compensation_type, sig.compensation_basis = "unknown", None
            sig.reasons = [r for r in sig.reasons if not r.startswith(("unknown:", "availability:", "withdrawn:"))]
            sig.reasons += [f"unknown:{field}" for field in f.unknowns] + [f"availability:{f.availability}"]
            sig.lifecycle = "expired" if f.availability in ("historical", "expired") else "observed"
            session.flush()
            recompute_signal(session, sig, now=now)
        prior = session.scalars(select(SponsorshipSignal).join(SignalEvidence)
            .where(SignalEvidence.evidence_id == evidence.id, SignalEvidence.role == "primary",
                   SponsorshipSignal.lifecycle != "superseded",
                   SponsorshipSignal.id.not_in([sig.id for sig in signals]))).all()
        for sig in prior:
            sig.lifecycle, sig.next_validation_at = "superseded", None
            sig.reasons = sorted(set(sig.reasons) | {"same_page_reclassified"})

    def handle_failure(self, session, ctx, item: DiscoveredItem, exc: BaseException) -> bool:
        now = self.deps.now()
        m = self._metrics(ctx)
        status = getattr(exc, "http_status", None)
        if isinstance(exc, Rejected):
            reason, expected = exc.reason, True
            gone = reason in {"no_recruitment_language", "job_page", "no_text"} | EDITORIAL_REJECTIONS
        elif isinstance(exc, AccessDenied):
            reason, expected, gone = "robots_disallowed", True, False
        elif isinstance(exc, FetchError) and status in (404, 410):
            reason, expected, gone = f"http_{status}", True, True
        elif isinstance(exc, FetchError) and status in (401, 403, 429):
            reason, expected, gone = f"access_restricted_{status}", True, False
        elif isinstance(exc, FetchError) and status is not None and 400 <= status < 500:
            reason, expected, gone = f"http_{status}", True, False
        elif isinstance(exc, FetchError):
            reason, expected, gone = "fetch_transient" if exc.transient else "fetch_failed", False, False
        else:
            return False
        self._mark_seen(ctx.checkpoint, item.ref)
        if not expected:
            # Provider/transport failures remain retryable; don't mark the page observed.
            ctx.checkpoint["seen"].pop(_h(item.ref), None)
            if not item.meta.get("revalidate"):
                ctx.checkpoint.setdefault("pending", []).append({"ref": item.ref, "meta": item.meta})
        rej = ctx.checkpoint.setdefault("rejected", [])
        rej.append({"url": item.ref, "reason": reason, "at": now.isoformat(), "query": item.meta.get("query")})
        del rej[:-REJECTED_KEEP]
        m["rejected"] = m.get("rejected", 0) + 1
        m[f"rejected_{reason}"] = m.get(f"rejected_{reason}", 0) + 1
        if item.meta.get("revalidate"):
            self._revalidation_failed(session, item.meta["revalidate"], gone, now, reason)
        return expected

    def _revalidation_failed(self, session, signal_id: str, gone: bool, now: datetime, reason: str) -> None:
        sig = session.get(SponsorshipSignal, signal_id, with_for_update=True)
        if sig is None:
            return
        if not gone:  # cannot verify (robots/auth/limits): try again later, never counted as withdrawal
            sig.next_validation_at = now + timedelta(days=self.deps.settings.recruitment_ambiguous_revalidate_days)
            return
        sig.validation_failures += 1
        if sig.validation_failures >= self.deps.settings.recruitment_withdraw_after_failures:
            sig.lifecycle, sig.availability, sig.next_validation_at = "withdrawn", "withdrawn", None
            sig.reasons = sorted(set(sig.reasons) | {f"withdrawn:{reason}"})
            if reason in EDITORIAL_REJECTIONS:
                sig.verification_status = "disputed"
                for evidence in session.scalars(select(EvidenceRecord).join(SignalEvidence).where(
                    SignalEvidence.signal_id == sig.id, SignalEvidence.role == "primary",
                )):
                    evidence.verification_status = "rejected"
        else:
            sig.next_validation_at = now + timedelta(days=1)


def register_adapter(deps: Deps) -> RecruitmentAdapter:
    registry.unregister(KEY)
    adapter = RecruitmentAdapter(deps)
    registry.register(adapter)
    return adapter
