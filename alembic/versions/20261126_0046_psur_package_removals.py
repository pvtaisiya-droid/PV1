"""Record removal of PSUR approval packages without changing their snapshots."""

from alembic import op
import sqlalchemy as sa


revision = "20261126_0046"
down_revision = "20261126_0045"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tblPSURPackageRevisionRemovals",
        sa.Column("version_id", sa.String(36), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("actor_id", sa.String(36), sa.ForeignKey("tblUsers.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id", "revision"], ["tblPSURPackageRevisions.version_id", "tblPSURPackageRevisions.revision"],
        ),
    )


def downgrade():
    raise RuntimeError("Restore the pre-upgrade backup to preserve package removal history.")
