"""Niche taxonomy, versioned embeddings, brand/niche embeddings and search indexes.

* embedding_versions: one row per vector space (model + revision). Version 1 = the Phase 6 English
  model, registered ACTIVE with its Phase 6 thresholds (0.95 duplicates, 0.75 events), so nothing changes
  behaviour on upgrade. Version 2 = the multilingual model, registered as CANDIDATE: it becomes active only
  through `python -m app.embeddings activate` after backfill, coverage and threshold checks.
* article_embeddings gains embedding_version_id + pipeline_version; existing rows are attached to the
  version of their (model, revision) (unknown models are registered as retired "legacy-<n>" versions).
  No vector is modified or deleted.
* niches (+ cycle-refusing trigger), brand_niches, brand_embeddings, niche_embeddings.
* Partial HNSW indexes (vector_cosine_ops, m=16, ef_construction=64) for version 2 only, and a GIN
  full-text index on brands ('simple' configuration).

Index builds take a SHARE lock on the table (writes wait). On this schema they are built while version 2
has no rows, so they are instant; rebuilding an HNSW index on a large populated table should use
CREATE INDEX CONCURRENTLY outside a transaction (see CLAUDE.md > Phase 8 > HNSW).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-17
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
import pgvector.sqlalchemy

revision: str = '0007'
down_revision: str | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Model facts verified 2026-12-17 against the Hugging Face API at these exact commits.
VERSIONS = [
    {"id": 1, "key": "minilm-l6-v2", "model_name": "sentence-transformers/all-MiniLM-L6-v2",
     "model_revision": "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
     "notes": "Phase 6 English model (Apache-2.0, 384-d, 256 tokens). Thresholds from the Phase 6 synthetic probe."},
    {"id": 2, "key": "multilingual-minilm-l12-v2",
     "model_name": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
     "model_revision": "e8f8c211226b894fcb81acc59f3b34ba3efd5f42",
     "notes": "Multilingual (50+ languages incl. hi, mr, gu, ur), Apache-2.0, 384-d, 128 tokens. Candidate until "
              "backfilled, calibrated and activated."},
]

NICHE_CYCLE_FUNCTION = """
CREATE OR REPLACE FUNCTION niches_refuse_cycle() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.parent_id IS NULL THEN
        RETURN NEW;
    END IF;
    IF NEW.parent_id = NEW.id OR EXISTS (
        WITH RECURSIVE ancestors(id, depth) AS (
            SELECT parent_id, 1 FROM niches WHERE id = NEW.parent_id
            UNION ALL
            SELECT n.parent_id, a.depth + 1 FROM niches n JOIN ancestors a ON n.id = a.id
            WHERE a.id IS NOT NULL AND a.depth < 100
        )
        SELECT 1 FROM ancestors WHERE id = NEW.id
    ) THEN
        RAISE EXCEPTION 'niche hierarchy cycle: % cannot be under %', NEW.id, NEW.parent_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'ck_niches_no_cycle';
    END IF;
    RETURN NEW;
END $$;
"""


def upgrade() -> None:
    op.create_table('embedding_versions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('key', sa.Text(), nullable=False),
    sa.Column('model_name', sa.Text(), nullable=False),
    sa.Column('model_revision', sa.Text(), nullable=False),
    sa.Column('dimensions', sa.Integer(), nullable=False),
    sa.Column('status', sa.Text(), server_default='candidate', nullable=False),
    sa.Column('duplicate_similarity_threshold', sa.Float(), nullable=True),
    sa.Column('event_similarity_threshold', sa.Float(), nullable=True),
    sa.Column('notes', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('activated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('retired_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("key ~ '^[a-z0-9][a-z0-9._-]{1,62}$'", name='ck_embedding_versions_key_format'),
    sa.CheckConstraint("status <> 'active' OR (duplicate_similarity_threshold IS NOT NULL AND event_similarity_threshold IS NOT NULL AND activated_at IS NOT NULL)", name='ck_embedding_versions_active_ready'),
    sa.CheckConstraint("status IN ('candidate', 'active', 'retired')", name='ck_embedding_versions_status'),
    sa.CheckConstraint('dimensions = 384', name='ck_embedding_versions_dimensions'),
    sa.CheckConstraint('duplicate_similarity_threshold IS NULL OR (duplicate_similarity_threshold > 0 AND duplicate_similarity_threshold <= 1)', name='ck_embedding_versions_duplicate_threshold'),
    sa.CheckConstraint('event_similarity_threshold IS NULL OR (event_similarity_threshold > 0 AND event_similarity_threshold <= 1)', name='ck_embedding_versions_event_threshold'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('key', name='uq_embedding_versions_key'),
    sa.UniqueConstraint('model_name', 'model_revision', name='uq_embedding_versions_model')
    )
    op.create_index('uq_embedding_versions_one_active', 'embedding_versions', ['status'], unique=True, postgresql_where=sa.text("status = 'active'"))
    versions = sa.table("embedding_versions", sa.column("id", sa.Integer), sa.column("key", sa.Text),
                        sa.column("model_name", sa.Text), sa.column("model_revision", sa.Text),
                        sa.column("dimensions", sa.Integer), sa.column("notes", sa.Text))
    op.bulk_insert(versions, [v | {"dimensions": 384} for v in VERSIONS])
    op.execute("UPDATE embedding_versions SET status = 'active', activated_at = now(), "
               "duplicate_similarity_threshold = 0.95, event_similarity_threshold = 0.75 WHERE id = 1")
    # Embeddings of any other (model, revision) already stored: keep them, as retired legacy versions.
    op.execute("""
        INSERT INTO embedding_versions (id, key, model_name, model_revision, dimensions, status, retired_at, notes)
        SELECT 100 + row_number() OVER (ORDER BY model_name, model_revision),
               'legacy-' || row_number() OVER (ORDER BY model_name, model_revision),
               model_name, model_revision, 384, 'retired', now(), 'registered by migration 0007 from existing rows'
        FROM (SELECT DISTINCT model_name, model_revision FROM article_embeddings) m
        WHERE NOT EXISTS (SELECT 1 FROM embedding_versions v
                          WHERE v.model_name = m.model_name AND v.model_revision = m.model_revision)
    """)
    op.execute("SELECT setval(pg_get_serial_sequence('embedding_versions', 'id'), "
               "GREATEST((SELECT max(id) FROM embedding_versions), 200))")
    op.create_table('niches',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('name', sa.Text(), nullable=False),
    sa.Column('slug', sa.Text(), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('parent_id', sa.UUID(), nullable=True),
    sa.Column('keywords', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$' AND char_length(slug) <= 80", name='ck_niches_slug_format'),
    sa.CheckConstraint('cardinality(keywords) <= 30', name='ck_niches_keywords_count'),
    sa.CheckConstraint('char_length(name) BETWEEN 1 AND 100', name='ck_niches_name_length'),
    sa.CheckConstraint('description IS NULL OR char_length(description) <= 1000', name='ck_niches_description_length'),
    sa.CheckConstraint('parent_id IS NULL OR parent_id <> id', name='ck_niches_not_own_parent'),
    sa.ForeignKeyConstraint(['parent_id'], ['niches.id'], name='fk_niches_parent_id_niches', ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('slug', name='uq_niches_slug')
    )
    op.create_index('ix_niches_parent_id', 'niches', ['parent_id'], unique=False)
    op.execute(NICHE_CYCLE_FUNCTION)
    op.execute("CREATE TRIGGER trg_niches_no_cycle BEFORE INSERT OR UPDATE OF parent_id ON niches "
               "FOR EACH ROW EXECUTE FUNCTION niches_refuse_cycle()")
    op.create_table('brand_embeddings',
    sa.Column('brand_id', sa.UUID(), nullable=False),
    sa.Column('embedding_version_id', sa.Integer(), nullable=False),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('model_name', sa.Text(), nullable=False),
    sa.Column('model_revision', sa.Text(), nullable=False),
    sa.Column('dimensions', sa.Integer(), nullable=False),
    sa.Column('embedding', pgvector.sqlalchemy.vector.VECTOR(dim=384), nullable=False),
    sa.Column('input_text', sa.Text(), nullable=False),
    sa.Column('input_hash', sa.Text(), nullable=False),
    sa.Column('truncated', sa.Boolean(), nullable=False),
    sa.Column('pipeline_version', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name='ck_brand_embeddings_input_hash_format'),
    sa.CheckConstraint('dimensions = 384', name='ck_brand_embeddings_dimensions'),
    sa.ForeignKeyConstraint(['brand_id'], ['brands.id'], name='fk_brand_embeddings_brand_id_brands', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['embedding_version_id'], ['embedding_versions.id'], name='fk_brand_embeddings_version', ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('brand_id', 'embedding_version_id', name='uq_brand_embeddings_brand_version')
    )
    op.create_index('ix_brand_embeddings_hnsw_v2', 'brand_embeddings', ['embedding'], unique=False, postgresql_using='hnsw', postgresql_with={'m': 16, 'ef_construction': 64}, postgresql_ops={'embedding': 'vector_cosine_ops'}, postgresql_where=sa.text('embedding_version_id = 2'))
    op.create_index('ix_brand_embeddings_version', 'brand_embeddings', ['embedding_version_id'], unique=False)
    op.create_table('brand_niches',
    sa.Column('brand_id', sa.UUID(), nullable=False),
    sa.Column('niche_id', sa.UUID(), nullable=False),
    sa.Column('assignment_method', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("assignment_method IN ('manual', 'seed')", name='ck_brand_niches_method'),
    sa.ForeignKeyConstraint(['brand_id'], ['brands.id'], name='fk_brand_niches_brand_id_brands', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['niche_id'], ['niches.id'], name='fk_brand_niches_niche_id_niches', ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('brand_id', 'niche_id', name='pk_brand_niches')
    )
    op.create_index('ix_brand_niches_niche_id', 'brand_niches', ['niche_id'], unique=False)
    op.create_table('niche_embeddings',
    sa.Column('niche_id', sa.UUID(), nullable=False),
    sa.Column('embedding_version_id', sa.Integer(), nullable=False),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('model_name', sa.Text(), nullable=False),
    sa.Column('model_revision', sa.Text(), nullable=False),
    sa.Column('dimensions', sa.Integer(), nullable=False),
    sa.Column('embedding', pgvector.sqlalchemy.vector.VECTOR(dim=384), nullable=False),
    sa.Column('input_text', sa.Text(), nullable=False),
    sa.Column('input_hash', sa.Text(), nullable=False),
    sa.Column('truncated', sa.Boolean(), nullable=False),
    sa.Column('pipeline_version', sa.Text(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name='ck_niche_embeddings_input_hash_format'),
    sa.CheckConstraint('dimensions = 384', name='ck_niche_embeddings_dimensions'),
    sa.ForeignKeyConstraint(['embedding_version_id'], ['embedding_versions.id'], name='fk_niche_embeddings_version', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['niche_id'], ['niches.id'], name='fk_niche_embeddings_niche_id_niches', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('niche_id', 'embedding_version_id', name='uq_niche_embeddings_niche_version')
    )
    op.create_index('ix_niche_embeddings_version', 'niche_embeddings', ['embedding_version_id'], unique=False)
    op.add_column('article_embeddings', sa.Column('embedding_version_id', sa.Integer(), nullable=True))
    op.add_column('article_embeddings', sa.Column('pipeline_version', sa.Text(), nullable=True))
    op.execute("""
        UPDATE article_embeddings e SET embedding_version_id = v.id, pipeline_version = 'a1'
        FROM embedding_versions v WHERE v.model_name = e.model_name AND v.model_revision = e.model_revision
    """)
    op.alter_column('article_embeddings', 'embedding_version_id', nullable=False)
    op.alter_column('article_embeddings', 'pipeline_version', nullable=False)
    op.create_index('ix_article_embeddings_hnsw_v2', 'article_embeddings', ['embedding'], unique=False, postgresql_using='hnsw', postgresql_with={'m': 16, 'ef_construction': 64}, postgresql_ops={'embedding': 'vector_cosine_ops'}, postgresql_where=sa.text('embedding_version_id = 2'))
    op.create_index('ix_article_embeddings_version', 'article_embeddings', ['embedding_version_id'], unique=False)
    op.create_foreign_key('fk_article_embeddings_version', 'article_embeddings', 'embedding_versions', ['embedding_version_id'], ['id'], ondelete='RESTRICT')
    op.create_index('ix_brands_fts', 'brands', [sa.literal_column("to_tsvector('simple'::regconfig, (name || ' '::text) || COALESCE(description, ''::text))")], unique=False, postgresql_using='gin')


def downgrade() -> None:
    # Drops the multilingual and legacy-version article vectors too (the Phase 6 schema has no version
    # column, so they could not be told apart); the version-1 rows are kept unchanged.
    op.execute("DELETE FROM article_embeddings WHERE embedding_version_id <> 1")
    op.drop_index('ix_brands_fts', table_name='brands', postgresql_using='gin')
    op.drop_constraint('fk_article_embeddings_version', 'article_embeddings', type_='foreignkey')
    op.drop_index('ix_article_embeddings_version', table_name='article_embeddings')
    op.drop_index('ix_article_embeddings_hnsw_v2', table_name='article_embeddings', postgresql_using='hnsw', postgresql_with={'m': 16, 'ef_construction': 64}, postgresql_ops={'embedding': 'vector_cosine_ops'}, postgresql_where=sa.text('embedding_version_id = 2'))
    op.drop_column('article_embeddings', 'pipeline_version')
    op.drop_column('article_embeddings', 'embedding_version_id')
    op.drop_index('ix_niche_embeddings_version', table_name='niche_embeddings')
    op.drop_table('niche_embeddings')
    op.drop_index('ix_brand_niches_niche_id', table_name='brand_niches')
    op.drop_table('brand_niches')
    op.drop_index('ix_brand_embeddings_version', table_name='brand_embeddings')
    op.drop_index('ix_brand_embeddings_hnsw_v2', table_name='brand_embeddings', postgresql_using='hnsw', postgresql_with={'m': 16, 'ef_construction': 64}, postgresql_ops={'embedding': 'vector_cosine_ops'}, postgresql_where=sa.text('embedding_version_id = 2'))
    op.drop_table('brand_embeddings')
    op.execute("DROP TRIGGER IF EXISTS trg_niches_no_cycle ON niches")
    op.execute("DROP FUNCTION IF EXISTS niches_refuse_cycle()")
    op.drop_index('ix_niches_parent_id', table_name='niches')
    op.drop_table('niches')
    op.drop_index('uq_embedding_versions_one_active', table_name='embedding_versions', postgresql_where=sa.text("status = 'active'"))
    op.drop_table('embedding_versions')
