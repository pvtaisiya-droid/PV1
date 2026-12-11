from datetime import date
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.concurrency import require_version
from app.database import get_db
from app.models import SOP, SOPVersion
from app.pagination import paginate_items
from app.security import require_csrf
from app.ui_helpers import contains_search, redirect_with_message
from app.unit_of_work import atomic_write
from app.workflow_models import (
    TrainingAssignment, TrainingCompletion, TrainingMaterial, TrainingMaterialRevision,
    TrainingParticipant, TrainingQuestion,
)
from app.workspace_ui import (
    Field, expected_version, file_link, form_card, inputs, option_lists, partner_ref, posted, record, ref, rows, save, table, view,
)


from app.auth import require_any_permission

router = APIRouter()
BASE = "/training"
MODULE = "Обучение"
SECTIONS = {
    "materials": "Материалы обучения", "questions": "Банк вопросов",
    "assignments": "План и назначения", "journal": "Журнал обучения",
}
AUDIENCES = (("employees", "Сотрудники"), ("partners", "Партнёры"), ("all", "Сотрудники и партнёры"))
STATES = (("active", "Действует"), ("archived", "Архив"))
ASSIGNMENT_STATES = (("planned", "Запланировано"), ("progress", "В процессе"), ("completed", "Завершено"))
RESULTS = (("passed", "Пройдено"), ("repeat", "Требуется повторное обучение"), ("attendance", "Без проверки знаний"))
QUESTION_TYPES = (("single", "Один ответ"), ("multiple", "Несколько ответов"), ("free", "Свободный ответ"))
Tab = Literal["materials", "questions", "assignments", "journal"]


def tabs(selected):
    return [(label, f"{BASE}?tab={key}", key == selected) for key, label in SECTIONS.items()] + [
        ("Документы Ж-4", f"{BASE}/documents", False),
    ]


def references(db):
    opts = option_lists(db)
    opts["sops"] = [(version.id, f"{sop.sop_code} · {sop.title} · {version.version_label}")
                    for version in rows(db, SOPVersion,
                                        SOPVersion.status.in_(("Effective", "Requires Review", "Archived")))
                    if (sop := db.get(SOP, version.sop_id)) and not sop.is_deleted]
    opts["materials"] = [(rev.id, f"{rev.material.title} · {rev.label}")
                         for rev in rows(db, TrainingMaterialRevision) if not rev.material.is_deleted]
    return opts


def audience_matches(row, audience, partner_id):
    return (not audience or row.audience in (audience, "all")) and (not partner_id or row.partner_id == partner_id)


@router.get(BASE, response_class=HTMLResponse)
def training(request: Request, tab: Tab = "materials", employee_id: str | None = None,
             audience: str = "", partner_id: str = "", search: str = "", state: str = "",
             sop_id: str = "", page: int = 1, per_page: int | None = None, db=Depends(get_db)):
    if employee_id:
        return RedirectResponse(f"{BASE}/documents?{urlencode({'employee_id': employee_id})}", status_code=303)
    opts = references(db)
    material_titles, sop_titles = dict(opts["materials"]), dict(opts["sops"])
    partner_names, people = dict(opts["partners"]), dict(opts["people"])
    sop_versions = {row.id for row in rows(db, SOPVersion, SOPVersion.sop_id == sop_id)} if sop_id else None
    state_options = STATES
    if tab == "materials":
        current = {}
        for revision in rows(db, TrainingMaterialRevision):
            current.setdefault(revision.material_id, revision)
        columns = ("Название / версия", "Аудитория / компания", "Связанная СОП", "Актуальность", "Файл")
        entries = [
            ((f"{row.material.title} · {row.label}", f"{BASE}/materials/{row.material_id}"),
             partner_names.get(row.partner_id) or dict(AUDIENCES)[row.audience], sop_titles.get(row.sop_version_id),
             dict(STATES)[row.state], file_link(db, row.document_id))
            for row in current.values() if audience_matches(row, audience, partner_id)
            and (not state or row.state == state) and (sop_versions is None or row.sop_version_id in sop_versions)
            and contains_search(search, row.material.title, sop_titles.get(row.sop_version_id))]
        new_label = "Добавить материал"
    elif tab == "questions":
        columns = ("Вопрос / тема", "Материал / версия", "СОП / версия", "Тип", "Актуальность")
        entries = [
            ((row.title, f"{BASE}/questions/{row.id}"), material_titles.get(row.material_revision_id),
             sop_titles.get(row.sop_version_id), dict(QUESTION_TYPES)[row.kind], dict(STATES)[row.state])
            for row in rows(db, TrainingQuestion) if audience_matches(row, audience, partner_id)
            and (not state or row.state == state) and (sop_versions is None or row.sop_version_id in sop_versions)
            and contains_search(search, row.title, row.topic, material_titles.get(row.material_revision_id))]
        new_label = "Добавить вопрос"
    elif tab == "assignments":
        state_options = ASSIGNMENT_STATES
        columns = ("Тема обучения", "Аудитория / компания", "Срок", "Ответственный", "Выполнение")
        entries = [
            ((row.title, f"{BASE}/assignments/{row.id}"), partner_names.get(row.partner_id) or dict(AUDIENCES)[row.audience],
             str(row.due_date or "—"), people.get(row.responsible_id), dict(ASSIGNMENT_STATES)[row.state])
            for row in rows(db, TrainingAssignment) if audience_matches(row, audience, partner_id)
            and (not state or row.state == state) and (sop_versions is None or row.sop_version_id in sop_versions)
            and contains_search(search, row.title, material_titles.get(row.material_revision_id))]
        new_label = "Назначить обучение"
    else:
        state_options = RESULTS
        columns = ("Участник / компания", "Обучение / версия", "Дата прохождения", "Результат", "Подтверждение")
        entries = []
        for row in rows(db, TrainingCompletion):
            participant = row.participant
            assignment = participant.assignment
            if (audience and audience != ("partners" if participant.partner_id else "employees")
                    or partner_id and participant.partner_id != partner_id or state and row.result != state
                    or sop_versions is not None and row.sop_version_id not in sop_versions
                    or not contains_search(search, participant.title, assignment.title)):
                continue
            entries.append(((participant.title, f"{BASE}/journal/{row.id}"),
                            material_titles.get(row.material_revision_id) or assignment.title,
                            str(row.completed_on), dict(RESULTS)[row.result], file_link(db, row.document_id)))
        new_label = "Зафиксировать прохождение"
    results, pagination = paginate_items(entries, page, per_page)
    can_create = "create" in request.state.permission_codes
    return view(
        request, MODULE if tab == "materials" else SECTIONS[tab], "training",
        subtitle="Учёт обучения сотрудников и партнёров", tabs=tabs(tab),
        actions=[(new_label, f"{BASE}/{tab}/new", True)] if can_create else [],
        filters=(Field("search", "Поиск", "search"), ref("audience", "Аудитория", AUDIENCES[:2]),
                 partner_ref("Компания / партнёр", opts["partner_records"]), ref("state", "Состояние", state_options)),
        filter_values={"search": search, "audience": audience, "partner_id": partner_id, "state": state},
        filter_hidden={"tab": tab, **({"sop_id": sop_id} if sop_id else {})}, filter_reset=f"{BASE}?tab={tab}",
        tables=[table(SECTIONS[tab], columns, results)], pagination=pagination,
        footer="Обучение и проверка знаний проходят во внешней системе.",
    )


def material_groups(opts, new):
    identity = (Field("title", "Название материала", required=True),) if new else ()
    return [
        ("Реквизиты материала", identity + (
            Field("label", "Версия", required=True, limit=50), Field("revision_date", "Дата версии", "date", True),
            ref("audience", "Аудитория", AUDIENCES, True), partner_ref("Компания / партнёр", opts["partner_records"]),
            ref("sop_version_id", "СОП / версия", opts["sops"]), Field("description", "Описание", "textarea", limit=12000),
        )),
        ("Файл и внешнее обучение", (
            Field("document_id", "Файл материала", "file"), Field("external_url", "Ссылка на внешнюю систему", "url", limit=1000),
            Field("review_date", "Дата пересмотра", "date"), ref("state", "Актуальность", STATES, True),
        )),
    ]


def question_groups(opts):
    return [
        ("Вопрос и варианты", (
            Field("title", "Текст вопроса", "textarea", True, limit=12000),
            ref("kind", "Тип вопроса", QUESTION_TYPES, True),
            Field("options", "Варианты ответов (по одному в строке)", "textarea", limit=12000),
            Field("answer_key", "Ключ / правильный ответ", "textarea", limit=6000),
        )),
        ("Связи и применение", (
            Field("topic", "Тема"), ref("material_revision_id", "Материал / версия", opts["materials"]),
            ref("sop_version_id", "СОП / версия", opts["sops"]), ref("audience", "Аудитория", AUDIENCES, True),
            partner_ref("Компания / партнёр", opts["partner_records"]), ref("state", "Актуальность", STATES, True),
            Field("external_id", "Идентификатор во внешней системе"),
        )),
    ]


def assignment_groups(opts):
    return [("Параметры обучения", (
        Field("title", "Тема обучения", required=True), ref("material_revision_id", "Материал / версия", opts["materials"]),
        ref("sop_version_id", "СОП / версия", opts["sops"]), ref("audience", "Аудитория", AUDIENCES, True),
        partner_ref("Компания / партнёр", opts["partner_records"]), ref("responsible_id", "Ответственный", opts["people"]),
        Field("due_date", "Срок прохождения", "date"), ref("state", "Состояние", ASSIGNMENT_STATES, True),
        Field("external_url", "Ссылка на внешнее обучение", "url", limit=1000),
        Field("note", "Примечание", "textarea", limit=12000),
    ))]


def completion_groups(db, existing, assignment_id=None):
    participants = rows(db, TrainingParticipant, TrainingParticipant.assignment_id == assignment_id) if assignment_id else rows(db, TrainingParticipant)
    participant = [] if existing else [ref("participant_id", "Участник / назначение",
                                           [(row.id, f"{row.title} · {row.assignment.title}") for row in participants], True)]
    return [
        ("Участник и обучение", tuple(participant) + (Field("completed_on", "Дата прохождения", "date", True),)),
        ("Результат и подтверждение", (
            ref("result", "Результат внешней проверки", RESULTS, True), Field("score", "Оценка", limit=100),
            Field("external_id", "Внешняя система / идентификатор"), Field("document_id", "Подтверждение", "file"),
            Field("repeat_on", "Дата повторного обучения", "date"), Field("note", "Комментарий", "textarea", limit=12000),
        )),
    ]


def card_groups(db, section, row=None, assignment_id=None):
    if section == "journal":
        return completion_groups(db, row is not None, assignment_id)
    return {"questions": question_groups, "assignments": assignment_groups}[section](references(db))


@router.get(f"{BASE}/materials/{{material_id}}", response_class=HTMLResponse)
def material_page(request: Request, material_id: str, revision_id: str = "", add_version: bool = False,
                  db=Depends(get_db)):
    material = record(db, TrainingMaterial, material_id) if material_id != "new" else None
    versions = rows(db, TrainingMaterialRevision, TrainingMaterialRevision.material_id == material.id) if material else []
    current = next((row for row in versions if row.id == revision_id), None) if revision_id else next(iter(versions), None)
    if revision_id and current is None:
        raise HTTPException(404, "Версия материала не найдена.")
    can_create = "create" in request.state.permission_codes
    adding = material is None or add_version
    if adding and not can_create:
        raise HTTPException(403, "Нет права на добавление.")
    path = f"{BASE}/materials/{material_id}"
    values = {"state": "active", "revision_date": date.today()}
    if add_version and current:
        values.update({"audience": current.audience, "partner_id": current.partner_id, "sop_version_id": current.sop_version_id,
                       "description": current.description, "external_url": current.external_url})
    links = [("К материалам", f"{BASE}?tab=materials", False)]
    if material and can_create and not add_version:
        links.append(("Добавить версию", f"{path}?add_version=1", True))
    return view(
        request, material.title if material and not add_version else "Материал обучения", "training",
        tabs=tabs("materials"), actions=links,
        form=form_card(db, path, material_groups(references(db), material is None),
                       row=None if adding else current, values=values if adding else None, readonly=not adding),
        tables=[table("Версии материала", ("Версия", "Дата", "Актуальность", "Файл"),
                      [((row.label, f"{path}?revision_id={row.id}"), str(row.revision_date),
                        dict(STATES)[row.state], file_link(db, row.document_id)) for row in versions])] if material else [],
    )


@router.post(f"{BASE}/materials/{{material_id}}", dependencies=[Depends(require_any_permission("create")), Depends(require_csrf)])
@atomic_write
def material_save(request: Request, material_id: str, raw=Depends(posted), db=Depends(get_db)):
    new = material_id == "new"
    path = f"{BASE}/materials/{material_id}"
    fields = [field for _, group in material_groups(references(db), new) for field in group]
    try:
        data = inputs(raw, fields)
        if data["review_date"] and data["review_date"] < data["revision_date"]:
            raise ValueError("Дата пересмотра не может быть раньше даты версии.")
        material = save(db, request, TrainingMaterial(), {"title": data.pop("title")}) if new else record(db, TrainingMaterial, material_id)
        revision = save(db, request, TrainingMaterialRevision(material_id=material.id), data, fields, MODULE)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(path if new else f"{path}?add_version=1", validation=str(exc))
    return redirect_with_message(f"{BASE}/materials/{material.id}?revision_id={revision.id}", message="Версия материала сохранена.")


CARD_MODELS = {"questions": TrainingQuestion, "assignments": TrainingAssignment, "journal": TrainingCompletion}
CARD_TITLES = {"questions": "Вопрос для проверки знаний", "assignments": "Карточка обучения", "journal": "Запись о прохождении"}


@router.get(f"{BASE}/{{section}}/{{entry_id}}", response_class=HTMLResponse)
def card(request: Request, section: Literal["questions", "assignments", "journal"], entry_id: str,
         assignment_id: str | None = None, db=Depends(get_db)):
    row = None if entry_id == "new" else record(db, CARD_MODELS[section], entry_id)
    permissions = request.state.permission_codes
    readonly = ("edit" if row else "create") not in permissions
    if row is None and readonly:
        raise HTTPException(403, "Нет права на добавление.")
    groups = card_groups(db, section, row, assignment_id)
    actions = [("К списку", f"{BASE}?tab={section}", False)]
    tables = []
    subtitle = None
    if section == "assignments" and row:
        participants = rows(db, TrainingParticipant, TrainingParticipant.assignment_id == row.id)
        ids = [item.id for item in participants]
        latest = {}
        for completion in rows(db, TrainingCompletion, TrainingCompletion.participant_id.in_(ids)):
            if completion.participant_id not in latest or completion.completed_on > latest[completion.participant_id].completed_on:
                latest[completion.participant_id] = completion
        actions += [("Добавить участника", f"{BASE}/assignments/{row.id}/participants/new", True),
                    ("Зафиксировать прохождение", f"{BASE}/journal/new?assignment_id={row.id}", False)] if "create" in permissions else []
        tables.append(table("Участники и прохождение", ("Участник", "Срок", "Дата прохождения", "Результат"),
                            [(item.title, str(item.due_date or row.due_date or "—"),
                              str(latest[item.id].completed_on) if item.id in latest else None,
                              (dict(RESULTS)[latest[item.id].result], f"{BASE}/journal/{latest[item.id].id}")
                              if item.id in latest else None) for item in participants]))
    elif section == "journal" and row:
        participant = row.participant
        opts = references(db)
        subtitle = f"{participant.title} · {participant.assignment.title}"
        tables.append(table("Использованные версии", ("Материал", "СОП"), [
            (dict(opts["materials"]).get(row.material_revision_id), dict(opts["sops"]).get(row.sop_version_id))
        ]))
    return view(
        request, CARD_TITLES[section], "training", subtitle=subtitle, tabs=tabs(section), actions=actions, tables=tables,
        form=form_card(db, f"{BASE}/{section}/{entry_id}", groups, row=row, readonly=readonly,
                       values=None if row else {"audience": "employees", "state": "planned" if section == "assignments" else "active",
                                                "completed_on": date.today()},
                       hidden=({"expected_version": row.version} if row else {})
                       | ({"assignment_id": assignment_id} if assignment_id else {})),
    )


@router.post(f"{BASE}/{{section}}/{{entry_id}}",
             dependencies=[Depends(require_any_permission("create", "edit")), Depends(require_csrf)])
@atomic_write
def card_save(request: Request, section: Literal["questions", "assignments", "journal"], entry_id: str,
              raw=Depends(posted), db=Depends(get_db)):
    new = entry_id == "new"
    if ("create" if new else "edit") not in request.state.permission_codes:
        raise HTTPException(403, "Недостаточно прав для сохранения.")
    model = CARD_MODELS[section]
    row = model() if new else record(db, model, entry_id)
    if not new:
        require_version(row, expected_version(raw))
    assignment_id = raw.get("assignment_id") or None
    fields = [field for _, group in card_groups(db, section, None if new else row, assignment_id) for field in group]
    try:
        values = inputs(raw, fields)
        if section == "journal":
            if values["repeat_on"] and values["repeat_on"] < values["completed_on"]:
                raise ValueError("Дата повторного обучения не может быть раньше прохождения.")
            if new:
                participant = record(db, TrainingParticipant, values["participant_id"])
                values.update(material_revision_id=participant.assignment.material_revision_id,
                              sop_version_id=participant.assignment.sop_version_id)
        else:
            if values.get("material_revision_id"):
                material = record(db, TrainingMaterialRevision, values["material_revision_id"])
                if material.sop_version_id and values["sop_version_id"] not in (None, material.sop_version_id):
                    raise ValueError("Выберите версию СОП, указанную в материале.")
                values["sop_version_id"] = values["sop_version_id"] or material.sop_version_id
            if section == "assignments" and not new and rows(db, TrainingParticipant, TrainingParticipant.assignment_id == row.id):
                if any(values[key] != getattr(row, key) for key in ("material_revision_id", "sop_version_id", "audience", "partner_id")):
                    raise ValueError("Для другой аудитории или версии материала создайте новое назначение.")
        save(db, request, row, values, fields, MODULE)
        db.commit()
    except ValueError as exc:
        path = f"{BASE}/{section}/{entry_id}" + (f"?assignment_id={assignment_id}" if assignment_id else "")
        return redirect_with_message(path, validation=str(exc))
    return redirect_with_message(f"{BASE}/{section}/{row.id}", message="Запись сохранена.")


def participant_fields(db, assignment):
    opts = option_lists(db)
    fields = []
    if assignment.audience in ("employees", "all"):
        fields.append(ref("employee_id", "Сотрудник", opts["people"]))
    if assignment.audience in ("partners", "all"):
        partners = [partner for partner in opts["partner_records"] if not assignment.partner_id or partner.id == assignment.partner_id]
        fields.extend((partner_ref("Компания партнёра", partners), Field("title", "ФИО представителя партнёра")))
    fields.append(Field("due_date", "Индивидуальный срок", "date"))
    return fields


@router.get(f"{BASE}/assignments/{{assignment_id}}/participants/new", response_class=HTMLResponse,
            dependencies=[Depends(require_any_permission("create"))])
def participant_page(request: Request, assignment_id: str, db=Depends(get_db)):
    assignment = record(db, TrainingAssignment, assignment_id)
    path = f"{BASE}/assignments/{assignment.id}"
    return view(request, "Участник обучения", "training", subtitle=assignment.title, tabs=tabs("assignments"),
                actions=[("К назначению", path, False)],
                form=form_card(db, f"{path}/participants/new", [("Участник", participant_fields(db, assignment))],
                               hidden={"expected_version": assignment.version}))


@router.post(f"{BASE}/assignments/{{assignment_id}}/participants/new",
             dependencies=[Depends(require_any_permission("create")), Depends(require_csrf)])
@atomic_write
def participant_save(request: Request, assignment_id: str, raw=Depends(posted), db=Depends(get_db)):
    assignment = record(db, TrainingAssignment, assignment_id)
    require_version(assignment, expected_version(raw))
    path = f"{BASE}/assignments/{assignment.id}"
    try:
        values = inputs(raw, participant_fields(db, assignment))
        employee_id, partner_id, name = (values.get(key) for key in ("employee_id", "partner_id", "title"))
        if employee_id and not (partner_id or name):
            values["title"] = dict(option_lists(db)["people"])[employee_id]
            values["participant_key"] = employee_id
        elif not employee_id and partner_id and name:
            values["participant_key"] = f"{partner_id}:{' '.join(name.casefold().split())}"
        else:
            raise ValueError("Выберите сотрудника либо укажите партнёра и ФИО его представителя.")
        assignment.version += 1
        save(db, request, TrainingParticipant(assignment_id=assignment.id), values)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(f"{path}/participants/new", validation=str(exc))
    return redirect_with_message(path, message="Участник добавлен.")
