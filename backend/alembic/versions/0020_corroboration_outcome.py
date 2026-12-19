"""Phase 15E: corroboration is decided by event grouping (corroborated / not_corroborated candidates)

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-19 18:00:00
"""
from collections.abc import Sequence

from alembic import op

revision: str = '0020'
down_revision: str | None = '0019'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = "'pending_review', 'accepted', 'rejected', 'duplicate', 'routed'"


def upgrade() -> None:
    op.drop_constraint('ck_discovery_candidates_status', 'discovery_candidates', type_='check')
    op.create_check_constraint('ck_discovery_candidates_status', 'discovery_candidates',
                               f"status IN ({STATUSES}, 'corroborated', 'not_corroborated')")


def downgrade() -> None:
    op.execute("UPDATE discovery_candidates SET status = 'routed' "
               "WHERE status IN ('corroborated', 'not_corroborated')")
    op.drop_constraint('ck_discovery_candidates_status', 'discovery_candidates', type_='check')
    op.create_check_constraint('ck_discovery_candidates_status', 'discovery_candidates', f"status IN ({STATUSES})")
