"""Freeze an exact PSUR package with the existing immutable document versions."""
import json

from sqlalchemy import event, inspect, select
from starlette.datastructures import UploadFile

from app import crud
from app.audit import log_audit
from app.clinical_revision import digest, snapshot
from app.clinical_values import dump
from app.models import DocumentVersion, PSURPackageDecision, PSURPackageRemoval, PSURVersionPackage
from app.psur_workspace import report_holder, report_scope, scope_source, version_documents
from app.routers.placeholders import resolve_document_path, store_document_file


def columns(row):
    return {prop.key: getattr(row, prop.key) for prop in inspect(type(row)).column_attrs}


def pin_file(db, report, version, document, actor_id):
    name = document.file_name
    source = resolve_document_path(document.file_path)
    if not source or not source.is_file() or document.psur_plan_id != report.plan_id:
        raise ValueError(f"Файл отсутствует в хранилище: {name}.")
    with source.open("rb") as stream:
        copied = store_document_file(UploadFile(stream, filename=name))
    attachment = crud.create_attachment(
        db, file_name=name, document_type="PSUR", related_object_type="PSURReportVersion",
        related_object_id=version.id, uploaded_by_user_id=actor_id, commit=False, **copied,
    )
    fixed = db.scalar(select(DocumentVersion).where(DocumentVersion.attachment_id == attachment.id))
    return {
        "document_id": document.id, "document_version_id": fixed.id, "name": name,
        "type": document.document_type, "sha256": fixed.checksum_sha256, "size": fixed.file_size_bytes,
    }


def freeze_package(db, report, version, actor_id, purpose):
    if not version.document or version.document.psur_plan_id != report.plan_id:
        raise ValueError("Сначала загрузите файл версии ПООБ.")
    if purpose not in {"approval", "filing"}:
        raise ValueError("Неизвестное назначение комплекта.")
    db.flush()
    plan = report.plan
    catalog = {product.id: product for product in crud.list_products(db)}
    scope = report_scope(report, catalog)
    holder = report_holder(report, catalog)
    cases = []
    for link in sorted(plan.psur_cases, key=lambda row: row.id):
        if link.is_deleted:
            continue
        if link.case_included and (link.assessment_comment or "").startswith("Требует проверки:"):
            raise ValueError("Уточните неоднозначный отбор ИСНР перед закреплением комплекта.")
        clinical = snapshot(db, link.case_id) if link.case_included else None
        cases.append({"selection": columns(link), "clinical": clinical, "sha256": digest(clinical) if clinical else None})
    active_files = {item.id: item for item in version_documents(report, version)}
    materials = {
        item.id: item for item in plan.documents
        if not item.is_deleted and item.document_type not in {"Submission Confirmation", "Regulatory decision", "Filed Report"}
        and not item.version_number
    }
    materials.update(active_files)
    for request in plan.partner_requests:
        if not request.is_deleted and request.document and not request.document.is_deleted:
            materials[request.document.id] = request.document
    files = [pin_file(db, report, version, item, actor_id) for item in sorted(materials.values(), key=lambda item: item.id)
             if item.file_path or item.id in active_files]
    contents = dict(schema="pv1-psur-package-1", purpose=purpose, report=report.number,
                    version=version.number, official_number=report.official_number,
                    holder={"id": holder.id, "name": holder.partner_name, "code": holder.partner_code} if holder else None,
                    substance=columns(plan.active_substance), scope=scope, scope_source=scope_source(report, scope),
                    plan=columns(plan), cases=cases,
                    sections=[columns(row) for row in sorted(plan.sections, key=lambda row: row.id) if not row.is_deleted],
                    requests=[columns(row) for row in sorted(plan.partner_requests, key=lambda row: row.id) if not row.is_deleted],
                    materials=[columns(row) for row in sorted(materials.values(), key=lambda row: row.id)],
                    version_file_ids=list(active_files), files=files)
    revision = version.packages[-1].revision + 1 if version.packages else 1
    package = PSURVersionPackage(version_id=version.id, revision=revision, author_id=actor_id,
                                 manifest=json.loads(dump(contents)), checksum_sha256=digest(contents))
    version.packages.append(package)
    plan.version += 1
    log_audit(db, entity_type="PSURPlan", entity_id=plan.id, action="psur_package_frozen", field_name="package",
              new_value={"version": version.number, "purpose": purpose, "sha256": package.checksum_sha256}, user_id=actor_id)
    return package


def decide_package(db, report, version, actor_id, result, remarks):
    package = version.package
    if not package or package.manifest["purpose"] != "approval" or package.decision:
        raise ValueError("У версии нет комплекта, ожидающего согласования.")
    reviewer = package.manifest["plan"]["reviewer_user_id"]
    if reviewer and actor_id != reviewer:
        raise ValueError("Решение сохраняет назначенный согласующий.")
    if result not in {"approved", "rework"} or (result == "rework" and not remarks.strip()):
        raise ValueError("Укажите решение и причину возврата на доработку.")
    package.decision = PSURPackageDecision(author_id=actor_id, result=result, remarks=remarks.strip() or None)
    report.plan.version += 1
    log_audit(db, entity_type="PSURPlan", entity_id=report.plan_id, action="psur_package_decided", field_name="package",
              new_value={"version": version.number, "sha256": package.checksum_sha256, "decision": result}, user_id=actor_id)


def require_ready_package(db, report, version, actor_id):
    package = version.package
    if package and package.manifest["purpose"] == "approval" and (
        not package.decision or package.decision.result != "approved" or not package_matches_files(report, version)
    ):
        raise ValueError("Перед подачей согласуйте текущую редакцию комплекта.")
    return package or freeze_package(db, report, version, actor_id, "filing")


def package_matches_files(report, version):
    manifest = version.package.manifest
    current = [item.id for item in version_documents(report, version)]
    if "version_file_ids" in manifest:
        return current == manifest["version_file_ids"]
    return len(current) == 1 and any(item["document_id"] == current[0] for item in manifest["files"])


def can_submit_package(report, version):
    if version is not report.latest or report.status != "drafting" or not version.document:
        return False
    package = version.package
    return not package or (
        package.manifest["purpose"] == "approval" and package.decision
        and (package.decision.result == "rework" or not package_matches_files(report, version))
    )


def can_remove_package(report, version, package):
    return (package.removal is None and package.manifest["purpose"] == "approval"
            and version.status in {"planned", "drafting"}
            and not any(filing.version_id == version.id for filing in report.filing_records))


def prevent_package_mutation(mapper, connection, row):
    raise ValueError("Закреплённый комплект и решение нельзя изменить.")


def prevent_scalar_update(mapper, connection, row):
    state = inspect(row)
    if any(state.attrs[column.key].history.has_changes() for column in mapper.column_attrs):
        prevent_package_mutation(mapper, connection, row)


for model in (PSURVersionPackage, PSURPackageDecision, PSURPackageRemoval):
    event.listen(model, "before_update", prevent_scalar_update)
    event.listen(model, "before_delete", prevent_package_mutation)
