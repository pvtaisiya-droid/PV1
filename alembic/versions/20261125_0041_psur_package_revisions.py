"""Preserve multiple approval rounds within one PSUR version."""

import sqlalchemy as sa
from alembic import op

revision = "20261125_0041"
down_revision = "20261124_0040"
branch_labels = None
depends_on = None


def upgrade():
    packages = op.create_table(
        "tblPSURPackageRevisions",
        sa.Column("version_id", sa.String(36), sa.ForeignKey("tblPSURReportVersions.id"), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("author_id", sa.String(36), sa.ForeignKey("tblUsers.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("checksum_sha256", sa.String(64), nullable=False),
    )
    decisions = op.create_table(
        "tblPSURPackageRevisionDecisions",
        sa.Column("version_id", sa.String(36), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("author_id", sa.String(36), sa.ForeignKey("tblUsers.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", sa.String(20), nullable=False),
        sa.Column("remarks", sa.Text()),
        sa.ForeignKeyConstraint(["version_id", "revision"], ["tblPSURPackageRevisions.version_id", "tblPSURPackageRevisions.revision"]),
    )
    db = op.get_bind()
    old_metadata = sa.MetaData()
    for source, target in (("tblPSURVersionPackages", packages), ("tblPSURPackageDecisions", decisions)):
        old = sa.Table(source, old_metadata, autoload_with=db)
        db.execute(target.insert().from_select(
            ["revision", *old.c.keys()], sa.select(sa.literal(1), *old.c),
        ))
    op.drop_table("tblPSURPackageDecisions")
    op.drop_table("tblPSURVersionPackages")


def downgrade():
    raise RuntimeError("Restore the pre-upgrade backup to revert PSUR package revisions.")
