"""Update unused working sections after an internal package decision."""

from datetime import datetime, timezone
from uuid import uuid4

import sqlalchemy as sa
from alembic import op

from app.psur_sections import LEGACY_SECTIONS, PSUR_SECTIONS_20261125


revision = "20261125_0043"
down_revision = "20261125_0042"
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
    decisions = sa.Table("tblPSURPackageRevisionDecisions", metadata, autoload_with=db)
    filings = sa.Table("tblPSURFilings", metadata, autoload_with=db)

    newer_version = versions.alias()
    newer_package = packages.alias()
    candidates = db.scalars(sa.select(plans.c.psur_plan_id).select_from(
        plans.join(reports, reports.c.plan_id == plans.c.psur_plan_id)
        .join(versions, versions.c.report_number == reports.c.number)
        .join(packages, packages.c.version_id == versions.c.id)
        .join(decisions, sa.and_(decisions.c.version_id == packages.c.version_id,
                                decisions.c.revision == packages.c.revision))
    ).where(
        plans.c.is_deleted.is_(False), plans.c.psur_type.in_(("PSUR", "PBRER")),
        sa.func.lower(plans.c.status) == "drafting", versions.c.status == "drafting",
        decisions.c.result.in_(("approved", "rework")),
        ~sa.exists().where(newer_version.c.report_number == reports.c.number,
                           newer_version.c.number > versions.c.number),
        ~sa.exists().where(newer_package.c.version_id == versions.c.id,
                           newer_package.c.revision > packages.c.revision),
        ~sa.exists().where(filings.c.report_number == reports.c.number),
    )).all()

    now = datetime.now(timezone.utc)
    legacy = dict(LEGACY_SECTIONS)
    for plan_id in candidates:
        plan_sections = sections.c.psur_plan_id == plan_id
        rows = db.execute(sa.select(sections).where(plan_sections)).mappings().all()
        if {row["section_code"]: row["section_title"] for row in rows} != legacy or any(
            row["is_deleted"] or not row["is_active"] or row["version"] != 1
            or row["section_status"] != "Not Started" or row["gpt_generated"] or row["human_confirmed"]
            or any(row[field] is not None for field in SECTION_WORK_FIELDS)
            for row in rows
        ):
            continue

        # The submitted-for-review package has its own section snapshot and checksum.
        for code, title in PSUR_SECTIONS_20261125:
            if code in legacy:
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
    raise RuntimeError("Restore the pre-upgrade backup to revert the PSUR working section migration.")
