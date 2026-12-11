"""Allow several international registration dates per substance and one choice per product."""

import sqlalchemy as sa
from alembic import op

revision = "20261201_0051"
down_revision = "20261201_0050"
branch_labels = None
depends_on = None

DATE_TABLE = "tblSubstanceRegistrationDates"
PRODUCT_TABLE = "tblProducts"
CHOICE_COLUMN = "international_registration_date_id"
CHOICE_INDEX = "ix_tblProducts_international_registration_date_id"


def has_foreign_key(inspector, table, column, target):
    return any(
        key["constrained_columns"] == [column]
        and key["referred_table"] == target
        and key["referred_columns"] == ["id"]
        for key in inspector.get_foreign_keys(table)
    )


def upgrade():
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    date_columns = (
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("substance_id", sa.String(36), sa.ForeignKey("tblSubstances.id"), nullable=False),
        sa.Column("registration_date", sa.Date(), nullable=False),
    )
    if not inspector.has_table(DATE_TABLE):
        op.create_table(
            DATE_TABLE,
            *date_columns,
            sa.UniqueConstraint("substance_id", "registration_date", name="uq_substance_registration_date"),
        )
    else:
        actual = {column["name"]: column for column in inspector.get_columns(DATE_TABLE)}
        for column in date_columns:
            existing = actual.get(column.name)
            if (not existing or existing["nullable"]
                    or existing["type"]._type_affinity is not column.type._type_affinity
                    or getattr(existing["type"], "length", None) != getattr(column.type, "length", None)):
                raise RuntimeError(f"Review existing registration date column: {column.name}")
        unique = inspector.get_unique_constraints(DATE_TABLE)
        if (inspector.get_pk_constraint(DATE_TABLE)["constrained_columns"] != ["id"]
                or not any(key["column_names"] == ["substance_id", "registration_date"] for key in unique)
                or not has_foreign_key(inspector, DATE_TABLE, "substance_id", "tblSubstances")):
            raise RuntimeError("Review existing substance registration date constraints.")

    choice = next((column for column in inspector.get_columns(PRODUCT_TABLE)
                   if column["name"] == CHOICE_COLUMN), None)
    if choice is not None:
        if (not choice["nullable"] or not isinstance(choice["type"], sa.String)
                or choice["type"].length != 36):
            raise RuntimeError("Review the existing product registration date column.")

    existing_keys = [key for key in inspector.get_foreign_keys(PRODUCT_TABLE)
                     if CHOICE_COLUMN in key["constrained_columns"]]
    if existing_keys and not has_foreign_key(inspector, PRODUCT_TABLE, CHOICE_COLUMN, DATE_TABLE):
        raise RuntimeError("Review the existing product registration date foreign key.")
    if choice is None or not existing_keys:
        with op.batch_alter_table(PRODUCT_TABLE) as batch:
            if choice is None:
                batch.add_column(sa.Column(CHOICE_COLUMN, sa.String(36), nullable=True))
            if not existing_keys:
                batch.create_foreign_key("fk_product_registration_date", DATE_TABLE, [CHOICE_COLUMN], ["id"])

    index = next((index for index in inspector.get_indexes(PRODUCT_TABLE) if index["name"] == CHOICE_INDEX), None)
    if index is None:
        op.create_index(CHOICE_INDEX, PRODUCT_TABLE, [CHOICE_COLUMN])
    elif index["unique"] or index["column_names"] != [CHOICE_COLUMN]:
        raise RuntimeError("Review the existing product registration date index.")


def downgrade():
    raise RuntimeError("Export international registration dates and product assignments before downgrading.")
