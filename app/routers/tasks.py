from datetime import date
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session, joinedload, load_only
from starlette.datastructures import QueryParams, URL

from app import crud, models, schemas
from app.auth import require_any_permission, require_permission
from app.concurrency import protect_record, require_version
from app.database import get_db
from app.pagination import paginate_items
from app.plan_events import EVENT_LABELS, display_deadline, period_end
from app.security import require_csrf
from app.statuses import status_codes
from app.templating import templates
from app.unit_of_work import atomic_write
from app.ui_helpers import active_filters, contains_search, redirect_with_message, unique_values


router = APIRouter()

TASK_STATUS_OPTIONS = status_codes("task") + ["overdue"]
LEGACY_TASK_STATUS_OPTIONS = ["Open", "In Progress", "Completed", "Cancelled"]
TASK_PRIORITY_OPTIONS = ["low", "normal", "high", "critical"]
CREATE_TASK = Depends(require_any_permission("create", "create_related_requests", "comment"))
EDIT_TASK = Depends(require_permission("edit"))
RELATED_TASK_TYPES = {
    "Case": (models.Case, "ICSR"),
    "Partner": (models.Partner, "Partner"),
    "PSUR": (models.PSURPlan, "PSUR"),
    "PartnerReconciliation": (models.PartnerReconciliation, "Reconciliation"),
}


@router.get("/tasks", response_class=HTMLResponse)
def tasks_page(
    request: Request,
    search: str | None = None,
    status_filter: str | None = None,
    responsible_filter: str | None = None,
    page: int = 1,
    per_page: int | None = None,
    db: Session = Depends(get_db),
):
    all_tasks = crud.list_tasks(db)
    related_objects = task_related_objects(db)
    tasks = [
        task
        for task in all_tasks
        if contains_search(
            search,
            task.title,
            task.description,
            task.comment,
            task.related_entity_type,
            task.related_entity_id,
            related_objects.get((task.related_entity_type, task.related_entity_id), {}).get("label"),
            task.responsible_person,
            task.assigned_to.full_name if task.assigned_to else "",
            task.assigned_to.email if task.assigned_to else "",
        )
        and (not status_filter or task.status == status_filter)
        and (not responsible_filter or task_responsible(task) == responsible_filter)
    ]
    filters = {
        "search": search or "",
        "status_filter": status_filter or "",
        "responsible_filter": responsible_filter or "",
        "active": active_filters(
            search=search,
            status_filter=status_filter,
            responsible_filter=responsible_filter,
        ),
    }
    page_tasks, pagination = paginate_items(tasks, page, per_page)
    return templates.TemplateResponse(
        request,
        "tasks.html",
        {
            "request": request,
            "active_page": "tasks",
            "tasks": page_tasks,
            "users": crud.list_users(db),
            "related_objects": related_objects,
            "related_types": RELATED_TASK_TYPES,
            "status_options": TASK_STATUS_OPTIONS,
            "legacy_status_options": LEGACY_TASK_STATUS_OPTIONS,
            "priority_options": TASK_PRIORITY_OPTIONS,
            "responsible_options": unique_values([task_responsible(task) for task in all_tasks]),
            "display_deadline": display_deadline,
            "filters": filters,
            "total_count": len(all_tasks),
            "filtered_count": len(tasks),
            "pagination": pagination,
            "today": date.today(),
            "message": request.query_params.get("message"),
            "error": request.query_params.get("error"),
            "validation": request.query_params.get("validation"),
        },
    )


@router.get("/tasks/new", response_class=HTMLResponse, dependencies=[CREATE_TASK])
def new_task_page(
    request: Request,
    plan_filter: str = "week",
    return_to: str | None = None,
    relation: str | None = None,
    db: Session = Depends(get_db),
):
    return render_task_form(request, db, plan_filter=plan_filter, task_origin=safe_task_return_url(return_to), relation=relation)


@router.get("/tasks/audit-inspection/new", response_class=HTMLResponse, dependencies=[CREATE_TASK])
def audit_inspection_page(request: Request, plan_filter: str = "week", db: Session = Depends(get_db)):
    return render_audit_inspection(request, db, plan_filter)


@router.post("/tasks/audit-inspection/new", dependencies=[CREATE_TASK, Depends(require_csrf)])
@atomic_write
def create_audit_inspection(
    request: Request,
    event_type: Literal["audit", "inspection"] = Form(...),
    audit_organizer: str = Form("", max_length=255),
    audit_target: str = Form("", max_length=240),
    inspection_authority: str = Form("", max_length=255),
    inspection_target: str = Form("", max_length=240),
    due_precision: Literal["date", "month", "quarter"] = Form("date"),
    due_date: date | None = Form(None),
    due_month: str = Form(""),
    due_year: int | None = Form(None),
    due_quarter: int | None = Form(None),
    responsible_person: str = Form(..., max_length=255),
    plan_filter: str = Form("week"),
    db: Session = Depends(get_db),
):
    values = {
        "event_type": event_type,
        "audit_organizer": audit_organizer,
        "audit_target": audit_target,
        "inspection_authority": inspection_authority,
        "inspection_target": inspection_target,
        "due_precision": due_precision,
        "due_date": due_date,
        "due_month": due_month,
        "due_year": due_year,
        "due_quarter": due_quarter,
        "responsible_person": responsible_person,
    }
    if event_type == "audit":
        organizer, target, label = audit_organizer.strip(), audit_target.strip(), "Кто проводит аудит"
    else:
        organizer, target, label = inspection_authority.strip(), inspection_target.strip(), "Орган инспекции"
    responsible = responsible_person.strip()
    if not (organizer and target and responsible):
        return render_audit_inspection(request, db, plan_filter, values, "Укажите организатора, объект и ответственного.")
    try:
        deadline = due_date if due_precision == "date" else period_end(due_precision, due_month, due_year, due_quarter)
        if deadline is None:
            raise ValueError
    except ValueError:
        return render_audit_inspection(request, db, plan_filter, values, "Укажите дату или выберите период.")
    current_user = getattr(request.state, "current_user", None)
    event = crud.create_task(
        db,
        schemas.TaskCreate(
            title=f"{EVENT_LABELS[event_type]} — {target}",
            description=f"{label}: {organizer}",
            due_date=deadline,
            due_precision=None if due_precision == "date" else due_precision,
            plan_event_type=event_type,
            responsible_person=responsible,
        ),
        created_by_user_id=current_user.id if current_user else None,
    )
    period_filter = due_precision if due_precision in {"month", "quarter"} else plan_filter
    return redirect_with_message(task_return_url(period_filter, saved_event=event.id))


def render_audit_inspection(request, db, plan_filter, values=None, validation=None):
    return templates.TemplateResponse(request, "audit_inspection_form.html", {
        "active_page": "dashboard",
        "plan_filter": plan_filter,
        "return_url": task_return_url(plan_filter),
        "users": crud.list_users(db),
        "values": values or {},
        "validation": validation,
    }, status_code=422 if validation else 200)


@router.get(
    "/tasks/{task_id}/edit",
    response_class=HTMLResponse,
    dependencies=[EDIT_TASK],
)
def edit_task_page(
    task_id: str,
    request: Request,
    plan_filter: str | None = None,
    db: Session = Depends(get_db),
):
    task = crud.get_task(db, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return render_task_form(request, db, task=task, plan_filter=plan_filter)


@router.post("/tasks", dependencies=[CREATE_TASK])
@router.post("/tasks/new", dependencies=[CREATE_TASK, Depends(require_csrf)])
@atomic_write
def create_task_form(
    request: Request,
    title: str = Form(..., max_length=255),
    description: str | None = Form(None),
    status_value: str = Form("new"),
    priority: str = Form("normal"),
    due_date: date | None = Form(None),
    assigned_to_user_id: str | None = Form(None),
    responsible_person: str | None = Form(None, max_length=255),
    related_entity_type: str | None = Form(None),
    related_entity_id: str | None = Form(None),
    comment: str | None = Form(None),
    expected_related_version: int | None = Form(None, gt=0),
    link_submitted: bool = Form(False),
    plan_filter: str = Form("week"),
    return_to: str | None = Form(None),
    db: Session = Depends(get_db),
):
    standalone_form = request.scope["route"].path == "/tasks/new"
    task_origin = safe_task_return_url(return_to) if standalone_form else None
    form_url = "/tasks"
    if standalone_form:
        form_params = {"plan_filter": plan_filter}
        if task_origin is not None:
            form_params["return_to"] = task_origin
        if link_submitted:
            form_params["relation"] = f"{related_entity_type}:{related_entity_id}" if related_entity_id else ""
        form_url = "/tasks/new?" + urlencode(form_params)
    if not title.strip():
        return redirect_with_message(form_url, validation="Task title is required.")
    if standalone_form and due_date is None:
        return redirect_with_message(form_url, validation="Task due date is required.")
    if standalone_form and (status_value not in TASK_STATUS_OPTIONS or priority not in TASK_PRIORITY_OPTIONS):
        return redirect_with_message(form_url, validation="Invalid task status or priority.")
    validate_task_link(db, related_entity_type, related_entity_id, expected_related_version)
    assigned_user = crud.get_user(db, assigned_to_user_id) if assigned_to_user_id else None
    if standalone_form and assigned_to_user_id and assigned_user is None:
        return redirect_with_message(form_url, validation="Task assignee not found.")
    current_user = getattr(request.state, "current_user", None)
    crud.create_task(
        db,
        schemas.TaskCreate(
            title=title.strip(),
            description=description,
            status=status_value,
            priority=priority,
            due_date=due_date,
            assigned_to_user_id=assigned_to_user_id or None,
            responsible_person=(responsible_person or "").strip()
            or (assigned_user.full_name or assigned_user.email if assigned_user else None),
            related_entity_type=related_entity_type,
            related_entity_id=related_entity_id,
            comment=comment,
        ),
        created_by_user_id=current_user.id if current_user else None,
    )
    if task_origin is not None:
        origin_url = URL(task_origin)
        if origin_url.path in {"/", "/dashboard"}:
            return redirect_with_message(task_origin, message="Task saved.")
        return redirect_with_message(str(origin_url.include_query_params(task_saved="1")))
    return redirect_with_message(task_return_url(plan_filter if standalone_form else None), message="Task saved.")


@router.post("/tasks/{task_id}/edit", dependencies=[EDIT_TASK, Depends(require_csrf)])
@atomic_write
def edit_task_form(
    task_id: str,
    request: Request,
    expected_version: int = Form(..., gt=0),
    title: str = Form(..., max_length=255),
    description: str | None = Form(None),
    status_value: str = Form(...),
    priority: str = Form(...),
    due_date: date | None = Form(None),
    due_precision: Literal["date", "month", "quarter"] = Form("date"),
    due_month: str = Form(""),
    due_year: int | None = Form(None),
    due_quarter: int | None = Form(None),
    assigned_to_user_id: str | None = Form(None),
    responsible_person: str | None = Form(None, max_length=255),
    comment: str | None = Form(None),
    related_entity_type: str | None = Form(None),
    related_entity_id: str | None = Form(None),
    expected_related_version: int | None = Form(None, gt=0),
    link_submitted: bool = Form(False),
    plan_filter: str | None = Form(None),
    db: Session = Depends(get_db),
):
    task = crud.get_task(db, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    require_version(task, expected_version)
    form_url = f"/tasks/{task.id}/edit"
    if plan_filter is not None:
        form_url += "?" + urlencode({"plan_filter": plan_filter})
    if not title.strip():
        return redirect_with_message(form_url, validation="Task title is required.")
    if task.plan_event_type and due_precision != "date":
        try:
            due_date = period_end(due_precision, due_month, due_year, due_quarter)
        except ValueError:
            return redirect_with_message(form_url, validation="Укажите месяц или квартал.")
    if (plan_filter is not None or task.plan_event_type) and due_date is None:
        return redirect_with_message(form_url, validation="Task due date is required.")
    if (
        status_value not in TASK_STATUS_OPTIONS + LEGACY_TASK_STATUS_OPTIONS + [task.status]
        or priority not in TASK_PRIORITY_OPTIONS + [task.priority]
    ):
        return redirect_with_message(form_url, validation="Invalid task status or priority.")
    if assigned_to_user_id and assigned_to_user_id != task.assigned_to_user_id:
        if crud.get_user(db, assigned_to_user_id) is None:
            return redirect_with_message(form_url, validation="Task assignee not found.")
    current_user = getattr(request.state, "current_user", None)
    changes = {
        "title": title.strip(),
        "description": description,
        "status": status_value,
        "priority": priority,
        "due_date": due_date,
        "assigned_to_user_id": assigned_to_user_id or None,
        "responsible_person": responsible_person,
        "comment": comment,
    }
    if task.plan_event_type:
        changes["due_precision"] = None if due_precision == "date" else due_precision
    new_link = related_entity_type, related_entity_id
    if (link_submitted or any(new_link)) and new_link != (task.related_entity_type, task.related_entity_id):
        validate_task_link(db, *new_link, expected_related_version)
        changes.update(related_entity_type=related_entity_type, related_entity_id=related_entity_id)
    crud.update_task(
        db,
        task,
        changes,
        changed_by_user_id=current_user.id if current_user else None,
    )
    if task.plan_event_type and plan_filter is not None:
        return redirect_with_message(task_return_url(task.due_precision or plan_filter, saved_event=task.id))
    return redirect_with_message(task_return_url(plan_filter), message="Task saved.")


@router.post(
    "/tasks/{task_id}/status",
    dependencies=[Depends(require_any_permission("edit", "comment"))],
)
@atomic_write
def update_task_status_form(
    task_id: str,
    request: Request,
    status_value: str = Form(...),
    expected_version: int = Form(..., gt=0),
    db: Session = Depends(get_db),
):
    protect_record(db, models.Task, task_id, expected_version)
    task = crud.get_task(db, task_id)
    if not task:
        return redirect_with_message("/tasks", error="Task not found.")
    allowed_statuses = set(TASK_STATUS_OPTIONS + LEGACY_TASK_STATUS_OPTIONS)
    if status_value not in allowed_statuses:
        return redirect_with_message("/tasks", validation="Invalid task status.")
    current_user = getattr(request.state, "current_user", None)
    crud.update_task_status(
        db,
        task,
        status=status_value,
        changed_by_user_id=current_user.id if current_user else None,
    )
    return redirect_with_message("/tasks", message="Task status saved.")


def task_responsible(task) -> str:
    return (
        task.responsible_person
        or (task.assigned_to.full_name if task.assigned_to else None)
        or (task.assigned_to.email if task.assigned_to else None)
        or ""
    )


def task_related_objects(db: Session) -> dict:
    options = {}
    for kind, (model, _) in RELATED_TASK_TYPES.items():
        query = db.query(model).filter(model.is_deleted.is_(False))
        if kind == "Case":
            query = query.options(load_only(model.id, model.version, model.case_number))
        elif kind == "Partner":
            query = query.options(load_only(model.id, model.version, model.partner_name, model.partner_code, model.partner_type))
        elif kind == "PSUR":
            query = query.options(joinedload(model.workspace_report), joinedload(model.product), joinedload(model.active_substance))
        else:
            query = query.options(load_only(model.id, model.version, model.period_start, model.period_end),
                                  joinedload(model.partner).load_only(models.Partner.partner_name))
        for row in query:
            if kind == "Case":
                label, href = row.case_number, f"/cases/{row.id}"
            elif kind == "Partner":
                label = " · ".join(filter(None, (row.partner_name, row.partner_code)))
                href = f"/partners/{row.id}"
            elif kind == "PSUR":
                report = row.workspace_report
                names = dict.fromkeys(item.get("product_name") for item in (report.scope or [])) if report else {}
                product = ", ".join(filter(None, names)) or (
                    row.product.product_name if row.product else row.active_substance.substance_name if row.active_substance else None
                )
                number = f"№ {report.official_number}" if report and report.official_number else None
                label = " · ".join(filter(None, (number, product, related_period(row.reporting_period_start, row.reporting_period_end))))
                href = f"/psur/reports/{report.number}" if report else f"/psur/{row.id}"
            else:
                label = " · ".join(filter(None, (row.partner.partner_name if row.partner else None, related_period(row.period_start, row.period_end))))
                href = f"/partner-reconciliation?reconciliation_id={row.id}"
            options[(kind, row.id)] = {
                "label": label or row.id, "href": href, "version": row.version,
                "archived": kind == "Partner" and row.partner_type == "archive",
            }
    return options


def related_period(start, end) -> str:
    return " – ".join(value.strftime("%d.%m.%Y") for value in (start, end) if value)


def validate_task_link(db: Session, kind, record_id, expected_version) -> None:
    if kind is None and record_id is None:
        return
    entry = RELATED_TASK_TYPES.get(kind)
    if entry is None or not record_id or expected_version is None:
        raise HTTPException(status_code=422, detail="Select a related object and its version")
    model = entry[0]
    parent = protect_record(db, model, record_id, expected_version)
    if model is models.Case and crud.case_is_controlled(parent):
        raise HTTPException(status_code=409, detail="Case is locked. Reload before saving.")


def task_origin_link(origin: str | None, options: dict) -> tuple:
    if not origin:
        return None, None
    url = URL(origin)
    section, _, record_id = url.path.strip("/").partition("/")
    keys = {"cases": "Case", "partners": "Partner", "psur": "PSUR"}
    if section == "partner-reconciliation" and not record_id:
        return "PartnerReconciliation", QueryParams(url.query).get("reconciliation_id")
    if section == "psur" and record_id.startswith("reports/"):
        return next((key for key, entry in options.items() if key[0] == "PSUR" and entry["href"] == url.path), (None, None))
    return keys.get(section), record_id


def task_return_url(plan_filter: str | None, *, saved_event: str | None = None) -> str:
    if plan_filter is None:
        return "/tasks"
    params = {"plan_filter": plan_filter}
    if saved_event:
        params["saved_event"] = saved_event
    return "/?" + urlencode(params)


def safe_task_return_url(value: str | None) -> str | None:
    if (
        not value
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        return None
    return str(URL(value).remove_query_params(["message", "error", "validation", "task_saved"]))


def render_task_form(
    request: Request,
    db: Session,
    *,
    task: models.Task | None = None,
    plan_filter: str | None,
    task_origin: str | None = None,
    relation: str | None = None,
):
    related_objects = task_related_objects(db)
    if task:
        related_choice = (task.related_entity_type, task.related_entity_id)
    elif relation is not None:
        kind, _, record_id = relation.partition(":")
        related_choice = (kind, record_id)
        if related_choice not in related_objects:
            related_choice = (None, None)
    else:
        related_choice = task_origin_link(task_origin, related_objects)
        if related_choice not in related_objects:
            related_choice = (None, None)
    statuses = TASK_STATUS_OPTIONS + (LEGACY_TASK_STATUS_OPTIONS if task else [])
    priorities = TASK_PRIORITY_OPTIONS.copy()
    if task and task.status not in statuses:
        statuses.append(task.status)
    if task and task.priority not in priorities:
        priorities.append(task.priority)
    timing = {}
    if task and task.plan_event_type and task.due_date:
        timing = {
            "due_precision": task.due_precision or "date",
            "due_date": task.due_date if task.due_precision is None else None,
            "due_month": task.due_date.isoformat()[:7] if task.due_precision == "month" else "",
            "due_year": task.due_date.year,
            "due_quarter": (task.due_date.month - 1) // 3 + 1,
        }
    return templates.TemplateResponse(
        request,
        "task_form.html",
        {
            "active_page": "tasks",
            "task": task,
            "values": timing,
            "users": crud.list_users(db),
            "related_objects": related_objects,
            "related_types": RELATED_TASK_TYPES,
            "related_choice": related_choice,
            "suggested_link": not task and relation is None and related_choice in related_objects,
            "status_options": statuses,
            "priority_options": priorities,
            "plan_filter": plan_filter,
            "return_url": task_origin or task_return_url(plan_filter),
            "task_origin": task_origin,
            "validation": request.query_params.get("validation"),
        },
    )
