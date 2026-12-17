"""Hierarchical niche taxonomy: rules, DB backstops, idempotent seed, curated brand-niche links, API."""

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db import get_sessionmaker
from app.models import BrandNiche, Niche
from app.niches import NicheError, create_niche, path_names, set_brand_niches, update_niche
from app.seed import run_seed
from app.seed_data import SEED_BRAND_NICHES, SEED_NICHES
from tests.conftest import admin_headers, register_and_login
from tests.processing_helpers import add_brand


def _tree(s):
    root = create_niche(s, name="Beauty and Personal Care", slug="beauty-personal-care")
    skin = create_niche(s, name="Skincare", slug="skincare", parent_id=root.id, keywords=["skin care", "Skin Care", " serum "])
    organic = create_niche(s, name="Organic Skincare", slug="organic-skincare", parent_id=skin.id)
    return root, skin, organic


def test_hierarchy_paths_and_keyword_cleaning():
    with get_sessionmaker()() as s:
        root, skin, organic = _tree(s)
        s.commit()
        assert path_names(s, organic) == ["Beauty and Personal Care", "Skincare", "Organic Skincare"]
        assert organic.parent_id == skin.id and root.parent_id is None
        assert skin.keywords == ["skin care", "serum"]  # trimmed, case-insensitive duplicates dropped


@pytest.mark.parametrize("slug", ["Bad Slug", "trailing-", "-lead", "double--hyphen", "UPPER", "x" * 81])
def test_invalid_slugs_are_refused(slug):
    with get_sessionmaker()() as s, pytest.raises(NicheError):
        create_niche(s, name="Name", slug=slug)


def test_duplicate_slug_refused_by_service_and_database():
    with get_sessionmaker()() as s:
        create_niche(s, name="Gaming", slug="gaming")
        s.commit()
        with pytest.raises(NicheError, match="slug already exists"):
            create_niche(s, name="Gaming again", slug="gaming")
        with pytest.raises(IntegrityError):
            s.execute(text("INSERT INTO niches (id, name, slug) VALUES (gen_random_uuid(), 'x', 'gaming')"))
        s.rollback()


def test_self_parent_and_cycles_are_refused_by_service():
    with get_sessionmaker()() as s:
        root, skin, organic = _tree(s)
        s.commit()
        with pytest.raises(NicheError, match="own parent"):
            update_niche(s, skin, {"parent_id": skin.id})
        with pytest.raises(NicheError, match="cycle"):
            update_niche(s, root, {"parent_id": organic.id})
        with pytest.raises(NicheError, match="not found"):
            update_niche(s, root, {"parent_id": uuid.uuid4()})


def test_self_parent_and_cycles_are_refused_by_the_database():
    with get_sessionmaker()() as s:
        root, _, organic = _tree(s)
        s.commit()
        with pytest.raises(IntegrityError):  # CHECK constraint
            s.execute(text("UPDATE niches SET parent_id = id WHERE id = :id"), {"id": root.id})
        s.rollback()
        with pytest.raises(DBAPIError, match="niche hierarchy cycle"):  # trigger, 3-level cycle
            s.execute(text("UPDATE niches SET parent_id = :p WHERE id = :id"), {"p": organic.id, "id": root.id})
        s.rollback()


def test_seed_creates_the_hierarchy_once_and_never_overwrites_edits():
    with get_sessionmaker()() as s:
        first = run_seed(s)
        assert first.niches["created"] == len(SEED_NICHES)
        assert first.brand_niches["created"] == sum(len(v) for v in SEED_BRAND_NICHES.values())
        second = run_seed(s)
        assert second.niches["unchanged"] == len(SEED_NICHES) and second.niches["created"] == 0
        assert second.brand_niches["created"] == 0
        organic = s.scalar(select(Niche).where(Niche.slug == "organic-skincare"))
        assert path_names(s, organic) == ["Beauty and Personal Care", "Skincare", "Organic Skincare"]
        assert path_names(s, s.scalar(select(Niche).where(Niche.slug == "pc-gaming")))[0] == "Technology"
        organic.description = "Edited by an admin"
        s.commit()
        third = run_seed(s)
        assert third.niches["kept_existing"] == 1
        assert s.scalar(select(Niche.description).where(Niche.slug == "organic-skincare")) == "Edited by an admin"
        # seasonal contexts and business models are not niches
        slugs = set(s.scalars(select(Niche.slug)))
        assert not {"diwali", "holi", "d2c"} & slugs


def test_brand_niche_links_are_curated_and_replaceable():
    brand = add_brand("Synthetic Brand")
    with get_sessionmaker()() as s:
        _, skin, organic = _tree(s)
        s.commit()
        set_brand_niches(s, brand, [skin.id, organic.id], "manual")
        s.commit()
        set_brand_niches(s, brand, [organic.id], "manual")
        s.commit()
        links = s.scalars(select(BrandNiche).where(BrandNiche.brand_id == brand)).all()
        assert [(lnk.niche_id, lnk.assignment_method) for lnk in links] == [(organic.id, "manual")]
        with pytest.raises(NicheError, match="unknown or inactive"):
            set_brand_niches(s, brand, [uuid.uuid4()], "manual")
        with pytest.raises(IntegrityError):  # only curated methods
            s.execute(text("INSERT INTO brand_niches (brand_id, niche_id, assignment_method) "
                           "VALUES (:b, :n, 'embedding_similarity')"), {"b": brand, "n": skin.id})
        s.rollback()


def test_niche_api_read_for_creators_write_for_admins(client, make_client):
    creator = make_client()
    register_and_login(creator, "niches@example.com")
    body = {"name": "Gaming", "slug": "gaming", "keywords": ["esports"]}
    assert client.post("/niches", json=body).status_code == 401
    root = client.post("/niches", json=body, headers=admin_headers())
    assert root.status_code == 201
    child = client.post("/niches", json={"name": "Mobile Gaming", "slug": "mobile-gaming",
                                         "parent_id": root.json()["id"]}, headers=admin_headers()).json()
    assert client.post("/niches", json=body, headers=admin_headers()).status_code == 422  # duplicate slug
    assert client.post("/niches", json=body | {"slug": "x", "unknown": 1}, headers=admin_headers()).status_code == 422
    cycle = client.patch(f"/niches/{root.json()['id']}", json={"parent_id": child["id"]}, headers=admin_headers())
    assert cycle.status_code == 422 and "cycle" in cycle.json()["detail"]
    assert {n["slug"] for n in creator.get("/niches").json()["items"]} == {"gaming", "mobile-gaming"}
    assert creator.get("/niches", params={"include_inactive": True}).status_code == 403
    brand = add_brand("Synthetic Gaming Brand")
    assert creator.put(f"/brands/{brand}/niches", json={"niche_ids": [child["id"]]}).status_code == 401
    assert client.put(f"/brands/{brand}/niches", json={"niche_ids": [child["id"]]}, headers=admin_headers()).status_code == 200
    got = creator.get(f"/brands/{brand}/niches").json()["items"]
    assert [(n["slug"], n["assignment_method"]) for n in got] == [("mobile-gaming", "manual")]
