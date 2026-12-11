from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse

from app import crud
from app.auth import require_any_permission
from app.concurrency import require_version
from app.database import get_db
from app.literature_sources import SOURCE_CATEGORIES, list_sources, source_key, validate_source_url
from app.models import LiteratureSource
from app.pagination import paginate_items
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import contains_search, redirect_with_message
from app.unit_of_work import atomic_write
from app.workflow_models import MonitoringLogContext, MonitoringStrategyRevision, RegulatoryLetter, Signal, SignalEvidence
from app.workspace_ui import Field, expected_version, file_link, form_card, inputs, option_lists, partner_ref, posted, record, ref, rows, save, table, view


router = APIRouter()
BASE = "/literature-monitoring"
ACTIVE = "literature_monitoring"
MODULE = "Мониторинг безопасности"
RESULT_TABS = (("psur", "Материалы для ПООБ"), ("safety", "Сообщения по безопасности"), ("letters", "Письма регуляторов"))
LETTER_STATES = (("new", "Получено"), ("progress", "В работе"), ("done", "Рассмотрено"))


def tabs(request, selected):
    en = request.state.lang == "en"
    sections = (
        ("weekly", BASE, "Недельный мониторинг", "Weekly monitoring"),
        ("plan", f"{BASE}?tab=plan", "Стратегии поиска", "Search strategies"),
        ("sources", f"{BASE}/sources", "Справочник источников", "Source directory"),
        ("log", f"{BASE}?tab=log", "Журнал поисков", "Search log"),
        ("results", f"{BASE}?tab=results&section=safety", "Материалы мониторинга", "Monitoring materials"),
    )
    return [(english if en else russian, href, key == selected) for key, href, russian, english in sections]


def result_tabs(selected):
    return [(title, f"{BASE}?tab=results&section={key}" if key != "letters" else f"{BASE}/regulator-letters",
             selected == key) for key, title in RESULT_TABS]


@router.get(f"{BASE}/sources", response_class=HTMLResponse)
def source_catalogue(request: Request, db=Depends(get_db)):
    en = request.state.lang == "en"
    return templates.TemplateResponse(request, "literature_sources.html", {
        "active_page": ACTIVE, "workspace_tabs": tabs(request, "sources"),
        "sources": list_sources(db), "categories": {key: titles[en] for key, titles in SOURCE_CATEGORIES.items()},
        "can_edit": "manage_reference_data" in request.state.permission_codes,
        "validation": request.query_params.get("validation"),
    })


@router.post(f"{BASE}/sources", dependencies=[
    Depends(require_any_permission("manage_reference_data")), Depends(require_csrf),
])
@atomic_write
def store_source(
    request: Request,
    source_id: str = Form(""),
    name: str = Form("", max_length=255),
    url: str = Form("", max_length=1000),
    category: str = Form("literature"),
    sections: str = Form("", max_length=4000),
    version: int = Form(0),
    db=Depends(get_db),
):
    dest = f"{BASE}/sources"
    row = db.get(LiteratureSource, source_id) if source_id else None
    if source_id and (row is None or row.is_deleted):
        raise HTTPException(404, "Источник не найден.")
    if row:
        require_version(row, version)
    try:
        if category not in SOURCE_CATEGORIES:
            raise ValueError("Выберите группу источника.")
        values = {
            "category": category, "url": validate_source_url(url),
            "sections": list(dict.fromkeys(line.strip() for line in sections.splitlines() if line.strip())),
        }
        if row is None:
            name = " ".join(name.split())
            if not name:
                raise ValueError("Укажите название источника.")
            key = source_key(name)
            if any(source.source_key == key for source in list_sources(db)):
                raise ValueError("Такой источник уже есть в справочнике.")
            row = LiteratureSource()
            values.update(name=name, source_key=key)
        save(db, request, row, values, module=MODULE)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(dest, validation=str(exc))
    return redirect_with_message(dest)


def revisions(db, plan_id):
    return rows(db, MonitoringStrategyRevision, MonitoringStrategyRevision.plan_id == plan_id)


def plan_products(plan):
    return [(link.product_id, link.product.product_name) for link in plan.products if not link.is_deleted and link.product]


def strategy_fields(db, plan):
    options = option_lists(db)
    groups = [("Общие сведения", (
        Field("title", "Название стратегии", required=True), Field("label", "Версия", required=True, limit=50),
        Field("effective_date", "Действует с", "date", True), Field("overview", "Общее описание", "textarea", limit=12000),
        Field("sources", "Источники и поисковые условия", "textarea", limit=12000),
        Field("document_id", "Документ стратегии", "file"),
    ))]
    for identifier, name in plan_products(plan):
        groups.append((name, (
            Field(f"description_{identifier}", "Описание поиска по ЛП", "textarea", limit=12000),
            Field(f"sources_{identifier}", "Источники и поисковые условия", "textarea", limit=12000),
            Field(f"frequency_{identifier}", "Периодичность", limit=100),
            ref(f"responsible_{identifier}", "Ответственный", options["people"]),
        )))
    return groups


def get_plan(db, plan_id):
    plan = crud.get_literature_plan(db, plan_id)
    if not plan:
        raise HTTPException(404, "Стратегия не найдена.")
    return plan


@router.get(f"{BASE}/strategies/{{plan_id}}", response_class=HTMLResponse)
def strategy_page(request: Request, plan_id: str, revision_id: str = "", add_version: bool = False, db=Depends(get_db)):
    plan = get_plan(db, plan_id)
    history = revisions(db, plan_id)
    current = next((row for row in history if row.id == revision_id), None) if revision_id else next(iter(history), None)
    if revision_id and current is None:
        raise HTTPException(404, "Версия стратегии не найдена.")
    editable = "edit" in request.state.permission_codes
    if add_version and not editable:
        raise HTTPException(403, "Недостаточно прав.")
    path = f"{BASE}/strategies/{plan.id}"
    links = [("К стратегиям", f"{BASE}?tab=plan", False)]
    if editable and not add_version:
        links.append(("Добавить версию", f"{path}?add_version=1", True))
    groups = strategy_fields(db, plan)
    if current and not add_version:
        options = option_lists(db)
        groups = groups[:1] + [(name, (
            Field(f"description_{identifier}", "Описание поиска по ЛП", "textarea"),
            Field(f"sources_{identifier}", "Источники и поисковые условия", "textarea"),
            Field(f"frequency_{identifier}", "Периодичность"),
            ref(f"responsible_{identifier}", "Ответственный", options["people"]),
        )) for identifier, name in current.snapshot["products"]]
    values = dict(current.snapshot["fields"]) if current else {"overview": plan.search_strategy, "sources": plan.monitoring_sources}
    if add_version:
        values["effective_date"] = date.today()
    return view(request, current.title if current and not add_version else "Стратегия поиска", ACTIVE,
                subtitle=plan.partner.partner_name, tabs=tabs(request, "plan"), actions=links,
                form=form_card(db, path, groups, row=None if add_version else current, readonly=not add_version,
                               values=values, hidden={"expected_version": plan.version}),
                tables=[table("Версии стратегии", ("Версия", "Название", "Действует с", "Документ"),
                              [((row.label, f"{path}?revision_id={row.id}"), row.title, str(row.effective_date),
                                file_link(db, row.document_id)) for row in history])])


@router.post(f"{BASE}/strategies/{{plan_id}}", dependencies=[Depends(require_any_permission("edit")), Depends(require_csrf)])
@atomic_write
def strategy_save(request: Request, plan_id: str, raw=Depends(posted), db=Depends(get_db)):
    plan = get_plan(db, plan_id)
    require_version(plan, expected_version(raw))
    fields = [field for _, group in strategy_fields(db, plan) for field in group]
    path = f"{BASE}/strategies/{plan.id}"
    try:
        values = inputs(raw, fields)
        metadata = {key: values.pop(key) for key in ("title", "label", "effective_date", "document_id") if key in values}
        if any(row.label == metadata["label"] for row in revisions(db, plan_id)):
            raise ValueError("Версия с таким обозначением уже существует.")
        plan.version += 1
        save(db, request, MonitoringStrategyRevision(plan_id=plan.id, snapshot={
            "fields": values, "products": plan_products(plan),
        }), metadata, fields, MODULE)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(f"{path}?add_version=1", validation=str(exc))
    return redirect_with_message(path, message="Версия стратегии сохранена.")


def assign_strategy(db, request, log, revision_id=None):
    history = revisions(db, log.plan_id)
    if not history and not revision_id:
        return
    choices = [row for row in history if row.effective_date <= log.search_date]
    selected = next((row for row in choices if row.id == revision_id), None) if revision_id else max(
        choices, key=lambda row: (row.effective_date, row.created_at), default=None,
    )
    if revision_id and selected is None:
        raise ValueError("Выберите версию этой стратегии, действовавшую на дату проверки.")
    if selected:
        save(db, request, MonitoringLogContext(search_log_id=log.id), {"strategy_id": selected.id})


def log_review_fields(db, log):
    candidates = [(row.id, f"{row.label} · {row.title}") for row in revisions(db, log.plan_id)
                  if row.effective_date <= log.search_date]
    return (ref("strategy_id", "Использованная версия стратегии", candidates),
            Field("document_id", "Подтверждающий материал", "file"))


@router.get(f"{BASE}/journal/{{log_id}}", response_class=HTMLResponse)
def log_review(request: Request, log_id: str, db=Depends(get_db)):
    log = crud.get_literature_search_log(db, log_id)
    if not log:
        raise HTTPException(404, "Запись мониторинга не найдена.")
    context = next(iter(rows(db, MonitoringLogContext, MonitoringLogContext.search_log_id == log.id)), None)
    findings = [row for row in crud.list_literature_results(db) if row.search_log_id == log.id]
    path = f"{BASE}/journal/{log.id}"
    links = [("В журнал", f"{BASE}?tab=log", False)]
    if "create" in request.state.permission_codes:
        links.append(("Добавить находку", f"{BASE}?tab=results&log_id={log.id}&plan_id={log.plan_id}#add-result", True))
    if context and context.strategy_id:
        links.append(("Версия стратегии", f"{BASE}/strategies/{log.plan_id}?revision_id={context.strategy_id}", False))
    return view(request, "Рассмотрение находок", ACTIVE, subtitle=f"{log.search_date} · {log.search_source}", tabs=tabs(request, "log"),
                actions=links, form=form_card(db, path, [("Запись мониторинга", log_review_fields(db, log))], row=context,
                                              readonly="edit" not in request.state.permission_codes,
                                              hidden={"expected_version": log.version}),
                tables=[table("Результаты проверки", ("Период", "Запрос / описание", "Найдено", "Примечание"),
                              [(f"{log.period_start} — {log.period_end}", log.search_strategy,
                                log.publications_found, log.comment or log.summary)]),
                        table("Находки", ("Материал", "Состояние"), [
                            ((row.publication_title, f"{BASE}/findings/{row.id}"), row.processing_status) for row in findings
                        ])])


@router.post(f"{BASE}/journal/{{log_id}}", dependencies=[Depends(require_any_permission("edit")), Depends(require_csrf)])
@atomic_write
def log_review_save(request: Request, log_id: str, raw=Depends(posted), db=Depends(get_db)):
    log = crud.get_literature_search_log(db, log_id)
    if not log:
        raise HTTPException(404, "Запись мониторинга не найдена.")
    require_version(log, expected_version(raw))
    context = next(iter(rows(db, MonitoringLogContext, MonitoringLogContext.search_log_id == log.id)), None)
    if context is None:
        context = MonitoringLogContext(search_log_id=log.id)
    path = f"{BASE}/journal/{log.id}"
    fields = log_review_fields(db, log)
    try:
        values = inputs(raw, fields)
        log.version += 1
        save(db, request, context, values, fields, MODULE)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(path, validation=str(exc))
    return redirect_with_message(path, message="Запись мониторинга сохранена.")


@router.get(f"{BASE}/findings/{{result_id}}", response_class=HTMLResponse)
def finding(request: Request, result_id: str, db=Depends(get_db)):
    result = crud.get_literature_result(db, result_id)
    if not result:
        raise HTTPException(404, "Результат не найден.")
    search_url = f"{BASE}?{urlencode({'tab': 'results', 'search': result.publication_title})}"
    links = [("Результаты и действия", f"{search_url}#result-{result.id}", False)]
    signals = rows(db, SignalEvidence, SignalEvidence.result_id == result.id)
    if result.search_log_id:
        links.append(("Запись мониторинга", f"{BASE}/journal/{result.search_log_id}", False))
    if "create" in request.state.permission_codes:
        links.append(("Зарегистрировать сигнал", f"/signals/new?from_result={result.id}", True))
    return view(request, "Карточка результата", ACTIVE, subtitle=result.publication_title, tabs=tabs(request, "results"), actions=links,
                form=form_card(db, "", [("Материал", (
                    Field("publication_title", "Название"), Field("publication_date", "Дата источника"),
                    Field("journal_source", "Источник"), Field("url", "Ссылка"), Field("abstract", "Описание", "textarea"),
                    Field("specialist_comment", "Решение / комментарий", "textarea"),
                ))], row=result, readonly=True),
                tables=[table("Связанные материалы", ("Файл", "Сигнал", "ИСНР", "ПООБ"), [
                    (file_link(db, result.article_pdf_document_id), None,
                     ("Открыть ИСНР", f"/cases/{result.linked_case_id}") if result.linked_case_id else None,
                     ("Открыть ПООБ", f"/psur/{result.linked_psur_plan_id}") if result.linked_psur_plan_id else None),
                    *[(None, (signal.title, f"/signals/{signal.id}"), None, None)
                      for evidence in signals if (signal := db.get(Signal, evidence.signal_id)) and not signal.is_deleted],
                ])])


def letter_fields(db):
    opts = option_lists(db)
    logs = [(row.id, f"{row.search_date} · {row.search_source}") for row in crud.list_literature_search_logs(db)]
    return [("Реквизиты письма", (
        Field("title", "Тема письма", required=True), Field("regulator", "Регуляторный орган", required=True),
        Field("country", "Страна / регион", limit=100), Field("reference", "Номер письма", limit=100),
        Field("letter_date", "Дата письма", "date"), Field("received_date", "Дата выявления / получения", "date", True),
        partner_ref("Партнёр", opts["partner_records"]), ref("product_id", "ЛП", opts["products"]),
        ref("search_log_id", "Запись мониторинга", logs), Field("document_id", "Письмо и приложения", "file"),
    )), ("Действия и результат", (
        Field("action", "Требуемые действия", "textarea", limit=12000), ref("responsible_id", "Ответственный", opts["people"]),
        Field("due_date", "Срок", "date"), ref("state", "Состояние", LETTER_STATES, True),
        Field("conclusion", "Результат рассмотрения", "textarea", limit=12000),
        Field("confirmation_id", "Подтверждение выполнения", "file"),
    ))]


LETTERS = f"{BASE}/regulator-letters"


@router.get(LETTERS, response_class=HTMLResponse)
def letters(request: Request, search: str = "", partner_id: str = "", state: str = "", page: int = 1,
            per_page: int | None = None, db=Depends(get_db)):
    opts = option_lists(db)
    records = [row for row in rows(db, RegulatoryLetter) if (not partner_id or row.partner_id == partner_id)
               and (not state or row.state == state) and contains_search(search, row.title, row.regulator, row.reference)]
    records, pagination = paginate_items(records, page, per_page)
    return view(request, "Письма регуляторов", ACTIVE, tabs=tabs(request, "results"), sub_tabs=result_tabs("letters"), pagination=pagination,
                actions=[("Добавить письмо", f"{LETTERS}/new", True)] if "create" in request.state.permission_codes else [],
                filters=(Field("search", "Тема / номер", "search"), partner_ref("Партнёр", opts["partner_records"]),
                         ref("state", "Состояние", LETTER_STATES)), filter_reset=LETTERS,
                filter_values={"search": search, "partner_id": partner_id, "state": state},
                tables=[table("Письма регуляторов", ("Тема", "Регулятор / номер", "Получено", "Срок", "Состояние"),
                              [((row.title, f"{LETTERS}/{row.id}"), " · ".join(filter(None, (row.regulator, row.reference))),
                                str(row.received_date), str(row.due_date or "—"), dict(LETTER_STATES)[row.state]) for row in records])])


@router.get(f"{LETTERS}/{{letter_id}}", response_class=HTMLResponse)
def letter(request: Request, letter_id: str, db=Depends(get_db)):
    row = None if letter_id == "new" else record(db, RegulatoryLetter, letter_id)
    editable = ("edit" if row else "create") in request.state.permission_codes
    if row is None and not editable:
        raise HTTPException(403, "Нет права на добавление.")
    return view(request, "Письмо регулятора", ACTIVE, subtitle=row.title if row else None, tabs=tabs(request, "results"),
                sub_tabs=result_tabs("letters"), actions=[("К списку писем", LETTERS, False)],
                form=form_card(db, f"{LETTERS}/{letter_id}", letter_fields(db), row=row, readonly=not editable,
                               values=None if row else {"state": "new", "received_date": date.today()},
                               hidden={"expected_version": row.version} if row else {}))


@router.post(f"{LETTERS}/{{letter_id}}",
             dependencies=[Depends(require_any_permission("create", "edit")), Depends(require_csrf)])
@atomic_write
def letter_save(request: Request, letter_id: str, raw=Depends(posted), db=Depends(get_db)):
    new = letter_id == "new"
    if ("create" if new else "edit") not in request.state.permission_codes:
        raise HTTPException(403, "Недостаточно прав для сохранения.")
    row = RegulatoryLetter() if new else record(db, RegulatoryLetter, letter_id)
    if not new:
        require_version(row, expected_version(raw))
    fields = [field for _, group in letter_fields(db) for field in group]
    try:
        values = inputs(raw, fields)
        if values["letter_date"] and values["letter_date"] > values["received_date"]:
            raise ValueError("Дата получения не может быть раньше даты письма.")
        save(db, request, row, values, fields, MODULE)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(f"{LETTERS}/{letter_id}", validation=str(exc))
    return redirect_with_message(f"{LETTERS}/{row.id}", message="Письмо сохранено.")
