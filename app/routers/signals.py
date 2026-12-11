from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from app import crud
from app.auth import require_any_permission
from app.concurrency import require_version
from app.database import get_db
from app.models import Case
from app.pagination import paginate_items
from app.security import require_csrf
from app.signal_screening import signal_candidates
from app.ui_helpers import contains_search, redirect_with_message
from app.unit_of_work import atomic_write
from app.workflow_models import Signal, SignalEvidence, SignalMeasure, SignalStepResult
from app.workspace_ui import Field, expected_version, file_link, form_card, inputs, option_lists, partner_ref, posted, record, ref, rows, save, table, view


router = APIRouter()
BASE = "/signals"
ACTIVE = "journal_signals"
STAGES = ("Выявление", "Валидация", "Анализ и оценка", "Решение и меры", "Наблюдение и закрытие", "Закрыт")
MEASURE_STATES = (("planned", "Запланировано"), ("progress", "В работе"), ("done", "Выполнено"))
STAGE_FIELDS = (
    (("source", "Источник выявления"), ("reaction", "Событие / реакция"), ("description", "Основание выявления")),
    (("question", "Что проверено"), ("findings", "Данные для валидации"), ("conclusion", "Заключение по валидации")),
    (("analysis", "Результаты анализа"), ("limitations", "Неопределённость и ограничения"), ("conclusion", "Заключение по оценке")),
    (("decision", "Принятое решение"), ("basis", "Обоснование решения")),
    (("plan", "План последующего наблюдения"), ("results", "Результаты наблюдения"),
     ("conclusion", "Итоговое заключение"), ("closing_basis", "Основание закрытия")),
)
OUTCOME = (Field("outcome", "Результат этапа", "textarea", limit=12000), Field("decided_on", "Дата фиксации", "date"))


def tabs(selected):
    return [("Журнал сигналов", BASE, selected == "journal"), ("Выявление по ИСНР", f"{BASE}/screening", selected == "screening")]


@router.get("/journals/signals", response_class=HTMLResponse)
@router.get(BASE, response_class=HTMLResponse)
def journal(request: Request, partner_id: str = "", product_id: str = "", search: str = "", stage: str = "",
            page: int = 1, per_page: int | None = None, db=Depends(get_db)):
    opts = option_lists(db)
    partners, products, people = (dict(opts[key]) for key in ("partners", "products", "people"))
    items = [row for row in rows(db, Signal)
             if (not partner_id or row.partner_id == partner_id) and (not product_id or row.product_id == product_id)
             and (not stage or str(row.stage) == stage) and contains_search(search, row.title, products.get(row.product_id))]
    items, pagination = paginate_items(items, page, per_page)
    return view(request, "Сигналы", ACTIVE,
                subtitle="Выявление и рассмотрение", tabs=tabs("journal"), pagination=pagination,
                actions=[("Новый сигнал", f"{BASE}/new", True)] if "create" in request.state.permission_codes else [],
                filters=(Field("search", "Название / препарат", "search"), partner_ref("Партнёр", opts["partner_records"]),
                         ref("product_id", "Препарат", opts["products"]),
                         ref("stage", "Состояние", [(str(i), title) for i, title in enumerate(STAGES)])),
                filter_values={"partner_id": partner_id, "product_id": product_id, "search": search, "stage": stage},
                filter_reset=request.url.path,
                tables=[table("Журнал сигналов", ("Сигнал", "Дата выявления", "Препарат / партнёр", "Этап", "Ответственный"),
                              [((row.title, f"{BASE}/{row.id}"), str(row.detected_on),
                                " · ".join(filter(None, (products.get(row.product_id), partners.get(row.partner_id)))),
                                STAGES[row.stage], people.get(row.responsible_id)) for row in items])])


@router.get(f"{BASE}/screening", response_class=HTMLResponse)
def screening(request: Request, date_from: date | None = None, date_to: date | None = None, partner_id: str = "",
              product_id: str = "", case_threshold: int = Query(2, ge=2), page: int = 1,
              per_page: int | None = None, db=Depends(get_db)):
    opts = option_lists(db)
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "Проверьте границы периода.")
    candidates, pagination = paginate_items(signal_candidates(
        db, date_from=date_from, date_to=date_to, partner_id=partner_id, product_id=product_id,
        case_threshold=case_threshold,
    ), page, per_page)
    return view(request, "Выявление по ИСНР", ACTIVE, tabs=tabs("screening"), template="signal_candidates.html",
                candidates=candidates, pagination=pagination, filter_reset=f"{BASE}/screening",
                filters=(Field("date_from", "Первичное получение с", "date"), Field("date_to", "По включительно", "date"),
                         partner_ref("Партнёр", opts["partner_records"]), ref("product_id", "Препарат", opts["products"]),
                         Field("case_threshold", "Порог повторяемости ИСНР", "number")),
                filter_values={"date_from": date_from, "date_to": date_to, "partner_id": partner_id,
                               "product_id": product_id, "case_threshold": case_threshold},
                footer="Список для ручной проверки. Запись в журнале создаёт специалист.")


def identity(db):
    opts = option_lists(db)
    return (Field("title", "Название сигнала", required=True), Field("detected_on", "Дата выявления", "date", True),
            partner_ref("Партнёр", opts["partner_records"]), ref("product_id", "Препарат", opts["products"]),
            ref("responsible_id", "Ответственный", opts["people"]))


def stage_fields(stage):
    fields = [Field(name, label, "textarea", limit=12000) for name, label in STAGE_FIELDS[stage]]
    if stage == 4:
        fields.append(Field("next_review", "Дата следующей проверки", "date"))
    return fields


def signal_tables(db, signal):
    path = f"{BASE}/{signal.id}"
    return [
        table("Связанные материалы", ("Название", "ИСНР", "Результат мониторинга", "Источник", "Файл"),
              [((row.title, f"{path}/evidence/{row.id}"),
                ("Открыть ИСНР", f"/cases/{row.case_id}") if row.case_id else None,
                ("Открыть результат", f"/literature-monitoring?tab=results#result-{row.result_id}") if row.result_id else None,
                ("Открыть", row.source_url) if row.source_url else None, file_link(db, row.document_id))
               for row in rows(db, SignalEvidence, SignalEvidence.signal_id == signal.id)]),
        table("Меры и поручения", ("Мера", "Срок", "Выполнение", "Подтверждение"),
              [((row.title, f"{path}/measures/{row.id}"), str(row.due_date or "—"),
                dict(MEASURE_STATES)[row.state], file_link(db, row.document_id))
               for row in rows(db, SignalMeasure, SignalMeasure.signal_id == signal.id)]),
    ]


@router.get(f"{BASE}/{{signal_id}}", response_class=HTMLResponse)
def card(request: Request, signal_id: str, step: str = "", from_result: str = "", from_case: str = "",
         product_id: str = "", reaction: str = "", db=Depends(get_db)):
    signal = None if signal_id == "new" else record(db, Signal, signal_id)
    permissions = request.state.permission_codes
    actions = [("В журнал", BASE, False)]
    path = f"{BASE}/{signal_id}"
    if signal is None:
        if "create" not in permissions:
            raise HTTPException(403, "Нет права на добавление.")
        source = crud.get_literature_result(db, from_result) if from_result else None
        values = {"detected_on": date.today()}
        related = {}
        if from_case:
            case = record(db, Case, from_case)
            values.update(source="ИСНР", partner_id=case.partner_id, product_id=product_id, reaction=reaction,
                          description=f"Первичная проверка по ИСНР {case.case_number}")
            related["from_case"] = case.id
        if source:
            values.update(source="Мониторинг безопасности", title=source.publication_title[:255], partner_id=source.partner_id)
            related["from_result"] = source.id
        return view(request, "Выявление сигнала", ACTIVE, tabs=tabs(""), actions=actions,
                    form=form_card(db, path, [("Сигнал", identity(db)), ("Основание выявления", stage_fields(0))],
                                   values=values, hidden=related))
    if not step:
        step = str(min(signal.stage, 4))
    sub_tabs = [(label, f"{path}?step={i}", step == str(i)) for i, label in enumerate(STAGES[:5])]
    sub_tabs.append(("История", f"{path}?step=history", step == "history"))
    completed = rows(db, SignalStepResult, SignalStepResult.signal_id == signal.id)
    context = dict(subtitle=f"{signal.title} · {STAGES[signal.stage]}", tabs=tabs(""), sub_tabs=sub_tabs, actions=actions)
    if step == "history":
        return view(request, "История сигнала", ACTIVE, **context, tables=[
            table("Зафиксированные результаты", ("Этап", "Результат", "Дата", "Кто зафиксировал", "Переход"),
                  [((STAGES[row.stage], f"{path}?step={row.stage}"), row.outcome, str(row.decided_on),
                    row.actor.full_name or row.actor.login, STAGES[row.stage + 1]) for row in reversed(completed)])
        ])
    if step not in {"0", "1", "2", "3", "4"}:
        raise HTTPException(404, "Этап не найден.")
    stage = int(step)
    editable = stage == signal.stage and "edit" in permissions
    if signal.stage < 5 and "edit" in permissions:
        actions.append(("Добавить материал", f"{path}/evidence/new", False))
        if signal.stage >= 3:
            actions.append(("Добавить меру", f"{path}/measures/new", False))
    groups = ([("Сигнал", identity(db))] if stage == 0 else []) + [(STAGES[stage], stage_fields(stage)), ("Результат этапа", OUTCOME)]
    return view(request, STAGES[stage], ACTIVE, **context, tables=signal_tables(db, signal),
                form=form_card(db, path, groups, row=signal, values=signal.details.get(step, {}), readonly=not editable,
                               hidden={"stage": stage, "expected_version": signal.version},
                               complete=("Зафиксировать итог и закрыть" if stage == 4 else "Зафиксировать результат этапа") if editable else None))


@router.post(f"{BASE}/{{signal_id}}",
             dependencies=[Depends(require_any_permission("create", "edit")), Depends(require_csrf)])
@atomic_write
def save_signal(request: Request, signal_id: str, raw=Depends(posted), db=Depends(get_db)):
    new = signal_id == "new"
    if ("create" if new else "edit") not in request.state.permission_codes:
        raise HTTPException(403, "Недостаточно прав для сохранения.")
    signal = Signal(stage=0, details={}) if new else record(db, Signal, signal_id)
    stage = signal.stage
    if not new:
        require_version(signal, expected_version(raw))
        if stage == 5 or raw.get("stage") != str(stage):
            raise HTTPException(409, "Изменения доступны на текущем этапе.")
    complete = not new and raw.get("complete") == "1"
    path = f"{BASE}/{signal_id}"
    try:
        details = inputs(raw, stage_fields(stage))
        outcome = inputs(raw, OUTCOME) if not new else {}
        decided_on = outcome.get("decided_on")
        changes = inputs(raw, identity(db)) if stage == 0 else {}
        if details.get("next_review"):
            details["next_review"] = str(details["next_review"])
        details.update(outcome=outcome.get("outcome"), decided_on=str(decided_on) if decided_on else None)
        changes["details"] = signal.details | {str(stage): details}
        if complete:
            if not outcome["outcome"] or not decided_on:
                raise ValueError("Заполните результат и дату его фиксации.")
            dates = [signal.detected_on if stage else changes["detected_on"]]
            dates.extend(row.decided_on for row in rows(db, SignalStepResult, SignalStepResult.signal_id == signal.id))
            if decided_on < max(dates):
                raise ValueError("Дата фиксации не может быть раньше выявления или предыдущего решения.")
            if stage == 4 and not details["closing_basis"]:
                raise ValueError("Укажите основание закрытия.")
            db.add(SignalStepResult(signal_id=signal.id, stage=stage, snapshot=details, **outcome,
                                    actor_id=request.state.current_user.id))
            changes["stage"] = stage + 1
        save(db, request, signal, changes)
        if new and raw.get("from_result"):
            source = crud.get_literature_result(db, raw.get("from_result"))
            if not source:
                raise ValueError("Результат мониторинга больше недоступен.")
            save(db, request, SignalEvidence(signal_id=signal.id), {"title": source.publication_title[:255], "result_id": source.id})
        if new and raw.get("from_case"):
            case = record(db, Case, raw.get("from_case"))
            save(db, request, SignalEvidence(signal_id=signal.id), {"title": f"ИСНР {case.case_number}", "case_id": case.id})
        db.commit()
    except ValueError as exc:
        return redirect_with_message(path if new else f"{path}?step={stage}", validation=str(exc))
    return redirect_with_message(f"{BASE}/{signal.id}", message="Результат этапа зафиксирован." if complete else "Сигнал сохранён.")


def related_fields(db, section):
    if section == "evidence":
        cases = [(row.id, row.case_number) for row in crud.list_cases(db)]
        findings = [(row.id, row.publication_title) for row in crud.list_literature_results(db)]
        return (Field("title", "Название материала", required=True), ref("case_id", "Связанная ИСНР", cases),
                ref("result_id", "Результат мониторинга", findings), Field("source_url", "Источник / ссылка", "url", limit=1000),
                Field("note", "Примечание", "textarea", limit=12000), Field("document_id", "Файл материала", "file"))
    return (Field("title", "Мера / поручение", required=True),
            ref("responsible_id", "Ответственный", option_lists(db)["people"]), Field("due_date", "Срок", "date"),
            Field("completed_on", "Дата выполнения", "date"), ref("state", "Выполнение", MEASURE_STATES, True),
            Field("document_id", "Подтверждение выполнения", "file"))


def related_item(db, signal_id, section, entry_id):
    signal = record(db, Signal, signal_id)
    model = {"evidence": SignalEvidence, "measures": SignalMeasure}[section]
    row = model(signal_id=signal.id) if entry_id == "new" else record(db, model, entry_id)
    if row.signal_id != signal.id:
        raise HTTPException(404, "Запись не найдена.")
    return signal, row


@router.get(f"{BASE}/{{signal_id}}/{{section}}/{{entry_id}}", response_class=HTMLResponse)
def related_card(request: Request, signal_id: str, section: Literal["evidence", "measures"], entry_id: str, db=Depends(get_db)):
    signal, row = related_item(db, signal_id, section, entry_id)
    editable = signal.stage < 5 and "edit" in request.state.permission_codes and (section == "evidence" or signal.stage >= 3)
    if row.id is None and not editable:
        raise HTTPException(403, "Сейчас добавление недоступно.")
    path = f"{BASE}/{signal.id}"
    title = "Материал к сигналу" if section == "evidence" else "Мера по сигналу"
    return view(request, title, ACTIVE, subtitle=signal.title, tabs=tabs(""), actions=[("К сигналу", path, False)],
                form=form_card(db, f"{path}/{section}/{entry_id}", [(title, related_fields(db, section))], row=row,
                               readonly=not editable, values={"state": "planned"} if row.id is None else None,
                               hidden={"expected_version": signal.version}))


@router.post(f"{BASE}/{{signal_id}}/{{section}}/{{entry_id}}",
             dependencies=[Depends(require_any_permission("edit")), Depends(require_csrf)])
@atomic_write
def save_related(request: Request, signal_id: str, section: Literal["evidence", "measures"], entry_id: str,
                 raw=Depends(posted), db=Depends(get_db)):
    signal, row = related_item(db, signal_id, section, entry_id)
    require_version(signal, expected_version(raw))
    if signal.stage == 5 or (section == "measures" and signal.stage < 3):
        raise HTTPException(409, "На этом этапе изменение записи недоступно.")
    fields = related_fields(db, section)
    path = f"{BASE}/{signal.id}"
    try:
        values = inputs(raw, fields)
        if section == "measures" and values["state"] == "done" and not values["completed_on"]:
            raise ValueError("Укажите дату выполнения.")
        signal.version += 1
        save(db, request, row, values, fields, "Сигналы")
        db.commit()
    except ValueError as exc:
        return redirect_with_message(f"{path}/{section}/{entry_id}", validation=str(exc))
    return redirect_with_message(path, message="Запись сохранена.")
