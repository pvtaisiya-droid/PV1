"""Keep additional Word and PDF files with each PSUR filing."""

from alembic import op
import sqlalchemy as sa


revision = "20261126_0045"
down_revision = "20261125_0044"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tblPSURFilingReportFiles",
        sa.Column("submission_id", sa.String(36), sa.ForeignKey("tblPSURFilings.submission_id"), primary_key=True),
        sa.Column("document_id", sa.String(36), sa.ForeignKey("tblPSURDocuments.psur_document_id"), primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
    )


def downgrade():
    raise RuntimeError("Restore the pre-upgrade backup to retain the complete filing archive.")
