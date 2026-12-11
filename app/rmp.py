from copy import deepcopy
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select

from app import crud
from app.audit import log_audit
from app.config import get_settings
from app.models import AuditTrail, Product, User, new_uuid
from app.routers.placeholders import validate_upload_name
from app.workspace_ui import Field, inputs, ref, save_file


COUNTRIES = {"RU": "РФ", "BY": "РБ", "KZ": "Казахстан", "AM": "Армения", "KG": "Кыргызстан"}
PARTS = {
    "I": "Общие сведения о препаратах", "II": "Спецификация по безопасности",
    "III": "План фармаконадзора", "IV": "Исследования эффективности",
    "V": "Минимизация рисков", "VI": "Резюме ПУР", "VII": "Приложения",
}
PART_STATES = {"new": "Не начато", "work": "В работе", "checked": "Проверено"}
CHECKS = (
    "Сверены состав препаратов, версии и даты",
    "Перечень проблем безопасности согласован во всех частях",
    "Отдельное резюме сверено с частью VI",
)
PACK_FILES = {"pur": "ПУР", "summary": "Резюме ПУР"}
DECISIONS = {"accepted": "Принято", "revision": "Запрошена доработка", "rejected": "Отклонено"}
STATUSES = {
    "draft": "В подготовке", "review": "На согласовании", "ready": "Согласована",
    "submitted": "Ожидает решения", "partial": "Частично принята", **DECISIONS,
}
CATEGORIES = {
    "identified": "Важный идентифицированный риск",
    "potential": "Важный потенциальный риск",
    "missing": "Отсутствующая информация",
}
ACTIVITY_TYPES = {
    "pv": "Дополнительное мероприятие ФН", "minimization": "Дополнительная мера минимизации",
    "evaluation": "Оценка эффективности мер", "other": "Другое обязательство ПУР",
}
CHANNELS = {
    "portal": "Личный кабинет", "email": "Электронная почта",
    "paper": "Бумажная подача", "other": "Другое",
}
ACTIONS = {
    "create": "Создана карточка ПУР", "version": "Создана версия", "overview": "Изменены сведения версии",
    "parts": "Обновлены отметки частей ПУР", "risk": "Добавлена проблема безопасности",
    "risk_edit": "Изменена проблема безопасности", "material": "Добавлен исходный материал",
    "files": "Загружены файлы комплекта", "review": "Комплект передан на согласование",
    "approve": "Комплект согласован", "revise": "Комплект возвращён в подготовку",
    "filing": "Зарегистрирована подача", "decision": "Зарегистрировано решение регулятора",
    "plan": "Добавлена задача обновления", "plan_edit": "Изменена задача обновления",
    "activity": "Добавлено мероприятие", "complete": "Зафиксировано выполнение мероприятия",
}


def local_now():
    return datetime.now(ZoneInfo(get_settings().business_timezone))


def find(items, identifier):
    return next((item for item in items if item["id"] == identifier), None)


def require_item(items, identifier):
    item = find(items, identifier)
    if item is None:
        raise HTTPException(404, "Запись ПУР не найдена.")
    return item


def text(form, key, label, *, required=True, limit=255):
    return inputs(form, [Field(key, label, required=required, limit=limit)])[key]


def choice(form, key, label, options):
    return inputs(form, [ref(key, label, options.items(), required=True)])[key]


def day(form, key, label, *, required=False, actual=False):
    value = inputs(form, [Field(key, label, "date", required)])[key]
    if actual and value and value > local_now().date():
        raise ValueError(f"Дата в поле «{label}» позже сегодняшней.")
    return value.isoformat() if value else None


def person(db, form, key, label):
    identifier = text(form, key, label)
    user = db.get(User, identifier)
    if not user or user.is_deleted or not user.is_active:
        raise ValueError(f"Выберите действующего сотрудника в поле «{label}».")
    return {"id": user.id, "name": user.full_name or user.login or user.email}


def scope_for(db, holder_id, selected, former):
    identifiers = list(dict.fromkeys(selected))
    if not identifiers:
        raise ValueError("Выберите препараты из справочника.")
    products = {
        row.id: row for row in db.scalars(
            select(Product).where(Product.id.in_(identifiers), Product.mah_partner_id == holder_id,
                                  Product.is_deleted.is_(False))
        )
    }
    saved_scope = {p["id"]: p for p in former}
    scope = []
    for identifier in identifiers:
        product = products.get(identifier)
        if product is None:
            previous = saved_scope.get(identifier)
            if previous is None:
                raise ValueError("Выберите препараты указанного держателя.")
            scope.append(previous)
            continue
        registrations = list(dict.fromkeys(cert.registration_number for cert in product.registration_certificates
                                            if not cert.is_deleted))
        scope.append({
            "id": product.id, "name": product.product_name,
            "form": product.dosage_form_ref.name_ru if product.dosage_form_ref else product.dosage_form,
            "strength": product.strength,
            "registrations": registrations or ([product.authorization_number] if product.authorization_number else []),
        })
    return scope


def overview(db, card, form, version):
    markets = list(dict.fromkeys(form.getlist("markets")))
    if not markets or not set(markets) <= COUNTRIES.keys():
        raise ValueError("Выберите государства из списка.")
    return {
        "reason": text(form, "reason", "Основание", limit=4000),
        "owner": person(db, form, "owner", "Ответственный"),
        "markets": markets,
        "cutoff": day(form, "cutoff", "Дата окончания сбора данных", actual=True),
        "signed": day(form, "signed", "Дата подписания", actual=True),
        "due": day(form, "due", "Плановый срок"),
        "scope": scope_for(db, card.holder_id, form.getlist("products"), version.get("scope", [])),
        "applications": text(form, "applications", "Номера заявок и уточнения по РУ", required=False, limit=1000),
    }


def make_version(db, card, versions, form, source=None):
    number = text(form, "number", "Номер версии по документу", limit=50)
    if any(v["number"].casefold() == number.casefold() for v in versions):
        raise ValueError("Версия с таким номером уже есть в карточке.")
    source = source or {}
    return {
        "id": new_uuid(), "number": number, "created": local_now().date().isoformat(),
        **overview(db, card, form, {}),
        "phase": "draft", "revision": 1, "parts": dict.fromkeys(PARTS, "new"),
        "checks": [], "files": {}, "packs": [], "filings": [],
        "risks": deepcopy(source.get("risks", [])), "materials": deepcopy(source.get("materials", [])),
    }


def active_versions(card):
    current = {}
    for index, version in enumerate(card.details["versions"]):
        for filing in version["filings"]:
            decision = filing.get("decision")
            if decision and decision["result"] == "accepted":
                key = (decision["date"], filing["date"], index, decision["recorded"])
                if filing["country"] not in current or current[filing["country"]][0] < key:
                    current[filing["country"]] = (key, version)
    return {country: current[country][1] for country in COUNTRIES if country in current}


def status(version):
    filings = version["filings"]
    if not filings:
        return version["phase"]
    accepted = {filing["country"] for filing in filings
                if (filing.get("decision") or {}).get("result") == "accepted"}
    if accepted:
        return "accepted" if accepted == set(version["markets"]) else "partial"
    if any(not filing.get("decision") for filing in filings):
        return "submitted"
    return "revision" if any(f["decision"]["result"] == "revision" for f in latest_by_country(filings).values()) else "rejected"


def latest_by_country(filings):
    return {filing["country"]: filing for filing in filings}


def history(db, card):
    return db.scalars(select(AuditTrail).where(AuditTrail.entity_type == "RMP", AuditTrail.entity_id == card.id)
                      .order_by(AuditTrail.timestamp.desc(), AuditTrail.id.desc())).all()


def event(db, request, card, action, *, version=None, details=None, old=None, new=None):
    summary = f"Версия {version['number']}" if version else ""
    log_audit(db, entity_type="RMP", entity_id=card.id, action=action,
              user_id=request.state.current_user.id, source_module="RMP",
              comment=" · ".join(filter(None, (summary, details))), old_value=old, new_value=new)


def upload(db, request, card, form, key, label, *, required=True):
    file = inputs(form, [Field(key, label, "file", required)]).get(key)
    if file is None:
        return None
    if "upload" not in request.state.permission_codes:
        raise HTTPException(403, "Permission required: upload")
    filename = validate_upload_name(file.filename)
    attachment_id = save_file(db, request, card, file, "risk management plan", title=label)
    version = crud.list_document_versions(db, attachment_id)[0]
    return {"id": version.id, "name": filename, "checksum": version.checksum_sha256}


def preparation(db, request, card, version, action, form):
    if version["phase"] != "draft":
        raise ValueError("Изменения доступны в рабочей редакции.")
    old = None
    if action == "overview":
        values = overview(db, card, form, version)
        old = {key: version[key] for key in values}
        version.update(values)
        if old != values:
            version["checks"] = []
    elif action == "parts":
        old = version["parts"]
        values = {part: choice(form, "part_" + part, "Часть " + part, PART_STATES) for part in PARTS}
        version["parts"] = values
    elif action in {"risk", "risk_edit"}:
        values = {
            "name": text(form, "name", "Проблема безопасности"),
            "category": choice(form, "category", "Категория", CATEGORIES),
            "basis": text(form, "basis", "Основание", limit=4000),
            "measure": text(form, "measure", "Меры минимизации", required=False, limit=4000),
            "pv": text(form, "pv", "Мероприятия ФН", required=False, limit=4000),
        }
        if action == "risk":
            values["id"] = new_uuid()
            version["risks"].append(values)
        else:
            risk = require_item(version["risks"], form.get("item"))
            old = dict(risk)
            risk.update(values)
        version["checks"] = []
    elif action == "material":
        values = upload(db, request, card, form, "material", "Исходный материал")
        version["materials"].append(values)
    else:
        values = {key: file for key, label in PACK_FILES.items()
                  if (file := upload(db, request, card, form, key, label, required=False))}
        if not values:
            raise ValueError("Выберите ПУР или резюме ПУР для загрузки.")
        old = dict(version["files"])
        version["files"].update(values)
        version["checks"] = []
    event(db, request, card, action, version=version, old=old, new=values,
          details=values.get("name") if action in {"risk", "risk_edit", "material"} else None)


def agreement(db, request, card, version, action, form):
    now = local_now().isoformat()
    actor = request.state.current_user.id
    if action == "review":
        if version["phase"] != "draft":
            raise ValueError("Передать на согласование можно рабочую редакцию.")
        if version["files"].keys() != PACK_FILES.keys():
            raise ValueError("Загрузите ПУР и отдельное резюме.")
        if any(state != "checked" for state in version["parts"].values()):
            raise ValueError("Отметьте проверку всех семи частей ПУР.")
        if set(form.getlist("checks")) != set(map(str, range(len(CHECKS)))):
            raise ValueError("Подтвердите все пункты ручной сверки.")
        reviewer = person(db, form, "reviewer", "Согласующий")
        from app.rbac import permission_codes_for_user
        if "approve" not in permission_codes_for_user(db.get(User, reviewer["id"])):
            raise ValueError("У выбранного сотрудника нет права согласования.")
        pack = {key: deepcopy(version[key]) for key in (
            "number", "revision", "reason", "markets", "scope", "applications", "cutoff",
            "signed", "due", "owner", "files", "parts", "materials", "risks",
        )}
        pack.update(id=new_uuid(), reviewer=reviewer, submitted=now, submitted_by=actor, checks=list(CHECKS))
        version["packs"].append(pack)
        version.update(phase="review", checks=list(CHECKS))
    else:
        if version["phase"] not in {"review", "ready"} or version["filings"]:
            raise ValueError("Действие доступно для комплекта до подачи.")
        pack = version["packs"][-1]
        if action == "approve":
            if version["phase"] != "review":
                raise ValueError("Комплект уже согласован.")
            if pack["reviewer"]["id"] != actor:
                raise HTTPException(403, "Комплект согласует назначенный сотрудник.")
            pack["approval"] = {"at": now, "by": actor,
                                "note": text(form, "note", "Комментарий", required=False, limit=4000)}
            version["phase"] = "ready"
        else:
            if version["phase"] == "review" and (
                pack["reviewer"]["id"] != actor or "approve" not in request.state.permission_codes
            ):
                raise HTTPException(403, "Комплект возвращает назначенный согласующий.")
            pack["return"] = {"at": now, "by": actor, "note": text(form, "note", "Основание возврата", limit=4000)}
            version.update(phase="draft", revision=version["revision"] + 1, checks=[])
    details = f"Редакция {pack['revision']}"
    if action == "revise":
        details += " · " + pack["return"]["note"]
    event(db, request, card, action, version=version, details=details, new=pack)


def regulatory(db, request, card, version, action, form):
    if action == "filing":
        if version["phase"] != "ready":
            raise ValueError("Сначала согласуйте комплект.")
        country = choice(form, "country", "Государство", {code: COUNTRIES[code] for code in version["markets"]})
        previous = latest_by_country(version["filings"]).get(country)
        if previous and (not previous.get("decision") or previous["decision"]["result"] == "accepted"):
            raise ValueError("В этом государстве версия уже принята или ожидает решения.")
        filed = day(form, "date", "Дата фактической подачи", required=True, actual=True)
        if previous and filed < previous["decision"]["date"]:
            raise ValueError("Дата повторной подачи раньше решения по предыдущей.")
        reference = text(form, "reference", "Идентификатор подачи")
        if any(f["country"] == country and f["reference"].casefold() == reference.casefold()
               for f in version["filings"]):
            raise ValueError("Подача с таким идентификатором в этом государстве уже зарегистрирована.")
        filing = {
            "id": new_uuid(), "country": country, "date": filed, "reference": reference,
            "channel": choice(form, "channel", "Канал", CHANNELS),
            "pack_id": version["packs"][-1]["id"],
            "proof": upload(db, request, card, form, "proof", "Подтверждение подачи", required=False),
        }
        version["filings"].append(filing)
        details = f"{COUNTRIES[country]} · {reference}"
    else:
        filing = require_item(version["filings"], form.get("item"))
        if filing.get("decision"):
            raise ValueError("Решение по этой подаче уже зарегистрировано.")
        decided = day(form, "date", "Дата решения", required=True, actual=True)
        if decided < filing["date"]:
            raise ValueError("Дата решения раньше даты подачи.")
        result = choice(form, "result", "Решение", DECISIONS)
        decision = {
            "result": result, "date": decided, "recorded": local_now().isoformat(),
            "reference": text(form, "reference", "Реквизиты решения"),
            "note": text(form, "note", "Содержание решения", required=result != "accepted", limit=4000),
            "proof": upload(db, request, card, form, "proof", "Документ с решением", required=False),
        }
        filing["decision"] = decision
        details = f"{COUNTRIES[filing['country']]} · {DECISIONS[result]} · {decision['reference']}"
    event(db, request, card, action, version=version, details=details, new=filing)


def plan_status(plan):
    if plan["done"]:
        return "done"
    if plan["due"] < local_now().date().isoformat():
        return "overdue"
    return "work" if plan["version_id"] else "planned"


def plan_change(db, request, card, details, action, form):
    versions = details["versions"]
    previous = require_item(details["plans"], form.get("item")) if action == "plan_edit" else None
    linked = text(form, "linked", "Версия", required=False)
    version = require_item(versions, linked) if linked else None
    done = form.get("done") == "1"
    if done and not version:
        raise ValueError("Для завершения задачи укажите связанную версию.")
    plan = {
        "id": previous["id"] if previous else new_uuid(),
        "reason": text(form, "reason", "Основание", limit=4000),
        "source": text(form, "source", "Источник", limit=1000),
        "due": day(form, "due", "Срок", required=True),
        "owner": person(db, form, "owner", "Ответственный"),
        "version_id": version["id"] if version else None, "done": done,
    }
    event(db, request, card, action, version=version, details=plan["reason"], old=previous, new=plan)
    if previous:
        previous.update(plan)
    else:
        details["plans"].append(plan)


def activity_change(db, request, card, details, version, action, form):
    if action == "activity":
        risk = text(form, "risk", "Проблема безопасности", required=False)
        if risk:
            require_item(version["risks"], risk)
        activity = {
            "id": new_uuid(), "version_id": version["id"],
            "title": text(form, "title", "Мероприятие", limit=1000),
            "kind": choice(form, "kind", "Вид мероприятия", ACTIVITY_TYPES),
            "owner": person(db, form, "owner", "Ответственный"),
            "risk": risk, "due": day(form, "due", "Плановый срок"),
        }
        details["activities"].append(activity)
    else:
        activity = require_item(details["activities"], form.get("item"))
        if activity["version_id"] != version["id"] or activity.get("completion"):
            raise ValueError("Проверьте версию и состояние мероприятия.")
        completed = day(form, "date", "Фактическая дата выполнения", required=True, actual=True)
        note = text(form, "note", "Подтверждение выполнения", required=False, limit=4000)
        proof = upload(db, request, card, form, "proof", "Подтверждение выполнения", required=False)
        if not (note or proof):
            raise ValueError("Укажите подтверждение выполнения или приложите файл.")
        activity["completion"] = {"date": completed, "note": note, "proof": proof}
    event(db, request, card, action, version=version, details=activity["title"], new=activity)
