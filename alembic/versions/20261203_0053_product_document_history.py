"""Record whether a product's RMP and PSUR had previously been prepared."""

import sqlalchemy as sa
from alembic import op


revision = "20261203_0053"
down_revision = "20261201_0052"
branch_labels = None
depends_on = None

HISTORY_FIELDS = ("rmp_not_previously_developed", "psur_not_previously_developed")


def upgrade():
    for field in HISTORY_FIELDS:
        op.add_column("tblProducts", sa.Column(field, sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    with op.batch_alter_table("tblProducts") as table:
        for field in HISTORY_FIELDS:
            table.drop_column(field)
