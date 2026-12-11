"""Use active and archived as the two partner statuses."""

from datetime import datetime, timezone
from uuid import uuid4

import sqlalchemy as sa
from alembic import op


revision = "20261201_0050"
down_revision = "20261130_0049"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    metadata = sa.MetaData()
    partners = sa.Table("tblPartners", metadata, autoload_with=connection)
    legacy = partners.c.partner_type == "registration_in_progress"
    ids = connection.execute(sa.select(partners.c.id).where(legacy)).scalars().all()
    if not ids:
        return
    now = datetime.now(timezone.utc)
    connection.execute(partners.update().where(legacy).values(
        partner_type="fn", version=partners.c.version + 1, updated_at=now,
    ))
    audit = sa.Table("tblAuditTrail", metadata, autoload_with=connection)
    connection.execute(audit.insert(), [
        {
            "id": str(uuid4()), "version": 1, "is_active": True, "is_deleted": False,
            "created_at": now, "updated_at": now, "timestamp": now, "changed_at": now,
            "entity_type": "Partner", "entity_id": partner_id, "action": "migration",
            "field_name": "partner_type", "old_value": "registration_in_progress",
            "new_value": "fn", "source_module": "Partners", "change_reason": revision,
        }
        for partner_id in ids
    ])


def downgrade():
    # Older versions accept active status. Retain the data decision and its audit history.
    pass
