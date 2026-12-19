"""Remove graph-owned public identities when their final relationship is withdrawn."""
from alembic import op
import sqlalchemy as sa

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("observed_creators", sa.Column("created_by_adapter", sa.Text(), nullable=True))
    op.execute("""CREATE FUNCTION ms4_remove_orphan_creator() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          DELETE FROM observed_creators c
            WHERE c.id=OLD.observed_creator_id AND c.created_by_adapter='reverse_public_web'
              AND NOT EXISTS (SELECT 1 FROM brand_creator_relationships r WHERE r.observed_creator_id=c.id);
          RETURN NULL;
        END $$""")
    op.execute("""CREATE TRIGGER ms4_remove_orphan_creator AFTER DELETE ON brand_creator_relationships
        FOR EACH ROW EXECUTE FUNCTION ms4_remove_orphan_creator()""")


def downgrade():
    op.execute("DROP TRIGGER ms4_remove_orphan_creator ON brand_creator_relationships")
    op.execute("DROP FUNCTION ms4_remove_orphan_creator()")
    op.drop_column("observed_creators", "created_by_adapter")
