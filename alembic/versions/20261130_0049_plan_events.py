"""Store event type and approximate deadlines in the PV plan."""

import sqlalchemy as sa
from alembic import op

revision = "20261130_0049"
down_revision = "20261130_0048"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"]: column for column in sa.inspect(op.get_bind()).get_columns("tblTasks")}
    for name, length in (("plan_event_type", 20), ("due_precision", 10)):
        existing = columns.get(name)
        if existing is None:
            op.add_column("tblTasks", sa.Column(name, sa.String(length), nullable=True))
        elif not existing["nullable"] or not isinstance(existing["type"], sa.String) or existing["type"].length != length:
            raise RuntimeError(f"Review the existing task column: {name}.")


def downgrade():
    op.drop_column("tblTasks", "due_precision")
    op.drop_column("tblTasks", "plan_event_type")
