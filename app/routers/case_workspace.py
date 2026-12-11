import json
from datetime import date, timezone
from itertools import groupby
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app import ae_card, case_workspace as workspace, crud
from app.auth import require_any_permission
from app.causality import (
    ASSESSOR_ROLES, CAUSALITY_RESULT_LABELS, NARANJO_QUESTIONS, WHO_UMC_CATEGORIES, WHO_UMC_DESCRIPTIONS,
)
from app.case_workspace_models import CaseClarification, CaseClarificationReply, IcsrFormDraft
from app.case_numbering import business_timezone
from app.concurrency import require_version
from app.database import get_db
from app.models import utcnow
from app.pagination import paginate_query
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import redirect_with_message
from app.unit_of_work import atomic_write


router = APIRouter()
edit_permissions = [Depends(require_any_permission("edit", "icsr_workflow")), Depends(require_csrf)]


async def form_data(request: Request):
    return await request.form()


def load_case(db, case_id):
    case = crud.get_case(db, case_id)
    if not case or case.is_deleted:
        raise HTTPException(404, "Случай не найден.")
    return case


def render_case_page(request, db, case, *, audit_page=1, **form_context):
    audit_days, audit_pagination = ([], None)
    if "audit_view" in request.state.permission_codes:
        audit_entries, audit_pagination = paginate_query(crud.case_audit_query(db, case.id), audit_page, 25)
        local_zone = business_timezone()
        # SQLite can return UTC timestamps without tzinfo.
        timed_entries = (
            (entry.timestamp.replace(tzinfo=entry.timestamp.tzinfo or timezone.utc).astimezone(local_zone), entry)
            for entry in audit_entries
        )
        audit_days = [(day, list(rows)) for day, rows in groupby(timed_entries, key=lambda row: row[0].date())]
    causality_assessments = crud.list_case_causality_assessments(db, case)
    current_user = getattr(request.state, "current_user", None)
    ae_context = {}
    if case.safety_report and case.safety_report.intake_enabled:
        pv_route = ae_card.route_for(case.safety_report)
        if pv_route:
            ae_context = dict(ae_state=ae_card.state_for(case.safety_report, pv_route.details),
                ae_contacts=[ae_card.directory_person(row) for row in crud.list_contract_contacts(db)],
                ae_products=[dict(id=row.id, name=row.product_name) for row in crud.list_products(db)],
                ae_case_mode=True, report=case.safety_report, route_numbers={"pv": pv_route.route_number})
    return templates.TemplateResponse(
        request,
        "case_detail.html",
        {
            "request": request,
            "case": case,
            "reactions_editable": not crud.case_is_controlled(case),
            "products": crud.list_products(db),
            "partners": crud.list_partners(db),
            "audit_days": audit_days,
            "audit_pagination": audit_pagination,
            "causality_assessments": causality_assessments,
            "who_umc_categories": WHO_UMC_CATEGORIES,
            "who_umc_descriptions": WHO_UMC_DESCRIPTIONS,
            "naranjo_questions": NARANJO_QUESTIONS,
            "assessor_roles": ASSESSOR_ROLES,
            "assessor_role_labels": dict(ASSESSOR_ROLES),
            "default_assessor_name": (
                current_user.full_name or current_user.email if current_user else ""
            ),
            "default_assessor_role": "ars" if current_user else None,
            "causality_result_labels": CAUSALITY_RESULT_LABELS,
            "naranjo_answers_by_assessment": {
                assessment.id: json.loads(assessment.naranjo_answers_json)
                for assessment in causality_assessments
                if assessment.naranjo_answers_json
            },
            "today": date.today(),
            "message": request.query_params.get("message"),
            "error": request.query_params.get("error"),
            "validation": request.query_params.get("validation"),
            "active_page": "cases",
            **workspace.workspace_context(db, case),
            **ae_context,
            **form_context,
        },
    )


def editable_case(db, case_id, expected_version):
    case = load_case(db, case_id)
    require_version(case, expected_version)
    try:
        crud.assert_case_editable(case)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return case


@router.post("/cases/{case_id}/forms", dependencies=edit_permissions)
@atomic_write
def create_case_form(
    case_id: str,
    template_code: str = Form(...),
    expected_version: int = Form(..., gt=0),
    followup_id: str = Form(""),
    db: Session = Depends(get_db),
):
    case = editable_case(db, case_id, expected_version)
    template = workspace.template_for(case, template_code)
    if template is None:
        raise HTTPException(404, "Шаблон для этого случая недоступен.")
    if followup_id and followup_id not in {row.id for row in workspace.received_followups(case)}:
        raise HTTPException(422, "Выберите полученное повторное сообщение этого случая.")
    data = workspace.snapshot(case, template)
    draft = IcsrFormDraft(
        case_id=case.id, template_code=template.code, followup_id=followup_id or None,
        partner_id=case.partner_id if template.partner_code else None,
        values=data, source_values=data,
    )
    db.add(draft)
    db.flush()
    workspace.audit_event(db, case, draft, "create", template.code, after=draft.status)
    db.commit()
    return RedirectResponse(f"/cases/{case.id}/forms/{draft.id}", status_code=303)


@router.get("/cases/{case_id}/forms/{draft_id}", response_class=HTMLResponse)
def view_case_form(case_id: str, draft_id: str, request: Request,
                   preview: bool = False, section: int = 0, audit_page: int = 1,
                   db: Session = Depends(get_db)):
    case = load_case(db, case_id)
    draft = workspace.draft_for(db, case, draft_id)
    template = workspace.template_for(case, draft.template_code)
    followup = next((row for row in case.followups if row.id == draft.followup_id), None)
    return render_case_page(
        request, db, case, audit_page=audit_page, icsr_form=draft,
        form_template=template, form_labels=workspace.FIELD_LABELS, form_followup=followup,
        form_preview=preview, form_section=max(0, min(section, len(template.groups) - 1)),
        form_source_changed=draft.source_values != workspace.snapshot(case, template),
    )


@router.post("/cases/{case_id}/forms/{draft_id}", dependencies=edit_permissions)
@atomic_write
def save_case_form(
    case_id: str, draft_id: str,
    expected_version: int = Form(..., gt=0),
    expected_draft_version: int = Form(..., gt=0),
    action: Literal["save", "prepare", "refresh"] = Form(...),
    section: int = Form(0),
    form=Depends(form_data), db: Session = Depends(get_db),
):
    case = editable_case(db, case_id, expected_version)
    draft = workspace.draft_for(db, case, draft_id)
    template = workspace.template_for(case, draft.template_code)
    workspace.change_draft(db, case, draft, template, action, form, expected_draft_version)
    db.commit()
    query = {"section": max(0, min(section, len(template.groups) - 1))}
    if action == "prepare":
        query["preview"] = "true"
    url = f"/cases/{case.id}/forms/{draft.id}?{urlencode(query)}"
    return redirect_with_message(url, message={
        "save": "Черновик сохранён.", "prepare": "Форма отмечена как подготовленная.",
        "refresh": "Общие поля обновлены из случая.",
    }[action])


@router.post("/cases/{case_id}/clarifications", dependencies=edit_permissions)
@atomic_write
def create_clarification(
    case_id: str,
    expected_version: int = Form(..., gt=0),
    form=Depends(form_data), db: Session = Depends(get_db),
):
    case = editable_case(db, case_id, expected_version)
    sent_on = workspace.input_date(form, "sent_on", required=True)
    due_on = workspace.input_date(form, "due_on")
    if due_on and due_on < sent_on:
        raise HTTPException(422, "Срок ответа не может быть раньше даты запроса.")
    entry = CaseClarification(
        case_id=case.id, sent_on=sent_on, due_on=due_on,
        recipient=workspace.form_text(form, "recipient", max_length=255, required=True),
        question=workspace.form_text(form, "question", required=True),
        attempts=[],
    )
    db.add(entry)
    db.flush()
    workspace.audit_event(db, case, entry, "create", "Запрос уточнений", after=entry.status)
    db.commit()
    return redirect_with_message(f"/cases/{case.id}?tab=followup", message="Запрос уточнений сохранён.")


@router.post("/cases/{case_id}/clarifications/{request_id}", dependencies=edit_permissions)
@atomic_write
def edit_clarification(
    case_id: str, request_id: str,
    expected_version: int = Form(..., gt=0),
    expected_request_version: int = Form(..., gt=0),
    action: Literal["status", "attempt"] = Form(...),
    form=Depends(form_data), db: Session = Depends(get_db),
):
    case = editable_case(db, case_id, expected_version)
    entry = db.get(CaseClarification, request_id)
    if not entry or entry.is_deleted or entry.case_id != case.id:
        raise HTTPException(404, "Запрос не найден.")
    workspace.update_request(db, case, entry, action, form, expected_request_version)
    db.commit()
    return redirect_with_message(f"/cases/{case.id}?tab=followup", message="Запрос обновлён.")


@router.post("/cases/{case_id}/followups/{followup_id}/review", dependencies=edit_permissions)
@atomic_write
def review_followup(
    case_id: str, followup_id: str,
    expected_version: int = Form(..., gt=0),
    expected_followup_version: int = Form(..., gt=0),
    form=Depends(form_data), db: Session = Depends(get_db),
):
    case = editable_case(db, case_id, expected_version)
    followup = next((row for row in workspace.received_followups(case) if row.id == followup_id), None)
    if followup is None:
        raise HTTPException(404, "Повторное сообщение не найдено.")
    require_version(followup, expected_followup_version)
    if followup.processed_at is not None:
        raise HTTPException(409, "Повторное сообщение уже разобрано.")
    if form.get("apply_outcome") == "true":
        outcome = workspace.form_text(form, "outcome", max_length=100, required=True)
        workspace.audit_event(db, case, case, "update", "case_outcome", case.case_outcome, outcome)
        case.case_outcome = outcome
    followup.processed_at = utcnow()
    followup.processed_by_user_id = crud.audit_user_id(db)
    workspace.audit_event(db, case, followup, "update", "Разбор повторного сообщения", after="Разобрано")
    db.commit()
    return redirect_with_message(f"/cases/{case.id}?tab=followup&follow=messages", message="Разбор сообщения сохранён.")


@router.post("/cases/{case_id}/followups/{followup_id}/clarifications", dependencies=edit_permissions)
@atomic_write
def set_followup_requests(
    case_id: str, followup_id: str,
    expected_version: int = Form(..., gt=0),
    clarification_ids: list[str] | None = Form(None),
    db: Session = Depends(get_db),
):
    case = editable_case(db, case_id, expected_version)
    followup = next((row for row in workspace.received_followups(case) if row.id == followup_id), None)
    if followup is None:
        raise HTTPException(404, "Повторное сообщение не найдено.")
    requests = workspace.clarifications(db, case.id)
    selected = set(clarification_ids or [])
    if not selected <= {entry.id for entry in requests}:
        raise HTTPException(422, "Выберите запросы этого случая.")
    for entry in requests:
        link = next((reply for reply in entry.replies if reply.followup_id == followup.id), None)
        if entry.id in selected and link is None:
            db.add(CaseClarificationReply(clarification_id=entry.id, followup_id=followup.id))
            workspace.audit_event(db, case, followup, "link", "Ответ на запрос уточнений", after=entry.id)
        elif entry.id not in selected and link is not None:
            db.delete(link)
            workspace.audit_event(db, case, followup, "unlink", "Ответ на запрос уточнений", before=entry.id)
    db.commit()
    return redirect_with_message(f"/cases/{case.id}?tab=followup&follow=messages", message="Связи с запросами сохранены.")
