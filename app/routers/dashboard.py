from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app import crud
from app.case_numbering import business_timezone
from app.database import get_db
from app.models import Task
from app.plan_events import display_deadline, period_start
from app.templating import templates


router = APIRouter()


CHECKLIST_PAGES = {
    "new-partner": "Новый партнёр",
    "new-product": "Новый препарат",
    "new-safety-message": "Сообщение",
    "new-reconciliation": "Сверка",
    "new-document": "Документ",
    "literature-search": "Лит. поиск",
}

PLAN_FILTERS = {
    "overdue": "Просрочено",
    "today": "Сегодня",
    "week": "Эта неделя",
    "month": "Месяц",
    "quarter": "Квартал",
    "halfyear": "Полугодие",
    "year": "Год",
}

CLOSED_TASK_STATUSES = {"completed", "cancelled", "выполнено", "закрыто"}
TASK_MODULES = {
    "Case": "ИСНР",
    "Partner": "Партнёры",
    "PSUR": "ПООБ",
    "PartnerReconciliation": "Сверки",
}


@router.get("/", response_class=HTMLResponse)
@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(
    request: Request, plan_filter: str = "week", saved_event: str | None = None,
    db: Session = Depends(get_db),
):
    today = datetime.now(business_timezone()).date()
    selected_filter = plan_filter if plan_filter in PLAN_FILTERS else "week"
    plan_tasks = []
    event_saved = False
    for task in crud.list_tasks(db):
        matches = task_matches_filter(task, selected_filter, today)
        is_saved_event = task.id == saved_event and bool(task.plan_event_type)
        if matches or is_saved_event:
            row = prepare_plan_task(task, today)
            row["outside_filter"] = not matches
            plan_tasks.append(row)
        event_saved = event_saved or is_saved_event
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "request": request,
            "active_page": "dashboard",
            "today": today,
            "today_display": format_date(today),
            "plan_filters": PLAN_FILTERS,
            "selected_filter": selected_filter,
            "plan_tasks": plan_tasks,
            "event_saved": event_saved,
            "message": request.query_params.get("message"),
        },
    )


@router.get("/checklists", response_class=HTMLResponse)
def checklist_index(request: Request):
    return render_checklist_placeholder(request, "Все сценарии")


@router.get("/checklists/{scenario}", response_class=HTMLResponse)
def checklist_scenario(request: Request, scenario: str):
    if scenario == "new-product":
        return RedirectResponse("/products/new", status_code=303)
    return render_checklist_placeholder(request, CHECKLIST_PAGES.get(scenario, "Сценарий"))


def render_checklist_placeholder(request: Request, title: str):
    return templates.TemplateResponse(
        request,
        "checklist_placeholder.html",
        {
            "request": request,
            "active_page": "dashboard",
            "page_title": title,
        },
    )


def prepare_plan_task(task: Task, today: date) -> dict[str, object]:
    due_date = task.due_date
    is_done = task.status.strip().lower() in CLOSED_TASK_STATUSES
    return {
        "id": task.id,
        "title": task.title,
        "due_date": due_date,
        "due_display": display_deadline(due_date, task.due_precision),
        "due_approximate": bool(task.due_precision),
        "responsible": task.responsible_person
        or (task.assigned_to.full_name or task.assigned_to.email if task.assigned_to else None),
        "module": "Аудиты и инспекции" if task.plan_event_type else TASK_MODULES.get(
            task.related_entity_type, task.related_entity_type
        ),
        "status": task.status,
        "is_overdue": due_date < today and not is_done,
        "is_today": not task.due_precision and due_date == today,
        "is_weekend": not task.due_precision and due_date.weekday() >= 5,
        "is_done": is_done,
    }


def task_matches_filter(task: Task, filter_key: str, today: date) -> bool:
    due_date = task.due_date
    if due_date is None or filter_key not in PLAN_FILTERS:
        return False
    if due_date < today and task.status.strip().lower() not in CLOSED_TASK_STATUSES:
        return True
    if filter_key == "overdue":
        return False
    if task.due_precision and filter_key in {"today", "week"}:
        return False
    if filter_key == "today":
        return due_date == today
    if filter_key == "week":
        week_start = today - timedelta(days=today.weekday())
        return week_start <= due_date <= week_start + timedelta(days=6)
    if filter_key == "month":
        return period_start(due_date, task.due_precision).replace(day=1) <= today.replace(day=1) <= due_date
    if filter_key == "quarter":
        return (
            due_date.year == today.year
            and (due_date.month - 1) // 3 == (today.month - 1) // 3
        )
    if filter_key == "halfyear":
        return due_date.year == today.year and (due_date.month <= 6) == (today.month <= 6)
    return due_date.year == today.year


def format_date(value: date) -> str:
    return value.strftime("%d.%m.%Y")
