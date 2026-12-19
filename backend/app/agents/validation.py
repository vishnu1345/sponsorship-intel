"""Application-side validation, brand resolution, duplicate prevention and storage of a
submitted discovery candidate. Nothing the model claims is trusted:

- evidence refs must have been issued by a tool in THIS run; quotes are checked verbatim
  (after whitespace/quote normalization) against the text that tool actually retrieved;
- at least one cited item must be a stored article or a fetched page (search snippets are leads);
- the brand must be named in the cited evidence; brand_id/event_id must have been returned
  by a tool in this run; proposed brands are resolved against the registry, never created;
- event_date and website are kept only when the cited evidence supports them;
- duplicates are detected by URL, content hash, event membership and embedding similarity,
  with a transaction-scoped advisory lock plus a partial unique index as the race backstop;
- sponsorship_confirmed is always false (only a human reviewer can change it).
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time

from sqlalchemy import bindparam, select, text
from sqlalchemy.exc import IntegrityError

from app.agents.ledger import EvidenceRecord
from app.agents.schemas import CandidateSubmission
from app.agents.tools import ToolContext, ToolFailure, ToolOutcome
from app.agents.untrusted import comparable
from app.models import Article, Brand, BrandAlias, DiscoveryCandidate, DiscoveryEvidence, Event
from app.normalization import canonical_domain, normalize_name, normalize_url, url_host

logger = logging.getLogger("app.agents")

DISCOVERY_LOCK_KEY = 0x5349_4441_0003  # serializes candidate submissions (any process)
SEMANTIC_DUPLICATE_THRESHOLD = 0.95  # same as the article duplicate threshold (Phase 6)
SEMANTIC_RELATED_THRESHOLD = 0.75  # same as the event threshold: "possibly the same finding"
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december")


@dataclass
class Checked:
    citations: list[tuple[EvidenceRecord, str, str]]  # (record, excerpt, supports)
    brand_id: uuid.UUID | None
    resolution: str
    possible_brand_ids: list[uuid.UUID] | None
    proposed_name: str | None
    proposed_normalized: str | None
    website: str | None
    event_id: uuid.UUID | None
    event_date: date | None
    notes: list[str] = field(default_factory=list)


def _mentions(name_norm: str, texts: list[str]) -> bool:
    return any(f" {name_norm} " in f" {normalize_name(t)} " for t in texts)


def _date_supported(day: date, records: list[EvidenceRecord], texts: list[str]) -> bool:
    """A date is kept only if it is a cited item's publication date or is written in its text."""
    if any(r.published_at and r.published_at.astimezone(UTC).date() == day for r in records):
        return True
    month = _MONTHS[day.month - 1]
    forms = (day.isoformat(), f"{day.day} {month} {day.year}", f"{month} {day.day}, {day.year}",
             f"{month} {day.day} {day.year}")
    return any(form in comparable(t) for t in texts for form in forms)


def check_submission(ctx: ToolContext, cand: CandidateSubmission) -> Checked:
    problems: list[str] = []
    citations = []
    for c in cand.evidence:
        record = ctx.ledger.evidence.get(c.ref)
        if record is None:
            problems.append(f"{c.ref} was not returned by any tool in this run")
            continue
        if comparable(c.excerpt) not in comparable(record.text):
            problems.append(f"the excerpt cited for {c.ref} is not a verbatim quote of that evidence")
            continue
        citations.append((record, c.excerpt, c.supports))
    if problems:
        raise ToolFailure("; ".join(problems))
    if not any(r.kind in ("stored_article", "webpage") for r, _, _ in citations):
        raise ToolFailure("cite at least one stored article (A…) or fetched page (W…); search snippets are only leads")
    texts = [r.text for r, _, _ in citations]
    notes: list[str] = []

    with ctx.session_factory() as s:
        brand_id, resolution, possible, proposed, proposed_norm = None, "proposed", None, None, None
        if cand.brand_id:
            if cand.brand_id not in ctx.ledger.seen_brand_ids:
                raise ToolFailure("brand_id was not returned by a tool in this run (use search_brands)")
            brand = s.get(Brand, cand.brand_id)
            if brand is None:
                raise ToolFailure("unknown brand_id")
            names = [normalize_name(brand.name), *(a.normalized_alias for a in brand.aliases)]
            if not any(_mentions(n, texts) for n in names if n):
                raise ToolFailure(f"the cited evidence does not mention {brand.name} (or its aliases)")
            brand_id, resolution = brand.id, "existing"
            if cand.proposed_brand_name:
                notes.append("proposed_brand_name ignored: a registered brand_id was given")
        else:
            proposed = cand.proposed_brand_name
            proposed_norm = normalize_name(proposed or "")
            if not proposed_norm or not _mentions(proposed_norm, texts):
                raise ToolFailure(f"the cited evidence does not mention {proposed!r}")
            matches = sorted(set(s.scalars(select(Brand.id).where(Brand.normalized_name == proposed_norm)).all())
                             | set(s.scalars(select(BrandAlias.brand_id)
                                             .where(BrandAlias.normalized_alias == proposed_norm)).all()))
            if len(matches) == 1:
                brand_id, resolution = matches[0], "existing"
                notes.append("proposed brand name matched exactly one registered brand: linked to it")
            elif len(matches) > 1:
                resolution, possible = "ambiguous", matches
                notes.append(f"proposed brand name matches {len(matches)} registered brands: needs a reviewer")

        website = None
        if cand.proposed_brand_website and resolution != "existing":
            try:
                normalized = normalize_url(cand.proposed_brand_website)
                domain = canonical_domain(normalized)
                hosts = {url_host(r.normalized_url).removeprefix("www.") for r, _, _ in citations}
                if domain in hosts or any(domain in comparable(t) for t in texts):
                    website = normalized
                else:
                    notes.append("proposed_brand_website dropped: not supported by the cited evidence")
            except ValueError:
                notes.append("proposed_brand_website dropped: invalid or non-public URL")

        event_id = None
        if cand.existing_event_id:
            event = s.get(Event, cand.existing_event_id)
            if cand.existing_event_id not in ctx.ledger.seen_event_ids or event is None:
                raise ToolFailure("existing_event_id was not returned by a tool in this run (use search_events)")
            if event.brand_id != brand_id:
                raise ToolFailure("existing_event_id belongs to a different brand")
            event_id = event.id
        article_ids = [r.article_id for r, _, _ in citations if r.article_id]
        if brand_id and article_ids:
            member = s.scalar(text(
                "SELECT event_id FROM event_articles WHERE brand_id = :b AND article_id IN :ids "
                "ORDER BY event_id LIMIT 1").bindparams(bindparam("ids", expanding=True)),
                {"b": brand_id, "ids": article_ids})
            if member and member != event_id:
                if event_id:
                    notes.append("existing_event_id replaced by the event the cited article belongs to")
                event_id = member

    event_date = None
    if cand.event_date:
        if _date_supported(cand.event_date, [r for r, _, _ in citations], texts):
            event_date = cand.event_date
        else:
            notes.append("event_date dropped: not stated by the cited evidence or its publication date")
    return Checked(citations, brand_id, resolution, possible, proposed, proposed_norm, website, event_id,
                   event_date, notes)


def _identity(checked: Checked) -> str:
    return f"brand:{checked.brand_id}" if checked.brand_id else f"name:{checked.proposed_normalized}"


def dedup_key(checked: Checked) -> str:
    primary = next(r for r, _, _ in checked.citations if r.kind in ("stored_article", "webpage"))
    anchor = f"event:{checked.event_id}" if checked.event_id else f"url:{primary.normalized_url}"
    return hashlib.sha256(f"{_identity(checked)}|{anchor}".encode()).hexdigest()


def _same_identity_sql(checked: Checked) -> tuple[str, dict]:
    if checked.brand_id:
        return "c.brand_id = :bid", {"bid": checked.brand_id}
    return "c.brand_id IS NULL AND c.proposed_brand_normalized_name = :pn", {"pn": checked.proposed_normalized}


def _find_duplicate(s, ctx: ToolContext, checked: Checked) -> tuple[str, uuid.UUID | None, str | None]:
    """Return (kind, candidate_id, detail) with kind one of new / duplicate / additional_evidence / related."""
    cond, params = _same_identity_sql(checked)
    live = f"c.status <> 'rejected' AND {cond}"
    urls = [r.normalized_url for r, _, _ in checked.citations]
    if checked.event_id:
        existing = s.scalar(text(f"SELECT c.id FROM discovery_candidates c WHERE {live} AND c.event_id = :ev "
                                 "ORDER BY c.created_at LIMIT 1"), {**params, "ev": checked.event_id})
        if existing:
            known = set(s.scalars(select(DiscoveryEvidence.normalized_url)
                                  .where(DiscoveryEvidence.candidate_id == existing)).all())
            if set(urls) - known:
                return "additional_evidence", existing, "same event already proposed"
            return "duplicate", existing, "same event and evidence already proposed"
    hit = s.execute(text(
        f"SELECT c.id, ev.normalized_url FROM discovery_evidence ev JOIN discovery_candidates c ON c.id = ev.candidate_id "
        f"WHERE {live} AND ev.normalized_url IN :urls LIMIT 1").bindparams(bindparam("urls", expanding=True)),
        {**params, "urls": urls}).first()
    if hit:
        return "duplicate", hit[0], "evidence URL already cited by a candidate for this brand"
    article_ids = [r.article_id for r, _, _ in checked.citations if r.article_id]
    if article_ids:
        hit = s.scalar(text(
            "SELECT c.id FROM discovery_evidence ev JOIN discovery_candidates c ON c.id = ev.candidate_id "
            "JOIN articles prior ON prior.id = ev.article_id JOIN articles cur ON cur.id IN :ids "
            f"WHERE {live} AND prior.content_hash = cur.content_hash LIMIT 1")
            .bindparams(bindparam("ids", expanding=True)), {**params, "ids": article_ids})
        if hit:
            return "duplicate", hit, "same article content already cited by a candidate for this brand"
        best = s.execute(text(
            "SELECT c.id, max(1 - (ecur.embedding <=> eprior.embedding)) AS sim "
            "FROM discovery_evidence ev JOIN discovery_candidates c ON c.id = ev.candidate_id "
            "JOIN article_embeddings eprior ON eprior.article_id = ev.article_id "
            "AND eprior.model_name = :model AND eprior.model_revision = :rev "
            "JOIN article_embeddings ecur ON ecur.article_id IN :ids "
            "AND ecur.model_name = :model AND ecur.model_revision = :rev "
            f"WHERE {live} GROUP BY c.id ORDER BY sim DESC LIMIT 1").bindparams(bindparam("ids", expanding=True)),
            {**params, "ids": article_ids, "model": ctx.embedding_model, "rev": ctx.embedding_revision}).first()
        if best and best[1] is not None:
            if best[1] >= SEMANTIC_DUPLICATE_THRESHOLD:
                return "duplicate", best[0], f"near-identical evidence (cosine {best[1]:.3f})"
            if best[1] >= SEMANTIC_RELATED_THRESHOLD:
                return "related", best[0], f"similar evidence (cosine {best[1]:.3f})"
    return "new", None, None


def _evidence_rows(s, candidate_id: uuid.UUID, checked: Checked, skip_urls: set[str] = frozenset()) -> int:
    count = 0
    for record, excerpt, supports in checked.citations:
        if record.normalized_url in skip_urls:
            continue
        article_id = record.article_id or s.scalar(select(Article.id).where(
            Article.normalized_url == record.normalized_url))
        s.add(DiscoveryEvidence(
            candidate_id=candidate_id, agent_tool_call_id=record.tool_call_id, article_id=article_id,
            source_id=record.source_id, evidence_type=record.kind, url=record.url,
            normalized_url=record.normalized_url, source_title=record.title[:500] or None,
            published_at=record.published_at, retrieved_at=record.retrieved_at, excerpt=excerpt[:500],
            supports_claim=supports,
        ))
        skip_urls = {*skip_urls, record.normalized_url}
        count += 1
    return count


def checked_from_candidate(s, candidate_id: uuid.UUID) -> Checked:
    """The stored candidate as a minimal Checked (for re-routing after its fetched pages were ingested)."""
    from app.agents.ledger import EvidenceRecord

    c = s.get(DiscoveryCandidate, candidate_id)
    rows = s.scalars(select(DiscoveryEvidence).where(DiscoveryEvidence.candidate_id == candidate_id)).all()
    citations = [(EvidenceRecord(ref="", kind=r.evidence_type, url=r.url, normalized_url=r.normalized_url,
                                 title=r.source_title or "", text="", retrieved_at=r.retrieved_at, tool_sequence=0,
                                 published_at=r.published_at, article_id=r.article_id, source_id=r.source_id),
                  r.excerpt, r.supports_claim) for r in rows]
    return Checked(citations, c.brand_id, c.brand_resolution, c.possible_brand_ids, c.proposed_brand_name,
                   c.proposed_brand_normalized_name, c.proposed_brand_website, c.event_id, None)


def submit_candidate(ctx: ToolContext, cand: CandidateSubmission) -> ToolOutcome:
    from app.agents import routing

    checked = check_submission(ctx, cand)
    key = dedup_key(checked)
    refs = [r.ref for r, _, _ in checked.citations]
    with ctx.session_factory() as s:
        s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": DISCOVERY_LOCK_KEY})
        useful, why = routing.assess(s, ctx.task_spec, checked)
        if not useful:  # Phase 15E: valid but adds nothing for this task -> refused, counted, nothing stored
            s.rollback()
            raise ToolFailure(f"not a useful finding for this task: {why}. Nothing stored. "
                              f"{ctx.task_spec.requirement()}")
        kind, existing_id, detail = _find_duplicate(s, ctx, checked)
        if kind == "duplicate":
            s.rollback()
            raise ToolFailure(f"duplicate of existing candidate {existing_id} ({detail}); nothing stored. "
                              "Look for a different finding or finish.")
        if kind == "additional_evidence":
            known = set(s.scalars(select(DiscoveryEvidence.normalized_url)
                                  .where(DiscoveryEvidence.candidate_id == existing_id)).all())
            added = _evidence_rows(s, existing_id, checked, known)
            routed = routing.route(s, checked) if ctx.task_spec is not None else None
            if routed is not None:
                s.execute(text("UPDATE discovery_candidates SET status = 'routed', updated_at = now() "
                               "WHERE id = :c AND status = 'pending_review'"), {"c": existing_id})
            s.commit()
            summary = f"added {added} evidence item(s) to existing candidate {existing_id}"
            return ToolOutcome({"stored": "additional_evidence", "candidate_id": str(existing_id),
                                "evidence_added": added}, summary, evidence_refs=refs,
                               terminal_status="completed", decision_summary=summary)
        notes = list(checked.notes)
        spec = ctx.task_spec
        target_event = spec.event_id if spec is not None and spec.kind == "corroboration" else None
        if kind == "related":
            notes.append(f"possibly the same finding as candidate {existing_id} ({detail}): reviewer should compare")
        candidate = DiscoveryCandidate(
            agent_run_id=ctx.run_id, brand_id=checked.brand_id, brand_resolution=checked.resolution,
            possible_brand_ids=checked.possible_brand_ids, proposed_brand_name=checked.proposed_name,
            proposed_brand_normalized_name=checked.proposed_normalized, proposed_brand_website=checked.website,
            title=cand.title, observed_fact=cand.observed_fact, signal_type=cand.signal_type,
            opportunity_hypothesis=cand.opportunity_hypothesis,
            relevant_creator_categories=cand.relevant_creator_categories, sponsorship_confirmed=False,
            status="routed" if ctx.task_spec is not None else "pending_review",
            finding_kind="existing_event_evidence" if checked.event_id or target_event else "new_event",
            event_id=target_event or checked.event_id,  # corroboration: the event under investigation
            event_date=datetime.combine(checked.event_date, time.min, UTC) if checked.event_date else None,
            dedup_key=key, validation_notes="; ".join(notes) or None,
        )
        s.add(candidate)
        try:
            s.flush()
            _evidence_rows(s, candidate.id, checked)
            if ctx.task_spec is not None:  # Phase 15E: into the automatic pipeline (its policies decide)
                routed = routing.route(s, checked)
                candidate.validation_notes = "; ".join(
                    [*notes, f"useful: {why}", "routed: " + ", ".join(f"{k}={v}" for k, v in routed.items())])[:2000]
            s.commit()
        except IntegrityError as exc:
            s.rollback()
            if "uq_discovery_candidates_dedup_key" not in str(exc.orig):
                raise
            raise ToolFailure("an identical candidate was stored concurrently; nothing stored") from None
        result = {"stored": candidate.finding_kind, "candidate_id": str(candidate.id),
                  "brand_resolution": checked.resolution, "status": candidate.status,
                  "validation_notes": notes}
    return ToolOutcome(result, f"stored candidate {candidate.id} ({candidate.finding_kind}, {checked.resolution})",
                       evidence_refs=refs, terminal_status="completed", decision_summary=cand.title)
