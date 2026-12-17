"""RSS crawl pipeline: articles, source crawl state and crawl run history.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "articles",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("source_id", UUID, sa.ForeignKey("sources.id", ondelete="RESTRICT",
                                                   name="fk_articles_source_id_sources"), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("normalized_url", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=True),
        sa.Column("published_at", TZ, nullable=True),
        sa.Column("content_hash", sa.Text(), nullable=True),
        sa.Column("fetched_at", TZ, nullable=False),
        sa.Column("created_at", TZ, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("normalized_url", name="uq_articles_normalized_url"),
        sa.CheckConstraint("char_length(title) BETWEEN 1 AND 500", name="ck_articles_title_length"),
        sa.CheckConstraint("summary IS NULL OR char_length(summary) <= 4000", name="ck_articles_summary_length"),
        sa.CheckConstraint("char_length(url) <= 2048 AND char_length(normalized_url) <= 2048",
                           name="ck_articles_url_length"),
        sa.CheckConstraint("content_hash IS NULL OR content_hash ~ '^[0-9a-f]{64}$'",
                           name="ck_articles_content_hash_format"),
    )
    op.create_index("ix_articles_source_id_published_at", "articles", ["source_id", "published_at"])
    op.create_index("ix_articles_published_at", "articles", ["published_at"])
    op.create_index("ix_articles_fetched_at", "articles", ["fetched_at"])
    op.create_index("ix_articles_content_hash", "articles", ["content_hash"])

    op.create_table(
        "source_crawl_state",
        sa.Column("source_id", UUID, sa.ForeignKey("sources.id", ondelete="CASCADE",
                                                   name="fk_source_crawl_state_source_id_sources"), primary_key=True),
        sa.Column("etag", sa.Text(), nullable=True),
        sa.Column("last_modified", sa.Text(), nullable=True),
        sa.Column("last_attempted_at", TZ, nullable=True),
        sa.Column("last_successful_at", TZ, nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", TZ, nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("consecutive_failures >= 0", name="ck_source_crawl_state_failures_nonneg"),
    )

    op.create_table(
        "crawl_runs",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("source_id", UUID, sa.ForeignKey("sources.id", ondelete="RESTRICT",
                                                   name="fk_crawl_runs_source_id_sources"), nullable=False),
        sa.Column("started_at", TZ, nullable=False),
        sa.Column("finished_at", TZ, nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="running"),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("entries_found", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("articles_inserted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duplicates_skipped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("invalid_entries", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint("status IN ('running', 'success', 'not_modified', 'partial_failure', 'failed')",
                           name="ck_crawl_runs_status"),
        sa.CheckConstraint(
            "entries_found >= 0 AND articles_inserted >= 0 AND duplicates_skipped >= 0 AND invalid_entries >= 0",
            name="ck_crawl_runs_counts_nonneg",
        ),
        sa.CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="ck_crawl_runs_finished_when_done"),
    )
    op.create_index("ix_crawl_runs_source_id_started_at", "crawl_runs", ["source_id", "started_at"])
    op.create_index("ix_crawl_runs_started_at", "crawl_runs", ["started_at"])
    op.create_index("ix_crawl_runs_status", "crawl_runs", ["status"])


def downgrade() -> None:
    op.drop_table("crawl_runs")
    op.drop_table("source_crawl_state")
    op.drop_table("articles")
