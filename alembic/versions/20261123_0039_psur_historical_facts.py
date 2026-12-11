"""Store documented PSUR numbers and historical facts separately from card IDs."""

from alembic import op
import sqlalchemy as sa


revision = "20261123_0039"
down_revision = "20261123_0038"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tblPSURReportRecords", sa.Column("historical_facts", sa.JSON(none_as_null=True)))
    with op.batch_alter_table("tblPSURPlans") as batch:
        batch.alter_column("data_lock_point", existing_type=sa.Date(), nullable=True)


def downgrade():
    if op.get_bind().scalar(sa.text('SELECT count(*) FROM "tblPSURPlans" WHERE data_lock_point IS NULL')):
        raise RuntimeError("Restore the backup before removing support for reports without a data lock point.")
    with op.batch_alter_table("tblPSURPlans") as batch:
        batch.alter_column("data_lock_point", existing_type=sa.Date(), nullable=False)
    op.drop_column("tblPSURReportRecords", "historical_facts")
