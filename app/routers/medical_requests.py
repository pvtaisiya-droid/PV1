from datetime import datetime
import hashlib
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy.orm import Session

from app import crud, medical_requests as medical
from app.audit import log_audit
from app.auth import require_permission
from app.config import get_settings
from app.database import get_db
from app.duplicates import DuplicateContactError
from app.models import DocumentVersion, User
from app.rbac import permission_codes_for_user
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import redirect_with_message
from app.unit_of_work import atomic_write

router = APIRouter()


async def form_data(request: Request):
    return await request.form()


def page(request, db, route, *, form=None, validation=None, status_code=200):
    state = medical.state_for(route)
    if form is not None:
        for key in ("question", "draft", "references", "owner_id", "due_date", "person_source", "contact_id",
                    "name", "email", "phone", "reviewer_id", "review_notes", "recipient", "channel", "destination", "sent_date", "send_note"):
            if key in form and isinstance(form[key], str):
                state[key] = form[key]
        if "product_ids" in form:
            state["product_ids"] = form.getlist("product_ids")
    default_step = {"draft": "preparation", "review": "review", "approved": "review", "closed": "response"}[state["phase"]]
    step = (form.get("return_step") if form is not None else request.query_params.get("step")) or default_step
    if step not in {"preparation", "review", "response"}:
        step = default_step
    users = crud.list_users(db)
    contacts = crud.list_contract_contacts(db)
    people = {"sender": {key: getattr(route.report, "sender_" + key) or "" for key in ("name", "email", "phone")},
              "reporter": {key: getattr(route.report, "reporter_" + key) or "" for key in ("name", "email", "phone")}}
    products = crud.list_products(db)
    def local_time(value):
        if not value:
            return "—"
        return datetime.fromisoformat(value).astimezone(ZoneInfo(get_settings().business_timezone)).strftime("%d.%m.%Y %H:%M")
    return templates.TemplateResponse(request, "medical_request.html", {
        "request": request, "active_page": "medical_requests", "route": route, "report": route.report,
        "state": state, "step": step, "phase_labels": medical.PHASES, "event_labels": medical.EVENTS,
        "channels": medical.CHANNELS, "users": users,
        "reviewers": [user for user in users if "approve" in permission_codes_for_user(user)],
        "contacts": contacts, "products": products,
        "people": people, "contact_data": {c.id: {"name": c.known_name or "", "email": c.email or "",
            "phone": c.mobile_phone or c.work_phone or ""} for c in contacts},
        "files": medical.shown_files(db, route, state),
        "documents": [d for d in route.report.attachments if not d.is_deleted],
        "frozen": state["versions"][-1] if state["versions"] and state["phase"] != "draft" else None,
        "approval_user": db.get(User, state["approved_by"]) if state.get("approved_by") else None,
        "owner": db.get(User, state["owner_id"]) if state.get("owner_id") else None,
        "validation": validation, "message": request.query_params.get("message"),
        "save_contact_requested": form is not None and medical.flag(form, "save_contact"),
        "today": datetime.now(ZoneInfo(get_settings().business_timezone)).date(),
        "local_time": local_time,
    }, status_code=status_code)


@router.get("/medical-requests/{route_id}", response_class=HTMLResponse)
def medical_request_card(route_id: str, request: Request, db: Session = Depends(get_db)):
    return page(request, db, medical.get_route(db, route_id))


def mutate(route_id, action, request, db, form):
    try:
        route = medical.change(db, route_id, action, form, request.state.current_user, request.state.permission_codes)
    except ValueError as exc:
        db.rollback()
        from app.i18n import translate
        message = "A matching contact already exists. Select it from the directory." if isinstance(exc, DuplicateContactError) else str(exc)
        return page(request, db, medical.get_route(db, route_id), form=form,
                    validation=translate(message, request.state.lang), status_code=409 if isinstance(exc, DuplicateContactError) else 422)
    state = medical.state_for(route)
    step = {"draft": "preparation", "review": "review", "approved": "review", "closed": "response"}[state["phase"]]
    if action == "save":
        step = form.get("return_step") or step
    return redirect_with_message(f"/medical-requests/{route.id}?step={step}&saved=1", message=medical.EVENTS[action])


@router.post("/medical-requests/{route_id}/save", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def save_request(route_id: str, request: Request, form=Depends(form_data), db: Session = Depends(get_db)):
    return mutate(route_id, "save", request, db, form)


@router.post("/medical-requests/{route_id}/submit", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def submit_request(route_id: str, request: Request, form=Depends(form_data), db: Session = Depends(get_db)):
    return mutate(route_id, "submit", request, db, form)


@router.post("/medical-requests/{route_id}/return", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def return_request(route_id: str, request: Request, form=Depends(form_data), db: Session = Depends(get_db)):
    return mutate(route_id, "return", request, db, form)


@router.post("/medical-requests/{route_id}/revise", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def revise_request(route_id: str, request: Request, form=Depends(form_data), db: Session = Depends(get_db)):
    return mutate(route_id, "revise", request, db, form)


@router.post("/medical-requests/{route_id}/approve", dependencies=[Depends(require_permission("approve")), Depends(require_csrf)])
@atomic_write
def approve_request(route_id: str, request: Request, form=Depends(form_data), db: Session = Depends(get_db)):
    return mutate(route_id, "approve", request, db, form)


@router.post("/medical-requests/{route_id}/complete", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def complete_request(route_id: str, request: Request, form=Depends(form_data), db: Session = Depends(get_db)):
    return mutate(route_id, "complete", request, db, form)


@router.get("/medical-requests/{route_id}/files/{version_id}", dependencies=[Depends(require_permission("view"))])
def medical_file(route_id: str, version_id: str, request: Request, db: Session = Depends(get_db)):
    from app.routers.placeholders import resolve_document_path
    route = medical.get_route(db, route_id)
    state = medical.state_for(route)
    files = medical.shown_files(db, route, state)
    allowed = [file for group in files.values() for file in group]
    allowed.extend(file for version in state["versions"] for group in version["files"].values() for file in group)
    if not any(file["version_id"] == version_id for file in allowed):
        raise HTTPException(404, "Document version not found.")
    version = db.get(DocumentVersion, version_id)
    if version is None or version.is_deleted:
        raise HTTPException(404, "Document version not found.")
    path = resolve_document_path(version.storage_path)
    if not path or not path.is_file():
        raise HTTPException(404, "Document file not found.")
    if version.checksum_sha256:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != version.checksum_sha256:
                raise HTTPException(409, "Document integrity check failed.")
    log_audit(db, entity_type="DocumentVersion", entity_id=version.id, action="download",
              user_id=request.state.current_user.id, source_module="Medical requests")
    db.commit()
    return FileResponse(path, filename=version.file_name)
