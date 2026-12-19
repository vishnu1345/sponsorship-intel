"""Private pilot: pilot-account marker and status-only digests

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-19 19:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0021'
down_revision: str | None = '0020'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # set by signup when PILOT_ALLOWED_EMAILS is configured (an invited pilot account; neither synthetic nor public)
    op.add_column('users', sa.Column('is_pilot', sa.Boolean(), server_default=sa.text('false'), nullable=False))
    # a pilot "no new opportunities today" status email is a digest with zero items
    op.drop_constraint('ck_digests_not_empty', 'digests', type_='check')
    op.create_check_constraint('ck_digests_not_empty', 'digests', 'item_count >= 0')


def downgrade() -> None:
    op.execute("DELETE FROM digests WHERE item_count = 0")
    op.drop_constraint('ck_digests_not_empty', 'digests', type_='check')
    op.create_check_constraint('ck_digests_not_empty', 'digests', 'item_count >= 1')
    op.drop_column('users', 'is_pilot')
