"""Brand and source registry (shared platform data) and brand taxonomy reference data.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17
"""
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)

# Initial brand taxonomy. Reference data is frozen here (migrations must not import app code);
# add or relabel terms in a NEW migration. Never change or reuse a key.
INDUSTRIES = [
    ("beauty_personal_care", "Beauty and Personal Care"),
    ("fashion_apparel", "Fashion and Apparel"),
    ("consumer_electronics", "Consumer Electronics"),
    ("technology_software", "Technology and Software"),
    ("finance_fintech", "Finance and Fintech"),
    ("food_beverage", "Food and Beverage"),
    ("health_wellness", "Health and Wellness"),
    ("fitness_sports", "Fitness and Sports"),
    ("travel_hospitality", "Travel and Hospitality"),
    ("education", "Education"),
    ("automotive", "Automotive"),
    ("entertainment", "Entertainment"),
    ("home_lifestyle", "Home and Lifestyle"),
    ("other", "Other"),
]
BUSINESS_MODELS = [
    ("d2c", "D2C (direct-to-consumer)"),
    ("retail", "Retail"),
    ("ecommerce", "E-commerce"),
    ("b2b", "B2B"),
    ("b2c", "B2C"),
    ("marketplace", "Marketplace"),
    ("subscription", "Subscription"),
]


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]


def upgrade() -> None:
    # Trigram indexes for substring name search. pg_trgm ships with PostgreSQL (contrib).
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    terms = op.create_table(
        "brand_taxonomy_terms",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("classification_type", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        *_timestamps(),
        sa.UniqueConstraint("classification_type", "key", name="uq_brand_taxonomy_terms_type_key"),
        sa.UniqueConstraint("id", "classification_type", name="uq_brand_taxonomy_terms_id_type"),
        sa.CheckConstraint("classification_type IN ('industry', 'business_model')", name="ck_brand_taxonomy_terms_type"),
        sa.CheckConstraint("key ~ '^[a-z0-9_]{1,64}$'", name="ck_brand_taxonomy_terms_key_format"),
    )

    op.create_table(
        "brands",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("normalized_name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("website", sa.Text(), nullable=True),
        sa.Column("canonical_domain", sa.Text(), nullable=True),
        sa.Column("logo_url", sa.Text(), nullable=True),
        sa.Column("country_code", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("discovery_method", sa.Text(), nullable=False, server_default="manual"),
        *_timestamps(),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="ck_brands_name_length"),
        sa.CheckConstraint("char_length(normalized_name) >= 1", name="ck_brands_normalized_name_nonempty"),
        sa.CheckConstraint("discovery_method IN ('manual', 'seed')", name="ck_brands_discovery_method"),
        sa.CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="ck_brands_country_code_format"),
    )
    op.create_index("ix_brands_name", "brands", ["name"])
    op.create_index("ix_brands_normalized_name", "brands", ["normalized_name"])
    op.create_index("ix_brands_normalized_name_trgm", "brands", ["normalized_name"],
                    postgresql_using="gin", postgresql_ops={"normalized_name": "gin_trgm_ops"})
    op.create_index("ix_brands_canonical_domain", "brands", ["canonical_domain"])
    # Hard duplicate rule: same normalized name AND same domain (NULL domain counts as one value).
    op.create_index("uq_brands_identity", "brands", ["normalized_name", sa.text("COALESCE(canonical_domain, '')")],
                    unique=True)

    op.create_table(
        "brand_aliases",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("brand_id", UUID, sa.ForeignKey("brands.id", ondelete="CASCADE",
                                                  name="fk_brand_aliases_brand_id_brands"), nullable=False),
        sa.Column("alias", sa.Text(), nullable=False),
        sa.Column("normalized_alias", sa.Text(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("brand_id", "normalized_alias", name="uq_brand_aliases_brand_alias"),
        sa.CheckConstraint("char_length(alias) BETWEEN 1 AND 200", name="ck_brand_aliases_alias_length"),
        sa.CheckConstraint("char_length(normalized_alias) >= 1", name="ck_brand_aliases_normalized_nonempty"),
    )
    op.create_index("ix_brand_aliases_normalized_alias", "brand_aliases", ["normalized_alias"])
    op.create_index("ix_brand_aliases_normalized_alias_trgm", "brand_aliases", ["normalized_alias"],
                    postgresql_using="gin", postgresql_ops={"normalized_alias": "gin_trgm_ops"})

    op.create_table(
        "brand_classifications",
        sa.Column("brand_id", UUID, sa.ForeignKey("brands.id", ondelete="CASCADE",
                                                  name="fk_brand_classifications_brand_id_brands"), nullable=False),
        sa.Column("term_id", UUID, sa.ForeignKey("brand_taxonomy_terms.id", ondelete="RESTRICT",
                                                 name="fk_brand_classifications_term_id_terms"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("brand_id", "term_id", name="pk_brand_classifications"),
    )
    op.create_index("ix_brand_classifications_term_id", "brand_classifications", ["term_id"])

    op.create_table(
        "sources",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("homepage_url", sa.Text(), nullable=False),
        sa.Column("source_type", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("normalized_source_url", sa.Text(), nullable=False),
        sa.Column("language", sa.Text(), nullable=False, server_default="en"),
        sa.Column("country_code", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("origin", sa.Text(), nullable=False, server_default="manual"),
        *_timestamps(),
        sa.UniqueConstraint("source_type", "normalized_source_url", name="uq_sources_type_url"),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 200", name="ck_sources_name_length"),
        sa.CheckConstraint(
            "source_type IN ('rss', 'news_website', 'brand_website', 'sitemap', 'press_release', 'public_api')",
            name="ck_sources_source_type",
        ),
        sa.CheckConstraint("origin IN ('manual', 'seed')", name="ck_sources_origin"),
        sa.CheckConstraint("priority BETWEEN 0 AND 100", name="ck_sources_priority_range"),
        sa.CheckConstraint("language ~ '^[a-z]{2}(-[A-Z]{2})?$'", name="ck_sources_language_format"),
        sa.CheckConstraint("country_code ~ '^[A-Z]{2}$'", name="ck_sources_country_code_format"),
    )
    op.create_index("ix_sources_source_type", "sources", ["source_type"])
    op.create_index("ix_sources_active_priority", "sources", ["is_active", "priority"])

    op.create_table(
        "source_industries",
        sa.Column("source_id", UUID, sa.ForeignKey("sources.id", ondelete="CASCADE",
                                                   name="fk_source_industries_source_id_sources"), nullable=False),
        sa.Column("term_id", UUID, nullable=False),
        sa.Column("classification_type", sa.Text(), nullable=False, server_default="industry"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("source_id", "term_id", name="pk_source_industries"),
        sa.ForeignKeyConstraint(
            ["term_id", "classification_type"],
            ["brand_taxonomy_terms.id", "brand_taxonomy_terms.classification_type"],
            ondelete="RESTRICT",
            name="fk_source_industries_term_industry",
        ),
        sa.CheckConstraint("classification_type = 'industry'", name="ck_source_industries_industry_only"),
    )
    op.create_index("ix_source_industries_term_id", "source_industries", ["term_id"])

    rows = [
        {"id": uuid.uuid4(), "classification_type": kind, "key": key, "label": label, "sort_order": i}
        for kind, items in (("industry", INDUSTRIES), ("business_model", BUSINESS_MODELS))
        for i, (key, label) in enumerate(items, start=1)
    ]
    op.bulk_insert(terms, rows)


def downgrade() -> None:
    op.drop_table("source_industries")
    op.drop_table("sources")
    op.drop_table("brand_classifications")
    op.drop_table("brand_aliases")
    op.drop_table("brands")
    op.drop_table("brand_taxonomy_terms")
    # pg_trgm and vector extensions are intentionally left installed.
