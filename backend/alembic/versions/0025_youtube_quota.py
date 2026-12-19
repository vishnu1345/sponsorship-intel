"""Add YouTube quota counters and channel removal markers."""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


OLD_PURPOSES = "'research_agent', 'signals', 'enrichment', 'recruitment'"


def usage_constraint(purposes):
    op.drop_constraint("ck_llm_usage_purpose", "llm_usage", type_="check")
    op.create_check_constraint("ck_llm_usage_purpose", "llm_usage", f"purpose IN ({purposes})")


def upgrade():
    usage_constraint(OLD_PURPOSES + ", 'youtube'")
    op.create_table(
        "youtube_quota",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("pool", sa.Text(), primary_key=True),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.CheckConstraint("pool IN ('search', 'read') AND used >= 0", name="ck_youtube_quota_values"),
    )
    op.create_table("youtube_removals", sa.Column("channel_digest", sa.Text(), primary_key=True))


def downgrade():
    op.execute("DELETE FROM llm_usage WHERE purpose = 'youtube'")
    usage_constraint(OLD_PURPOSES)
    op.drop_table("youtube_removals")
    op.drop_table("youtube_quota")
