"""Distinguish catalogue registration dates from product-only choices."""

import sqlalchemy as sa
from alembic import op


revision = "20261203_0056"
down_revision = "20261203_0055"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "tblSubstanceRegistrationDates",
        sa.Column("is_shared", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade():
    if op.get_bind().execute(sa.text(
        'SELECT 1 FROM "tblSubstanceRegistrationDates" WHERE NOT is_shared LIMIT 1'
    )).first():
        raise RuntimeError("Export product-only registration dates before downgrading.")
    op.drop_column("tblSubstanceRegistrationDates", "is_shared")
