"""Article processing: processing state on articles, embeddings (pgvector), duplicate links,
entities, article-brand links, event candidates.

Non-destructive: existing articles get processing_status='pending' via the column default and
become eligible for processing. No existing data is modified or removed.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-17
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
TZ = sa.DateTime(timezone=True)
EFFECTIVE_AT = sa.text("COALESCE(published_at, fetched_at)")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # --- processing state on articles (all nullable or defaulted: safe on a populated table) ---
    op.add_column("articles", sa.Column("processing_status", sa.Text(), nullable=False, server_default="pending"))
    op.add_column("articles", sa.Column("processing_attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("articles", sa.Column("processing_claimed_at", TZ, nullable=True))
    op.add_column("articles", sa.Column("processed_at", TZ, nullable=True))
    op.add_column("articles", sa.Column("processing_error", sa.Text(), nullable=True))
    op.add_column("articles", sa.Column("processing_version", sa.Text(), nullable=True))
    op.add_column("articles", sa.Column("normalized_title", sa.Text(), nullable=True))
    op.create_check_constraint("ck_articles_processing_status", "articles",
                               "processing_status IN ('pending', 'processing', 'completed', 'failed')")
    op.create_check_constraint("ck_articles_processing_attempts_nonneg", "articles", "processing_attempts >= 0")
    op.create_index("ix_articles_processing_queue", "articles", [sa.text("processing_status"), EFFECTIVE_AT])
    op.create_index("ix_articles_effective_at", "articles", [EFFECTIVE_AT])
    op.create_index("ix_articles_normalized_title", "articles", ["normalized_title"])

    op.create_table(
        "article_embeddings",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("article_id", UUID, sa.ForeignKey("articles.id", ondelete="CASCADE",
                                                    name="fk_article_embeddings_article_id_articles"), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("model_revision", sa.Text(), nullable=False),
        sa.Column("dimensions", sa.Integer(), nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("created_at", TZ, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("article_id", "model_name", "model_revision", name="uq_article_embeddings_article_model"),
        sa.CheckConstraint("dimensions = 384", name="ck_article_embeddings_dimensions"),
        sa.CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name="ck_article_embeddings_input_hash_format"),
    )
    op.create_index("ix_article_embeddings_model", "article_embeddings", ["model_name", "model_revision"])
    # Exact (sequential) cosine search for now. When volume justifies it:
    #   CREATE INDEX ... USING hnsw (embedding vector_cosine_ops);

    op.create_table(
        "article_duplicate_links",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("article_id", UUID, sa.ForeignKey("articles.id", ondelete="CASCADE",
                                                    name="fk_article_duplicate_links_article_id"), nullable=False),
        sa.Column("related_article_id", UUID, sa.ForeignKey("articles.id", ondelete="CASCADE",
                                                            name="fk_article_duplicate_links_related_id"), nullable=False),
        sa.Column("match_type", sa.Text(), nullable=False),
        sa.Column("similarity_score", sa.Float(), nullable=True),
        sa.Column("created_at", TZ, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("article_id <> related_article_id", name="ck_article_duplicate_links_no_self"),
        sa.CheckConstraint("match_type IN ('exact_content', 'exact_title', 'semantic_candidate')",
                           name="ck_article_duplicate_links_match_type"),
        sa.CheckConstraint("similarity_score IS NULL OR (similarity_score >= -1 AND similarity_score <= 1.000001)",
                           name="ck_article_duplicate_links_score_range"),
    )
    op.create_index("uq_article_duplicate_links_pair", "article_duplicate_links",
                    [sa.text("LEAST(article_id, related_article_id)"), sa.text("GREATEST(article_id, related_article_id)")],
                    unique=True)
    op.create_index("ix_article_duplicate_links_related", "article_duplicate_links", ["related_article_id"])

    op.create_table(
        "article_entities",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("article_id", UUID, sa.ForeignKey("articles.id", ondelete="CASCADE",
                                                    name="fk_article_entities_article_id_articles"), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("normalized_name", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("spacy_label", sa.Text(), nullable=True),
        sa.Column("source_field", sa.Text(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=True),
        sa.Column("end_offset", sa.Integer(), nullable=True),
        sa.Column("extraction_method", sa.Text(), nullable=False),
        sa.Column("resolution", sa.Text(), nullable=False),
        sa.Column("brand_id", UUID, sa.ForeignKey("brands.id", ondelete="RESTRICT",
                                                  name="fk_article_entities_brand_id_brands"), nullable=True),
        sa.Column("candidate_brand_ids", postgresql.ARRAY(UUID), nullable=True),
        sa.Column("created_at", TZ, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("entity_type IN ('organization', 'product', 'brand')", name="ck_article_entities_type"),
        sa.CheckConstraint("source_field IN ('title', 'summary')", name="ck_article_entities_source_field"),
        sa.CheckConstraint("extraction_method IN ('spacy_ner', 'known_brand_matcher')", name="ck_article_entities_method"),
        sa.CheckConstraint("resolution IN ('linked', 'ambiguous', 'unresolved')", name="ck_article_entities_resolution"),
        sa.CheckConstraint("start_offset IS NULL OR (start_offset >= 0 AND end_offset > start_offset)",
                           name="ck_article_entities_offsets"),
        sa.CheckConstraint("(resolution = 'linked') = (brand_id IS NOT NULL)", name="ck_article_entities_linked_brand"),
        sa.CheckConstraint("(resolution = 'ambiguous') = (candidate_brand_ids IS NOT NULL)",
                           name="ck_article_entities_ambiguous_candidates"),
        sa.UniqueConstraint("article_id", "source_field", "start_offset", "end_offset", "extraction_method", "entity_type",
                            name="uq_article_entities_mention", postgresql_nulls_not_distinct=True),
    )
    op.create_index("ix_article_entities_normalized_name", "article_entities", ["normalized_name"])
    op.create_index("ix_article_entities_brand_id", "article_entities", ["brand_id"])
    op.create_index("ix_article_entities_resolution", "article_entities", ["resolution"])

    op.create_table(
        "article_brands",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("article_id", UUID, sa.ForeignKey("articles.id", ondelete="CASCADE",
                                                    name="fk_article_brands_article_id_articles"), nullable=False),
        sa.Column("brand_id", UUID, sa.ForeignKey("brands.id", ondelete="RESTRICT",
                                                  name="fk_article_brands_brand_id_brands"), nullable=False),
        sa.Column("link_method", sa.Text(), nullable=False),
        sa.Column("evidence_entity_id", UUID, sa.ForeignKey("article_entities.id", ondelete="CASCADE",
                                                            name="fk_article_brands_evidence_entity_id"), nullable=False),
        sa.Column("created_at", TZ, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("article_id", "brand_id", name="uq_article_brands_article_brand"),
        sa.CheckConstraint("link_method IN ('exact_name', 'alias')", name="ck_article_brands_link_method"),
    )
    op.create_index("ix_article_brands_brand_id", "article_brands", ["brand_id"])

    op.create_table(
        "events",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("brand_id", UUID, sa.ForeignKey("brands.id", ondelete="RESTRICT", name="fk_events_brand_id_brands"),
                  nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="candidate"),
        sa.Column("representative_article_id", UUID, sa.ForeignKey("articles.id", ondelete="RESTRICT",
                                                                   name="fk_events_representative_article_id"),
                  nullable=False),
        sa.Column("embedding_model", sa.Text(), nullable=False),
        sa.Column("embedding_model_revision", sa.Text(), nullable=False),
        sa.Column("first_seen_at", TZ, nullable=False),
        sa.Column("last_seen_at", TZ, nullable=False),
        sa.Column("created_at", TZ, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", TZ, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('candidate')", name="ck_events_status"),
        sa.CheckConstraint("last_seen_at >= first_seen_at", name="ck_events_seen_order"),
        sa.UniqueConstraint("id", "brand_id", name="uq_events_id_brand"),
    )
    op.create_index("ix_events_brand_first_seen", "events", ["brand_id", "first_seen_at"])

    op.create_table(
        "event_articles",
        sa.Column("event_id", UUID, nullable=False),
        sa.Column("article_id", UUID, sa.ForeignKey("articles.id", ondelete="CASCADE",
                                                    name="fk_event_articles_article_id"), nullable=False),
        sa.Column("brand_id", UUID, nullable=False),
        sa.Column("is_representative", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("similarity_to_representative", sa.Float(), nullable=True),
        sa.Column("created_at", TZ, nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("event_id", "article_id", name="pk_event_articles"),
        sa.UniqueConstraint("brand_id", "article_id", name="uq_event_articles_brand_article"),
        sa.ForeignKeyConstraint(["event_id", "brand_id"], ["events.id", "events.brand_id"], ondelete="CASCADE",
                                name="fk_event_articles_event_brand"),
    )
    op.create_index("ix_event_articles_article_id", "event_articles", ["article_id"])


def downgrade() -> None:
    op.drop_table("event_articles")
    op.drop_table("events")
    op.drop_table("article_brands")
    op.drop_table("article_entities")
    op.drop_table("article_duplicate_links")
    op.drop_table("article_embeddings")
    op.drop_index("ix_articles_normalized_title", table_name="articles")
    op.drop_index("ix_articles_effective_at", table_name="articles")
    op.drop_index("ix_articles_processing_queue", table_name="articles")
    op.drop_constraint("ck_articles_processing_attempts_nonneg", "articles", type_="check")
    op.drop_constraint("ck_articles_processing_status", "articles", type_="check")
    for column in ("normalized_title", "processing_version", "processing_error", "processed_at",
                   "processing_claimed_at", "processing_attempts", "processing_status"):
        op.drop_column("articles", column)
