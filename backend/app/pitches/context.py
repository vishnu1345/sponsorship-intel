"""Builds the minimal, grounded context for a pitch from data the platform already holds. Only what the draft needs:
no email address, user id, contact addresses, CRM notes or other creators. Everything that originates outside the
platform's own records (article text, event descriptions, brand descriptions) is cleaned, bounded and dropped when it
looks like an instruction (see app.agents.untrusted); the model additionally receives it as labelled untrusted data.
Missing facts stay missing: nothing is invented (no engagement rates, past collaborations or brand intentions)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.untrusted import clean, looks_like_injection
from app.contacts.config import DEPARTMENTS
from app.contacts.service import rank_contacts
from app.models import Brand, BrandContact, CreatorNiche, CreatorProfile, Event, Lead, Niche
from app.taxonomy import CATEGORIES

CATEGORY_LABELS = {c.id: c.label for c in CATEGORIES}
MAX_EVIDENCE = 3
# customer-support and undocumented-purpose contacts are not suitable recipients for a sponsorship pitch
UNSUITABLE_DEPARTMENTS = frozenset({"customer_support", "unknown"})


def _contact_department(db: Session, brand_id, now: datetime) -> dict | None:
    contacts = list(db.scalars(select(BrandContact).where(BrandContact.brand_id == brand_id)))
    for r in rank_contacts(contacts, now):
        if r.contact.department not in UNSUITABLE_DEPARTMENTS:
            return {"key": r.contact.department, "label": DEPARTMENTS[r.contact.department]}
    return None


def build_context(db: Session, lead: Lead, event: Event, brand: Brand, profile: CreatorProfile, brand_detail: dict,
                  evidence: list[dict], *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    dropped = 0
    niches = list(db.scalars(select(Niche.name).join(CreatorNiche, CreatorNiche.niche_id == Niche.id)
                             .where(CreatorNiche.creator_profile_id == profile.id).order_by(Niche.name)))

    title = clean(event.name, 200) or f"{brand.name} announcement"
    if looks_like_injection(title):
        title, dropped = f"{brand.name} announcement", dropped + 1
    description = clean(event.description, 400) or None
    if looks_like_injection(description):
        description, dropped = None, dropped + 1
    brand_description = clean(brand_detail.get("description"), 300) or None
    if looks_like_injection(brand_description):
        brand_description, dropped = None, dropped + 1

    ev_out = []
    for e in evidence:
        text = [e.get("title"), e.get("summary"), e.get("verified_excerpt")]
        if looks_like_injection(*text):
            dropped += 1
            continue
        ev_out.append({"source": clean(e.get("source"), 80) or None, "title": clean(e.get("title"), 160) or None,
                       "published_at": (e.get("published_at") or "")[:10] or None,
                       "summary": clean(e.get("verified_excerpt") or e.get("summary"), 300) or None,
                       "url": e.get("url")})
        if len(ev_out) == MAX_EVIDENCE:
            break

    reasons = [clean(r.get("text"), 220) for r in (lead.score_breakdown.get("explanations") or [])
               if isinstance(r, dict) and r.get("kind") != "caveat" and r.get("text")][:2]
    department = _contact_department(db, brand.id, now)
    creator_description = clean(profile.content_description, 300) or None

    ctx = {
        "creator": {"name": clean(profile.display_name, 100),
                    "categories": [CATEGORY_LABELS.get(c, c) for c in profile.categories],
                    "niches": niches[:6], "keywords": [clean(k, 40) for k in (profile.keywords or [])][:8],
                    "content_description": creator_description, "audience_size": profile.audience_size,
                    "audience_note": "self-reported Instagram follower count; not verified"},
        "brand": {"name": clean(brand.name, 100), "description": brand_description,
                  "industries": [i["label"] for i in brand_detail.get("industries", [])][:4]},
        "event": {"title": title, "description": description, "signal_type": event.signal_type,
                  "event_date": event.event_date.date().isoformat() if event.event_date else None,
                  "sponsorship_confirmed": bool(event.creator_collaboration_confirmed)},
        "evidence": ev_out,
        "alignment": reasons,
        "contact_department": department,
    }
    ctx["missing"] = [k for k, absent in (
        ("evidence", not ev_out), ("event_description", description is None),
        ("brand_description", brand_description is None), ("creator_description", creator_description is None),
        ("contact_department", department is None), ("alignment_reason", not reasons)) if absent]
    ctx["dropped_untrusted_items"] = dropped
    return ctx


def prompt_view(ctx: dict) -> dict:
    """What the model sees: untrusted external text under `untrusted_*` keys; evidence URLs are not needed."""
    ev = [{"untrusted_source": e["source"], "untrusted_title": e["title"], "published_at": e["published_at"],
           "untrusted_summary": e["summary"]} for e in ctx["evidence"]]
    return {
        "creator": ctx["creator"],
        "brand": {"name": ctx["brand"]["name"], "untrusted_description": ctx["brand"]["description"],
                  "industries": ctx["brand"]["industries"]},
        "event": {"untrusted_title": ctx["event"]["title"], "untrusted_description": ctx["event"]["description"],
                  "signal_type": ctx["event"]["signal_type"], "event_date": ctx["event"]["event_date"],
                  "sponsorship_confirmed_by_reviewer": ctx["event"]["sponsorship_confirmed"]},
        "untrusted_evidence": ev, "alignment_reasons": ctx["alignment"],
        "address_to": ctx["contact_department"]["label"] if ctx["contact_department"] else None,
        "facts_not_available": ctx["missing"],
    }


def grounding(ctx: dict) -> dict:
    """Persisted with the draft so the creator can see what it was based on (no contact data, no emails)."""
    return {"event_title": ctx["event"]["title"], "sponsorship_confirmed": ctx["event"]["sponsorship_confirmed"],
            "evidence": [{"source": e["source"], "title": e["title"], "url": e["url"],
                          "published_at": e["published_at"]} for e in ctx["evidence"]],
            "contact_department": ctx["contact_department"], "missing": ctx["missing"],
            "dropped_untrusted_items": ctx["dropped_untrusted_items"]}
