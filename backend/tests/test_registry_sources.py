"""Source registry API: admin-only, validation, duplicate identity, filters, disable."""

import uuid

import pytest

from tests.conftest import admin_headers, register_and_login

SOURCE = {
    "name": "Example News",
    "homepage_url": "https://www.news.example.com/",
    "source_type": "rss",
    "source_url": "https://www.news.example.com/feeds/business.xml",
    "language": "en",
    "country_code": "IN",
    "priority": 60,
    "industries": ["finance_fintech"],
}


def create_source(client, **overrides):
    return client.post("/sources", json={**SOURCE, **overrides}, headers=admin_headers())


def test_sources_are_admin_only(client, make_client):
    creator = make_client()
    register_and_login(creator, "creator@example.com")
    source_id = create_source(client).json()["id"]
    for c in (client, creator):
        assert c.get("/sources").status_code == 401
        assert c.get(f"/sources/{source_id}").status_code == 401
        assert c.post("/sources", json=SOURCE).status_code == 401
        assert c.patch(f"/sources/{source_id}", json={"is_active": False}).status_code == 401
    assert creator.get("/sources", headers=admin_headers("nope-" + "x" * 40)).status_code == 401


def test_create_and_get_source(client):
    resp = create_source(client)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["source_url"] == "https://www.news.example.com/feeds/business.xml"
    assert body["normalized_source_url"] == "news.example.com/feeds/business.xml"
    assert body["origin"] == "manual" and body["is_active"] is True
    assert [t["key"] for t in body["industries"]] == ["finance_fintech"]
    got = client.get(f"/sources/{body['id']}", headers=admin_headers())
    assert got.status_code == 200 and got.json()["name"] == "Example News"
    assert client.get(f"/sources/{uuid.uuid4()}", headers=admin_headers()).status_code == 404


def test_source_defaults(client):
    minimal = {k: SOURCE[k] for k in ("name", "homepage_url", "source_type", "source_url")}
    resp = client.post("/sources", json=minimal, headers=admin_headers())
    assert resp.status_code == 201
    body = resp.json()
    assert body["language"] == "en" and body["priority"] == 50 and body["industries"] == []
    assert body["country_code"] is None


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"source_type": "tiktok"}, "source_type"),
        ({"source_url": "not a url"}, "source_url"),
        ({"source_url": "http://localhost:8000/feed"}, "source_url"),
        ({"source_url": "http://169.254.169.254/latest/meta-data"}, "source_url"),
        ({"homepage_url": "file:///etc/passwd"}, "homepage_url"),
        ({"language": "english"}, "language"),
        ({"language": "en-XX"}, "language"),
        ({"priority": 101}, "priority"),
        ({"priority": -1}, "priority"),
        ({"priority": "50"}, "priority"),
        ({"priority": 5.5}, "priority"),
        ({"industries": ["d2c"]}, "industries"),  # business model, not an industry
        ({"origin": "seed"}, "origin"),
        ({"normalized_source_url": "x"}, "normalized_source_url"),
    ],
)
def test_create_source_validation(client, overrides, field):
    resp = create_source(client, **overrides)
    assert resp.status_code == 422, resp.text
    assert any(field in [str(p) for p in err["loc"]] for err in resp.json()["detail"])


def test_duplicate_source_prevented_by_normalized_url_and_type(client):
    assert create_source(client).status_code == 201
    # Same URL modulo scheme, case, www and trailing slash -> duplicate.
    resp = create_source(client, name="Dup", source_url="HTTP://news.example.com/feeds/business.xml/")
    assert resp.status_code == 409
    # Same URL registered under a different source type is a different source.
    assert create_source(client, source_type="sitemap").status_code == 201
    # Different query string is a different feed.
    assert create_source(client, source_url="https://news.example.com/feeds/business.xml?page=2").status_code == 201


def test_patch_source_disable_without_deletion(client):
    source_id = create_source(client).json()["id"]
    resp = client.patch(f"/sources/{source_id}", json={"is_active": False}, headers=admin_headers())
    assert resp.status_code == 200 and resp.json()["is_active"] is False
    assert client.get(f"/sources/{source_id}", headers=admin_headers()).status_code == 200
    active = client.get("/sources", params={"is_active": "true"}, headers=admin_headers()).json()
    inactive = client.get("/sources", params={"is_active": "false"}, headers=admin_headers()).json()
    assert active["total"] == 0 and inactive["total"] == 1
    assert client.get("/sources", headers=admin_headers()).json()["total"] == 1


def test_patch_source_fields_and_conflicts(client):
    a = create_source(client).json()
    b = create_source(client, name="Other", source_url="https://other.example.com/rss").json()
    resp = client.patch(f"/sources/{b['id']}", json={"source_url": "https://news.example.com/feeds/business.xml"},
                        headers=admin_headers())
    assert resp.status_code == 409
    resp = client.patch(f"/sources/{a['id']}", json={"priority": 90, "industries": [], "language": "hi"},
                        headers=admin_headers())
    assert resp.status_code == 200
    assert resp.json()["priority"] == 90 and resp.json()["industries"] == [] and resp.json()["language"] == "hi"
    for bad in ({"priority": 500}, {"source_type": None}, {"name": None}, {"id": str(uuid.uuid4())}):
        assert client.patch(f"/sources/{a['id']}", json=bad, headers=admin_headers()).status_code == 422
    assert client.patch(f"/sources/{uuid.uuid4()}", json={"priority": 1}, headers=admin_headers()).status_code == 404


def test_list_sources_filters_and_pagination(client):
    create_source(client, name="A rss", source_url="https://a.example.com/rss", priority=10)
    create_source(client, name="B site", source_type="news_website", source_url="https://b.example.com/", priority=90,
                  industries=[])
    create_source(client, name="C rss", source_url="https://c.example.com/rss", priority=50)
    resp = client.get("/sources", headers=admin_headers()).json()
    assert [s["name"] for s in resp["items"]] == ["B site", "C rss", "A rss"]  # priority desc
    rss = client.get("/sources", params={"source_type": "rss"}, headers=admin_headers()).json()
    assert rss["total"] == 2
    fin = client.get("/sources", params={"industry": "finance_fintech"}, headers=admin_headers()).json()
    assert fin["total"] == 2
    page = client.get("/sources", params={"page_size": 1, "page": 2}, headers=admin_headers()).json()
    assert [s["name"] for s in page["items"]] == ["C rss"] and page["total"] == 3
    assert client.get("/sources", params={"source_type": "tiktok"}, headers=admin_headers()).status_code == 422
    assert client.get("/sources", params={"page_size": 500}, headers=admin_headers()).status_code == 422
    assert client.get("/sources", params={"industry": "d2c"}, headers=admin_headers()).status_code == 422


def test_registering_a_source_makes_no_outbound_request(client, monkeypatch):
    """Registry only: creating a source must not open any network connection."""
    import socket

    def refuse(*args, **kwargs):
        raise AssertionError("outbound connection attempted")

    real_create = socket.create_connection
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    try:
        # The DB pool connection is already open from earlier requests in this session.
        resp = create_source(client, source_url="https://unreachable.example.invalid/feed")
    finally:
        monkeypatch.setattr(socket, "create_connection", real_create)
    assert resp.status_code == 201
