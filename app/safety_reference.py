from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app import crud
from app.audit import log_audit
from app.models import (
    Attachment,
    DocumentVersion,
    PSURSafetyReference,
    SafetyReferenceDocument,
    SafetyReferenceFile,
    SafetyReferenceRevision,
)
from app.psur_workspace import registration_key, report_scope

REGISTER_PATH = "/safety-reference"
ATTACHMENT_OBJECT = "SafetyReferenceRevision"
ANNEX = "Приложение З-3"
KINDS = {
    "smpc": "ОХЛП",
    "leaflet": "ЛВ",
    "instruction": "ИМП",
    "core": "CCDS/CCSI",
    "other": "Другое",
}
STATUSES = {"active": "Действующая", "draft": "Проект", "archived": "Архивная"}


def reference_documents(
    db: Session, product_ids: set[str], *, psmf: bool = False, include_deleted_products: bool = False,
) -> list[SafetyReferenceDocument]:
    files = selectinload(SafetyReferenceDocument.revisions).selectinload(SafetyReferenceRevision.files)
    if psmf:
        files = files.joinedload(SafetyReferenceFile.document_version).joinedload(DocumentVersion.attachment)
        files = files.selectinload(Attachment.psmf_links)
    else:
        files = files.joinedload(SafetyReferenceFile.document_version)
    statement = select(SafetyReferenceDocument).options(
        joinedload(SafetyReferenceDocument.product),
        joinedload(SafetyReferenceDocument.registration),
        files,
    ).where(SafetyReferenceDocument.product_id.in_(product_ids))
    if not include_deleted_products:
        statement = statement.where(SafetyReferenceDocument.product.has(is_deleted=False))
    return sorted(db.scalars(statement), key=lambda row: (
        row.product.product_name.casefold(), row.title.casefold(), row.country_code,
        row.registration.registration_number if row.registration else "",
    ))


def set_revision_status(db: Session, document: SafetyReferenceDocument, revision: SafetyReferenceRevision,
                        new_status: str, actor_id: str) -> None:
    if revision.status == new_status:
        return
    previous = document.active_revision
    if new_status == "active" and previous is not None and previous is not revision:
        set_revision_status(db, document, previous, "archived", actor_id)
        db.flush()
    log_audit(db, entity_type=ATTACHMENT_OBJECT, entity_id=revision.id, action="status_change",
              field_name="status", old_value=revision.status, new_value=new_status,
              user_id=actor_id, source_module="SafetyReference")
    revision.status = new_status


def report_references(db: Session, report, *, scope=None, successors=()) -> dict:
    if scope is None:
        products = {product.id: product for product in crud.list_products(db)}
        scope = report_scope(report, products)
    saved = set(db.scalars(select(PSURSafetyReference.revision_id).where(
        PSURSafetyReference.plan_id == report.plan_id)))
    product_ids = {item["product_id"] for item in (*scope, *successors)}
    if saved:
        product_ids.update(db.scalars(
            select(SafetyReferenceDocument.product_id).join(SafetyReferenceRevision)
            .where(SafetyReferenceRevision.id.in_(saved))))
    documents = reference_documents(db, product_ids, include_deleted_products=bool(saved))
    period_start = report.plan.reporting_period_start
    period_end = report.plan.reporting_period_end
    cutoff = report.plan.data_lock_point or period_end
    entries = []
    selectable = set()
    for document in documents:
        matches_scope = any(scope_matches(document, item) for item in scope)
        successor = next((item for item in successors if scope_matches(document, item)), None)
        revisions = [row for row in document.revisions if
                     row.id in saved or (matches_scope and row.status != "draft")]
        if not revisions and not (successor and document.active_revision):
            continue
        dated = sorted(
            (row for row in revisions if row.status != "draft" and row.effective_from),
            key=lambda row: (row.effective_from, row.number), reverse=True,
        )
        applicable = next((row for row in dated if cutoff and row.effective_from <= cutoff), None)
        if applicable and applicable.effective_until and applicable.effective_until < cutoff:
            applicable = None
        changes = [row for row in dated if matches_scope and period_start and period_end
                   and period_start <= row.effective_from <= period_end]
        selectable.update(row.id for row in revisions)
        entries.append(dict(document=document, revisions=revisions, candidate=applicable,
                            changes=changes, matches_scope=matches_scope, successor=successor))
    return dict(entries=entries, saved=saved, selectable=selectable, cutoff=cutoff)


def scope_matches(document: SafetyReferenceDocument, item: dict) -> bool:
    if document.product_id != item["product_id"]:
        return False
    country = (item.get("country") or "").strip().upper()
    number = item.get("registration", "")
    if country and document.country_code and country != document.country_code:
        return False
    if number and document.registration:
        return registration_key(number, country) == registration_key(
            document.registration.registration_number, country)
    return True
