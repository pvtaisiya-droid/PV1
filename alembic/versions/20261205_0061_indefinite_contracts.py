"""Allow contracts and additional agreements with no end date."""

import sqlalchemy as sa
from alembic import op


revision = "20261205_0061"
down_revision = "20261205_0060"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("tblContracts") as batch:
        batch.alter_column("valid_until", existing_type=sa.Date(), nullable=True)


def downgrade():
    if op.get_bind().execute(sa.text(
        'SELECT 1 FROM "tblContracts" WHERE valid_until IS NULL LIMIT 1'
    )).first():
        raise RuntimeError("Assign end dates to indefinite contracts before downgrading.")
    with op.batch_alter_table("tblContracts") as batch:
        batch.alter_column("valid_until", existing_type=sa.Date(), nullable=False)
