"""Add first-party website monitoring targets and bounded change history."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("monitor_pages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("brand_id", sa.Uuid(), sa.ForeignKey("brands.id", ondelete="CASCADE"), nullable=False),
        sa.Column("domain", sa.Text(), nullable=False), sa.Column("url", sa.Text(), nullable=False),
        sa.Column("url_key", sa.Text(), nullable=False), sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
        sa.Column("is_synthetic", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("evidence_id", sa.Uuid(), unique=True),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("previous_snapshot", postgresql.JSONB(), nullable=False, server_default="{}"),
        *[sa.Column(n, sa.Text()) for n in ("fingerprint", "etag", "last_modified", "final_url", "last_error")],
        *[sa.Column(n, sa.DateTime(timezone=True)) for n in ("last_attempt_at", "last_success_at", "previous_observed_at")],
        sa.Column("next_due_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("interval_minutes", sa.Integer()), sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("missing_count", sa.Integer(), nullable=False, server_default="0"), sa.Column("http_status", sa.Integer()),
        sa.UniqueConstraint("brand_id", "url_key", "is_synthetic", name="uq_monitor_page_url"),
        sa.UniqueConstraint("id", "is_synthetic", name="uq_monitor_page_synthetic"),
        sa.ForeignKeyConstraint(["evidence_id", "is_synthetic"], ["evidence_records.id", "evidence_records.is_synthetic"],
                                ondelete="CASCADE", name="fk_monitor_page_evidence"),
        sa.CheckConstraint("kind IN ('home','sitemap','product','collection','campaign','partnership')", name="ck_monitor_kind"),
        sa.CheckConstraint("status IN ('pending','active','failed','blocked','gone','alias')", name="ck_monitor_status"),
        sa.CheckConstraint("failures >= 0 AND missing_count >= 0 AND (interval_minutes IS NULL OR interval_minutes >= 60)", name="ck_monitor_schedule"))
    op.create_index("ix_monitor_due", "monitor_pages", ["is_synthetic", "next_due_at"])
    op.create_table("monitor_changes",
        sa.Column("id", sa.Uuid(), primary_key=True), sa.Column("page_id", sa.Uuid(), nullable=False),
        sa.Column("is_synthetic", sa.Boolean(), nullable=False), sa.Column("action", sa.Text(), nullable=False),
        sa.Column("item_key", sa.Text(), nullable=False), sa.Column("before", postgresql.JSONB()),
        sa.Column("after", postgresql.JSONB()), sa.Column("previous_observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False), sa.Column("signal_topic", sa.Text()),
        sa.ForeignKeyConstraint(["page_id", "is_synthetic"], ["monitor_pages.id", "monitor_pages.is_synthetic"],
                                ondelete="CASCADE", name="fk_monitor_change_page"),
        sa.CheckConstraint("action IN ('added','modified','removed','page_removed')", name="ck_monitor_action"))
    op.create_index("ix_monitor_change_page_date", "monitor_changes", ["page_id", "observed_at"])
    op.execute("""CREATE FUNCTION ms5_withdraw_deleted_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          UPDATE sponsorship_signals g SET lifecycle='withdrawn', availability='withdrawn',
            next_validation_at=NULL, verification_status='unverified', evidence_quality='weak'
          WHERE g.topic_key LIKE 'monitor:%' AND EXISTS
            (SELECT 1 FROM signal_evidence l WHERE l.signal_id=g.id AND l.evidence_id=OLD.id)
          AND NOT EXISTS (SELECT 1 FROM signal_evidence l WHERE l.signal_id=g.id AND l.evidence_id<>OLD.id);
          RETURN OLD;
        END $$""")
    op.execute("""CREATE TRIGGER ms5_deleted_evidence BEFORE DELETE ON evidence_records
        FOR EACH ROW WHEN (OLD.adapter_key='official_website_monitor') EXECUTE FUNCTION ms5_withdraw_deleted_evidence()""")


def downgrade():
    op.execute("DROP TRIGGER ms5_deleted_evidence ON evidence_records")
    op.execute("DROP FUNCTION ms5_withdraw_deleted_evidence()")
    op.drop_table("monitor_changes")
    op.drop_table("monitor_pages")
