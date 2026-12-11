from datetime import datetime, timezone
import hashlib
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy.orm import Session

from app import crud, quality_complaints as quality
from app.audit import log_audit
from app.auth import require_permission
from app.config import get_settings
from app.database import get_db
from app.duplicates import DuplicateContactError
from app.models import ContractContact, DocumentVersion, User
from app.message_intake import COMPLAINT_GROUPS
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import redirect_with_message
from app.unit_of_work import atomic_write

router = APIRouter()


async def form_data(request: Request):
    return await request.form()


def page(request, db, route, *, form=None, validation=None, status_code=200):
    state = quality.state_for(route)
    if form is not None:
        locked = (quality.ROUTE_LOCKED if state["phase"] != "registered" else set()) | (quality.RESULT_LOCKED if state["phase"] == "ready" else set())
        for key in (*quality.TEXT_FIELDS, *quality.DATE_FIELDS, *quality.IDENTIFIER_FIELDS, *quality.CHOICE_FIELDS, "name", "email", "phone"):
            if key in form and key not in locked and isinstance(form[key], str):
                state[key] = form[key]
        for key in quality.BOOL_FIELDS:
            state[key] = quality.flag(form, key)
        for key in ("product_ids", "complaints"):
            if ("products_present" if key == "product_ids" else "complaints_present") in form:
                state[key] = form.getlist(key)
    default_step = "complaint" if state["phase"] == "registered" else "result" if state["phase"] in {"ready", "closed"} else "review"
    step = (form.get("return_step") if form is not None else request.query_params.get("step")) or default_step
    if step not in {"complaint", "review", "result"}:
        step = default_step
    people = {source: {key: getattr(route.report, source + "_" + key) or "" for key in ("name", "email", "phone")}
              for source in ("sender", "reporter")}
    contacts = crud.list_contract_contacts(db)
    if state["contact_id"] and not any(contact.id == state["contact_id"] for contact in contacts):
        historical = db.get(ContractContact, state["contact_id"])
        if historical:
            contacts.append(historical)
    def local_time(value):
        if not value:
            return "—"
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(ZoneInfo(get_settings().business_timezone)).strftime("%d.%m.%Y %H:%M")
    return templates.TemplateResponse(request, "quality_complaint.html", {
        "request": request, "active_page": "quality_complaints", "route": route, "report": route.report,
        "state": state, "step": step, "phase_labels": quality.PHASES, "event_labels": quality.EVENTS,
        "results": quality.RESULTS, "channels": quality.CHANNELS, "users": crud.list_users(db),
        "contacts": contacts, "partners": crud.list_partners(db), "products": crud.list_products(db),
        "complaint_groups": COMPLAINT_GROUPS, "legacy_complaints": quality.LEGACY_COMPLAINTS,
        "cases": quality.linked_cases(db, route), "people": people,
        "contact_data": {c.id: {"name": c.known_name or "", "email": c.email or "", "phone": c.mobile_phone or c.work_phone or ""} for c in contacts},
        "files": quality.shown_files(db, route, state),
        "documents": [d for d in route.report.attachments if not d.is_deleted],
        "owner": db.get(User, state["owner_id"]) if state.get("owner_id") else None,
        "validation": validation, "message": request.query_params.get("message"),
        "save_contact_requested": form is not None and quality.flag(form, "save_contact"),
        "update_note": form.get("update_note", "") if form is not None else "",
        "today": datetime.now(ZoneInfo(get_settings().business_timezone)).date(), "local_time": local_time,
    }, status_code=status_code)


@router.get("/quality-complaints/{route_id}", response_class=HTMLResponse)
def quality_complaint_card(route_id: str, request: Request, db: Session = Depends(get_db)):
    return page(request, db, quality.get_route(db, route_id))


@router.post("/quality-complaints/{route_id}/save", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@router.post("/quality-complaints/{route_id}/start", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@router.post("/quality-complaints/{route_id}/change-route", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@router.post("/quality-complaints/{route_id}/result", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@router.post("/quality-complaints/{route_id}/revise-result", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@router.post("/quality-complaints/{route_id}/update", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@router.post("/quality-complaints/{route_id}/complete", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def change_complaint(route_id: str, request: Request, form=Depends(form_data), db: Session = Depends(get_db)):
    action = request.url.path.rsplit("/", 1)[-1]
    try:
        route = quality.change(db, route_id, action, form, request.state.current_user, request.state.permission_codes)
    except ValueError as exc:
        db.rollback()
        message = "Найден совпадающий контакт. Выберите его из справочника." if isinstance(exc, DuplicateContactError) else str(exc)
        return page(request, db, quality.get_route(db, route_id), form=form, validation=message,
                    status_code=409 if isinstance(exc, DuplicateContactError) else 422)
    step = form.get("return_step") or "complaint"
    if action == "start":
        step = "review"
    elif action in {"result", "revise-result", "complete"}:
        step = "result"
    return redirect_with_message(f"/quality-complaints/{route.id}?step={step}&saved=1", message=quality.EVENTS[action])


@router.get("/quality-complaints/{route_id}/files/{version_id}", dependencies=[Depends(require_permission("view"))])
def quality_file(route_id: str, version_id: str, request: Request, db: Session = Depends(get_db)):
    from app.routers.placeholders import resolve_document_path
    route = quality.get_route(db, route_id)
    state = quality.state_for(route)
    allowed = [file for group in quality.shown_files(db, route, state).values() for file in group]
    allowed.extend(quality.frozen_files(state))
    if not any(file["version_id"] == version_id for file in allowed):
        raise HTTPException(404, "Версия документа не найдена.")
    version = db.get(DocumentVersion, version_id)
    if version is None or version.is_deleted:
        raise HTTPException(404, "Версия документа не найдена.")
    path = resolve_document_path(version.storage_path)
    if not path or not path.is_file():
        raise HTTPException(404, "Файл документа не найден.")
    if version.checksum_sha256:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != version.checksum_sha256:
                raise HTTPException(409, "Нарушена целостность файла документа.")
    log_audit(db, entity_type="DocumentVersion", entity_id=version.id, action="download",
              user_id=request.state.current_user.id, source_module="Quality complaints")
    db.commit()
    return FileResponse(path, filename=version.file_name)
