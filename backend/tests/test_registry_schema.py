"""Migration 0003: tables, constraints, indexes and taxonomy reference data exist."""

from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.db import get_engine


def test_registry_tables_and_indexes_exist():
    insp = inspect(get_engine())
    tables = set(insp.get_table_names())
    assert {"brands", "brand_aliases", "brand_taxonomy_terms", "brand_classifications",
            "sources", "source_industries"} <= tables
    brand_idx = {i["name"] for i in insp.get_indexes("brands")}
    assert {"ix_brands_name", "ix_brands_normalized_name", "ix_brands_canonical_domain", "uq_brands_identity"} <= brand_idx
    # Shared platform data: no tenant ownership column.
    for t in ("brands", "brand_aliases", "sources", "brand_taxonomy_terms"):
        assert "user_id" not in {c["name"] for c in insp.get_columns(t)}
    uniques = {u["name"] for u in insp.get_unique_constraints("sources")}
    assert "uq_sources_type_url" in uniques
    assert "uq_brand_aliases_brand_alias" in {u["name"] for u in insp.get_unique_constraints("brand_aliases")}
    with get_engine().connect() as conn:
        revision = conn.scalar(text("SELECT version_num FROM alembic_version"))
    assert revision >= "0003"  # registry tables arrive in 0003; later migrations keep them


def test_taxonomy_reference_data_seeded_by_migration():
    with get_engine().connect() as conn:
        rows = conn.execute(text(
            "SELECT classification_type, count(*) FROM brand_taxonomy_terms GROUP BY 1 ORDER BY 1")).all()
    assert dict(rows) == {"business_model": 7, "industry": 14}


def test_source_industries_rejects_business_model_terms():
    """DB-level guard: the composite FK + CHECK only allow industry terms on sources."""
    engine = get_engine()
    with engine.connect() as conn:
        trans = conn.begin()
        sid = conn.scalar(text(
            "INSERT INTO sources (id, name, homepage_url, source_type, source_url, normalized_source_url) "
            "VALUES (gen_random_uuid(), 'x', 'https://x.com/', 'rss', 'https://x.com/f', 'x.com/f') RETURNING id"))
        d2c = conn.scalar(text("SELECT id FROM brand_taxonomy_terms WHERE key='d2c'"))
        try:
            conn.execute(text("INSERT INTO source_industries (source_id, term_id, classification_type) "
                              "VALUES (:s, :t, 'business_model')"), {"s": sid, "t": d2c})
            raise AssertionError("expected IntegrityError")
        except IntegrityError:
            pass
        finally:
            trans.rollback()


def test_database_rejects_out_of_range_priority_and_bad_type():
    engine = get_engine()
    for col_sql in ("priority, source_type) VALUES ('x','https://x.com/','https://x.com/f','x.com/f', 101, 'rss')",
                    "priority, source_type) VALUES ('x','https://x.com/','https://x.com/f','x.com/f', 5, 'tiktok')"):
        with engine.connect() as conn:
            trans = conn.begin()
            try:
                conn.execute(text("INSERT INTO sources (id, name, homepage_url, source_url, normalized_source_url, "
                                  + col_sql.replace("VALUES (", "VALUES (gen_random_uuid(), ")))
                raise AssertionError("expected IntegrityError")
            except IntegrityError:
                pass
            finally:
                trans.rollback()
