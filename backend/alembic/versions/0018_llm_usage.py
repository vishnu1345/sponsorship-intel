"""Phase 15E: hosted LLM usage metering (daily limits, latency, failures per provider/model/purpose)

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-19 12:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0018'
down_revision: str | None = '0017'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'llm_usage',
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('provider', sa.Text(), nullable=False),
        sa.Column('model', sa.Text(), nullable=False),
        sa.Column('purpose', sa.Text(), nullable=False),
        sa.Column('requests', sa.Integer(), server_default='0', nullable=False),
        sa.Column('input_tokens', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('output_tokens', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('failures', sa.Integer(), server_default='0', nullable=False),
        sa.Column('rate_limited', sa.Integer(), server_default='0', nullable=False),
        sa.Column('quota_refusals', sa.Integer(), server_default='0', nullable=False),
        sa.Column('latency_ms_total', sa.BigInteger(), server_default='0', nullable=False),
        sa.Column('latency_ms_max', sa.Integer(), server_default='0', nullable=False),
        sa.Column('timed_calls', sa.Integer(), server_default='0', nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("purpose IN ('research_agent', 'signals', 'enrichment')",
                           name='ck_llm_usage_purpose'),
        sa.CheckConstraint('requests >= 0 AND input_tokens >= 0 AND output_tokens >= 0 AND failures >= 0 '
                           'AND rate_limited >= 0 AND quota_refusals >= 0 AND timed_calls >= 0',
                           name='ck_llm_usage_non_negative'),
        sa.PrimaryKeyConstraint('day', 'provider', 'model', 'purpose'),
    )


def downgrade() -> None:
    op.drop_table('llm_usage')
