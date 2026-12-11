"""Add persistent risk management plan cards."""

import sqlalchemy as sa
from alembic import op

revision = "20261201_0052"
down_revision = "20261201_0051"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tblRiskManagementPlans",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_by", sa.String(36)),
        sa.Column("delete_reason", sa.Text()),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("inn", sa.String(255), nullable=False),
        sa.Column("holder_id", sa.String(36), sa.ForeignKey("tblPartners.id"), nullable=False),
        sa.Column("holder_name", sa.String(255), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
    )
    op.create_index("ix_tblRiskManagementPlans_holder_id", "tblRiskManagementPlans", ["holder_id"])


def downgrade():
    if op.get_bind().execute(sa.text('SELECT 1 FROM "tblRiskManagementPlans" LIMIT 1')).first():
        raise RuntimeError("Export RMP records and their documents before downgrading.")
    op.drop_table("tblRiskManagementPlans")
