"""The registry seed script is idempotent and never overwrites manual records."""

from sqlalchemy import func, select

from app.db import get_sessionmaker
from app.models import Brand, BrandAlias, Source
from app.seed import run_seed
from app.seed_data import SEED_BRANDS, SEED_SOURCES
from tests.conftest import admin_headers


def counts(db):
    return (db.scalar(select(func.count()).select_from(Brand)), db.scalar(select(func.count()).select_from(Source)),
            db.scalar(select(func.count()).select_from(BrandAlias)))


def test_seed_is_idempotent():
    with get_sessionmaker()() as db:
        first = run_seed(db)
        after_first = counts(db)
        second = run_seed(db)
        after_second = counts(db)
    assert first.brands["created"] == len(SEED_BRANDS) and first.sources["created"] == len(SEED_SOURCES)
    assert second.brands["unchanged"] == len(SEED_BRANDS) and second.sources["unchanged"] == len(SEED_SOURCES)
    assert second.brands["created"] == second.sources["created"] == 0
    assert after_first == after_second == (3, len(SEED_SOURCES), 2)


def test_seed_records_are_marked_and_classified(client):
    with get_sessionmaker()() as db:
        run_seed(db)
        brands = {b.name: b for b in db.scalars(select(Brand))}
        sources = {s.name: s for s in db.scalars(select(Source))}
        assert set(brands) == {"Mamaearth", "boAt", "Zivame"}
        assert all(b.discovery_method == "seed" for b in brands.values())
        assert all(s.origin == "seed" for s in sources.values())
        assert brands["boAt"].canonical_domain == "boat-lifestyle.com"
        assert {t.key for t in brands["Mamaearth"].terms} == {"beauty_personal_care", "d2c", "b2c"}
        assert {s.source_type for s in sources.values()} == {"rss", "sitemap"}
        # Phase 15C: the retired RSS / homepage entry became the publisher's robots.txt-declared news sitemap
        assert sources["Financial Express"].source_type == "sitemap"
        assert sources["Financial Express"].source_url == "https://www.financialexpress.com/news-sitemap.xml"
        assert sources["Financial Express"].crawl_config["fetch_full_text"] is True
    listing = client.get("/brands", params={"q": "boat"}, headers=admin_headers()).json()
    assert [b["name"] for b in listing["items"]] == ["boAt"]


def test_seed_preserves_admin_disable_and_restores_edits(client):
    with get_sessionmaker()() as db:
        run_seed(db)
        zivame = db.scalars(select(Brand).where(Brand.name == "Zivame")).one()
        zivame_id = zivame.id
    client.patch(f"/brands/{zivame_id}", json={"is_active": False, "description": "edited"}, headers=admin_headers())
    with get_sessionmaker()() as db:
        report = run_seed(db)
        zivame = db.get(Brand, zivame_id)
        assert zivame.is_active is False  # admin decision preserved
        assert zivame.description != "edited"  # seed content restored
    assert report.brands["updated"] == 1


def test_seed_never_modifies_manual_records(client):
    resp = client.post("/sources", headers=admin_headers(), json={
        "name": "My manual Social Samosa", "homepage_url": "https://www.socialsamosa.com/",
        "source_type": "rss", "source_url": "https://socialsamosa.com/rss", "priority": 5})
    assert resp.status_code == 201
    with get_sessionmaker()() as db:
        report = run_seed(db)
        manual = db.get(Source, resp.json()["id"])
        assert manual.origin == "manual" and manual.priority == 5 and manual.name == "My manual Social Samosa"
    assert report.sources["skipped_manual"] == 1 and report.sources["created"] == len(SEED_SOURCES) - 1
