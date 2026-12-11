"""Store the final file of each filing and permit unknown archive periods."""

from alembic import op
import sqlalchemy as sa


revision = "20261125_0044"
down_revision = "20261125_0043"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("tblPSURPlans") as batch:
        batch.alter_column("reporting_period_start", existing_type=sa.Date(), nullable=True)
        batch.alter_column("reporting_period_end", existing_type=sa.Date(), nullable=True)
    with op.batch_alter_table("tblPSURFilings") as batch:
        batch.add_column(sa.Column("report_document_id", sa.String(36), nullable=True))
        batch.create_foreign_key("fk_psur_filing_report_document", "tblPSURDocuments",
                                 ["report_document_id"], ["psur_document_id"])


def downgrade():
    raise RuntimeError("Restore the pre-upgrade backup to revert PSUR filing files and archive periods.")
