"""recruitment lifecycle columns and llm purpose

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-19 13:26:10.271449
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0023'
down_revision: str | None = '0022'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column('sponsorship_signals', sa.Column('availability', sa.Text(), nullable=True))
    op.add_column('sponsorship_signals', sa.Column('last_validated_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('sponsorship_signals', sa.Column('next_validation_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('sponsorship_signals', sa.Column('validation_failures', sa.Integer(), server_default='0', nullable=False))
    op.create_index('ix_sponsorship_signals_revalidation', 'sponsorship_signals', ['next_validation_at'], unique=False, postgresql_where=sa.text('next_validation_at IS NOT NULL'))
    op.create_check_constraint(
        'ck_sponsorship_signals_availability', 'sponsorship_signals',
        "availability IS NULL OR availability IN ('active_campaign', 'evergreen', 'historical', 'expired', 'ambiguous', 'withdrawn')")
    op.create_check_constraint('ck_sponsorship_signals_validation_failures', 'sponsorship_signals', 'validation_failures >= 0')
    # widen the llm_usage purpose CHECK (additive: the old values stay valid)
    op.drop_constraint('ck_llm_usage_purpose', 'llm_usage', type_='check')
    op.create_check_constraint('ck_llm_usage_purpose', 'llm_usage',
                               "purpose IN ('research_agent', 'signals', 'enrichment', 'recruitment')")


def downgrade() -> None:
    op.execute("DELETE FROM llm_usage WHERE purpose = 'recruitment'")
    op.drop_constraint('ck_llm_usage_purpose', 'llm_usage', type_='check')
    op.create_check_constraint('ck_llm_usage_purpose', 'llm_usage', "purpose IN ('research_agent', 'signals', 'enrichment')")
    op.drop_constraint('ck_sponsorship_signals_validation_failures', 'sponsorship_signals', type_='check')
    op.drop_constraint('ck_sponsorship_signals_availability', 'sponsorship_signals', type_='check')
    op.drop_index('ix_sponsorship_signals_revalidation', table_name='sponsorship_signals', postgresql_where=sa.text('next_validation_at IS NOT NULL'))
    op.drop_column('sponsorship_signals', 'validation_failures')
    op.drop_column('sponsorship_signals', 'next_validation_at')
    op.drop_column('sponsorship_signals', 'last_validated_at')
    op.drop_column('sponsorship_signals', 'availability')
