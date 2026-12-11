"""Distinguish full financial revisions from earlier tariff changes."""

import sqlalchemy as sa
from alembic import op


revision = "20261205_0060"
down_revision = "20261205_0059"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "tblContracts",
        sa.Column("is_financial_revision", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    if op.get_bind().execute(sa.text(
        'SELECT 1 FROM "tblContracts" WHERE is_financial_revision LIMIT 1'
    )).first():
        raise RuntimeError("Export agreement financial revisions before downgrading.")
    op.drop_column("tblContracts", "is_financial_revision")
