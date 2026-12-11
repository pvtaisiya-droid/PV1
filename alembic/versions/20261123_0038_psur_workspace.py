"""Add persistent numbers, plan scope, versions and status history for PSUR."""

from alembic import op
import sqlalchemy as sa


revision = "20261123_0038"
down_revision = "20261117_0037"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tblPSURReportRecords",
        sa.Column("number", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("plan_id", sa.String(36), sa.ForeignKey("tblPSURPlans.psur_plan_id"), nullable=False, unique=True),
        sa.Column("holder_id", sa.String(36), sa.ForeignKey("tblPartners.id")),
        sa.Column("scope", sa.JSON(none_as_null=True)),
        sa.Column("scope_key", sa.String(64), unique=True),
        sa.Column("international_birth_date", sa.Date()),
        sa.Column("plan_note", sa.Text()),
        sqlite_autoincrement=True,
    )
    op.execute(sa.text("""
        INSERT INTO "tblPSURReportRecords" (plan_id)
        SELECT psur_plan_id FROM "tblPSURPlans" ORDER BY created_at, psur_plan_id
    """))
    op.create_table(
        "tblPSURReportVersions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("report_number", sa.Integer(), sa.ForeignKey("tblPSURReportRecords.number"), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("document_id", sa.String(36), sa.ForeignKey("tblPSURDocuments.psur_document_id")),
        sa.Column("receipt_id", sa.String(36), sa.ForeignKey("tblPSURDocuments.psur_document_id")),
        sa.Column("filing_date", sa.Date()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("report_number", "number", name="uq_psur_report_version"),
        sa.CheckConstraint(
            "(receipt_id IS NULL AND filing_date IS NULL) OR (receipt_id IS NOT NULL AND filing_date IS NOT NULL)",
            name="ck_psur_version_filing",
        ),
    )
    op.create_table(
        "tblPSURReportEvents",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("report_number", sa.Integer(), sa.ForeignKey("tblPSURReportRecords.number"), nullable=False),
        sa.Column("version_id", sa.String(36), sa.ForeignKey("tblPSURReportVersions.id")),
        sa.Column("actor_id", sa.String(36), sa.ForeignKey("tblUsers.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("status_before", sa.String(50)),
        sa.Column("status_after", sa.String(50), nullable=False),
        sa.Column("file_name", sa.String(255)),
        sa.Column("filing_date", sa.Date()),
        sa.Column("receipt_name", sa.String(255)),
        sa.Column("note", sa.Text()),
    )
    op.create_index("ix_psur_report_events_report_number", "tblPSURReportEvents", ["report_number"])


def downgrade():
    raise RuntimeError("Restore the pre-upgrade database backup to remove the PSUR workspace.")
