from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app import literature_weekly as weekly
from app.auth import require_permission
from app.concurrency import lock_snapshot_inputs
from app.database import get_db
from app.routers.monitoring_workspace import tabs
from app.security import csrf_token, require_csrf
from app.templating import templates
from app.unit_of_work import atomic_write


router = APIRouter()


def weekly_page(request, db, week, view, group, journal_partner, notice, saved):
    today = weekly.current_day()
    start = weekly.monday(week or today)
    sources = weekly.load_week(db, start, today)
    current = weekly.monday(today)
    view = "journals" if view == "journals" else "sources"
    group = "inn" if group == "inn" else "partner"
    en = request.state.lang == "en"

    def tr(ru, english):
        return english if en else ru

    def link(day, **params):
        return weekly.week_url(day, **({"view": view, "group": group, "partner_id": journal_partner} | params))

    partners = {}
    journal = []
    cards = []
    undo = None
    for source in sources.values():
        rows = []
        substances = {}
        for key, entry in source["entries"].items():
            row = {
                **entry, "key": key, "state": source["outcomes"].get(key, "unknown"),
                "editable": key in source["active"],
                "position": entry.get("position", key),
                "forms": entry.get("forms", [entry["form"]] if entry.get("form") else []),
                "review": entry.get("review", []),
                "form_separated": entry.get("form_separated", False),
                "inn": " + ".join(sorted(set(entry["substances"].values()), key=str.casefold)) or tr("МНН не указано", "INN unavailable"),
                "publications": weekly.publication_url(entry),
            }
            rows.append(row)
            if row["editable"]:
                substances.update(row["substances"])
            partners[row["partner_id"]] = row["partner"]
            if row["state"] != "unknown":
                journal.append({**row, "source": source["name"]})
        group_key = group if group == "inn" else "partner"
        rows.sort(key=lambda row: (row[group_key].casefold(), row["product"].casefold(), row["key"]))
        cards.append({
            "key": source["key"], "name": source["name"], "token": source["token"],
            "rows": rows, "has_scope": bool(source["active"]), "marked": len(source["outcomes"]),
            "substances": sorted(substances.items(), key=lambda item: item[1].casefold()),
        })
        record = source["record"]
        operation = record.last_action if record else None
        if operation and operation["id"] == notice and operation["actor_id"] == request.state.current_user.id:
            undo = {"source_key": source["key"], "token": source["token"], "scope": notice}

    partner_choices = sorted(partners.items(), key=lambda item: item[1].casefold())
    partner = journal_partner if journal_partner in partners else next(iter(partner_choices), ("", ""))[0]
    journal = sorted((row for row in journal if row["partner_id"] == partner),
                     key=lambda row: (row["source"].casefold(), row["product"].casefold(), row["key"]))
    week_end = weekly.sunday(start)
    return templates.TemplateResponse(request, "literature_weekly.html", {
        "active_page": "literature_monitoring", "workspace_tabs": tabs(request, "weekly"),
        "tr": tr, "view": view, "group": group, "sources": cards, "partners": partner_choices,
        "partner": partner, "journal": journal, "week": start, "week_end": week_end,
        "week_label": f"{start:%d.%m.%Y} – {week_end:%d.%m.%Y}",
        "previous": link(start - timedelta(days=7)) if (start - date.min).days >= 7 else "",
        "following": link(start + timedelta(days=7)) if (date.max - start).days >= 7 else "",
        "current": link(current), "journals_url": link(start, view="journals"),
        "sources_url": link(start, view="sources"),
        "editable": "edit" in request.state.permission_codes, "states": {
            "unknown": tr("Не проверено", "Unchecked"), "yes": tr("Да", "Yes"), "no": tr("Нет", "No"),
        },
        "csrf": csrf_token(request), "undo": undo if "edit" in request.state.permission_codes else None,
        "saved": saved,
        "messages": {
            "source_no": tr("В источнике нет обновлений", "No updates from this source"),
            "search_no": tr("В этом поиске нет результатов", "No results for this search"),
            "search_yes": tr("В этом поиске есть публикации", "Publications found in this search"),
            "row_yes": tr("Поставить «Да»", "Mark as Yes"),
            "row_no": tr("Поставить «Нет»", "Mark as No"),
            "replace": tr("Подтвердите замену ранее отмеченного результата у ЛП:", "Confirm replacement of the earlier decision for products:"),
            "failure": tr("Результат не сохранён. Обновите страницу и повторите действие.", "The decision was not saved. Reload the page and try again."),
        },
    })


@router.post(f"{weekly.BASE}/weekly/decision", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def weekly_decision(
    request: Request,
    week: Annotated[date, Form()],
    source_key: Annotated[str, Form(min_length=64, max_length=64)],
    token: Annotated[str, Form(min_length=64, max_length=64)],
    action: Annotated[Literal["source_no", "search_no", "search_yes", "row_yes", "row_no", "undo"], Form()],
    scope: Annotated[str, Form()] = "",
    inn: Annotated[str, Form()] = "",
    selected: Annotated[list[str] | None, Form()] = None,
    replace: Annotated[bool, Form()] = False,
    group: Annotated[Literal["partner", "inn"], Form()] = "partner",
    db: Session = Depends(get_db),
):
    week = weekly.monday(week)
    lock_snapshot_inputs(db, weekly.WEEK_INPUTS)
    source = weekly.load_week(db, week, weekly.current_day()).get(source_key)
    if not source or source["token"] != token:
        raise StaleDataError("The weekly search changed. Reload before saving.")
    try:
        change_id = weekly.apply_decision(
            db, source, week, request.state.current_user.id, action, scope, inn,
            list(dict.fromkeys(selected or [])), replace,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    base = weekly.week_url(week, group=group, notice=change_id or "")
    return {"location": f"{base}&saved={'undo' if action == 'undo' else 'mark'}#source-{source_key}"}
