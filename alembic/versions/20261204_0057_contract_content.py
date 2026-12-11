"""Store the content and subject of agreements."""

import sqlalchemy as sa
from alembic import op


revision = "20261204_0057"
down_revision = "20261203_0056"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tblContracts", sa.Column("content_kind", sa.String(40), nullable=True))
    op.add_column("tblContracts", sa.Column("subject", sa.Text(), nullable=True))


def downgrade():
    if op.get_bind().execute(sa.text(
        'SELECT 1 FROM "tblContracts" WHERE content_kind IS NOT NULL OR subject IS NOT NULL LIMIT 1'
    )).first():
        raise RuntimeError("Export agreement content and subjects before downgrading.")
    op.drop_column("tblContracts", "subject")
    op.drop_column("tblContracts", "content_kind")
