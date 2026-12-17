"""Brand registry API: admin writes, creator reads, taxonomy, aliases, duplicates, pagination."""

import uuid

import pytest

from app.config import Settings, get_settings
from tests.conftest import admin_headers, register_and_login

BRAND = {
    "name": "Acme Glow",
    "description": "Skincare brand.",
    "website": "https://www.AcmeGlow.example.com/",
    "country_code": "in",
    "industries": ["beauty_personal_care"],
    "business_models": ["d2c", "b2c"],
    "aliases": ["Acme Glow Labs"],
}


def create_brand(client, **overrides):
    return client.post("/brands", json={**BRAND, **overrides}, headers=admin_headers())


@pytest.fixture
def creator(make_client):
    c = make_client()
    register_and_login(c, "creator@example.com")
    return c


# --- admin protection -------------------------------------------------------------------------


def test_create_brand_requires_admin_key(client, creator):
    assert client.post("/brands", json=BRAND).status_code == 401
    assert client.post("/brands", json=BRAND, headers=admin_headers("wrong-" + "x" * 40)).status_code == 401
    assert client.post("/brands", json=BRAND, headers=admin_headers("")).status_code == 401
    # A logged-in creator (with valid CSRF) is still not an admin.
    resp = creator.post("/brands", json=BRAND, headers={"X-CSRF-Token": creator.cookies.get("si_csrf")})
    assert resp.status_code == 401
    assert creator.patch(f"/brands/{uuid.uuid4()}", json={"is_active": False}).status_code == 401


def test_non_ascii_admin_key_is_rejected_not_500(client):
    resp = client.post("/brands", json=BRAND, headers={"X-Admin-API-Key": "ключ-admin".encode()})
    assert resp.status_code == 401


def test_admin_api_disabled_when_key_not_configured(client):
    from app.main import app

    def no_key() -> Settings:
        return get_settings().model_copy(update={"admin_api_key": None})

    app.dependency_overrides[get_settings] = no_key
    try:
        assert client.post("/brands", json=BRAND, headers=admin_headers()).status_code == 503
    finally:
        app.dependency_overrides.pop(get_settings)


def test_admin_key_never_echoed(client):
    resp = client.post("/brands", json=BRAND, headers=admin_headers("bad-" + "k" * 40))
    assert "kkkk" not in resp.text


# --- create / read ---------------------------------------------------------------------------------


def test_create_brand_normalizes_and_classifies(client):
    resp = create_brand(client)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["normalized_name"] == "acme glow"
    assert body["website"] == "https://www.acmeglow.example.com/"
    assert body["canonical_domain"] == "acmeglow.example.com"
    assert body["country_code"] == "IN"
    assert body["discovery_method"] == "manual"
    assert body["is_active"] is True
    assert [t["key"] for t in body["industries"]] == ["beauty_personal_care"]
    assert {t["key"] for t in body["business_models"]} == {"d2c", "b2c"}
    assert body["aliases"] == ["Acme Glow Labs"]
    assert body["possible_duplicates"] == []
    assert "user_id" not in body


def test_creator_can_read_brands_and_taxonomy(client, creator):
    brand_id = create_brand(client).json()["id"]
    resp = creator.get(f"/brands/{brand_id}")
    assert resp.status_code == 200
    assert resp.json()["name"] == "Acme Glow"
    tax = creator.get("/brand-taxonomy").json()
    assert len(tax["industries"]) == 14 and len(tax["business_models"]) == 7
    assert {"key": "d2c", "label": "D2C (direct-to-consumer)"} in tax["business_models"]
    # Kept separate from creator content categories.
    assert "industries" not in creator.get("/taxonomy/categories").text


def test_unauthenticated_reads_rejected(client):
    assert client.get("/brands").status_code == 401
    assert client.get("/brand-taxonomy").status_code == 401
    assert client.get(f"/brands/{uuid.uuid4()}").status_code == 401


def test_get_brand_not_found_and_bad_id(creator):
    assert creator.get(f"/brands/{uuid.uuid4()}").status_code == 404
    assert creator.get("/brands/not-a-uuid").status_code == 422


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"industries": ["space_tourism"]}, "industries"),
        ({"business_models": ["beauty_personal_care"]}, "business_models"),  # wrong classification type
        ({"industries": ["d2c"]}, "industries"),
        ({"industries": ["beauty_personal_care", "beauty_personal_care"]}, "industries"),
        ({"website": "javascript:alert(1)"}, "website"),
        ({"website": "http://192.168.1.1/"}, "website"),
        ({"logo_url": "ftp://x.com/logo.png"}, "logo_url"),
        ({"country_code": "XX"}, "country_code"),
        ({"name": "   "}, "name"),
        ({"name": "!!!"}, "name"),
        ({"name": "x" * 201}, "name"),
        ({"aliases": ["Glow", "glow!"]}, "aliases"),
        ({"aliases": ["ACME GLOW"]}, "aliases"),  # alias equal to the name
        ({"discovery_method": "seed"}, "discovery_method"),  # not client-settable
        ({"user_id": str(uuid.uuid4())}, "user_id"),
    ],
)
def test_create_brand_validation(client, overrides, field):
    resp = create_brand(client, **overrides)
    assert resp.status_code == 422, resp.text
    assert any(field in [str(p) for p in err["loc"]] for err in resp.json()["detail"]), resp.json()


# --- duplicates -----------------------------------------------------------------------------------------


def test_exact_identity_duplicate_rejected(client):
    assert create_brand(client).status_code == 201
    resp = create_brand(client, name="  ACME-glow ", website="http://acmeglow.example.com", aliases=[])
    assert resp.status_code == 409
    assert "existing id" in resp.json()["detail"]


def test_same_name_without_website_is_one_identity(client):
    assert create_brand(client, website=None).status_code == 201
    assert create_brand(client, website=None, name="acme glow").status_code == 409


def test_looser_matches_allowed_but_reported(client):
    first = create_brand(client).json()
    # Same name, different domain: allowed (could be a different company), flagged.
    other = create_brand(client, website="https://acme-glow.example.org/", aliases=[])
    assert other.status_code == 201
    dupes = other.json()["possible_duplicates"]
    assert dupes == [{"id": first["id"], "name": "Acme Glow", "canonical_domain": "acmeglow.example.com",
                      "reason": "same_name_different_domain"}]
    # Same domain, different name (e.g. a sub-brand on the parent's site): allowed, flagged.
    sub = create_brand(client, name="Acme Kids", aliases=[]).json()
    assert {d["reason"] for d in sub["possible_duplicates"]} == {"same_domain"}
    # Name equal to an existing alias: flagged.
    al = create_brand(client, name="Acme Glow Labs", website=None, aliases=[]).json()
    assert [d["reason"] for d in al["possible_duplicates"]] == ["alias_match"]


def test_same_alias_allowed_on_different_brands_but_not_twice_per_brand(client):
    a = create_brand(client, name="Brand A", website=None, aliases=["Shared"])
    b = create_brand(client, name="Brand B", website=None, aliases=["shared"])
    assert a.status_code == b.status_code == 201
    assert create_brand(client, name="Brand C", website=None, aliases=["Dup", "DUP"]).status_code == 422


# --- update --------------------------------------------------------------------------------------------


def test_patch_brand_updates_and_disables_without_deleting(client, creator):
    brand_id = create_brand(client).json()["id"]
    resp = client.patch(f"/brands/{brand_id}", json={"industries": ["health_wellness"], "aliases": ["AG"],
                                                     "description": None}, headers=admin_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [t["key"] for t in body["industries"]] == ["health_wellness"]
    assert {t["key"] for t in body["business_models"]} == {"d2c", "b2c"}  # untouched
    assert body["aliases"] == ["AG"]
    assert body["description"] is None

    assert client.patch(f"/brands/{brand_id}", json={"is_active": False}, headers=admin_headers()).status_code == 200
    # Hidden from creators, still present for admins.
    assert creator.get(f"/brands/{brand_id}").status_code == 404
    assert creator.get("/brands").json()["total"] == 0
    assert client.get(f"/brands/{brand_id}", headers=admin_headers()).json()["is_active"] is False
    listing = client.get("/brands", params={"include_inactive": "true"}, headers=admin_headers()).json()
    assert listing["total"] == 1
    assert creator.get("/brands", params={"include_inactive": "true"}).status_code == 403


def test_patch_brand_rename_into_existing_identity_conflicts(client):
    create_brand(client)
    other = create_brand(client, name="Other", aliases=[]).json()
    resp = client.patch(f"/brands/{other['id']}", json={"name": "ACME glow"}, headers=admin_headers())
    assert resp.status_code == 409


def test_patch_brand_rejects_null_for_required_and_unknown_fields(client):
    brand_id = create_brand(client).json()["id"]
    for body in ({"name": None}, {"industries": None}, {"normalized_name": "x"}, {"canonical_domain": "x.com"}):
        assert client.patch(f"/brands/{brand_id}", json=body, headers=admin_headers()).status_code == 422
    assert client.patch(f"/brands/{uuid.uuid4()}", json={"is_active": False}, headers=admin_headers()).status_code == 404


def test_patch_brand_website_recomputes_domain(client):
    brand_id = create_brand(client).json()["id"]
    body = client.patch(f"/brands/{brand_id}", json={"website": "https://www.new.example.net/x"},
                        headers=admin_headers()).json()
    assert body["canonical_domain"] == "new.example.net"
    body = client.patch(f"/brands/{brand_id}", json={"website": None}, headers=admin_headers()).json()
    assert body["website"] is None and body["canonical_domain"] is None


# --- list, search, filters, pagination ----------------------------------------------------------------


@pytest.fixture
def catalog(client):
    specs = [
        ("Alpha Beauty", ["beauty_personal_care"], ["d2c"], ["AB Cosmetics"]),
        ("Beta Audio", ["consumer_electronics"], ["d2c", "ecommerce"], []),
        ("Gamma Wear", ["fashion_apparel"], ["retail"], []),
        ("Delta Glow", ["beauty_personal_care"], ["retail", "b2c"], []),
        ("Epsilon 50% Off", ["other"], ["marketplace"], []),
    ]
    for name, ind, bm, aliases in specs:
        assert create_brand(client, name=name, website=None, industries=ind, business_models=bm,
                            aliases=aliases).status_code == 201


def names(resp):
    assert resp.status_code == 200, resp.text
    return [b["name"] for b in resp.json()["items"]]


def test_list_pagination(creator, catalog):
    first = creator.get("/brands", params={"page_size": 2}).json()
    assert first["total"] == 5 and first["page"] == 1 and first["page_size"] == 2
    assert [b["name"] for b in first["items"]] == ["Alpha Beauty", "Beta Audio"]
    third = creator.get("/brands", params={"page_size": 2, "page": 3}).json()
    assert [b["name"] for b in third["items"]] == ["Gamma Wear"]
    assert creator.get("/brands", params={"page": 99}).json()["items"] == []
    for bad in ({"page_size": 0}, {"page_size": 101}, {"page": 0}, {"page": "x"}):
        assert creator.get("/brands", params=bad).status_code == 422


def test_list_search_and_filters(creator, catalog):
    assert names(creator.get("/brands", params={"q": "GLOW"})) == ["Delta Glow"]
    assert names(creator.get("/brands", params={"q": "cosmetics"})) == ["Alpha Beauty"]  # alias match
    assert names(creator.get("/brands", params={"q": "50%"})) == ["Epsilon 50% Off"]
    assert names(creator.get("/brands", params={"q": "%"})) == names(creator.get("/brands"))  # no wildcard injection
    assert names(creator.get("/brands", params={"q": "_"})) == names(creator.get("/brands"))
    assert names(creator.get("/brands", params={"industry": "beauty_personal_care"})) == ["Alpha Beauty", "Delta Glow"]
    assert names(creator.get("/brands", params={"business_model": "retail"})) == ["Delta Glow", "Gamma Wear"]
    assert names(creator.get("/brands", params={"industry": "beauty_personal_care", "business_model": "d2c"})) == [
        "Alpha Beauty"]
    assert names(creator.get("/brands", params={"q": "zzz"})) == []
    assert creator.get("/brands", params={"industry": "d2c"}).status_code == 422
    assert creator.get("/brands", params={"business_model": "nope"}).status_code == 422
    assert creator.get("/brands", params={"q": "x" * 101}).status_code == 422


def test_creators_share_the_same_registry_view(make_client, catalog):
    """Shared platform data: every creator sees the same brands (no tenant scoping)."""
    a, b = make_client(), make_client()
    register_and_login(a, "a@example.com")
    register_and_login(b, "b@example.com")
    assert names(a.get("/brands")) == names(b.get("/brands"))
