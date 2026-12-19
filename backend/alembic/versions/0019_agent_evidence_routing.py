"""Phase 15E: route verified agent evidence into the automatic pipeline (agent mentions, routed candidates)

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-19 15:00:00
"""
from collections.abc import Sequence

from alembic import op

revision: str = '0019'
down_revision: str | None = '0018'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint('ck_article_entities_method', 'article_entities', type_='check')
    op.create_check_constraint('ck_article_entities_method', 'article_entities',
                               "extraction_method IN ('spacy_ner', 'known_brand_matcher', 'agent_evidence')")
    op.drop_constraint('ck_discovery_candidates_status', 'discovery_candidates', type_='check')
    op.create_check_constraint('ck_discovery_candidates_status', 'discovery_candidates',
                               "status IN ('pending_review', 'accepted', 'rejected', 'duplicate', 'routed')")


def downgrade() -> None:
    op.execute("UPDATE discovery_candidates SET status = 'pending_review' WHERE status = 'routed'")
    op.execute("DELETE FROM article_entities WHERE extraction_method = 'agent_evidence'")
    op.drop_constraint('ck_discovery_candidates_status', 'discovery_candidates', type_='check')
    op.create_check_constraint('ck_discovery_candidates_status', 'discovery_candidates',
                               "status IN ('pending_review', 'accepted', 'rejected', 'duplicate')")
    op.drop_constraint('ck_article_entities_method', 'article_entities', type_='check')
    op.create_check_constraint('ck_article_entities_method', 'article_entities',
                               "extraction_method IN ('spacy_ner', 'known_brand_matcher')")
