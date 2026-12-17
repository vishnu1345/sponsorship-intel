"""Add creator_profiles (one-to-one with users) and terms acceptance on users.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("terms_accepted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("terms_version", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_users_terms_fields_together",
        "users",
        "(terms_accepted_at IS NULL) = (terms_version IS NULL)",
    )

    op.create_table(
        "creator_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE", name="fk_creator_profiles_user_id_users"),
            nullable=False,
        ),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("categories", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("audience_size", sa.Integer(), nullable=False),
        sa.Column("ig_handle", sa.Text(), nullable=False),
        sa.Column("onboarding_completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        # One profile per user, enforced by the database (also indexes user_id).
        sa.UniqueConstraint("user_id", name="uq_creator_profiles_user_id"),
        sa.CheckConstraint("audience_size >= 0", name="ck_creator_profiles_audience_size_nonneg"),
        sa.CheckConstraint("cardinality(categories) >= 1", name="ck_creator_profiles_categories_nonempty"),
        sa.CheckConstraint(
            "char_length(display_name) BETWEEN 1 AND 100", name="ck_creator_profiles_display_name_length"
        ),
        sa.CheckConstraint("ig_handle ~ '^[a-z0-9._]{1,30}$'", name="ck_creator_profiles_ig_handle_format"),
    )


def downgrade() -> None:
    op.drop_table("creator_profiles")
    op.drop_constraint("ck_users_terms_fields_together", "users", type_="check")
    op.drop_column("users", "terms_version")
    op.drop_column("users", "terms_accepted_at")
