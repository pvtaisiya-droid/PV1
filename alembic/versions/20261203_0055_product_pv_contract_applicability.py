"""Store whether a pharmacovigilance agreement applies to a product."""

import sqlalchemy as sa
from alembic import op


revision = "20261203_0055"
down_revision = "20261203_0054"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "tblProducts",
        sa.Column("pv_contract_not_applicable", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    with op.batch_alter_table("tblProducts") as table:
        table.drop_column("pv_contract_not_applicable")
