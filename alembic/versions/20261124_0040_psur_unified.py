"""Link PSUR deliveries to the common submission journal."""
import uuid
from datetime import datetime, time

import sqlalchemy as sa
from alembic import op

revision = "20261124_0040"
down_revision = "20261123_0039"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tblPSURReportRecords", sa.Column("scope_provenance", sa.String(20)))
    op.add_column("tblPSURReportRecords", sa.Column("schedule_document_id", sa.String(36)))
    op.add_column("tblPSURReportVersions", sa.Column("regulatory_result", sa.JSON(none_as_null=True)))
    filings = op.create_table(
        "tblPSURFilings",
        sa.Column("submission_id", sa.String(36), sa.ForeignKey("tblSubmissions.id"), primary_key=True),
        sa.Column("report_number", sa.Integer(), sa.ForeignKey("tblPSURReportRecords.number"), nullable=False, index=True),
        sa.Column("version_id", sa.String(36), sa.ForeignKey("tblPSURReportVersions.id")),
        sa.Column("receipt_id", sa.String(36), sa.ForeignKey("tblPSURDocuments.psur_document_id")),
        sa.Column("ais_number", sa.String(50)),
        sa.Column("request_key", sa.String(64), unique=True),
        sa.Column("request_digest", sa.String(64)),
    )
    op.create_table(
        "tblPSURFilingChanges",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("submission_id", sa.String(36), sa.ForeignKey("tblPSURFilings.submission_id"), nullable=False, index=True),
        sa.Column("actor_id", sa.String(36), sa.ForeignKey("tblUsers.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("before", sa.JSON(), nullable=False),
        sa.Column("after", sa.JSON(), nullable=False),
    )
    op.create_table(
        "tblPSURVersionPackages",
        sa.Column("version_id", sa.String(36), sa.ForeignKey("tblPSURReportVersions.id"), primary_key=True),
        sa.Column("author_id", sa.String(36), sa.ForeignKey("tblUsers.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("checksum_sha256", sa.String(64), nullable=False),
    )
    op.create_table(
        "tblPSURPackageDecisions",
        sa.Column("version_id", sa.String(36), sa.ForeignKey("tblPSURVersionPackages.version_id"), primary_key=True),
        sa.Column("author_id", sa.String(36), sa.ForeignKey("tblUsers.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", sa.String(20), nullable=False),
        sa.Column("remarks", sa.Text()),
    )
    db = op.get_bind()
    db.execute(sa.text("UPDATE tblPSURReportRecords SET scope_provenance='confirmed' WHERE scope IS NOT NULL"))
    metadata = sa.MetaData()
    submissions = sa.Table("tblSubmissions", metadata, autoload_with=db)
    reports = sa.Table("tblPSURReportRecords", metadata, autoload_with=db)
    versions = sa.Table("tblPSURReportVersions", metadata, autoload_with=db)
    documents = sa.Table("tblPSURDocuments", metadata, autoload_with=db)
    s, r, v, d = submissions.c, reports.c, versions.c, documents.c
    rows = db.execute(sa.select(s.id, r.number, s.submitted_at, s.submission_number, s.submission_status).join(reports, s.pbrer_id == r.plan_id)).all()
    for entry in rows:
        db.execute(filings.insert().values(submission_id=entry.id, report_number=entry.number,
            ais_number=entry.submission_number if entry.submitted_at and not entry.submission_number.startswith(("SUB-", "PSUR-")) else None,
        ))
    legacy = db.execute(
        sa.select(v.id, v.report_number, v.filing_date, v.receipt_id, v.created_at,
                  r.plan_id, d.uploaded_by)
        .join(reports, v.report_number == r.number)
        .join(documents, sa.and_(v.receipt_id == d.psur_document_id, d.psur_plan_id == r.plan_id))
        .where(v.filing_date.is_not(None), d.is_deleted.is_(False), d.file_path.is_not(None))
    ).all()
    for entry in legacy:
        # An old common-journal date alone does not identify a particular version or receipt.
        # Keep both records for reconciliation unless the old card was the sole source.
        matching = [row for row in rows if row.number == entry.report_number and row.submitted_at
                    and row.submitted_at.date() == entry.filing_date]
        if matching:
            continue
        submission_id = str(uuid.uuid4())
        db.execute(submissions.insert().values(
            id=submission_id, submission_number="PSUR-" + uuid.uuid4().hex,
            submission_object_type="pbrer", pbrer_id=entry.plan_id, recipient_type="regulator",
            submission_type="psur", submission_status="acknowledged",
            submitted_at=datetime.combine(entry.filing_date, time.min),
            submitted_by_user_id=entry.uploaded_by, created_at=entry.created_at,
            updated_at=entry.created_at, version=1, is_active=True, is_deleted=False,
        ))
        db.execute(filings.insert().values(
            submission_id=submission_id, report_number=entry.report_number,
            version_id=entry.id, receipt_id=entry.receipt_id,
        ))


def downgrade():
    raise RuntimeError("Restore the verified pre-upgrade backup to revert PSUR filing consolidation.")
