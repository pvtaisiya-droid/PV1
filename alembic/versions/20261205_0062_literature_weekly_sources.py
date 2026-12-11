"""Store weekly literature monitoring decisions by source."""

import sqlalchemy as sa
from alembic import op


revision = "20261205_0062"
down_revision = "20261205_0061"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tblLiteratureWeeklySources",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("source_key", sa.String(64), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("composition", sa.JSON(), nullable=False),
        sa.Column("outcomes", sa.JSON(), nullable=False),
        sa.Column("last_action", sa.JSON(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("week_start", "source_key", name="uq_literature_weekly_source"),
    )


def downgrade():
    if op.get_bind().execute(sa.text('SELECT 1 FROM "tblLiteratureWeeklySources" LIMIT 1')).first():
        raise RuntimeError("Export weekly literature monitoring records before downgrading.")
    op.drop_table("tblLiteratureWeeklySources")
