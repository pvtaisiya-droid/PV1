"""Store additional content choices for agreements."""

import sqlalchemy as sa
from alembic import op


revision = "20261204_0058"
down_revision = "20261204_0057"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "tblContracts",
        sa.Column("additional_content_kinds", sa.JSON(none_as_null=True), nullable=True),
    )


def downgrade():
    if op.get_bind().execute(sa.text(
        'SELECT 1 FROM "tblContracts" WHERE additional_content_kinds IS NOT NULL LIMIT 1'
    )).first():
        raise RuntimeError("Export multiple agreement content choices before downgrading.")
    op.drop_column("tblContracts", "additional_content_kinds")
