"""PSUR register, holder planning, controlled files and submission history."""

from collections import defaultdict
from contextlib import ExitStack
from datetime import date
from hashlib import file_digest
from pathlib import Path
import re
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app import crud, schemas
from app.audit import log_audit
from app.auth import require_any_permission, require_permission
from app.concurrency import PSUR_INPUTS, lock_snapshot_inputs, protect_record, require_version, snapshot_token
from app.database import get_db
from app.models import (
    DocumentVersion, Partner, PSURDocument, PSURPackageRemoval, PSURPlan, PSURProduct,
    PSURReport, PSURReportVersion, PSURSafetyReference, User, new_uuid, utcnow,
)
from app.product_register import normalized_text
from app.psur_workspace import (
    DELETE_REASONS, PLAN_REASONS, PLAN_STATUS, add_event, case_decision, date_label, holder_catalog, matches_holder, period_label,
    plan_subjects, report_holder, report_kind, report_label, report_query, report_scope, scope_key, status_label,
    preparation_locked, preparation_url, registration_successors, scope_source, substance_name, version_documents, version_upload_mode,
    VERSION_ATTACHMENT_TYPE, workspace_register,
)
from app.psur_filings import (
    DELIVERY_STATES, begin_filing_write, filing_replay, filing_result, filing_values, primary_filing,
    request_digest, save_filing, snapshot_filing_file_ids,
)
from app.psur_packages import can_remove_package, can_submit_package, decide_package, freeze_package, require_ready_package
from app.psur_history_export import build_psur_history_workbook
from app.psur_registrations import report_registrations
from app.routers.placeholders import resolve_document_path, store_document_file, validate_upload_name
from app.safety_reference import KINDS as REFERENCE_KINDS, report_references
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import redirect_with_message
from app.unit_of_work import atomic_write


router = APIRouter()
ROOT = "/psur"
PACKAGE_INPUTS = PSUR_INPUTS + ("PSURPlan", "PSURReport", "PSURReportVersion", "PSURCase", "PSURSection", "PSURDocument", "DocumentVersion")
PLAN_INPUTS = ("PSURReport", "PSURPlan", "Partner", "Product", "ProductRegistrationCertificate", "ProductSubstance", "Substance")
FINAL_REPORT_EXTENSIONS = {".pdf", ".doc", ".docx"}
FORMAT = {
    "day": date_label, "period": period_label, "stage": status_label, "report_label": report_label,
    "primary_filing": primary_filing, "filing_result": filing_result,
    "upload_mode": version_upload_mode, "can_submit_package": can_submit_package, "version_documents": version_documents,
    "can_remove_package": can_remove_package,
}
TRANSITIONS = {
    "planned": ("planned", "drafting", "submitted"),
    "drafting": ("drafting", "submitted"),
    "submitted": ("submitted", "accepted", "rejected"),
    "accepted": ("accepted",),
    "rejected": ("rejected",),
}
PREPARATION_SECTIONS = {
    "cases": "Случаи ИСНР", "requests": "Запросы партнёрам", "sections": "Разделы отчёта",
    "materials": "Материалы", "tasks": "Задачи",
}


def render(request, name, **context):
    return templates.TemplateResponse(request, name, {
        "active_page": "psur", "hide_page_guide": True, "message": request.query_params.get("message"),
        "validation": request.query_params.get("validation"), **FORMAT, **context,
    })


def report_url(report):
    return f"{ROOT}/reports/{report.number}"


def get_report(db, number, *, include_duplicate=False):
    report = db.scalar(report_query().where(PSURReport.number == number))
    if not report or (report.duplicate_of and not include_duplicate):
        raise HTTPException(404, "Отчёт не найден.")
    return report


def plan_entries(db, holder):
    entries = workspace_register(db, holder, plan_only=True)
    return sorted(entries, key=lambda entry: (
        entry["report"].plan.due_date_submission or date.max, entry["report"].number,
    ))


def plan_register(db, holder, holder_search, include_archived, substance="", product=""):
    entries = workspace_register(
        db, holder, substance, product, plan_only=True, holder_search="" if holder else holder_search,
        include_archived=include_archived,
    )
    if not holder and not include_archived:
        entries = [entry for entry in entries if not entry["holder"] or entry["holder"].partner_type != "archive"]
    return entries


def filtered_url(**filters):
    query = urlencode({key: value for key, value in filters.items() if value})
    return f"{ROOT}?{query}" if query else ROOT


@router.get(ROOT, response_class=HTMLResponse)
def psur_workspace(
    request: Request, holder: str = "", holder_search: str = "", include_archived: bool = False,
    substance: str = "", search: str = "", status: str = "", expand: bool = False, ready: bool = False,
    db: Session = Depends(get_db),
):
    holders = crud.list_partners(db)
    terms = normalized_text(holder_search).split()
    if not holder and terms:
        matching_holders = [
            partner for partner in holders if matches_holder(partner, terms, include_archived=include_archived)
        ]
        if len(matching_holders) == 1:
            holder = matching_holders[0].id
    catalog = plan_register(db, holder, holder_search, include_archived)
    substances = {entry["report"].plan.active_substance_id: entry["inn"] for entry in catalog}
    entries = [entry for entry in catalog if not substance or entry["report"].plan.active_substance_id == substance]
    if ready:
        require_permission("upload")(request)
        require_any_permission("create", "edit")(request)
        return render(request, "psur_ready.html", entries=entries, holder=holder, substance=substance)
    subjects = plan_subjects(entries, date.today(), search, status)
    groups = defaultdict(list)
    for subject in subjects:
        partner = subject["holder"]
        key = (partner.partner_name, partner.partner_code, partner.id) if partner else ("Держатель не указан", "", "")
        groups[key].append(subject)
    export_filters = {"holder": holder} if holder else {"holder_search": holder_search}
    if include_archived:
        export_filters["include_archived"] = "true"
    export_filters.update({key: value for key, value in dict(substance=substance, search=search, status=status).items()
                           if value})
    return render(
        request, "psur_workspace.html", has_plan=bool(catalog), has_results=bool(subjects), holders=holders, expand=expand,
        substances=sorted(substances.items(), key=lambda item: normalized_text(item[1])),
        filters={"holder": holder, "holder_search": holder_search, "include_archived": include_archived,
                 "substance": substance, "search": search, "status": status},
        groups=sorted(groups.items(), key=lambda group: group[0][0].casefold()),
        export_query=urlencode({"tab": "plans", **export_filters}),
        today=date.today(),
    )


@router.get(f"{ROOT}/export.xlsx", dependencies=[Depends(require_permission("export"))])
def export_psur_workspace(
    holder: str = "", substance: str = "", product: str = "", search: str = "",
    tab: str = "", holder_search: str = "", include_archived: bool = False, status: str = "",
    db: Session = Depends(get_db),
):
    if tab == "plans":
        entries = plan_register(db, holder, holder_search, include_archived, substance, product)
        matches = plan_subjects(entries, date.today(), search, status)
        entries = sorted((entry for subject in matches for entry in subject["entries"]),
                         key=lambda entry: entry["report"].number)
    else:
        entries = workspace_register(
            db, holder, substance, product, search, holder_search="" if holder else holder_search,
            include_archived=include_archived,
        )
    if not entries:
        raise HTTPException(404, "По выбранным фильтрам отчётов нет.")
    register = [[
        "№ отчёта", "Вид", "Держатель", "Препараты", "МНН", "РУ, формы и дозировки",
        "Начало периода", "Конец периода", "Дата отсечения", "Плановая подача",
        "Первая подача", "Версия", "Текущий статус",
    ]]
    history = [[
        "№ отчёта", "Вид", "Версия", "Дата события", "Статус до", "Статус после",
        "Файл версии", "Дата подачи", "Подтверждение РЗН", "Примечание",
    ]]
    for entry in entries:
        report, holder_row = entry["report"], entry["holder"]
        plan, scope = report.plan, entry["scope"]
        number = report.official_number
        versions = ", ".join(map(str, report.version_numbers)) if report.recorded_versions else (
            report.latest.number if report.latest else None
        )
        register.append([
            number, report_kind(report), holder_row.partner_name if holder_row else "",
            " / ".join(dict.fromkeys(item["product_name"] for item in scope)), entry["inn"],
            "\n".join(" · ".join(filter(None, (item["product_name"], item["registration"], item["form"]))) for item in scope),
            plan.reporting_period_start, plan.reporting_period_end, plan.data_lock_point, plan.due_date_submission,
            report.first_confirmed_filing.filing_date if report.first_confirmed_filing else None, versions,
            status_label(report.status),
        ])
        for event in report.events:
            if event.note and event.note.startswith(("Подача в Росздравнадзор", "Дата подачи изменена")) and event.filing_date:
                continue
            history.append([
                number, report_kind(report), event.version.number if event.version else None,
                event.event_date, status_label(event.status_before) if event.status_before else "", status_label(event.status_after),
                event.file_name, event.filing_date, event.receipt_name, event.note,
            ])
        for filing in report.filings:
            submission = filing.submission
            history.append([
                number, report_kind(report), filing.version.number if filing.version else "Версия не установлена",
                submission.created_at.date(), "", status_label("submitted") if submission.submission_status != "failed" else "",
                "\n".join(document.file_name for document in filing.report_documents) if filing.report_documents else (
                    filing.version.document.file_name if filing.version and filing.version.document else ""
                ),
                filing.filing_date, filing.receipt.file_name if filing.confirmed else "",
                " · ".join(filter(None, (
                    DELIVERY_STATES.get(submission.submission_status, submission.submission_status),
                    f"АИС {filing.ais_number}" if filing.ais_number else "",
                    submission.acknowledgement_code,
                ))),
            ])
    content = build_psur_history_workbook(register, history)
    return Response(
        content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote('История отчётов по безопасности.xlsx')}"},
    )


def working_materials(report):
    version_files = {file_id for version in report.versions for file_id in (version.document_id, version.receipt_id)}
    for filing in report.filing_records:
        version_files.add(filing.receipt_id)
        version_files.update(document.id for document in filing.report_documents)
        version_files.update(change.before["receipt_id"] for change in filing.changes)
        for change in filing.changes:
            version_files.update(snapshot_filing_file_ids(change.before))
    return sorted(
        (document for document in report.plan.documents
         if not document.is_deleted and document.id not in version_files and document.document_type != VERSION_ATTACHMENT_TYPE),
        key=lambda document: document.uploaded_at or document.created_at,
        reverse=True,
    )


def previous_version_files(materials, version):
    return [document for document in materials if document.document_type == "Draft"
            and document.version_number == str(version.number) and document.file_path]


def linked_working_material_ids(report):
    return {report.schedule_document_id, *(row.document_id for row in report.plan.partner_requests if not row.is_deleted)}


def filing_file_choices(report, version, filing=None):
    version_label = str(version.number) if version else None
    documents = filing.report_documents if filing else []
    if version:
        documents.extend(version_documents(report, version))
    documents.extend(
        document for document in working_materials(report)
        if document.document_type in {"Draft", "Final", "Appendix", "Other", "Working Material"}
        and document.version_number in (None, "", version_label)
    )
    return list({
        document.id: document for document in documents
        if not document.is_deleted and document.psur_plan_id == report.plan_id and document.file_path
        and Path(document.file_name).suffix.casefold() in FINAL_REPORT_EXTENSIONS
    }.values())


@router.get(f"{ROOT}/reports/{{number}}", response_class=HTMLResponse)
def report_page(number: int, request: Request, db: Session = Depends(get_db)):
    report = get_report(db, number, include_duplicate=True)
    if report.duplicate_of:
        return RedirectResponse(report_url(get_report(db, report.duplicate_of)), status_code=303)
    tab = request.query_params.get("tab", "overview")
    products = {product.id: product for product in crud.list_products(db)}
    accepted = next((version for version in reversed(report.versions) if version.status == "accepted"), None)
    holder, scope = report_holder(report, products), report_scope(report, products)
    proposed_number = suggest_report_number(db, report, holder)
    if tab == "preparation":
        return render_preparation(request, db, report, holder, proposed_number, products, scope)
    if tab == "filings":
        return render(request, "psur_manage.html", report=report, deliveries=DELIVERY_STATES, new_key=new_uuid,
                      holder=holder, inn=substance_name(report.plan.active_substance), section="filings",
                      suggested_number=proposed_number, filing_file_choices=filing_file_choices,
                      snapshot_filing_file_ids=snapshot_filing_file_ids)
    related = [{"report": report, "scope": scope}]
    if holder and scope:
        entries = workspace_register(
            db, holder.id, report.plan.active_substance_id, plan_only=report.plan.psur_type != "Local Safety Report",
            include_history=True,
        )
        history_scope = next((entry["history_scope"] for entry in entries if entry["report"] is report), frozenset())
        related.extend(
            entry for entry in entries
            if entry["report"] is not report and history_scope.intersection(entry["history_scope"])
        )
    related.sort(key=lambda entry: (entry["report"].plan.reporting_period_end or date.min, entry["report"].number))
    closed = [entry for entry in related if entry["report"].status in {"accepted", "archived"}]
    numbered = [entry for entry in closed if entry["report"].official_number]
    unnumbered = [entry for entry in closed if not entry["report"].official_number] if numbered else []
    open_reports = [entry for entry in reversed(related) if entry["report"].status not in {"accepted", "archived"}]
    return render(
        request, "psur_report.html", report=report, accepted=accepted, stages=TRANSITIONS,
        holder=holder, scope=scope, history=numbered or closed, unnumbered=unnumbered,
        open_reports=open_reports, materials=working_materials(report), users=report_users(db),
        previous_version_files=previous_version_files, linked_material_ids=linked_working_material_ids(report),
        provenance=scope_source(report, scope), report_tab=tab if tab in {"versions", "history"} else "overview",
        suggested_number=proposed_number, delete_reasons=DELETE_REASONS,
        inn=substance_name(report.plan.active_substance), today=date.today(),
    )


def report_users(db):
    return list(db.scalars(select(User).where(User.is_active.is_(True), User.is_deleted.is_(False)).order_by(User.full_name)))


def render_preparation(request, db, report, holder, suggested_number, products, scope):
    plan = crud.get_psur_plan(db, report.plan_id)
    current = request.query_params.get("section", "cases")
    if current not in PREPARATION_SECTIONS:
        current = "cases"
    sections = [row for row in plan.sections if not row.is_deleted] if current == "sections" else []
    section_id = request.query_params.get("edit_section")
    selected = next((row for row in sections if row.id == section_id), sections[0] if sections else None)
    request_data = request.query_params.get("data") if current == "requests" else None
    show_references = request_data == "safety" or (selected and selected.section_code == "4")
    successors = registration_successors(scope, products) if request_data in {"safety", "registrations"} else []
    registrations = None
    if request_data == "registrations":
        registrations = report_registrations(
            db, plan, products, scope, successors=successors, include_audit="audit_view" in request.state.permission_codes,
        )
    return render(
        request, "psur_preparation.html", report=report, plan=plan, holder=holder,
        inn=substance_name(plan.active_substance), current=current, prep_sections=PREPARATION_SECTIONS,
        suggested_number=suggested_number,
        prep_url=preparation_url, case_decision=case_decision, selected=selected, sections=sections,
        safety_references=report_references(db, report, scope=scope, successors=successors) if show_references else None,
        reference_kinds=REFERENCE_KINDS, request_data=request_data, registrations=registrations,
        readonly=preparation_locked(report), input_snapshot=snapshot_token(db, PSUR_INPUTS) if current == "cases" else "",
        materials=working_materials(report) if current == "materials" else [],
        tasks=crud.list_psur_tasks(db, plan.id) if current == "tasks" else [],
        users=report_users(db) if current == "tasks" else [],
    )


@router.post(f"{ROOT}/reports/{{number}}/preparation/safety-reference",
             dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def save_preparation_safety_reference(
    number: int, request: Request, expected_version: int = Form(..., gt=0),
    revision_ids: list[str] = Form(default=[]), db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, PACKAGE_INPUTS + ("SafetyReferenceDocument", "SafetyReferenceRevision", "PSURSafetyReference"))
    report = get_report(db, number)
    plan = protect_record(db, PSURPlan, report.plan_id, expected_version)
    section = next((row for row in plan.sections if not row.is_deleted and row.section_code == "4"), None)
    target = preparation_url(report, "sections")
    if section is None:
        return redirect_with_message(target, validation="Раздел 4 не найден.")
    target += f"&edit_section={section.id}#safety-reference"
    if preparation_locked(report):
        return redirect_with_message(target, validation="Подготовка отчёта доступна для просмотра.")
    references = report_references(db, report)
    selected = set(revision_ids)
    if not selected <= references["selectable"]:
        return redirect_with_message(target, validation="Проверьте выбранные редакции для этого отчёта.")
    previous = references["saved"]
    for revision_id in previous - selected:
        db.delete(db.get(PSURSafetyReference, (plan.id, revision_id)))
    for revision_id in selected - previous:
        db.add(PSURSafetyReference(plan_id=plan.id, revision_id=revision_id))
    if selected != previous:
        log_audit(db, entity_type="PSURPlan", entity_id=plan.id, action="update",
                  field_name="safety_reference_revisions", old_value=sorted(previous), new_value=sorted(selected),
                  source_module="PSUR", user_id=request.state.current_user.id)
    db.commit()
    return redirect_with_message(target, message="Редакции для ПООБ сохранены.")


def get_holder(db, holder_id):
    holder = db.get(Partner, holder_id)
    if not holder or holder.is_deleted:
        raise ValueError("Выберите держателя из справочника партнёров.")
    return holder


async def plan_fields(request: Request) -> FormData:
    return await request.form()


@router.post(f"{ROOT}/reports/{{number}}/preparation/cases",
             dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def save_preparation_cases(
    number: int, request: Request, expected_version: int = Form(..., gt=0),
    fields: FormData = Depends(plan_fields), db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, PACKAGE_INPUTS)
    report = get_report(db, number)
    target = preparation_url(report)
    require_version(report.plan, expected_version)
    if preparation_locked(report):
        return redirect_with_message(target, validation="Подготовка отчёта доступна для просмотра.")
    rows = {row.id: row for row in report.plan.psur_cases if not row.is_deleted}
    updates = []
    try:
        for key in fields:
            if not key.startswith("decision-"):
                continue
            row_id = key.removeprefix("decision-")
            row, decision = rows.get(row_id), fields.get(key)
            reason = str(fields.get(f"basis-{row_id}", "")).strip()
            token = str(fields.get(f"version-{row_id}", ""))
            if row is None or decision not in {"include", "exclude", "review"} or not token.isdecimal():
                raise ValueError("Проверьте список случаев и обновите страницу.")
            require_version(row, int(token))
            if not reason and decision != "review":
                raise ValueError("Укажите основание каждого решения о включении или исключении.")
            assessment = f"Требует проверки: {reason}".rstrip() if decision == "review" else reason
            excluded = reason if decision == "exclude" else None
            if (decision, assessment, excluded) != (case_decision(row), row.assessment_comment, row.reason_excluded):
                updates.append((row, schemas.PSURCaseUpdate(
                    case_included=decision == "include", reason_excluded=excluded, assessment_comment=assessment,
                    seriousness=row.seriousness, listedness=row.listedness, case_origin=row.case_origin,
                )))
        for row, payload in updates:
            crud.update_psur_case(db, row, payload, changed_by_user_id=request.state.current_user.id, commit=False)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(target, validation=str(exc))
    return redirect_with_message(target, message="Решения по случаям сохранены.")


@router.post(f"{ROOT}/reports/{{number}}/preparation/requests",
             dependencies=[Depends(require_any_permission("create", "create_related_requests")), Depends(require_csrf)])
@atomic_write
def save_preparation_request(
    number: int, request: Request, expected_version: int = Form(..., gt=0),
    subject: str = Form(..., max_length=100), due_date: date | None = Form(None),
    attachment: UploadFile | None = File(None), db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, PACKAGE_INPUTS + ("PSURPartnerRequest", "Partner"))
    report = get_report(db, number)
    target = preparation_url(report, "requests")
    require_version(report.plan, expected_version)
    if preparation_locked(report):
        return redirect_with_message(target, validation="Подготовка отчёта доступна для просмотра.")
    holder = report_holder(report, {p.id: p for p in crud.list_products(db)})
    if not holder or not subject.strip():
        return redirect_with_message(target, validation="Укажите предмет запроса. В карточке должен быть указан держатель.")
    actor_id = request.state.current_user.id
    try:
        document = None
        if attachment and attachment.filename:
            require_permission("upload")(request)
            document = create_document(db, report, attachment, "Partner Request", None, actor_id)
        crud.create_psur_partner_request(
            db, report.plan, schemas.PSURPartnerRequestCreate(
                partner_id=holder.id, request_type=subject.strip(), due_date=due_date,
                request_date=date.today(), status="Not Sent", document_id=document.id if document else None,
            ),
            created_by_user_id=actor_id,
        )
    except ValueError as exc:
        return redirect_with_message(target, validation=str(exc))
    return redirect_with_message(target, message="Запись о запросе сохранена.")


def parse_date(fields, key, mandatory=False):
    value = fields.get(key)
    if not value and not mandatory:
        return None
    if not isinstance(value, str):
        raise ValueError("Заполните обязательные даты.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Проверьте даты отчётного периода и подачи.") from exc


def parse_row(fields, group, *, due_required=True, archived=False):
    prefix = group["id"] + "-"
    start = parse_date(fields, prefix + "start", not archived)
    end = parse_date(fields, prefix + "end", not archived)
    due = parse_date(fields, prefix + "due", due_required)
    cutoff = parse_date(fields, prefix + "cutoff")
    if not archived:
        cutoff = cutoff or end
    birth = parse_date(fields, prefix + "birth")
    if start and end and start > end:
        raise ValueError(f"Проверьте начало и конец периода для МНН «{group['name']}».")
    selected = set(fields.getlist(prefix + "scope"))
    scope = [choice for choice in group["choices"] if choice["key"] in selected]
    if (not scope and not archived) or selected != {choice["key"] for choice in scope}:
        raise ValueError(f"Выберите РУ и формы для МНН «{group['name']}» из списка держателя.")
    return scope, {
        "reporting_period_start": start,
        "reporting_period_end": end,
        "data_lock_point": cutoff,
        "due_date_submission": due,
    }, birth, str(fields.get(prefix + "note", "")).strip()[:1000]


def scope_birth_date(products, substance_id, scope):
    dates = set()
    for product_id in {item["product_id"] for item in scope}:
        choice = products[product_id].registration_date_choice
        if choice is None or choice.substance_id != substance_id:
            return None
        dates.add(choice.registration_date)
    return next(iter(dates)) if len(dates) == 1 else None


def set_report_scope(report, holder, scope, key, birth, note):
    report.holder_id = holder.id
    report.scope = scope
    report.scope_provenance = "confirmed" if scope else None
    report.scope_key = key
    report.international_birth_date = birth
    report.plan_note = note or None

    # The existing case selection workflow uses one included row per product.
    # The workspace stores the finer registration and form scope separately.
    plan = report.plan
    by_product = {item["product_id"]: item for item in reversed(scope)}
    for row in plan.psur_products:
        item = by_product.pop(row.product_id, None) if not row.is_deleted else None
        if row.is_deleted:
            continue
        row.included_in_report = item is not None
        if item:
            row.marketing_authorisation_number = item["registration"] or None
    for item in by_product.values():
        plan.psur_products.append(PSURProduct(
            product_id=item["product_id"], country=item["country"] or None,
            marketing_authorisation_number=item["registration"] or None, included_in_report=True,
        ))
    plan.product_id = scope[0]["product_id"] if scope else None


def editor_group(report, products, holder_id):
    substance = report.plan.active_substance
    original = report_scope(report, products)
    group = holder_catalog(products, holder_id).get(substance.id)
    choices = {choice["key"]: choice for choice in (group["choices"] if group else [])}
    choices.update({choice["key"]: choice for choice in original})
    return {"id": substance.id, "name": substance_name(substance), "choices": list(choices.values()),
            "selected": {item["key"] for item in original}}


def known_psur_numbers(db, holder):
    numbers = defaultdict(set)
    for entry in plan_entries(db, holder):
        report = entry["report"]
        value = str(report.official_number or "")
        if report.plan.psur_type == "PSUR" and value.isascii() and value.isdecimal() and len(value) <= 70:
            numbers[report.plan.active_substance_id].add(int(value))
    return numbers


def suggest_report_number(db, report, holder):
    if report.official_number or report.status in {"accepted", "archived"} or not holder or report.plan.psur_type != "PSUR":
        return None
    previous = max(known_psur_numbers(db, holder.id).get(report.plan.active_substance_id, ()), default=0)
    return previous + 1 if previous else None


def confirmed_psur_numbers(fields, substance, count, used):
    value = str(fields.get(substance + "-number", "")).strip()
    if not value.isascii() or not value.isdecimal() or len(value) > 6 or int(value) < 1:
        raise ValueError("Укажите и подтвердите положительный номер для каждого выбранного МНН.")
    first = int(value)
    numbers = range(first, first + count)
    if numbers[-1] >= 1000000 or used.intersection(numbers):
        raise ValueError("Один из номеров уже используется или выходит за допустимый диапазон.")
    return numbers


@router.get(f"{ROOT}/plans/edit", response_class=HTMLResponse, dependencies=[Depends(require_permission("edit"))])
def holder_plan_editor(holder: str, db: Session = Depends(get_db)):
    try:
        selected = get_holder(db, holder)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return RedirectResponse(filtered_url(holder=selected.id, expand="true"), status_code=303)


@router.get(f"{ROOT}/plans/new", response_class=HTMLResponse, dependencies=[Depends(require_permission("create"))])
def new_holder_plan(
    request: Request, holder: str = "", origin: str = "", include_archived: bool = False, substance: str = "",
    db: Session = Depends(get_db),
):
    holders = crud.list_partners(db)
    selected = next((row for row in holders if row.id == holder), None)
    products = {product.id: product for product in crud.list_products(db)} if selected else {}
    groups = list(holder_catalog(products, holder).values()) if selected else []
    known = known_psur_numbers(db, holder) if selected else {}
    for group in groups:
        previous = max(known.get(group["id"], ()), default=0)
        group["suggested_number"] = previous + 1 if previous else None
    return render(
        request, "psur_plan_editor.html", report=None, holders=holders, selected=selected,
        groups=groups, origin=origin, reasons=PLAN_REASONS, include_archived=include_archived,
        selected_substance=substance,
    )


@router.post(f"{ROOT}/plans/new", dependencies=[Depends(require_permission("create")), Depends(require_csrf)])
@atomic_write
def save_holder_plan(
    request: Request, holder_id: str = Form(...), origin: str = Form(""),
    selected_substance: str = Form(""), file: UploadFile | None = File(None),
    archived: bool = Form(False),
    fields: FormData = Depends(plan_fields), db: Session = Depends(get_db),
):
    target = f"{ROOT}/plans/new?{urlencode({'holder': holder_id, 'origin': origin, 'substance': selected_substance})}"
    ready = origin == "ready"
    if archived and not ready:
        return redirect_with_message(target, validation="Добавляйте архивный ПООБ через форму отчёта вне плана.")
    has_file = bool(file and file.filename)
    if ready and (not archived or has_file):
        require_permission("upload")(request)
    lock_snapshot_inputs(db, PLAN_INPUTS)
    try:
        holder = get_holder(db, holder_id)
        products = {product.id: product for product in crud.list_products(db)}
        catalog = holder_catalog(products, holder_id)
        selected = list(dict.fromkeys(fields.getlist("include")))
        if not selected or any(key not in catalog for key in selected):
            raise ValueError("Отметьте МНН из списка держателя.")
        if not archived and fields.get("confirm_numbers") != "true":
            raise ValueError("Подтвердите номера новых ПООБ.")
        reason = str(fields.get("outside_reason", "")).strip()
        if ready and len(selected) != 1:
            raise ValueError("Выберите одно МНН для отчёта вне плана.")
        if ready and not archived and (not reason or not has_file):
            raise ValueError("Приложите файл и укажите основание создания отчёта вне плана.")
        actor_id = request.state.current_user.id
        known = known_psur_numbers(db, holder_id)
        reports = []
        for substance_id in selected:
            scope, dates, birth, note = parse_row(fields, catalog[substance_id], due_required=not ready, archived=archived)
            mode = fields.get(substance_id + "-scope-mode", "together")
            scopes = [[item] for item in scope] if mode == "separate" and not ready else [scope]
            has_number = str(fields.get(substance_id + "-number", "")).strip()
            numbers = [None] if archived and not has_number else confirmed_psur_numbers(
                fields, substance_id, len(scopes), known[substance_id],
            )
            for report_items, official in zip(scopes, numbers):
                start, end = dates["reporting_period_start"], dates["reporting_period_end"]
                key = scope_key(holder_id, substance_id, start, end, report_items) if start and end and report_items else None
                product_id = report_items[0]["product_id"] if report_items else None
                payload = (schemas.PSURArchivedPlanCreate(active_substance_id=substance_id, product_id=product_id,
                                                         status="archived", **dates) if archived else
                           schemas.PSURPlanCreate(active_substance_id=substance_id, product_id=product_id, **dates))
                plan = crud.create_psur_plan(
                    db, payload, created_by_user_id=actor_id,
                )
                report = db.scalar(select(PSURReport).where(PSURReport.plan_id == plan.id))
                report_birth = birth if birth or archived else scope_birth_date(products, substance_id, report_items)
                set_report_scope(report, holder, report_items, key, report_birth, note)
                report.historical_facts = {"report_number": official, **({"outside_plan": True} if ready else {})}
                if archived:
                    if has_file:
                        validate_final_report(file)
                        create_document(db, report, file, "Archive Report", None, actor_id)
                    description = "Добавлен архивный ПООБ вне плана"
                    add_event(db, report, None, actor_id, date.today(), None,
                              description + (f" · {reason[:1000]}" if reason else ""))
                    reports.append(report)
                    continue
                version = PSURReportVersion(report_number=report.number, number=1, status="planned")
                report.versions.append(version)
                if ready:
                    add_event(db, report, version, actor_id, date.today(), None,
                              f"ПООБ № {official} создан вне плана · {reason[:1000]}")
                    save_version_files(db, report, [file], "", actor_id)
                else:
                    add_event(db, report, version, actor_id, date.today(), None,
                              f"Добавлен в план ПООБ № {official} · номер подтверждён")
                reports.append(report)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(target, validation=str(exc))
    except IntegrityError:
        return redirect_with_message(target, validation="Запись с таким периодом и составом уже есть в плане.")
    if archived:
        return redirect_with_message(report_url(reports[0]), message="Архивный ПООБ сохранён.")
    if ready:
        return redirect_with_message(report_url(reports[0]) + "?tab=versions", message="Готовый ПООБ сохранён.")
    if origin == "reports" and len(reports) == 1:
        return redirect_with_message(report_url(reports[0]), message="Отчёт добавлен в план ПООБ.")
    return redirect_with_message(filtered_url(holder=holder_id), message="План сохранён.")


@router.get(f"{ROOT}/plans/{{number}}/edit", response_class=HTMLResponse,
            dependencies=[Depends(require_permission("edit"))])
def edit_holder_plan(number: int, request: Request, db: Session = Depends(get_db)):
    report = get_report(db, number)
    if not report.editable:
        return redirect_with_message(report_url(report), validation="План этой записи недоступен для редактирования.")
    products = {product.id: product for product in crud.list_products(db)}
    holder = report_holder(report, products)
    groups = [editor_group(report, products, holder.id)] if holder else []
    return render(request, "psur_plan_editor.html", report=report, selected=holder,
                  groups=groups, origin="plans", reasons=PLAN_REASONS)


@router.post(f"{ROOT}/plans/{{number}}/edit", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def update_holder_plan(
    number: int, request: Request, expected_version: int = Form(..., gt=0),
    reason: str = Form(...), explanation: str = Form("", max_length=1000),
    fields: FormData = Depends(plan_fields), db: Session = Depends(get_db),
):
    target = f"{ROOT}/plans/{number}/edit"
    lock_snapshot_inputs(db, PLAN_INPUTS)
    report = get_report(db, number)
    require_version(report.plan, expected_version)
    if not report.editable:
        return redirect_with_message(report_url(report), validation="План этой записи недоступен для редактирования.")
    explanation = explanation.strip()
    if reason not in PLAN_REASONS or (reason == "Другое" and not explanation):
        return redirect_with_message(target, validation="Выберите причину изменения. Для «Другое» добавьте пояснение.")
    products = {product.id: product for product in crud.list_products(db)}
    holder = report_holder(report, products)
    if not holder:
        return redirect_with_message(target, validation="У записи должен быть определён держатель.")
    try:
        scope, dates, birth, note = parse_row(fields, editor_group(report, products, holder.id))
        key = scope_key(holder.id, report.plan.active_substance_id,
                        dates["reporting_period_start"], dates["reporting_period_end"], scope)
        before = {field: getattr(report.plan, field) for field in dates}
        old_scope = report_scope(report, products)
        old_birth, old_note = report.international_birth_date, report.plan_note
        if (before, old_scope, old_birth, old_note or "") == (dates, scope, birth, note):
            return redirect_with_message(target, validation="Измените даты, состав или примечание плана.")
        actor_id = request.state.current_user.id
        report.plan.version += 1
        for field, value in dates.items():
            setattr(report.plan, field, value)
        set_report_scope(report, holder, scope, key, birth, note)
        comment = " · ".join(part for part in (reason, explanation) if part)
        add_event(db, report, report.latest, actor_id, date.today(), report.status, f"План изменён · {comment}")
        log_audit(
            db, entity_type="PSURPlan", entity_id=report.plan_id, user_id=actor_id, action="plan_updated",
            field_name="plan", change_reason=comment, source_module="PSUR / PBRER",
            old_value=str({**before, "scope": old_scope, "birth_date": old_birth, "note": old_note}),
            new_value=str({**dates, "scope": scope, "birth_date": birth, "note": note}),
        )
        db.commit()
    except ValueError as exc:
        return redirect_with_message(target, validation=str(exc))
    except IntegrityError:
        return redirect_with_message(target, validation="Запись с таким периодом и составом уже есть в плане.")
    return redirect_with_message(filtered_url(holder=holder.id), message="Изменения плана сохранены.")


def validate_final_report(file):
    if Path(validate_upload_name(file.filename)).suffix.casefold() not in FINAL_REPORT_EXTENSIONS:
        raise ValueError("Финальный отчёт должен быть в формате PDF, DOC или DOCX.")


def create_document(db, report, file, kind, version_number, actor_id, comment=None):
    name = validate_upload_name(file.filename)
    stored = store_document_file(file)
    return crud.add_psur_document(db, report.plan, schemas.PSURDocumentCreate(
        document_type=kind, file_name=name, file_path=stored["storage_path"],
        version_number=str(version_number) if version_number is not None else None, comment=comment,
    ), uploaded_by_user_id=actor_id)


def create_filing_receipt(db, report, file, version, actor_id, acknowledgement_code):
    original = validate_upload_name(file.filename)
    if acknowledgement_code:
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", acknowledgement_code).strip(" .")
        if name:
            file.filename = name + Path(original).suffix
    return create_document(db, report, file, "Submission Confirmation", version.number if version else None, actor_id)


@router.post(f"{ROOT}/reports/{{number}}/materials",
             dependencies=[Depends(require_permission("upload")), Depends(require_csrf)])
@atomic_write
def upload_working_materials(
    number: int, request: Request, expected_version: int = Form(..., gt=0),
    files: list[UploadFile] = File(...), note: str = Form("", max_length=1000),
    db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, PACKAGE_INPUTS)
    report = get_report(db, number)
    require_version(report.plan, expected_version)
    target = preparation_url(report, "materials")
    if preparation_locked(report):
        return redirect_with_message(target, validation="Подготовка отчёта доступна для просмотра.")
    try:
        for file in files:
            create_document(db, report, file, "Working Material", None, request.state.current_user.id, note.strip() or None)
        db.commit()
    except ValueError as exc:
        # Keep the query in the validation redirect so the transaction rolls back.
        response = redirect_with_message(target, validation=str(exc))
    else:
        response = redirect_with_message(target, message="Рабочие материалы прикреплены.")
    response.headers["location"] += "#documents"
    return response


@router.get(f"{ROOT}/reports/{{number}}/materials/{{document_id}}",
            dependencies=[Depends(require_permission("view"))])
def open_working_material(number: int, document_id: str, db: Session = Depends(get_db)):
    report = get_report(db, number)
    document = next((item for item in working_materials(report) if item.id == document_id), None)
    return open_report_file(report, document)


@router.post(f"{ROOT}/reports/{{number}}/versions",
             dependencies=[Depends(require_permission("edit")), Depends(require_permission("upload")), Depends(require_csrf)])
@atomic_write
def upload_report_version(
    number: int, request: Request, expected_version: int = Form(..., gt=0),
    files: list[UploadFile] | None = File(None), file: list[UploadFile] | None = File(None),
    note: str = Form("", max_length=1000), for_approval: bool = Form(False), db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, PACKAGE_INPUTS + ("Submission", "PSURFiling"))
    report = get_report(db, number)
    require_version(report.plan, expected_version)
    actor_id = request.state.current_user.id
    target = report_url(report) + "?tab=versions"
    try:
        incoming = [item for item in (files or file or []) if item.filename]
        version = save_version_files(
            db, report, incoming, note, actor_id, final=for_approval, replace_primary=not files and len(incoming) == 1,
        )
        if for_approval:
            if not can_submit_package(report, version):
                raise ValueError("Передача текущего комплекта на согласование недоступна.")
            freeze_package(db, report, version, actor_id, "approval")
        db.commit()
    except ValueError as exc:
        return redirect_with_message(target, validation=str(exc))
    message = "Файлы закреплены в комплекте на согласование." if for_approval else "Версия сохранена."
    return redirect_with_message(target, message=message)


def save_version_files(db, report, files, note, actor_id, *, final=False, replace_primary=False):
    if not files:
        raise ValueError("Выберите хотя бы один файл.")
    if final:
        validate_final_report(files[0])
    mode = version_upload_mode(report)
    if not mode:
        raise ValueError("В текущем состоянии файлы отчёта изменить нельзя.")
    if mode == "next" and not note.strip():
        raise ValueError("Укажите, что доработано после отклонения версии регулятором.")
    previous = report.status
    version = report.latest
    if mode == "next" or version is None:
        version = PSURReportVersion(report_number=report.number, number=max(report.version_numbers, default=0) + 1)
        report.versions.append(version)
    messages = {
        "first": "Загружены файлы версии",
        "revision": "Обновлены файлы без изменения номера версии",
        "next": "Создана новая версия после отклонения РО",
    }
    description = messages[mode] + (f" · {note.strip()}" if note.strip() else "")
    version.status = "drafting"
    if not version.document or final or replace_primary:
        version.document = create_document(
            db, report, files[0], "Final" if final else "Draft", version.number, actor_id, description,
        )
        files = files[1:]
    for attachment in files:
        create_document(db, report, attachment, VERSION_ATTACHMENT_TYPE, version.number, actor_id, description)
    if files:
        db.expire(report.plan, ["documents"])
    report.plan.status = PLAN_STATUS[version.status]
    add_event(db, report, version, actor_id, date.today(), previous, description)
    return version


@router.post(f"{ROOT}/reports/{{number}}/versions/{{version_number}}/files/{{document_id}}/delete",
             dependencies=[Depends(require_permission("edit")), Depends(require_permission("soft_delete")),
                           Depends(require_csrf)])
@atomic_write
def delete_report_version_file(
    number: int, version_number: int, document_id: str, request: Request,
    expected_version: int = Form(..., gt=0), db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, PACKAGE_INPUTS + ("Submission", "PSURFiling"))
    report = get_report(db, number)
    require_version(report.plan, expected_version)
    version = select_version(report, version_number)
    if not version:
        raise HTTPException(404, "Версия не найдена.")
    target = report_url(report) + "?tab=versions"
    previous = previous_version_files(working_materials(report), version)
    document = next((item for item in previous if item.id == document_id), None)
    if document:
        if document.id in linked_working_material_ids(report):
            return redirect_with_message(target, validation="Файл связан с графиком или запросом партнёру.")
    else:
        if version is not report.latest or version_upload_mode(report) not in {"first", "revision"}:
            return redirect_with_message(target, validation="Файлы этой версии закреплены.")
        active = version_documents(report, version)
        document = next((item for item in active if item.id == document_id), None)
        if not document:
            raise HTTPException(404, "Файл не найден.")
        if document is version.document:
            version.document = active[1] if len(active) > 1 else None
            if version.document:
                version.document.document_type = "Draft"
    actor_id = request.state.current_user.id
    document.is_deleted = True
    document.deleted_at = utcnow()
    document.deleted_by = actor_id
    report.plan.version += 1
    add_event(db, report, version, actor_id, date.today(), report.status, f"Удалён файл · {document.file_name}")
    log_audit(db, entity_type="PSURDocument", entity_id=document.id, action="document_deleted",
              field_name="file_name", old_value=document.file_name, user_id=actor_id, source_module="PSUR / PBRER")
    db.commit()
    return redirect_with_message(target, message="Файл удалён.")


@router.post(f"{ROOT}/reports/{{number}}/versions/{{version_number}}",
             dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def update_report_version(
    number: int, version_number: int, request: Request, expected_version: int = Form(..., gt=0),
    status: str = Form(...), event_date: date = Form(...), filing_date: date | None = Form(None),
    receipt: UploadFile | None = File(None), note: str = Form("", max_length=1000),
    db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, PACKAGE_INPUTS + ("Submission", "PSURFiling"))
    report = get_report(db, number)
    version = next((row for row in report.versions if row.number == version_number), None)
    if not version:
        raise HTTPException(404, "Версия не найдена.")
    target = report_url(report)
    previous = version.status
    filing = primary_filing(report, version)
    note = note.strip()
    receipt = receipt if receipt and receipt.filename else None
    actor_id = request.state.current_user.id
    key = "card:" + version.id
    try:
        if receipt:
            require_permission("upload")(request)
        digest = request_digest(report, version, filing_date, "acknowledged", None, None, receipt, actor_id) if filing_date else None
        if status == "submitted" and receipt and digest and filing and filing.request_digest == digest:
            return redirect_with_message(target, message="Сведения о версии сохранены.")
        require_version(report.plan, expected_version)
        correcting = filing is not None and status == previous
        if (version is not report.latest and not correcting) or status not in TRANSITIONS.get(previous, ()):
            raise ValueError("Этот переход для версии недоступен.")
        if status in {"accepted", "rejected"} and status != previous:
            require_permission("approve")(request)
            if sum(row.version_id == version.id for row in report.filings) > 1:
                raise ValueError("Выберите конкретную запись в разделе «Подачи и решения».")
        if status in {"submitted", "accepted", "rejected"} and not version.document:
            raise ValueError("Сначала загрузите файл версии.")
        if status == "submitted" or correcting:
            if not filing_date or not (receipt or filing and filing.confirmed):
                raise ValueError("Укажите дату подачи и приложите подтверждение РЗН.")
            require_ready_package(db, report, version, actor_id)
            existing, changed = save_filing(
                db, report, version, actor_id=actor_id, filing_date=filing_date, delivery="acknowledged",
                create_receipt=(lambda: create_filing_receipt(
                    db, report, receipt, version, actor_id, filing.submission.acknowledgement_code if filing else None,
                )) if receipt else None,
                row=filing, reason=note, request_key=key if not filing else None, digest=digest,
                ais_number=filing.ais_number if filing else None,
                acknowledgement_code=filing.submission.acknowledgement_code if filing else None,
            )
            if not changed and previous == status:
                return redirect_with_message(target, message="Сведения о версии сохранены.")
        elif filing and event_date < filing.filing_date:
            raise ValueError("Дата результата предшествует дате подачи.")
        if status != version.status:
            report.plan.version += 1
            version.status = status
            if version is report.latest:
                report.plan.status = PLAN_STATUS[status]
            if status in {"accepted", "rejected"}:
                version.regulatory_result = {"date": event_date.isoformat(), "result": status, "remarks": note,
                                             "actor_id": actor_id, "submission_id": filing.submission_id if filing else None}
            add_event(db, report, version, actor_id, event_date, previous, note or "Обновлены сведения о версии")
            log_audit(db, entity_type="PSURPlan", entity_id=report.plan_id, action="psur_version_updated",
                      field_name=f"version_{version.number}", old_value=previous, new_value=status,
                      user_id=actor_id, comment=note, source_module="PSUR / PBRER")
        elif not correcting and status == previous:
            if not note:
                raise ValueError("Измените статус, дату подачи или добавьте примечание.")
            report.plan.version += 1
            add_event(db, report, version, actor_id, event_date, previous, note)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(target, validation=str(exc))
    return redirect_with_message(target, message="Сведения о версии сохранены.")


@router.get(f"{ROOT}/reports/{{number}}/versions/{{version_number}}/files/{{kind}}",
            dependencies=[Depends(require_permission("view"))])
def open_report_version_file(number: int, version_number: int, kind: str, db: Session = Depends(get_db)):
    report = get_report(db, number)
    version = next((row for row in report.versions if row.number == version_number), None)
    document = None
    if version:
        if kind == "receipt":
            filing = primary_filing(report, version)
            return open_report_file(report, filing.receipt if filing else version.receipt)
        document = version.document if kind == "report" else next(
            (item for item in version_documents(report, version) if item.id == kind), None,
        )
        if document and not document.is_deleted and version.package:
            fixed = next((item for item in version.package.manifest["files"] if item["document_id"] == document.id), None)
            if fixed:
                return download_package_file(db, fixed)
    return open_report_file(report, document)


def open_report_file(report, document):
    if not document or document.is_deleted or document.psur_plan_id != report.plan_id:
        raise HTTPException(404, "Файл не найден.")
    path = resolve_document_path(document.file_path)
    if not path or not path.is_file():
        raise HTTPException(404, "Файл отсутствует в хранилище.")
    pdf = path.suffix.casefold() == ".pdf"
    return FileResponse(
        path, filename=document.file_name, media_type="application/pdf" if pdf else "application/octet-stream",
        content_disposition_type="inline" if pdf else "attachment", headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get(f"{ROOT}/reports/{{number}}/filings/{{submission_id}}/files/{{document_id}}",
            dependencies=[Depends(require_permission("view"))])
def open_filing_document(number: int, submission_id: str, document_id: str, db: Session = Depends(get_db)):
    report = get_report(db, number)
    filing = next((row for row in report.filings if row.submission_id == submission_id), None)
    if not filing:
        raise HTTPException(404, "Файл подачи не найден.")
    archive_ids = {filing.receipt_id, *(document.id for document in filing.report_documents)}
    for change in filing.changes:
        archive_ids.add(change.before.get("receipt_id"))
        archive_ids.update(snapshot_filing_file_ids(change.before))
    if document_id not in archive_ids:
        raise HTTPException(404, "Файл подачи не найден.")
    return open_report_file(report, next((row for row in report.plan.documents if row.id == document_id), None))


def select_version(report, version_number):
    return next((row for row in report.versions if row.number == version_number), None)


def management_url(report):
    return f"{report_url(report)}?tab=filings"


@router.get(f"{ROOT}/reports/{{number}}/manage", response_class=HTMLResponse,
            dependencies=[Depends(require_permission("view"))])
def manage_report(number: int, request: Request, db: Session = Depends(get_db)):
    report = get_report(db, number)
    catalog = {product.id: product for product in crud.list_products(db)}
    scope = report_scope(report, catalog)
    return render(request, "psur_manage.html", report=report, deliveries=DELIVERY_STATES, new_key=new_uuid,
                  users=report_users(db), scope=scope, provenance=scope_source(report, scope),
                  holder=report_holder(report, catalog), inn=substance_name(report.plan.active_substance),
                  materials=working_materials(report), section="all", filing_file_choices=filing_file_choices,
                  snapshot_filing_file_ids=snapshot_filing_file_ids)


@router.get("/api/psur/reports/{number}/filings", dependencies=[Depends(require_permission("view"))])
def get_report_filings(number: int, db: Session = Depends(get_db)):
    report = get_report(db, number)
    return [
        {**filing_values(row), "id": row.submission_id, "version": row.version.number if row.version else None,
         "confirmed": row.confirmed, "record_version": row.submission.version,
         "recorded_by": row.submission.submitted_by_user_id, "recorded_at": row.submission.created_at,
         "regulatory_result": filing_result(row),
         "changes": [{"before": change.before, "after": change.after, "at": change.created_at,
                      "reason": change.reason, "by": change.actor_id} for change in row.changes]}
        for row in report.filings
    ]


def archive_filing_files(db, report, version, actor_id, selected, uploads, filing):
    if not selected and not uploads:
        return version, None
    archived_ids = {document.id for document in filing.report_documents} if filing else set()
    documents = []
    for source in (*selected, *uploads):
        with ExitStack() as stack:
            if isinstance(source, PSURDocument):
                if source.id in archived_ids:
                    documents.append(source)
                    continue
                path = resolve_document_path(source.file_path)
                if not path or not path.is_file():
                    raise ValueError(f"Файл отсутствует в хранилище: {source.file_name}.")
                file = UploadFile(stack.enter_context(path.open("rb")), filename=source.file_name)
            else:
                file = source
            if not filing and (not version or not version.document):
                if report.status not in {"planned", "drafting"} or version is not report.latest:
                    raise ValueError("Загрузите файл для текущей версии отчёта.")
                version = save_version_files(db, report, [file], "", actor_id, final=True)
                documents.append(version.document)
            else:
                documents.append(create_document(db, report, file, "Filed Report", version.number if version else None, actor_id))
    return version, documents


@router.post(f"{ROOT}/reports/{{number}}/filings", dependencies=[Depends(require_any_permission("create", "edit")), Depends(require_csrf)])
@router.post("/api/psur/reports/{number}/filings",
             dependencies=[Depends(require_any_permission("create", "edit")), Depends(require_csrf)])
@atomic_write
def register_filing(
    number: int, request: Request, expected_version: int = Form(..., gt=0),
    filing_date: date = Form(...), delivery: str = Form(...), request_key: str = Form(..., min_length=16, max_length=64),
    version_number: int | None = Form(None), submission_id: str = Form(""),
    expected_submission_version: int | None = Form(None, gt=0), ais_number: str = Form("", max_length=50),
    acknowledgement_code: str = Form("", max_length=100), reason: str = Form("", max_length=1000),
    receipt: UploadFile | None = File(None), final_report: list[UploadFile] | None = File(None),
    report_document_ids: list[str] | None = Form(None),
    db: Session = Depends(get_db),
):
    require_permission("edit" if submission_id else "create")(request)
    lock_snapshot_inputs(db, PACKAGE_INPUTS + ("Submission", "PSURFiling", "PSURFilingReportFile"))
    report = get_report(db, number)
    version = select_version(report, version_number)
    if version_number and not version:
        raise HTTPException(404, "Версия не найдена.")
    receipt = receipt if receipt and receipt.filename else None
    uploads = [file for file in final_report or [] if file.filename]
    selected_ids = list(dict.fromkeys(document_id for document_id in report_document_ids or [] if document_id))
    if receipt or uploads:
        require_permission("upload")(request)
    actor_id = request.state.current_user.id
    ais_number = ais_number.strip() or None
    acknowledgement_code = acknowledgement_code.strip() or None
    api = request.url.path.startswith("/api/")

    def response(row, created=False):
        if api:
            return JSONResponse({"id": row.submission_id, **filing_values(row)}, status_code=201 if created else 200)
        return redirect_with_message(management_url(report), message="Подача сохранена.")

    try:
        if not submission_id:
            if not api and not uploads and not selected_ids:
                raise ValueError("Выберите прикреплённые файлы отчёта или загрузите файлы Word или PDF.")
            if not version and not uploads and not selected_ids:
                raise ValueError("Выберите версию поданного комплекта.")
            digest = request_digest(report, version, filing_date, delivery, ais_number, acknowledgement_code, receipt,
                                    actor_id, final_reports=uploads, selected_ids=selected_ids, requested_version=version_number)
            replay = filing_replay(db, request_key, digest)
            if replay:
                return response(replay)
        else:
            digest = None
        require_version(report.plan, expected_version)
        row = next((item for item in report.filing_records if item.submission_id == submission_id), None)
        if submission_id and (not row or expected_submission_version is None):
            raise ValueError("Запись подачи или версия записи не найдена.")
        if row and row.version and row.version != version:
            raise ValueError("Для зарегистрированной подачи можно уточнить только ранее неизвестную версию.")
        if not row:
            version = version or report.latest
            if version is not report.latest:
                raise ValueError("Подачу можно зарегистрировать для текущей версии в работе.")
        selected = []
        if selected_ids:
            choices = {document.id: document for document in filing_file_choices(report, version, row)}
            if any(document_id not in choices for document_id in selected_ids):
                raise ValueError("Выберите файлы из текущей версии или рабочих материалов этого отчёта.")
            selected = [choices[document_id] for document_id in selected_ids]
        for file in uploads:
            validate_final_report(file)
        version, filed_documents = archive_filing_files(db, report, version, actor_id, selected, uploads, row)
        if not row:
            if not version or version.status not in {"drafting", "submitted"}:
                raise ValueError("Подачу можно зарегистрировать для текущей версии в работе.")
            require_ready_package(db, report, version, actor_id)
        row, changed = save_filing(
            db, report, version, actor_id=actor_id, filing_date=filing_date, delivery=delivery,
            row=row, reason=reason, ais_number=ais_number, acknowledgement_code=acknowledgement_code,
            request_key=request_key if not submission_id else None, digest=digest,
            expected_submission_version=expected_submission_version,
            filed_documents=filed_documents,
            create_receipt=(lambda: create_filing_receipt(
                db, report, receipt, version, actor_id, acknowledgement_code,
            )) if receipt else None,
        )
        if changed:
            db.commit()
        return response(row, created=not submission_id)
    except ValueError as exc:
        if api:
            raise HTTPException(422, str(exc)) from exc
        return redirect_with_message(management_url(report), validation=str(exc))


@router.post(f"{ROOT}/reports/{{number}}/packages/{{version_number}}/{{action}}",
             dependencies=[Depends(require_any_permission("edit", "approve")), Depends(require_csrf)])
@atomic_write
def package_action(
    number: int, version_number: int, action: str, request: Request,
    expected_version: int = Form(..., gt=0), result: str = Form(""),
    remarks: str = Form("", max_length=2000), db: Session = Depends(get_db),
):
    require_permission("edit" if action == "submit" else "approve")(request)
    lock_snapshot_inputs(db, PACKAGE_INPUTS)
    report = get_report(db, number)
    require_version(report.plan, expected_version)
    version = select_version(report, version_number)
    if not version or action not in {"submit", "decide"}:
        raise HTTPException(404, "Действие или версия не найдены.")
    actor_id = request.state.current_user.id
    try:
        if action == "submit":
            if not can_submit_package(report, version):
                raise ValueError("Передача текущего комплекта на согласование недоступна.")
            freeze_package(db, report, version, actor_id, "approval")
        else:
            decide_package(db, report, version, actor_id, result, remarks)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(report_url(report) + "?tab=versions", validation=str(exc))
    return redirect_with_message(report_url(report) + "?tab=versions", message="Сведения о комплекте сохранены.")


@router.post(f"{ROOT}/reports/{{number}}/packages/{{version_number}}/{{revision}}/delete",
             dependencies=[Depends(require_permission("edit")), Depends(require_permission("soft_delete")),
                           Depends(require_csrf)])
@atomic_write
def delete_report_package(
    number: int, version_number: int, revision: int, request: Request,
    expected_version: int = Form(..., gt=0), db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, PACKAGE_INPUTS + ("Submission", "PSURFiling", "PSURVersionPackage", "PSURPackageRemoval"))
    report = get_report(db, number)
    require_version(report.plan, expected_version)
    version = select_version(report, version_number)
    package = next((row for row in version.active_packages if row.revision == revision), None) if version else None
    if not package:
        raise HTTPException(404, "Комплект не найден.")
    target = report_url(report) + "?tab=versions"
    if can_remove_package(report, version, package):
        actor_id = request.state.current_user.id
        package.removal = PSURPackageRemoval(actor_id=actor_id)
        report.plan.version += 1
        add_event(db, report, version, actor_id, date.today(), version.status, f"Удалён комплект согласования · {revision}")
        log_audit(db, entity_type="PSURPlan", entity_id=report.plan_id, action="psur_package_deleted",
                  field_name="package", old_value={"version": version.number, "revision": revision,
                                                   "sha256": package.checksum_sha256},
                  user_id=actor_id, source_module="PSUR / PBRER")
        db.commit()
        response = redirect_with_message(target, message="Комплект удалён.")
    else:
        response = redirect_with_message(target, validation="Комплект закреплён для подачи или относится к закрытой версии.")
    response.headers["location"] += "#approval"
    return response


@router.get(f"{ROOT}/reports/{{number}}/packages/{{version_number}}", dependencies=[Depends(require_permission("view"))])
@router.get("/api/psur/reports/{number}/packages/{version_number}", dependencies=[Depends(require_permission("view"))])
def get_package(number: int, version_number: int, revision: int | None = None, db: Session = Depends(get_db)):
    version = select_version(get_report(db, number), version_number)
    package = (version.package if revision is None else next(
        (row for row in version.active_packages if row.revision == revision), None,
    )) if version else None
    if not package:
        raise HTTPException(404, "Комплект не найден.")
    decision = package.decision
    return {"sha256": package.checksum_sha256, "created_at": package.created_at, "author_id": package.author_id,
            "manifest": package.manifest, "decision": (
                {"author_id": decision.author_id, "at": decision.created_at,
                 "result": decision.result, "remarks": decision.remarks} if decision else None)}


@router.get(f"{ROOT}/reports/{{number}}/packages/{{version_number}}/files/{{file_id}}",
            dependencies=[Depends(require_permission("view"))])
def open_package_file(number: int, version_number: int, file_id: str, db: Session = Depends(get_db)):
    version = select_version(get_report(db, number), version_number)
    files = [item for package in version.active_packages for item in package.manifest["files"]] if version else []
    fixed = next((item for item in files if item["document_version_id"] == file_id), None)
    return download_package_file(db, fixed)


def download_package_file(db, fixed):
    document = db.get(DocumentVersion, fixed["document_version_id"]) if fixed else None
    path = resolve_document_path(document.storage_path) if document else None
    if not path or not path.is_file():
        raise HTTPException(404, "Файл комплекта не найден.")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != fixed["sha256"]:
            raise HTTPException(409, "Контрольная сумма файла комплекта не совпадает.")
    pdf = path.suffix.casefold() == ".pdf"
    return FileResponse(path, filename=fixed["name"], media_type="application/pdf" if pdf else "application/octet-stream",
                        content_disposition_type="inline" if pdf else "attachment",
                        headers={"X-Content-Type-Options": "nosniff"})


@router.post(f"{ROOT}/reports/{{number}}/result/{{version_number}}",
             dependencies=[Depends(require_permission("approve")), Depends(require_csrf)])
@atomic_write
def record_regulatory_result(
    number: int, version_number: int, request: Request, expected_version: int = Form(..., gt=0),
    result: str = Form(...), event_date: date = Form(...), reference: str = Form("", max_length=255),
    response_due: date | None = Form(None), remarks: str = Form("", max_length=2000),
    submission_id: str = Form(""),
    document: UploadFile | None = File(None), db: Session = Depends(get_db),
):
    begin_filing_write(db)
    report = get_report(db, number)
    require_version(report.plan, expected_version)
    version = select_version(report, version_number)
    if not version or result not in {"accepted", "rejected"}:
        raise HTTPException(422, "Укажите версию и результат рассмотрения.")
    before = version.regulatory_result
    candidates = [row for row in report.filings if row.version_id == version.id
                  and row.submission.submission_status in {"submitted", "acknowledged"}]
    if submission_id:
        filing = next((row for row in candidates if row.submission_id == submission_id), None)
        if not filing:
            return redirect_with_message(management_url(report), validation="Выберите подачу этой версии в журнале.")
    elif len(candidates) == 1:
        filing = candidates[0]
    elif candidates:
        return redirect_with_message(management_url(report), validation="Укажите, к какой подаче относится результат.")
    else:
        filing = None
    if version is not report.latest and (not before or before["result"] != result):
        return redirect_with_message(management_url(report), validation="Исход завершённой версии закреплён в истории.")
    if not filing and version.status not in {"submitted", "accepted", "rejected"}:
        return redirect_with_message(management_url(report), validation="Сначала зарегистрируйте подачу версии.")
    if (filing and event_date < filing.filing_date) or (response_due and response_due < event_date):
        return redirect_with_message(management_url(report), validation="Проверьте даты подачи, решения и ответа.")
    document = document if document and document.filename else None
    actor_id = request.state.current_user.id
    previous = version.status
    try:
        evidence_id = (before or {}).get("document_id")
        if document:
            require_permission("upload")(request)
            evidence_id = create_document(db, report, document, "Regulatory decision", version.number, actor_id).id
        after = {"date": event_date.isoformat(), "result": result, "reference": reference.strip(),
                 "response_due": response_due.isoformat() if response_due else None, "remarks": remarks.strip(),
                 "document_id": evidence_id, "submission_id": filing.submission_id if filing else None}
        if before and all(before.get(key) == value for key, value in after.items()):
            return redirect_with_message(management_url(report), message="Результат рассмотрения сохранён.")
        version.regulatory_result = {**after, "actor_id": actor_id}
        version.status = result
        report.plan.version += 1
        if version is report.latest:
            report.plan.status = PLAN_STATUS[result]
        add_event(db, report, version, actor_id, event_date, previous, remarks or reference or "Результат рассмотрения")
        log_audit(db, entity_type="PSURPlan", entity_id=report.plan_id, action="psur_result_recorded",
                  field_name=f"version_{version.number}", old_value=before, new_value=version.regulatory_result,
                  user_id=actor_id)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(management_url(report), validation=str(exc))
    return redirect_with_message(management_url(report), message="Результат рассмотрения сохранён.")

@router.post(f"{ROOT}/reports/{{number}}/settings",
             dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def update_report_settings(
    number: int, request: Request, expected_version: int = Form(..., gt=0),
    official_number: str = Form("", max_length=70), recorded_versions: str = Form("", max_length=150),
    responsible_id: str = Form(""), reviewer_id: str = Form(""), internal_due: date | None = Form(None),
    schedule_document_id: str = Form(""), confirm_scope: bool = Form(False),
    reason: str = Form(..., min_length=1, max_length=1000), confirm_official_number: bool = Form(False),
    db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, PLAN_INPUTS)
    report = get_report(db, number)
    require_version(report.plan, expected_version)
    plan = report.plan
    target = report_url(report)
    try:
        parsed = [part.strip() for part in recorded_versions.split(",") if part.strip()]
        if any(not value.isascii() or not value.isdigit() or not 0 < int(value) < 1000000 for value in parsed):
            raise ValueError("Укажите положительные номера архивных версий через запятую.")
        versions = sorted(set(map(int, parsed)))
        official = official_number.strip()
        official = report.official_number if official == str(report.official_number or "") else official or None
        if official and not report.official_number and report.status not in {"accepted", "archived"} and not confirm_official_number:
            raise ValueError("Подтвердите официальный номер ПООБ.")
        catalog = {product.id: product for product in crud.list_products(db)} if official != report.official_number or confirm_scope else {}
        scope = report_scope(report, catalog) if confirm_scope else None
        if confirm_scope and (not scope or scope_source(report, scope) != "reconstructed"):
            raise ValueError("Проверке подлежит только состав, восстановленный по справочникам.")
        if official and official != report.official_number:
            holder = report_holder(report, catalog)
            candidates = db.scalars(report_query().where(
                PSURPlan.active_substance_id == plan.active_substance_id, PSURPlan.psur_type == plan.psur_type,
            ))
            for candidate in candidates:
                same_number = str(candidate.official_number or "").casefold() == str(official).casefold()
                if candidate is not report and not candidate.duplicate_of and same_number and report_holder(candidate, catalog) == holder:
                    raise ValueError(f"Проверьте совпадение с карточкой {candidate.number}.")
        for user_id in (responsible_id, reviewer_id):
            user = db.get(User, user_id) if user_id else None
            if user_id and (not user or user.is_deleted or not user.is_active):
                raise ValueError("Выберите действующего сотрудника.")
        if schedule_document_id and not any(doc.id == schedule_document_id and doc.file_path for doc in working_materials(report)):
            raise ValueError("Выберите документ из рабочих материалов отчёта.")
        before = dict(number=report.official_number, versions=report.recorded_versions, responsible=plan.responsible_user_id,
                      reviewer=plan.reviewer_user_id, internal_due=plan.due_date_internal, schedule=report.schedule_document_id)
        after = dict(number=official, versions=versions, responsible=responsible_id or None, reviewer=reviewer_id or None,
                     internal_due=internal_due, schedule=schedule_document_id or None)
        if before == after and not confirm_scope:
            return redirect_with_message(target, message="Изменений нет.")
        if not reason.strip():
            raise ValueError("Укажите причину изменения.")
        report.historical_facts = {**(report.historical_facts or {}), "report_number": official, "version_numbers": versions}
        report.schedule_document_id = schedule_document_id or None
        if confirm_scope:
            holder = report_holder(report, catalog)
            report.scope = scope
            report.scope_provenance = "confirmed"
            report.holder_id = holder.id if holder else None
            before["scope_source"] = "reconstructed"
            after["scope_source"] = "confirmed"
            after["scope"] = scope
        plan.responsible_user_id = responsible_id or None
        plan.reviewer_user_id = reviewer_id or None
        plan.due_date_internal = internal_due
        plan.version += 1
        log_audit(db, entity_type="PSURPlan", entity_id=plan.id, action="psur_settings_changed", field_name="settings",
                  old_value=before, new_value=after, user_id=request.state.current_user.id, comment=reason.strip())
        db.commit()
    except ValueError as exc:
        return redirect_with_message(target, validation=str(exc))
    return redirect_with_message(target, message="Изменения сохранены.")
