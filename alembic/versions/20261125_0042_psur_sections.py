"""Replace unused legacy PSUR outlines with the 20-section template."""

from datetime import datetime, timezone
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

from app.psur_sections import LEGACY_SECTIONS, PSUR_SECTIONS_20261125


revision = "20261125_0042"
down_revision = "20261125_0041"
branch_labels = None
depends_on = None

SECTION_WORK_FIELDS = (
    "assigned_to", "reviewed_by", "section_text", "comment", "gpt_prompt",
    "gpt_output_json", "confirmed_by", "confirmed_at", "last_updated_at",
)


def upgrade():
    db = op.get_bind()
    metadata = sa.MetaData()
    plans = sa.Table("tblPSURPlans", metadata, autoload_with=db)
    sections = sa.Table("tblPSURSections", metadata, autoload_with=db)
    reports = sa.Table("tblPSURReportRecords", metadata, autoload_with=db)
    versions = sa.Table("tblPSURReportVersions", metadata, autoload_with=db)
    packages = sa.Table("tblPSURPackageRevisions", metadata, autoload_with=db)
    has_package = sa.exists(
        sa.select(1).select_from(
            reports.join(versions, reports.c.number == versions.c.report_number)
            .join(packages, versions.c.id == packages.c.version_id)
        ).where(reports.c.plan_id == plans.c.psur_plan_id)
    )
    candidates = db.execute(sa.select(plans.c.psur_plan_id, sa.func.lower(plans.c.status)).where(
        plans.c.is_deleted.is_(False), plans.c.psur_type.in_(("PSUR", "PBRER")),
        sa.func.lower(plans.c.status).not_in(("accepted", "archived")), ~has_package,
    )).all()
    now = datetime.now(timezone.utc)
    for plan_id, status in candidates:
        plan_sections = sections.c.psur_plan_id == plan_id
        rows = db.execute(sa.select(sections).where(plan_sections)).mappings().all()
        existing = {row["section_code"]: row["section_title"] for row in rows}
        if rows:
            if existing != dict(LEGACY_SECTIONS) or any(
                row["is_deleted"] or not row["is_active"] or row["version"] != 1
                or row["section_status"] != "Not Started" or row["gpt_generated"] or row["human_confirmed"]
                or any(row[field] is not None for field in SECTION_WORK_FIELDS)
                for row in rows
            ):
                continue
        elif status not in {"planned", "drafting"}:
            continue

        for code, title in PSUR_SECTIONS_20261125:
            if code in existing:
                db.execute(sections.update().where(plan_sections, sections.c.section_code == code).values(
                    section_title=title, updated_at=now, version=sections.c.version + 1,
                ))
            else:
                db.execute(sections.insert().values(
                    psur_section_id=str(uuid4()), psur_plan_id=plan_id, section_code=code,
                    section_title=title, section_status="Not Started", gpt_generated=False,
                    human_confirmed=False, created_at=now, updated_at=now, is_active=True,
                    is_deleted=False, version=1,
                ))
        db.execute(plans.update().where(plans.c.psur_plan_id == plan_id).values(
            updated_at=now, version=plans.c.version + 1,
        ))


def downgrade():
    raise RuntimeError("Restore the pre-upgrade backup to revert the PSUR section template migration.")
