"""Persist ICSR form snapshots and requests for clarification."""

import sqlalchemy as sa
from alembic import op


revision = "20261207_0064"
down_revision = "20261205_0063"
branch_labels = None
depends_on = None


def record_columns():
    return (
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_by", sa.String(36)),
        sa.Column("delete_reason", sa.Text()),
        sa.Column("version", sa.Integer(), nullable=False),
    )


def upgrade():
    op.create_table(
        "tblIcsrFormDrafts", *record_columns(),
        sa.Column("case_id", sa.String(36), sa.ForeignKey("tblCases.id"), nullable=False),
        sa.Column("followup_id", sa.String(36), sa.ForeignKey("tblFollowUps.id")),
        sa.Column("template_code", sa.String(40), nullable=False),
        sa.Column("partner_id", sa.String(36), sa.ForeignKey("tblPartners.id")),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("values", sa.JSON(), nullable=False),
        sa.Column("source_values", sa.JSON(), nullable=False),
        sa.CheckConstraint("status IN ('draft', 'prepared')", name="ck_icsr_form_status"),
    )
    op.create_index("ix_tblIcsrFormDrafts_case_id", "tblIcsrFormDrafts", ["case_id"])
    op.create_table(
        "tblCaseClarifications", *record_columns(),
        sa.Column("case_id", sa.String(36), sa.ForeignKey("tblCases.id"), nullable=False),
        sa.Column("recipient", sa.String(255), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("sent_on", sa.Date(), nullable=False),
        sa.Column("due_on", sa.Date()),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("resolution", sa.Text()),
        sa.Column("attempts", sa.JSON(), nullable=False),
        sa.CheckConstraint(
            "status IN ('waiting', 'partial', 'answered', 'closed_without_reply')",
            name="ck_case_clarification_status",
        ),
    )
    op.create_index("ix_tblCaseClarifications_case_id", "tblCaseClarifications", ["case_id"])
    op.create_table(
        "tblCaseClarificationReplies",
        sa.Column("clarification_id", sa.String(36), sa.ForeignKey("tblCaseClarifications.id"), primary_key=True),
        sa.Column("followup_id", sa.String(36), sa.ForeignKey("tblFollowUps.id"), primary_key=True),
    )
    op.create_index("ix_tblCaseClarificationReplies_followup_id", "tblCaseClarificationReplies", ["followup_id"])


def downgrade():
    op.drop_table("tblCaseClarificationReplies")
    op.drop_table("tblCaseClarifications")
    op.drop_table("tblIcsrFormDrafts")
