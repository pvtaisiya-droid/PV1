"""Store English and foreign-market trade names alongside the Russian name."""

import sqlalchemy as sa
from alembic import op


revision = "20261203_0054"
down_revision = "20261203_0053"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tblProducts", sa.Column("product_name_en", sa.String(255), nullable=True))
    op.add_column("tblProducts", sa.Column("foreign_trade_names", sa.JSON(), nullable=False, server_default=sa.text("'[]'")))


def downgrade():
    with op.batch_alter_table("tblProducts") as table:
        table.drop_column("foreign_trade_names")
        table.drop_column("product_name_en")
