"""Phase 15D: creator match requests (event-driven creator matching) and the synthetic-account marker

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-19 09:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0017'
down_revision: str | None = '0016'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('users', sa.Column('is_synthetic', sa.Boolean(), server_default='false', nullable=False))
    op.create_table(
        'creator_match_requests',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('creator_profile_id', sa.UUID(), nullable=False),
        sa.Column('status', sa.Text(), server_default='pending', nullable=False),
        sa.Column('reasons', postgresql.ARRAY(sa.Text()), server_default='{}', nullable=False),
        sa.Column('profile_fingerprint', sa.Text(), nullable=False),
        sa.Column('requested_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('not_before', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('edits', sa.Integer(), server_default='1', nullable=False),
        sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
        sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('matching_run_id', sa.UUID(), nullable=True),
        sa.Column('result', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'running', 'done', 'failed')", name='ck_creator_match_requests_status'),
        sa.CheckConstraint('attempts >= 0', name='ck_creator_match_requests_attempts'),
        sa.CheckConstraint("(status IN ('pending', 'running')) = (finished_at IS NULL)",
                           name='ck_creator_match_requests_finished'),
        sa.ForeignKeyConstraint(['creator_profile_id'], ['creator_profiles.id'], ondelete='CASCADE',
                                name='fk_creator_match_requests_creator'),
        sa.ForeignKeyConstraint(['matching_run_id'], ['matching_runs.id'], ondelete='SET NULL',
                                name='fk_creator_match_requests_run'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('uq_creator_match_requests_pending', 'creator_match_requests', ['creator_profile_id'],
                    unique=True, postgresql_where=sa.text("status = 'pending'"))
    op.create_index('ix_creator_match_requests_due', 'creator_match_requests', ['not_before'],
                    postgresql_where=sa.text("status = 'pending'"))
    op.create_index('ix_creator_match_requests_creator', 'creator_match_requests',
                    ['creator_profile_id', 'requested_at'])


def downgrade() -> None:
    op.drop_index('ix_creator_match_requests_creator', table_name='creator_match_requests')
    op.drop_index('ix_creator_match_requests_due', table_name='creator_match_requests',
                  postgresql_where=sa.text("status = 'pending'"))
    op.drop_index('uq_creator_match_requests_pending', table_name='creator_match_requests',
                  postgresql_where=sa.text("status = 'pending'"))
    op.drop_table('creator_match_requests')
    op.drop_column('users', 'is_synthetic')
