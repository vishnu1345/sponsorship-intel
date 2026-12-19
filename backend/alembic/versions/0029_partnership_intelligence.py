"""Add revision-scoped affiliate/agency observations and withdrawal safeguards."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("partnership_observations",
        sa.Column("evidence_id", sa.Uuid(), primary_key=True), sa.Column("signal_id", sa.Uuid(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        *[sa.Column(k, sa.Text(), nullable=False) for k in ("kind", "publisher_kind", "publisher_name", "program_type", "program_name", "availability", "compensation_model")],
        sa.Column("brand_name", sa.Text()), sa.Column("application_url", sa.Text()),
        sa.Column("details", postgresql.JSONB(), nullable=False), sa.Column("relationship_id", sa.Uuid()),
        sa.ForeignKeyConstraint(["signal_id", "evidence_id"], ["signal_evidence.signal_id", "signal_evidence.evidence_id"], ondelete="CASCADE", name="fk_partnership_signal_evidence"),
        sa.ForeignKeyConstraint(["relationship_id", "evidence_id"], ["relationship_evidence.relationship_id", "relationship_evidence.evidence_id"], ondelete="CASCADE", name="fk_partnership_relationship_evidence"),
        sa.CheckConstraint("revision >= 1", name="ck_partnership_revision"),
        sa.CheckConstraint("publisher_kind IN ('brand','network','agency')", name="ck_partnership_publisher_kind"),
        sa.CheckConstraint("kind IN ('program','case')", name="ck_partnership_kind"),
        sa.CheckConstraint("compensation_model IN ('affiliate_commission','referral_reward','gifted','barter','fixed_fee','paid_unspecified','hybrid','unspecified')", name="ck_partnership_compensation"),
        sa.CheckConstraint("availability IN ('active_campaign','evergreen','historical','expired','ambiguous','withdrawn')", name="ck_partnership_availability"))
    op.create_index("ix_partnership_signal", "partnership_observations", ["signal_id"])
    op.create_index("ix_partnership_application", "partnership_observations", ["application_url"])
    # Own only MS6-attributed relationship links, preserving the shared relationship if another observation survives.
    op.execute("""CREATE FUNCTION ms6_delete_support() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE rid uuid;
        BEGIN
          FOR rid IN SELECT DISTINCT relationship_id FROM partnership_observations
              WHERE evidence_id=OLD.id AND relationship_id IS NOT NULL LOOP
            PERFORM 1 FROM brand_creator_relationships WHERE id=rid FOR UPDATE;
            DELETE FROM relationship_evidence WHERE relationship_id=rid AND evidence_id=OLD.id;
            DELETE FROM brand_creator_relationships WHERE id=rid AND NOT EXISTS
              (SELECT 1 FROM relationship_evidence WHERE relationship_id=rid);
            UPDATE brand_creator_relationships r SET
              (observation_count,first_observed_at,last_observed_at) =
                (SELECT count(*),min(observed_at),max(observed_at) FROM relationship_evidence WHERE relationship_id=rid)
              WHERE r.id=rid;
          END LOOP;
          UPDATE sponsorship_signals g SET lifecycle='withdrawn', availability='withdrawn',
            next_validation_at=NULL, verification_status='unverified', evidence_quality='weak',
            compensation_type='unknown', compensation_basis=NULL, requirements='{}'::jsonb
          WHERE g.topic_key LIKE 'ms6:%' AND EXISTS
            (SELECT 1 FROM signal_evidence l WHERE l.signal_id=g.id AND l.evidence_id=OLD.id)
          AND NOT EXISTS (SELECT 1 FROM signal_evidence l WHERE l.signal_id=g.id AND l.evidence_id<>OLD.id);
          RETURN OLD;
        END $$""")
    op.execute("""CREATE TRIGGER ms6_deleted_evidence BEFORE DELETE ON evidence_records
        FOR EACH ROW WHEN (OLD.adapter_key='public_partnerships') EXECUTE FUNCTION ms6_delete_support()""")
    op.execute("""CREATE FUNCTION ms6_remove_orphan_creator() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          DELETE FROM observed_creators c WHERE c.id=OLD.observed_creator_id AND c.created_by_adapter='public_partnerships'
            AND NOT EXISTS (SELECT 1 FROM brand_creator_relationships r WHERE r.observed_creator_id=c.id);
          RETURN NULL;
        END $$""")
    op.execute("""CREATE TRIGGER ms6_remove_orphan_creator AFTER DELETE ON brand_creator_relationships
        FOR EACH ROW EXECUTE FUNCTION ms6_remove_orphan_creator()""")


def downgrade():
    op.execute("DROP TRIGGER ms6_remove_orphan_creator ON brand_creator_relationships")
    op.execute("DROP FUNCTION ms6_remove_orphan_creator()")
    op.execute("DROP TRIGGER ms6_deleted_evidence ON evidence_records")
    op.execute("DROP FUNCTION ms6_delete_support()")
    op.drop_table("partnership_observations")
