"""Brand contact registry: normalization, validation, provenance, staleness, ranking, admin API, creator API.
All contacts here are SYNTHETIC (fixtures.example.com / invented brands) and live only in the _test database."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.contacts.config import CONTACT_TYPES, DEPARTMENTS, TIER_LABELS
from app.contacts.service import (
    ContactInput,
    ContactValidationError,
    DuplicateContact,
    create_contact,
    effective_status,
    normalize_contact,
    rank_contacts,
    update_contact,
)
from app.db import get_sessionmaker
from app.models import BrandContact
from tests.conftest import admin_headers, csrf_headers, register_and_login
from tests.test_leads_api import onboard, world_with_api_creators

NOW = datetime(2026, 12, 18, 12, tzinfo=UTC)
SRC = "https://fixtures.example.com/contact"


def _brand() -> uuid.UUID:
    from tests.matching_helpers import add_registry_brand
    return add_registry_brand("SYNTHETIC Contact Brand", description=None, industries=["beauty_personal_care"])


# ------------------------------------------------------------------ normalization / validation
@pytest.mark.parametrize("ctype,value,expected", [
    ("email", " Collabs@Brand.Example.com ", "collabs@brand.example.com"),
    ("email", "mailto:pr@brand.example.com", "pr@brand.example.com"),
    ("instagram", "https://instagram.com/Brand.Example/?hl=en", "instagram.com/brand.example"),
    ("linkedin", "https://in.linkedin.com/company/Brand-Example/about/", "linkedin.com/company/brand-example"),
    ("contact_form", "https://WWW.brand.example.com/contact/", "brand.example.com/contact"),
    ("partnership_page", "http://brand.example.com/collab?x=1", "brand.example.com/collab?x=1"),
])
def test_normalization(ctype, value, expected):
    assert normalize_contact(ctype, value)[1] == expected


@pytest.mark.parametrize("ctype,value", [
    ("email", "not-an-email"), ("email", "someone@gmail.com"), ("email", "a@b"),
    ("contact_form", "ftp://brand.example.com/x"), ("contact_form", "javascript:alert(1)"),
    ("other_url", "http://localhost/contact"), ("other_url", "http://10.0.0.1/x"),
    ("other_url", "https://user:pw@brand.example.com/"), ("instagram", "https://brand.example.com/ig"),
    ("instagram", "https://instagram.com/a/b"), ("linkedin", "https://linkedin.com/feed/"),
    ("other_url", "https://www.instagram.com/brand/"), ("fax", "123"), ("email", "a b@brand.example.com"),
])
def test_invalid_values_rejected(ctype, value):
    with pytest.raises(ContactValidationError):
        normalize_contact(ctype, value)


def test_create_and_duplicates_scoped_per_brand(make_client):
    b1, b2 = _brand(), None
    from tests.matching_helpers import add_registry_brand
    b2 = add_registry_brand("SYNTHETIC Other Brand", description=None, industries=[])
    with get_sessionmaker()() as s:
        create_contact(s, b1, ContactInput("email", "team@shared.example.com", "marketing"))
        with pytest.raises(DuplicateContact):
            create_contact(s, b1, ContactInput("email", "TEAM@shared.example.com"))
        # same value under another brand (agency, parent company) is allowed: not globally unique
        create_contact(s, b2, ContactInput("email", "team@shared.example.com"))
        s.commit()
        assert s.scalar(select(text("count(*)")).select_from(BrandContact)) == 2


def test_db_unique_constraint_is_backstop():
    b = _brand()
    with get_sessionmaker()() as s:
        for _ in range(2):
            s.add(BrandContact(brand_id=b, contact_type="email", contact_value="x@brand.example.com",
                               normalized_value="x@brand.example.com"))
        with pytest.raises(IntegrityError):
            s.flush()


def test_provenance_rules():
    b = _brand()
    with get_sessionmaker()() as s:
        with pytest.raises(ContactValidationError, match="source_url"):
            create_contact(s, b, ContactInput("email", "a@brand.example.com", verification_status="source_verified"))
        with pytest.raises(ContactValidationError, match="source_url"):  # named person needs public evidence
            create_contact(s, b, ContactInput("email", "b@brand.example.com", contact_name="Jane Example"))
        with pytest.raises(ContactValidationError, match="future"):
            create_contact(s, b, ContactInput("email", "c@brand.example.com", source_url=SRC,
                                              verification_status="source_verified",
                                              last_verified_at=datetime.now(UTC) + timedelta(days=2)))
        c = create_contact(s, b, ContactInput("email", "d@brand.example.com", source_url=SRC,
                                              verification_status="source_verified"))
        assert c.last_verified_at is not None  # defaults to now
    with get_sessionmaker()() as s, pytest.raises(IntegrityError):  # DB CHECK mirrors the rule
        s.add(BrandContact(brand_id=b, contact_type="email", contact_value="e@brand.example.com",
                           normalized_value="e@brand.example.com", verification_status="source_verified"))
        s.flush()


def test_staleness_is_computed_not_deleted():
    b = _brand()
    with get_sessionmaker()() as s:
        c = create_contact(s, b, ContactInput("email", "old@brand.example.com", source_url=SRC,
                                              verification_status="source_verified",
                                              last_verified_at=NOW - timedelta(days=91)), now=NOW)
        assert effective_status(c, NOW) == "stale"
        assert effective_status(c, NOW - timedelta(days=2)) == "source_verified"
        ranked = rank_contacts([c], NOW)
        assert ranked[0].needs_reverification and "90 days" in ranked[0].explanation
        assert c.verification_status == "source_verified" and c.is_active  # stored data untouched


def _mk(s, b, ctype, value, dept, status="source_verified", days=1, active=True):
    return create_contact(s, b, ContactInput(ctype, value, dept, source_url=SRC, verification_status=status,
                                             last_verified_at=NOW - timedelta(days=days) if status != "unverified"
                                             else None, is_active=active), now=NOW)


def test_ranking_order_and_exclusions():
    b = _brand()
    with get_sessionmaker()() as s:
        cs = [
            _mk(s, b, "email", "help@brand.example.com", "customer_support"),
            _mk(s, b, "email", "hello@brand.example.com", "general_inquiries"),
            _mk(s, b, "email", "bd@brand.example.com", "business_development"),
            _mk(s, b, "email", "pr@brand.example.com", "public_relations"),
            _mk(s, b, "email", "mkt@brand.example.com", "marketing"),
            _mk(s, b, "partnership_page", "https://brand.example.com/collab", "unknown"),
            _mk(s, b, "email", "partners@brand.example.com", "brand_partnerships"),
            _mk(s, b, "email", "creators@brand.example.com", "influencer_partnerships", status="unverified"),
            _mk(s, b, "email", "creators2@brand.example.com", "influencer_partnerships"),
            _mk(s, b, "email", "gone@brand.example.com", "influencer_partnerships", active=False),
            _mk(s, b, "email", "wrong@brand.example.com", "influencer_partnerships", status="invalid"),
            _mk(s, b, "other_url", "https://brand.example.com/misc", "unknown"),
        ]
        ranked = rank_contacts(cs, NOW)
        values = [r.contact.contact_value for r in ranked]
        assert values == ["creators2@brand.example.com", "creators@brand.example.com", "partners@brand.example.com",
                          "https://brand.example.com/collab", "mkt@brand.example.com", "pr@brand.example.com",
                          "bd@brand.example.com", "hello@brand.example.com", "help@brand.example.com",
                          "https://brand.example.com/misc"]
        assert "gone@brand.example.com" not in values and "wrong@brand.example.com" not in values
        assert [r.rank for r in ranked] == list(range(1, 11))
        support = next(r for r in ranked if r.contact.department == "customer_support")
        assert "customer service" in support.explanation and "No more specific" not in support.explanation
        assert rank_contacts(list(reversed(cs)), NOW)[0].contact.id == ranked[0].contact.id  # deterministic
        for r in ranked:
            assert "probab" not in r.explanation.lower() and "%" not in r.explanation


def test_support_only_brand_says_so():
    b = _brand()
    with get_sessionmaker()() as s:
        r = rank_contacts([_mk(s, b, "email", "help@brand.example.com", "customer_support")], NOW)[0]
        assert "No more specific public contact" in r.explanation and r.label.startswith("Not recommended")


def test_vocabularies_match_db_checks():
    from app import models
    assert tuple(CONTACT_TYPES) == models.CONTACT_TYPES and tuple(DEPARTMENTS) == models.CONTACT_DEPARTMENTS
    assert set(TIER_LABELS) == set(range(1, 10))


def test_update_keeps_verification_history():
    b = _brand()
    with get_sessionmaker()() as s:
        c = _mk(s, b, "email", "a@brand.example.com", "marketing", days=10)
        verified = c.last_verified_at
        update_contact(s, c, {"verification_status": "stale"}, now=NOW)
        assert c.last_verified_at == verified
        update_contact(s, c, {"verification_status": "source_verified"}, now=NOW)
        assert c.last_verified_at == NOW
        with pytest.raises(ContactValidationError):
            update_contact(s, c, {"brand_id": uuid.uuid4()})


# ------------------------------------------------------------------ admin API
def test_admin_create_update_deactivate(client):
    b = _brand()
    url = f"/brands/{b}/contacts"
    body = {"contact_type": "email", "contact_value": "Collabs@Brand.Example.com", "department": "influencer_partnerships",
            "source_url": SRC, "source_kind": "official_website", "verification_status": "source_verified",
            "admin_notes": "SYNTHETIC: internal note"}
    assert client.post(url, json=body).status_code == 401
    r = client.post(url, json=body, headers=admin_headers())
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["normalized_value"] == "collabs@brand.example.com" and c["discovery_method"] == "manual"
    assert client.post(url, json=body, headers=admin_headers()).status_code == 409
    assert client.post(url, json=body | {"discovery_method": "seed"}, headers=admin_headers()).status_code == 422
    assert client.post(url, json=body | {"contact_value": "x@gmail.com"}, headers=admin_headers()).status_code == 422
    assert client.post(url, json=body | {"department": "sales"}, headers=admin_headers()).status_code == 422
    assert client.post(f"/brands/{uuid.uuid4()}/contacts", json=body, headers=admin_headers()).status_code == 404
    p = f"{url}/{c['id']}"
    r = client.patch(p, json={"department": "marketing", "verification_status": "invalid"}, headers=admin_headers())
    assert r.status_code == 200 and r.json()["department"] == "marketing"
    assert client.patch(p, json={"is_active": False}, headers=admin_headers()).json()["is_active"] is False
    assert client.patch(p, json={"is_active": None}, headers=admin_headers()).status_code == 422
    assert client.patch(f"/brands/{uuid.uuid4()}/contacts/{c['id']}", json={}, headers=admin_headers()
                        ).status_code == 404
    assert len(client.get(url, headers=admin_headers()).json()["items"]) == 0
    assert len(client.get(url + "?include_inactive=true", headers=admin_headers()).json()["items"]) == 1


def test_admin_write_refused_for_creators(make_client):
    w, a, *_ = world_with_api_creators(make_client)
    b = w["brands"]["glowleaf"]
    r = a.post(f"/brands/{b}/contacts", headers=csrf_headers(a),
               json={"contact_type": "email", "contact_value": "x@brand.example.com"})
    assert r.status_code == 401


# ------------------------------------------------------------------ creator API
def _add(client, brand, **kw):
    body = {"contact_type": "email", "source_url": SRC, "verification_status": "source_verified"} | kw
    r = client.post(f"/brands/{brand}/contacts", json=body, headers=admin_headers())
    assert r.status_code == 201, r.text
    return r.json()


def test_creator_list_ranked_safe_and_scoped(make_client):
    w, a, b, *_ = world_with_api_creators(make_client)
    glow, voltix = w["brands"]["glowleaf"], w["brands"]["voltix"]
    _add(a, glow, contact_value="help@glowleaf.example.com", department="customer_support",
         admin_notes="SYNTHETIC secret note")
    _add(a, glow, contact_value="creators@glowleaf.example.com", department="influencer_partnerships")
    _add(a, glow, contact_value="old@glowleaf.example.com", department="marketing", is_active=False)
    _add(a, glow, contact_type="partnership_page", contact_value="https://glowleaf.example.com/collab",
         department="unknown")
    r = a.get(f"/brands/{glow}/contacts")
    assert r.status_code == 200
    body = r.json()
    items = body["items"]
    assert [i["contact_value"] for i in items] == ["creators@glowleaf.example.com",
                                                   "https://glowleaf.example.com/collab", "help@glowleaf.example.com"]
    flat = str(body)
    for hidden in ("admin_notes", "SYNTHETIC secret", "normalized_value", "discovery_method", "is_active",
                   "creator_id", "crm", "relationship", "stage"):
        assert hidden not in flat
    assert "not a likelihood" in body["note"] or "does not guarantee" in body["note"]
    assert items[0]["suitability"]["rank"] == 1 and items[0]["verification_status"] == "source_verified"
    assert len(a.get(f"/brands/{glow}/contacts?limit=1").json()["items"]) == 1
    assert a.get(f"/brands/{glow}/contacts?limit=21").status_code == 422
    assert a.get(f"/brands/{glow}/contacts?include_inactive=true").status_code == 403
    # anti-harvesting: only brands of the creator's own leads; unknown brands look the same
    assert b.get(f"/brands/{glow}/contacts").status_code == 404
    assert a.get(f"/brands/{uuid.uuid4()}/contacts").status_code == 404
    assert b.get(f"/brands/{voltix}/contacts").json()["items"] == []
    assert make_client().get(f"/brands/{glow}/contacts").status_code == 401


def test_creator_contacts_rate_limited(make_client, monkeypatch):
    w, a, *_ = world_with_api_creators(make_client)
    monkeypatch.setattr(get_settings(), "contacts_rate_limit_max", 2)
    glow = w["brands"]["glowleaf"]
    assert [a.get(f"/brands/{glow}/contacts").status_code for _ in range(3)] == [200, 200, 429]


def test_unonboarded_user_cannot_read_contacts(client):
    b = _brand()
    register_and_login(client, "nobody@example.com")
    assert client.get(f"/brands/{b}/contacts").status_code == 404


def test_seed_contacts_idempotent_real_only():
    from app.seed import run_seed
    from app.seed_data import SEED_BRAND_CONTACTS
    with get_sessionmaker()() as s:
        first = run_seed(s)
        second = run_seed(s)
    total = sum(len(v) for v in SEED_BRAND_CONTACTS.values())
    assert first.contacts["created"] == total and second.contacts["unchanged"] == total
    assert "Zivame" not in SEED_BRAND_CONTACTS  # source could not be verified: nothing stored
    with get_sessionmaker()() as s:
        rows = s.scalars(select(BrandContact)).all()
        assert len(rows) == total
        assert all(r.discovery_method == "seed" and r.source_url and r.verification_status == "source_verified"
                   for r in rows)
        # no guessed role addresses
        assert not any(r.normalized_value.split("@")[0] in ("partnerships", "marketing", "collab", "influencer")
                       for r in rows if r.contact_type == "email")
