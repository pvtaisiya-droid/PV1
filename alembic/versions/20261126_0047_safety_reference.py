"""Add the safety reference register and pinned PSUR source revisions."""

from alembic import op
import sqlalchemy as sa

revision = "20261126_0047"
down_revision = "20261126_0046"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tblSafetyReferenceDocuments",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("product_id", sa.String(36), sa.ForeignKey("tblProducts.id"), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("title_key", sa.String(512), nullable=False),
        sa.Column("country_code", sa.String(2), nullable=False),
        sa.Column("registration_id", sa.String(36), sa.ForeignKey("tblProductRegistrationCertificates.id")),
        sa.Column("registration_key", sa.String(36), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.UniqueConstraint("product_id", "kind", "title_key", "country_code", "registration_key",
                            name="uq_safety_reference_scope"),
    )
    op.create_table(
        "tblSafetyReferenceRevisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("document_id", sa.String(36), sa.ForeignKey("tblSafetyReferenceDocuments.id"), nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("label", sa.String(50), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("effective_from", sa.Date),
        sa.Column("effective_until", sa.Date),
        sa.Column("source", sa.String(255)),
        sa.Column("change_summary", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("tblUsers.id")),
        sa.UniqueConstraint("document_id", "number", name="uq_safety_reference_number"),
        sa.UniqueConstraint("document_id", "label", name="uq_safety_reference_label"),
        sa.CheckConstraint("status IN ('active', 'draft', 'archived')", name="ck_safety_reference_status"),
    )
    op.create_index(
        "uq_safety_reference_active", "tblSafetyReferenceRevisions", ["document_id"], unique=True,
        sqlite_where=sa.text("status = 'active'"), postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "tblSafetyReferenceFiles",
        sa.Column("document_version_id", sa.String(36), sa.ForeignKey("tblDocumentVersions.id"), primary_key=True),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("tblSafetyReferenceRevisions.id"), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.UniqueConstraint("revision_id", "position", name="uq_safety_reference_file_position"),
    )
    op.create_table(
        "tblPSURSafetyReferences",
        sa.Column("plan_id", sa.String(36), sa.ForeignKey("tblPSURPlans.psur_plan_id"), primary_key=True),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("tblSafetyReferenceRevisions.id"), primary_key=True),
    )


def downgrade():
    raise RuntimeError("Restore the pre-upgrade backup to preserve the safety reference register.")
