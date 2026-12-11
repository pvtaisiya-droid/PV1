"""Quality complaint workflow on the existing incoming message route.

No source messages or clinical records are rewritten. Route/result snapshots pin
immutable document versions; the entire state and audit share one CAS transaction.
"""
from copy import deepcopy
from datetime import date, datetime
from zoneinfo import ZoneInfo
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from app import crud
from app.audit import log_audit
from app.concurrency import lock_snapshot_inputs, require_version
from app.config import get_settings
from app.medical_requests import file_records, optional_date, person_name, require_user, save_files
from app.message_contacts import prepare_message_contacts
from app.message_intake import COMPLAINTS, LEGACY_COMPLAINTS, choice, flag, text
from app.models import (Attachment, Case, Partner, SafetyReportRoute,
                        SafetyReportRouteDocument, User, utcnow)

KEY = "quality_workflow"
PHASES = {"registered": "Зарегистрировано", "external": "Ожидается заключение партнёра",
          "internal": "На внутреннем рассмотрении", "ready": "Результат получен, ожидает завершения",
          "closed": "Завершено"}
EVENTS = {"save": "Изменения сохранены", "start": "Рассмотрение начато",
          "change-route": "Открыто изменение маршрута", "result": "Результат зарегистрирован",
          "revise-result": "Открыто уточнение результата", "update": "Добавлена запись рассмотрения",
          "complete": "Обращение завершено"}
RESULTS = {"confirmed": "Претензия подтверждена", "not_confirmed": "Претензия не подтверждена",
           "insufficient": "Недостаточно данных для вывода", "other": "Иной результат"}
CHANNELS = {"email": "Электронная почта", "phone": "Телефон", "post": "Почтовое отправление", "other": "Другое"}
GROUPS = ("materials", "work", "result", "proof")
TEXT_FIELDS = ("description", "batch", "expiry", "location", "purchase", "storage", "sample",
               "health_note", "partner_name", "partner_contact", "external_number", "transfer_note",
               "assignee", "task", "conclusion_author", "conclusion", "measures", "recipient", "destination", "answer_text", "no_answer_reason")
DATE_FIELDS = ("detected_date", "due_date", "transfer_date", "expected_date", "start_date", "internal_due", "conclusion_date", "answer_date", "close_date")
IDENTIFIER_FIELDS = ("owner_id", "partner_id", "contact_id", "linked_case_id")
BOOL_FIELDS = ("has_photo", "has_pack", "has_sample")
CHOICE_FIELDS = ("review_route", "person_source", "health", "result", "channel", "response_mode")
ROUTE_LOCKED = {"review_route", "partner_id", "partner_name", "partner_contact", "transfer_date", "transfer_note", "assignee", "start_date", "task"}
RESULT_LOCKED = {"result", "conclusion_author", "conclusion_date", "conclusion", "measures"}


def get_route(db, identifier):
    route = db.query(SafetyReportRoute).filter_by(id=identifier, route_kind="quality", is_deleted=False, is_active=True).first()
    if not route or route.report.is_deleted:
        raise HTTPException(404, "Обращение по качеству не найдено.")
    return route


def linked_cases(db, route):
    return db.query(Case).filter(Case.is_deleted.is_(False), or_(
        Case.safety_report_id == route.safety_report_id, Case.id == route.report.case_id)).order_by(Case.case_number).all()


def state_for(route):
    details, report = route.details or {}, route.report
    if isinstance(details.get(KEY), dict):
        return deepcopy(details[KEY])
    state = {key: "" for key in (*TEXT_FIELDS, *DATE_FIELDS, *IDENTIFIER_FIELDS)}
    state.update({key: False for key in BOOL_FIELDS})
    state.update(phase="registered", review_route="external", person_source="sender",
        name=report.sender_name or "", email=report.sender_email or "", phone=report.sender_phone or "",
        contact_id=report.sender_contact_id or "", health=details.get("health") or "unknown", result="", channel="email", response_mode="answer",
        description=details.get("description") or details.get("other_text") or report.raw_text or "",
        batch=details.get("batch") or "", expiry=details.get("expiry") or "",
        detected_date=details.get("detected_date") or "", location=details.get("location") or "",
        due_date=details.get("due_date") or "", complaints=details.get("complaints") or [],
        product_ids=details.get("product_ids", []) if details.get("products_overridden") else list(report.product_ids),
        files={"materials": [link.attachment_id for link in route.document_links if not link.is_deleted],
               "work": [], "result": [], "proof": []},
        route_versions=[], result_versions=[], history=[], completed_at="", response=None)
    return state


def shown_files(db, route, state):
    shown = {}
    for group in GROUPS:
        if group == "result" and state["phase"] in {"ready", "closed"} and state["result_versions"]:
            shown[group] = deepcopy(state["result_versions"][-1]["files"])
        elif state.get("response"):
            shown[group] = deepcopy(state["response"]["files"][group])
        else:
            shown[group] = []
            for identifier in state["files"][group]:
                document = db.get(Attachment, identifier)
                if document and not document.is_deleted:
                    version = next((v for v in document.versions if not v.is_deleted), None)
                    shown[group].append({"id": identifier, "version_id": version.id if version else "",
                        "file_name": document.file_name, "size": document.file_size_bytes})
    return shown


def frozen_files(state):
    for version in state.get("route_versions", []):
        yield from version.get("files", [])
    for version in state.get("result_versions", []):
        yield from version.get("files", [])
    for event in state.get("history", []):
        yield from event.get("files", [])
    for files in (state.get("response") or {}).get("files", {}).values():
        yield from files


def pinned_document(db, identifier):
    links = db.query(SafetyReportRouteDocument).options(joinedload(SafetyReportRouteDocument.route)).filter_by(
        attachment_id=identifier, is_deleted=False).all()
    return any(file.get("id") == identifier for link in links
               for file in frozen_files((link.route.details or {}).get(KEY) or {}))


def edit_fields(db, route, state, form, permissions):
    previous_contact_id = state["contact_id"]
    locked = (ROUTE_LOCKED if state["phase"] != "registered" else set()) | (RESULT_LOCKED if state["phase"] == "ready" else set())
    for key in TEXT_FIELDS:
        if key not in locked and key in form:
            state[key] = text(form, key, 100000 if key in {"description", "conclusion", "answer_text"} else 10000) or ""
    for key in DATE_FIELDS:
        if key not in locked and key in form:
            state[key] = optional_date(text(form, key, 10))
    for key in IDENTIFIER_FIELDS:
        if key not in locked and key in form:
            state[key] = text(form, key, 36) or ""
    for key in BOOL_FIELDS:
        state[key] = flag(form, key)
    for key, allowed, default in (("review_route", {"external", "internal"}, "external"),
            ("person_source", {"sender", "reporter", "manual"}, "sender"),
            ("health", {"unknown", "yes", "no"}, "unknown"), ("result", set(RESULTS) | {""}, ""),
            ("channel", set(CHANNELS), "email"), ("response_mode", {"answer", "no_answer"}, "answer")):
        if key not in locked and key in form:
            state[key] = choice(form, key, allowed, default)
    if "products_present" in form:
        state["product_ids"] = crud.validate_message_product_ids(db, form.getlist("product_ids"))
    if "complaints_present" in form:
        complaints = list(dict.fromkeys(form.getlist("complaints")))
        if any(value not in COMPLAINTS + LEGACY_COMPLAINTS for value in complaints):
            raise ValueError("Неизвестный вид претензии к качеству.")
        state["complaints"] = complaints
    require_user(db, state["owner_id"])
    if state["partner_id"]:
        partner = db.get(Partner, state["partner_id"])
        if not partner or partner.is_deleted:
            raise ValueError("Выбранный партнёр не найден.")
    if state["linked_case_id"] and state["linked_case_id"] not in {case.id for case in linked_cases(db, route)}:
        raise ValueError("Выберите ИСНР, связанный с исходным входящим.")
    source = state["person_source"]
    contact_id = state["contact_id"] if source == "manual" else getattr(route.report, source + "_contact_id")
    values = {"partner_id": route.report.partner_id, "sender_contact_id": contact_id,
              **{"sender_" + key: text(form, key, 255) if key in form else state[key] for key in ("name", "email", "phone")}}
    save_contact = source == "manual" and flag(form, "save_contact")
    if save_contact and not {"create", "manage_reference_data"} & permissions:
        raise HTTPException(403, "Для сохранения контакта в справочник недостаточно прав.")
    prepare_message_contacts(db, values, save_sender=save_contact,
        existing_report=SimpleNamespace(sender_contact_id=previous_contact_id))
    state.update(contact_id=values.get("sender_contact_id") or "")
    state.update({key: values.get("sender_" + key) or "" for key in ("name", "email", "phone")})


def actual_date(value, label):
    if not value:
        raise ValueError("Укажите " + label + ".")
    if date.fromisoformat(value) > datetime.now(ZoneInfo(get_settings().business_timezone)).date():
        raise ValueError("Дата выполненного действия не может быть в будущем.")


def record_result(db, route, state, actor):
    if not state["result"] or not state["conclusion_author"]:
        raise ValueError("Укажите результат и автора заключения.")
    actual_date(state["conclusion_date"], "дату заключения")
    if not state["conclusion"] and not state["files"]["result"]:
        raise ValueError("Добавьте текст заключения или документ с результатами.")
    state["result_versions"].append({"number": len(state["result_versions"]) + 1,
        **{key: state[key] for key in RESULT_LOCKED}, "at": utcnow().isoformat(), "by": actor.id,
        "files": file_records(db, route, state["files"]["result"], require_file=True)})
    state["phase"] = "ready"


def assign_state(db, route, state, actor, action, *, note="", files=None):
    old = deepcopy(route.details or {})
    owner = db.get(User, state["owner_id"]) if state["owner_id"] else None
    state["history"].append({"action": action, "at": utcnow().isoformat(), "actor_id": actor.id,
        "actor": person_name(actor), "note": note, "files": files or []})
    case = db.get(Case, state["linked_case_id"]) if state["linked_case_id"] else None
    details = {**old, KEY: state, **{key: state[key] for key in
        ("description", "batch", "expiry", "detected_date", "location", "health", "complaints", "product_ids")},
        "products_overridden": True, "due_date": state["due_date"] or None, "responsible": person_name(owner),
        "status": {"registered": "new", "external": "quality_external", "internal": "quality_internal",
                   "ready": "quality_ready", "closed": "completed"}[state["phase"]],
        "materials": "yes" if any(state[key] for key in BOOL_FIELDS) or state["files"]["materials"] else "no",
        "result": RESULTS.get(state["result"], "") if state["phase"] in {"ready", "closed"} else "",
        "related_card_numbers": [case.case_number] if case else []}
    route.details = details
    linked = {link.attachment_id for link in route.document_links if not link.is_deleted}
    needed = {identifier for group in state["files"].values() for identifier in group}
    for identifier in needed - linked:
        db.add(SafetyReportRouteDocument(route_id=route.id, attachment_id=identifier))
    log_audit(db, entity_type="SafetyReportRoute", entity_id=route.id, action="quality_" + action,
        old_value=old, new_value=details, user_id=actor.id, source_module="Quality complaints")
    db.commit()


def change(db, identifier, action, form, actor, permissions):
    lock_snapshot_inputs(db, ("SafetyReport", "SafetyReportRoute", "SafetyReportRouteDocument", "Attachment",
                              "DocumentVersion", "ContractContact", "Product", "Partner", "User", "Case"))
    route = get_route(db, identifier)
    try:
        expected, expected_report = int(form.get("expected_version", "")), int(form.get("expected_report_version", ""))
    except (ValueError, TypeError):
        raise HTTPException(422, "Обновите карточку перед сохранением.") from None
    require_version(route, expected)
    require_version(route.report, expected_report)
    state = state_for(route)
    phase = state["phase"]
    if phase == "closed":
        raise HTTPException(409, "Обращение завершено и доступно только для чтения.")
    if action not in EVENTS:
        raise HTTPException(404, "Неизвестное действие.")
    if "edit" not in permissions:
        raise HTTPException(403, "Недостаточно прав для изменения обращения.")
    if form.get("form_phase") != phase:
        raise HTTPException(409, "Этап обращения изменился. Обновите карточку.")
    if action == "change-route":
        if phase not in {"external", "internal", "ready"}:
            raise HTTPException(409, "Маршрут уже открыт для изменения.")
        edit_fields(db, route, state, form, permissions)
        save_files(db, route, state, form, actor.id, permissions,
            [group for group in GROUPS if group != "result" or phase != "ready"], document_prefix="quality")
        external = state["review_route"] == "external"
        partner = db.get(Partner, state["partner_id"]) if state["partner_id"] else None
        previous = [("Получатель", partner.partner_name if partner else state["partner_name"]),
                    ("Контакт", state["partner_contact"]), ("Номер", state["external_number"]),
                    ("Передача", state["transfer_date"]), ("Ожидаемое заключение", state["expected_date"]),
                    ("Материалы и способ передачи", state["transfer_note"])] if external else [
                    ("Исполнитель", state["assignee"]), ("Начало", state["start_date"]),
                    ("Срок", state["internal_due"]), ("Задача", state["task"])]
        note = "Предыдущий маршрут: " + ("производитель / партнёр" if external else "внутри компании") + ".\n"
        note += "\n".join(label + ": " + value for label, value in previous if value)
        files = [file for group in ("materials", "work") for file in file_records(db, route, state["files"][group], require_file=True)]
        state["phase"] = "registered"
        assign_state(db, route, state, actor, action, note=note, files=files)
        return route
    if action == "revise-result":
        if phase != "ready":
            raise HTTPException(409, "Нет зафиксированного результата для уточнения.")
        edit_fields(db, route, state, form, permissions)
        save_files(db, route, state, form, actor.id, permissions,
                   ("materials", "work", "proof"), document_prefix="quality")
        state["phase"] = state["review_route"]
        assign_state(db, route, state, actor, action)
        return route
    if action == "start" and phase != "registered" or action in {"result", "complete"} and phase not in {"external", "internal", "ready"}:
        raise HTTPException(409, "Сначала зафиксируйте начало рассмотрения.")
    if action == "result" and phase == "ready":
        raise HTTPException(409, "Для изменения результата откройте уточнение.")
    edit_fields(db, route, state, form, permissions)
    groups = [group for group in GROUPS if group != "result" or phase != "ready"]
    save_files(db, route, state, form, actor.id, permissions, groups, document_prefix="quality")
    note, files = "", []
    if action == "start":
        if not state["description"] or not state["owner_id"]:
            raise ValueError("Заполните суть претензии и назначьте ответственного.")
        external = state["review_route"] == "external"
        partner = db.get(Partner, state["partner_id"]) if state["partner_id"] else None
        if external and not partner and not state["partner_name"]:
            raise ValueError("Укажите производителя или партнёра, которому переданы материалы.")
        if not external and not state["assignee"]:
            raise ValueError("Укажите подразделение или исполнителя рассмотрения.")
        actual_date(state["transfer_date"] if external else state["start_date"], "дату фактической передачи" if external else "дату начала рассмотрения")
        state["phase"] = state["review_route"]
        state["route_versions"].append({"number": len(state["route_versions"]) + 1,
            **{key: state[key] for key in ROUTE_LOCKED | {"external_number", "expected_date", "internal_due"}},
            "partner_label": partner.partner_name if partner else state["partner_name"],
            "at": utcnow().isoformat(), "by": actor.id,
            "files": file_records(db, route, state["files"]["materials"], require_file=True)})
    elif action == "update":
        note = text(form, "update_note", 100000) or ""
        if not note:
            raise ValueError("Заполните запись о ходе рассмотрения.")
        files = file_records(db, route, state["files"]["work"], require_file=True)
    elif action == "result":
        record_result(db, route, state, actor)
    elif action == "complete":
        if phase != "ready":
            record_result(db, route, state, actor)
        answering = state["response_mode"] == "answer"
        if answering and (not state["recipient"] or not state["destination"]):
            raise ValueError("Укажите получателя ответа и контакт или адрес.")
        actual_date(state["answer_date"] if answering else state["close_date"], "дату фактического ответа" if answering else "дату завершения")
        if not answering and not state["no_answer_reason"]:
            raise ValueError("Укажите причину завершения без ответа.")
        if answering and state["channel"] == "email":
            from email.headerregistry import Address
            from email.errors import HeaderParseError
            try:
                address = Address(addr_spec=state["destination"])
                if not address.username or not address.domain:
                    raise ValueError("Incomplete address")
            except (ValueError, HeaderParseError):
                raise ValueError("Проверьте email получателя ответа.") from None
        if answering and state["channel"] == "phone" and not state["answer_text"]:
            raise ValueError("Для телефонного ответа требуется запись о разговоре.")
        if answering and not state["answer_text"] and not state["files"]["proof"]:
            raise ValueError("Добавьте содержание ответа или подтверждающий документ.")
        state.update(phase="closed", completed_at=utcnow().isoformat())
        state["response"] = {"at": state["completed_at"], "by": actor.id,
            **{key: state[key] for key in ("recipient", "channel", "destination", "answer_date", "answer_text", "response_mode", "no_answer_reason", "close_date")},
            "result_version": state["result_versions"][-1]["number"],
            "files": {group: (deepcopy(state["result_versions"][-1]["files"]) if group == "result" else
                       file_records(db, route, state["files"][group], require_file=True)) for group in GROUPS}}
        note = "Ответ предоставлен: " + state["recipient"] if answering else "Завершено без ответа. Причина: " + state["no_answer_reason"]
    assign_state(db, route, state, actor, action, note=note, files=files)
    return route
