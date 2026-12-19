"""Attach public, revision-scoped attributes to MS1 relationship observations."""
from alembic import op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("reverse_attributions",
        sa.Column("relationship_id", sa.Uuid(), primary_key=True),
        sa.Column("evidence_id", sa.Uuid(), primary_key=True),
        sa.Column("signal_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("category", sa.Text()), sa.Column("niche_slug", sa.Text()), sa.Column("country", sa.Text()),
        sa.Column("audience_size", sa.BigInteger()), sa.Column("campaign", sa.Text()),
        sa.ForeignKeyConstraint(["relationship_id", "evidence_id"],
                                ["relationship_evidence.relationship_id", "relationship_evidence.evidence_id"],
                                ondelete="CASCADE", name="fk_reverse_relationship_evidence"),
        sa.ForeignKeyConstraint(["signal_id", "evidence_id"], ["signal_evidence.signal_id", "signal_evidence.evidence_id"],
                                ondelete="CASCADE", name="fk_reverse_signal_evidence"),
        sa.CheckConstraint("revision > 0 AND (audience_size IS NULL OR audience_size >= 0)", name="ck_reverse_values"))
    op.create_index("ix_reverse_category", "reverse_attributions", ["category", "evidence_id"])
    op.create_index("ix_reverse_evidence", "reverse_attributions", ["evidence_id"])
    # MS1's origin FK is SET NULL. Preserve the restriction when an upstream original disappears.
    op.execute("""CREATE FUNCTION ms4_preserve_copy() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          NEW.provenance := NEW.provenance || jsonb_build_object('ms4_copy',true);
          RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER ms4_copy_removed BEFORE UPDATE OF origin_evidence_id ON evidence_records
        FOR EACH ROW WHEN (OLD.origin_evidence_id IS NOT NULL AND NEW.origin_evidence_id IS NULL
                           AND NEW.adapter_key IN ('reverse_public_web','news_rss'))
        EXECUTE FUNCTION ms4_preserve_copy()""")

    # The evidence owner can also delete a source directly (including article FK cascades).
    # Retire only links MS4 attributed. MS1 links from other evidence keep their original IDs.
    op.execute("""CREATE FUNCTION ms4_delete_support() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE rid uuid;
        BEGIN
          FOR rid IN SELECT relationship_id FROM reverse_attributions WHERE evidence_id=OLD.id LOOP
            DELETE FROM relationship_evidence WHERE relationship_id=rid AND evidence_id=OLD.id;
            DELETE FROM brand_creator_relationships WHERE id=rid AND NOT EXISTS
              (SELECT 1 FROM relationship_evidence WHERE relationship_id=rid);
            UPDATE brand_creator_relationships r SET
              (observation_count,first_observed_at,last_observed_at) =
                (SELECT count(*),min(observed_at),max(observed_at) FROM relationship_evidence WHERE relationship_id=rid)
              WHERE r.id=rid;
          END LOOP;
          DELETE FROM sponsorship_signals WHERE topic_key LIKE ('reverse:' || OLD.id || ':%');
          RETURN OLD;
        END $$""")
    op.execute("""CREATE TRIGGER ms4_delete_support BEFORE DELETE ON evidence_records
        FOR EACH ROW WHEN (OLD.adapter_key IN ('reverse_public_web','news_rss')) EXECUTE FUNCTION ms4_delete_support()""")


def downgrade():
    op.execute("DROP TRIGGER ms4_delete_support ON evidence_records")
    op.execute("DROP FUNCTION ms4_delete_support()")
    op.execute("DROP TRIGGER ms4_copy_removed ON evidence_records")
    op.execute("DROP FUNCTION ms4_preserve_copy()")
    op.drop_table("reverse_attributions")
