"""Distinguish barter from gifted recruitment compensation."""

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

_TABLE_CONSTRAINTS = (
    ("sponsorship_signals", "ck_sponsorship_signals_compensation"),
    ("brand_creator_relationships", "ck_brand_creator_relationships_comp"),
)
_PREVIOUS = "'paid', 'gifted', 'affiliate_commission', 'revenue_share', 'unspecified', 'unknown'"


def upgrade() -> None:
    for table, constraint in _TABLE_CONSTRAINTS:
        op.drop_constraint(constraint, table, type_="check")
        op.create_check_constraint(constraint, table, f"compensation_type IN ({_PREVIOUS}, 'barter')")


def downgrade() -> None:
    for table, constraint in _TABLE_CONSTRAINTS:
        op.execute(f"UPDATE {table} SET compensation_type = 'gifted' WHERE compensation_type = 'barter'")
        op.drop_constraint(constraint, table, type_="check")
        op.create_check_constraint(constraint, table, f"compensation_type IN ({_PREVIOUS})")
