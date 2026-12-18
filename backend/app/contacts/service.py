"""Brand contact validation, normalization, writes and deterministic suitability ranking.

Normalization is conservative: email -> trimmed, lowercased (whole address; used for duplicate detection only,
the value as entered is displayed); URL -> registry normalize_url (http/https, public host, no credentials) and an
identity form (host without www, no trailing slash, query kept); Instagram -> instagram.com/<handle>; LinkedIn ->
company/school/showcase/in pages only. Nothing is guessed: no address patterns, no name-based emails."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contacts.config import (
    CONTACT_TYPES,
    DEFAULT_POLICY,
    DEPARTMENTS,
    PERSONAL_EMAIL_DOMAINS,
    SOURCE_KINDS,
    TIER_LABELS,
    URL_TYPES,
    VERIFICATION_STATUSES,
    SuitabilityPolicy,
)
from app.models import Brand, BrandContact
from app.normalization import normalize_url, source_identity_url

_INSTAGRAM_HANDLE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_LINKEDIN_PREFIXES = ("company", "school", "showcase", "in")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class ContactValidationError(ValueError):
    pass


class DuplicateContact(Exception):
    def __init__(self, existing_id: uuid.UUID | None) -> None:
        super().__init__("this contact channel is already registered for the brand")
        self.existing_id = existing_id


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def normalize_contact(contact_type: str, value: str) -> tuple[str, str]:
    """-> (display value, normalized value). Raises ContactValidationError."""
    if contact_type not in CONTACT_TYPES:
        raise ContactValidationError(f"contact_type must be one of: {', '.join(CONTACT_TYPES)}")
    value = (value or "").strip()
    if not value or _CONTROL.search(value):
        raise ContactValidationError("contact_value must be non-empty and contain no control characters")
    if contact_type == "email":
        if value.lower().startswith("mailto:"):
            value = value[7:]
        try:
            info = validate_email(value, check_deliverability=False)  # syntax only: no DNS, no SMTP probing
        except EmailNotValidError as exc:
            raise ContactValidationError(f"invalid email address: {exc}") from exc
        domain = info.domain.lower()
        if domain in PERSONAL_EMAIL_DOMAINS:
            raise ContactValidationError("personal webmail addresses are not stored as brand contacts")
        return info.normalized, info.normalized.lower()
    try:
        url = normalize_url(value)
    except ValueError as exc:
        raise ContactValidationError(f"invalid URL: {exc}") from exc
    host = _host(url)
    path = [p for p in urlsplit(url).path.split("/") if p]
    if contact_type == "instagram":
        if host not in ("instagram.com", "m.instagram.com") or len(path) != 1 or not _INSTAGRAM_HANDLE.match(path[0]):
            raise ContactValidationError("an Instagram contact must be https://www.instagram.com/<handle>")
        return f"https://www.instagram.com/{path[0]}/", f"instagram.com/{path[0].lower()}"
    if contact_type == "linkedin":
        if not (host == "linkedin.com" or host.endswith(".linkedin.com")) or len(path) < 2 \
                or path[0] not in _LINKEDIN_PREFIXES:
            raise ContactValidationError("a LinkedIn contact must be a linkedin.com/company/… (or school, showcase, "
                                         "in) page")
        return f"https://www.linkedin.com/{path[0]}/{path[1]}/", f"linkedin.com/{path[0]}/{path[1].lower()}"
    if host in ("instagram.com", "linkedin.com") or host.endswith(".linkedin.com"):
        raise ContactValidationError(f"use contact_type {'instagram' if 'instagram' in host else 'linkedin'}")
    return url, source_identity_url(url)


def _clean(value: str | None, max_len: int, field: str) -> str | None:
    if value is None:
        return None
    value = " ".join(value.split())
    if not value:
        return None
    if len(value) > max_len or _CONTROL.search(value):
        raise ContactValidationError(f"{field} must be at most {max_len} characters")
    return value


@dataclass
class ContactInput:
    contact_type: str
    contact_value: str
    department: str = "unknown"
    contact_name: str | None = None
    job_title: str | None = None
    description: str | None = None
    source_url: str | None = None
    source_kind: str | None = None
    verification_status: str = "unverified"
    last_verified_at: datetime | None = None
    is_active: bool = True
    admin_notes: str | None = None


def _validate_fields(c: BrandContact, now: datetime) -> None:
    if c.department not in DEPARTMENTS:
        raise ContactValidationError(f"department must be one of: {', '.join(DEPARTMENTS)}")
    if c.source_kind is not None and c.source_kind not in SOURCE_KINDS:
        raise ContactValidationError(f"source_kind must be one of: {', '.join(SOURCE_KINDS)}")
    if c.verification_status not in VERIFICATION_STATUSES:
        raise ContactValidationError(f"verification_status must be one of: {', '.join(VERIFICATION_STATUSES)}")
    if c.source_url is not None:
        try:
            c.source_url = normalize_url(c.source_url)
        except ValueError as exc:
            raise ContactValidationError(f"invalid source_url: {exc}") from exc
    if c.verification_status == "source_verified":
        if not c.source_url:
            raise ContactValidationError("a source_verified contact needs the public source_url where it was observed")
        if c.last_verified_at is None:
            c.last_verified_at = now
    if c.last_verified_at is not None and c.last_verified_at > now + timedelta(minutes=5):
        raise ContactValidationError("last_verified_at cannot be in the future")
    if (c.contact_name or c.job_title) and not c.source_url:
        raise ContactValidationError("a named person or role needs the public source_url documenting it")


def create_contact(s: Session, brand_id: uuid.UUID, data: ContactInput, *, discovery_method: str = "manual",
                   now: datetime | None = None) -> BrandContact:
    """Validate and insert (not committed). Raises ContactValidationError, DuplicateContact, LookupError."""
    now = now or datetime.now(UTC)
    if s.get(Brand, brand_id) is None:
        raise LookupError("brand not found")
    display, normalized = normalize_contact(data.contact_type, data.contact_value)
    contact = BrandContact(
        brand_id=brand_id, contact_type=data.contact_type, contact_value=display, normalized_value=normalized,
        department=data.department, contact_name=_clean(data.contact_name, 200, "contact_name"),
        job_title=_clean(data.job_title, 200, "job_title"), description=_clean(data.description, 1000, "description"),
        source_url=data.source_url, source_kind=data.source_kind, discovery_method=discovery_method,
        verification_status=data.verification_status, last_verified_at=data.last_verified_at,
        is_active=data.is_active, admin_notes=_clean(data.admin_notes, 2000, "admin_notes"))
    _validate_fields(contact, now)
    existing = s.scalar(select(BrandContact.id).where(BrandContact.brand_id == brand_id,
                                                      BrandContact.contact_type == data.contact_type,
                                                      BrandContact.normalized_value == normalized))
    if existing:
        raise DuplicateContact(existing)
    s.add(contact)
    try:
        with s.begin_nested():
            s.flush()
    except IntegrityError as exc:  # concurrent insert: the unique constraint is the backstop
        raise DuplicateContact(None) from exc
    return contact


UPDATABLE = ("contact_value", "department", "contact_name", "job_title", "description", "source_url", "source_kind",
             "verification_status", "last_verified_at", "is_active", "admin_notes")


def update_contact(s: Session, contact: BrandContact, changes: dict, now: datetime | None = None) -> BrandContact:
    """Partial update (not committed). Verification history is preserved: marking a contact stale or invalid keeps
    last_verified_at; recording a new verification sets it (default: now)."""
    now = now or datetime.now(UTC)
    unknown = set(changes) - set(UPDATABLE)
    if unknown:
        raise ContactValidationError(f"unknown fields: {', '.join(sorted(unknown))}")
    if "contact_value" in changes:
        display, normalized = normalize_contact(contact.contact_type, changes.pop("contact_value"))
        clash = s.scalar(select(BrandContact.id).where(
            BrandContact.brand_id == contact.brand_id, BrandContact.contact_type == contact.contact_type,
            BrandContact.normalized_value == normalized, BrandContact.id != contact.id))
        if clash:
            raise DuplicateContact(clash)
        contact.contact_value, contact.normalized_value = display, normalized
    for key, limit in (("contact_name", 200), ("job_title", 200), ("description", 1000), ("admin_notes", 2000)):
        if key in changes:
            changes[key] = _clean(changes[key], limit, key)
    if changes.get("verification_status") == "source_verified" and "last_verified_at" not in changes:
        changes["last_verified_at"] = now  # recording a fresh observation
    for key, value in changes.items():
        setattr(contact, key, value)
    _validate_fields(contact, now)
    return contact


# ------------------------------------------------------------------------------------------- ranking
def effective_status(contact: BrandContact, now: datetime, policy: SuitabilityPolicy = DEFAULT_POLICY) -> str:
    """source_verified older than the freshness window is treated as stale (stored status is unchanged)."""
    if (contact.verification_status == "source_verified" and contact.last_verified_at is not None
            and contact.last_verified_at < now - timedelta(days=policy.freshness_days)):
        return "stale"
    return contact.verification_status


def tier(contact: BrandContact, policy: SuitabilityPolicy = DEFAULT_POLICY) -> int:
    t = policy.department_tiers.get(contact.department, 9)
    if contact.contact_type in policy.collaboration_types and t > policy.collaboration_tier:
        t = policy.collaboration_tier
    return t


def is_creator_visible(contact: BrandContact) -> bool:
    return contact.is_active and contact.verification_status != "invalid"


@dataclass
class RankedContact:
    contact: BrandContact
    rank: int
    tier: int
    label: str
    explanation: str
    effective_status: str
    needs_reverification: bool


def rank_contacts(contacts: list[BrandContact], now: datetime | None = None,
                  policy: SuitabilityPolicy = DEFAULT_POLICY) -> list[RankedContact]:
    """Deterministic order: suitability tier, then verification (verified > unverified > stale), then most recently
    verified, then id. Inactive and invalid contacts are excluded. Not a probability of a reply."""
    now = now or datetime.now(UTC)
    visible = [c for c in contacts if is_creator_visible(c)]
    keyed = []
    for c in visible:
        status = effective_status(c, now, policy)
        keyed.append(((tier(c, policy), policy.verification_order.get(status, 5),
                       -(c.last_verified_at.timestamp() if c.last_verified_at else 0), str(c.id)), c, status))
    keyed.sort(key=lambda k: k[0])
    better_exists = any(k[0][0] <= 6 for k in keyed)
    out = []
    for i, (key, c, status) in enumerate(keyed, start=1):
        label, text = TIER_LABELS[key[0]]
        if key[0] >= 7 and not better_exists:
            text += " No more specific public contact has been recorded for this brand."
        if status == "stale":
            text += " Last verified more than 90 days ago: check the source before using it."
        elif status == "unverified":
            text += " Not verified at a public source."
        out.append(RankedContact(c, i, key[0], label, text, status, status == "stale"))
    return out
