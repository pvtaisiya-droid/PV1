"""Store financial terms recorded in an agreement."""

import sqlalchemy as sa
from alembic import op


revision = "20261205_0059"
down_revision = "20261204_0058"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tblContracts", sa.Column("financial_terms", sa.Text(), nullable=True))


def downgrade():
    if op.get_bind().execute(sa.text(
        'SELECT 1 FROM "tblContracts" WHERE financial_terms IS NOT NULL LIMIT 1'
    )).first():
        raise RuntimeError("Export agreement financial terms before downgrading.")
    op.drop_column("tblContracts", "financial_terms")
