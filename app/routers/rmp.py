import hashlib
from copy import deepcopy
from datetime import timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud, rmp as service
from app.audit import log_audit
from app.auth import require_permission
from app.concurrency import require_version
from app.database import get_db
from app.models import DocumentVersion, Partner, Product
from app.rbac import permission_codes_for_user
from app.rmp_model import RMP
from app.routers.placeholders import resolve_document_path
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import contains_search, redirect_with_message
from app.unit_of_work import atomic_write
from app.workspace_ui import expected_version, posted, record

router = APIRouter(prefix="/rmp")

PAGES = {"register": "Реестр ПУР", "plan": "План обновлений", "activities": "Мероприятия"}
TABS = {
    "overview": "Общие сведения", "preparation": "Подготовка", "pack": "Комплект и согласование",
    "filings": "Подачи и решения", "activities": "Мероприятия", "history": "История",
}
PREPARATION = {"parts": "Части ПУР", "risks": "Проблемы безопасности", "materials": "Исходные материалы"}
PLAN_STATES = {"planned": "Запланировано", "work": "В работе", "overdue": "Просрочено", "done": "Завершено"}
ACTIVITY_STATES = {"planned": "Открыто", "overdue": "Просрочено", "done": "Выполнено"}
ACTION_TABS = {
    "overview": ("overview", ""), "version": ("overview", ""),
    "parts": ("preparation", "parts"), "risk": ("preparation", "risks"),
    "risk_edit": ("preparation", "risks"), "material": ("preparation", "materials"),
    "files": ("pack", ""), "review": ("pack", ""), "approve": ("pack", ""), "revise": ("pack", ""),
    "filing": ("filings", ""), "decision": ("filings", ""),
    "activity": ("activities", ""), "complete": ("activities", ""),
}


def activity_status(activity):
    if activity.get("completion"):
        return "done"
    if activity["due"] and activity["due"] < service.local_now().date().isoformat():
        return "overdue"
    return "planned"


def card_url(card, version=None, tab="overview", prep=""):
    base = f"/rmp/{card.id}?tab={tab}"
    if version:
        base += f"&version={version['id']}"
    return base + (f"&prep={prep}" if prep else "")


def date_label(value):
    return value[8:10] + "." + value[5:7] + "." + value[:4] if value else "—"


def history_date(value):
    if not value.tzinfo:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(service.local_now().tzinfo).strftime("%d.%m.%Y %H:%M")


def page(request, template, *, status_code=200, **context):
    permissions = request.state.permission_codes
    return templates.TemplateResponse(request, template, {
        "active_page": "rmp", "pages": PAGES, "tabs": TABS, "prep_tabs": PREPARATION,
        "rmp": service, "plan_states": PLAN_STATES, "activity_states": ACTIVITY_STATES,
        "activity_status": activity_status, "card_url": card_url, "rmp_date": date_label,
        "can_edit": "edit" in permissions, "can_upload": "upload" in permissions,
        "can_approve": "approve" in permissions, "can_create": "create" in permissions,
        "actor": request.state.current_user.id, "today": service.local_now().date().isoformat(),
        "message": request.query_params.get("message"),
        **context,
    }, status_code=status_code)


def choices(db, card=None):
    users = [user for user in crud.list_users(db) if user.is_active]
    products = [p for p in crud.list_products(db) if p.mah_partner_id == card.holder_id] if card else []
    return {
        "people": [(user.id, user.full_name or user.login or user.email) for user in users],
        "reviewers": [(user.id, user.full_name or user.login or user.email)
                      for user in users if "approve" in permission_codes_for_user(user)],
        "products": products,
    }


@router.get("", dependencies=[Depends(require_permission("view"))])
def workspace(request: Request, section: str = "register", q: str = "", holder: str = "",
              state: str = "", db: Session = Depends(get_db)):
    section = section if section in PAGES else "register"
    cards = db.scalars(select(RMP).where(RMP.is_deleted.is_(False)).order_by(RMP.inn, RMP.holder_name, RMP.id)).all()
    partner_statuses = {partner.id: partner.partner_type for partner in crud.list_partners(db)}
    holder_names = {card.holder_id: card.holder_name for card in reversed(cards)}
    holders = [
        {"id": holder_id, "partner_name": name, "partner_type": partner_statuses.get(holder_id, "archive")}
        for holder_id, name in sorted(holder_names.items(), key=lambda pair: pair[1].casefold())
    ]
    entries = []
    for card in cards:
        if holder and holder != card.holder_id:
            continue
        versions = card.details["versions"]
        search_fields = (card.inn, card.holder_name, *(v["number"] for v in versions),
                         *(p["name"] for v in versions for p in v["scope"]))
        if section == "register":
            if contains_search(q, *search_fields) and (not state or any(service.status(v) == state for v in versions)):
                active = service.active_versions(card)
                entries.append((card, active, [v for v in reversed(versions) if service.status(v) != "accepted"]))
        elif section == "plan":
            entries.extend((card, plan, service.find(versions, plan["version_id"]))
                           for plan in card.details["plans"]
                           if contains_search(q, *search_fields, plan["reason"], plan["source"], plan["owner"]["name"])
                           and (not state or service.plan_status(plan) == state))
        else:
            entries.extend((card, activity, service.find(versions, activity["version_id"]))
                           for activity in card.details["activities"]
                           if contains_search(q, *search_fields, activity["title"], activity["owner"]["name"])
                           and (not state or activity_status(activity) == state))
    if section != "register":
        entries.sort(key=lambda item: (item[1]["due"] is None, item[1]["due"] or ""))
    return page(request, "rmp_register.html", section=section, entries=entries, holders=holders,
                q=q, holder=holder, state=state)


def new_page(request, db, holder, form=None, validation=None):
    all_holders = crud.list_partners(db)
    if holder and not any(partner.id == holder for partner in all_holders):
        holder = ""
    products = db.scalars(select(Product).where(Product.mah_partner_id == holder, Product.is_deleted.is_(False))
                          .order_by(Product.product_name)).all() if holder else []
    data = {"reason": "Первичная подготовка", "owner": {"id": request.state.current_user.id}, "markets": ["RU"]}
    selected = []
    if form is not None:
        data.update({key: form.get(key) for key in ("reason", "cutoff", "signed", "due", "applications")})
        data.update(owner={"id": form.get("owner")}, markets=form.getlist("markets"))
        selected = form.getlist("products")
    return page(request, "rmp_new.html", holder=holder, holders=all_holders,
                initial=data, selected=selected, catalog=products, form=form, validation=validation,
                status_code=422 if validation else 200, **choices(db))


@router.get("/new", dependencies=[Depends(require_permission("create"))])
def new_card(request: Request, holder: str = "", db: Session = Depends(get_db)):
    return new_page(request, db, holder)


@router.post("/new", dependencies=[Depends(require_permission("create")), Depends(require_csrf)])
@atomic_write
def create_card(request: Request, form=Depends(posted), db: Session = Depends(get_db)):
    try:
        holder_id = service.text(form, "holder", "Держатель РУ")
        holder = db.get(Partner, holder_id)
        if not holder or holder.is_deleted:
            raise ValueError("Выберите держателя РУ из справочника.")
        card = RMP(inn=service.text(form, "inn", "МНН"), holder_id=holder.id, holder_name=holder.partner_name,
                   details={"versions": [], "plans": [], "activities": []})
        version = service.make_version(db, card, [], form)
    except ValueError as exc:
        return new_page(request, db, form.get("holder"), form, str(exc))
    card.details["versions"].append(version)
    db.add(card)
    db.flush()
    service.event(db, request, card, "create", version=version, new=version)
    db.commit()
    return redirect_with_message(card_url(card, version), message=service.ACTIONS["create"])


def show_card(request, db, card, version_id=None, tab="overview", prep="parts",
              task_id=None, validation=None, submitted=None, failed_action=None):
    versions = card.details["versions"]
    version = service.require_item(versions, version_id) if version_id else versions[-1]
    active = service.active_versions(card)
    tab = tab if tab in {*TABS, "new_version", "plan"} else "overview"
    prep = prep if prep in PREPARATION else "parts"
    task = service.require_item(card.details["plans"], task_id) if task_id else None
    current_pack = version["packs"][-1] if version["phase"] != "draft" else None
    latest = service.latest_by_country(version["filings"])
    filing_countries = [(code, service.COUNTRIES[code]) for code in version["markets"]
                        if code not in latest or (latest[code].get("decision") and
                                                 latest[code]["decision"]["result"] != "accepted")]
    version_defaults = version | {"cutoff": "", "signed": "", "due": "", "reason": ""}
    if task:
        version_defaults.update(reason=task["reason"], due=task["due"], owner=task["owner"])
    return page(
        request, "rmp_card.html", card=card, versions=versions, version=version, active=active, tab=tab, prep=prep,
        task=task, pack=current_pack, draft=version["phase"] == "draft",
        version_choices=[(v["id"], v["number"]) for v in reversed(versions)], version_defaults=version_defaults,
        latest_filings=latest, filing_countries=filing_countries,
        risk_choices=[(risk["id"], risk["name"]) for risk in version["risks"]],
        history=service.history(db, card) if tab == "history" else [],
        history_date=history_date,
        validation=validation, submitted=submitted, failed_action=failed_action,
        status_code=422 if validation else 200, **choices(db, card),
    )


@router.get("/{card_id}", dependencies=[Depends(require_permission("view"))])
def detail(card_id: str, request: Request, version: str | None = None, tab: str = "overview",
           prep: str = "parts", task: str | None = None, db: Session = Depends(get_db)):
    return show_card(request, db, record(db, RMP, card_id), version, tab, prep, task)


def mutate(card_id, action, request, form, db):
    if action not in service.ACTIONS or action == "create":
        raise HTTPException(404, "Действие ПУР не найдено.")
    if action == "approve" and "approve" not in request.state.permission_codes:
        raise HTTPException(403, "Permission required: approve")
    card = record(db, RMP, card_id)
    require_version(card, expected_version(form))
    details = deepcopy(card.details)
    versions = details["versions"]
    version = service.require_item(versions, form.get("version_id"))
    tab, prep = ACTION_TABS.get(action, ("plan", ""))
    task_id = form.get("task")
    try:
        if action == "version":
            source = version
            version = service.make_version(db, card, versions, form, source)
            if task_id:
                task = service.require_item(details["plans"], task_id)
                if task["version_id"] or task["done"]:
                    raise ValueError("У задачи уже есть связанная версия.")
                task["version_id"] = version["id"]
                service.event(db, request, card, "plan_edit", version=version, details=task["reason"], new=task)
            versions.append(version)
            service.event(db, request, card, action, version=version, new=version)
        elif action in {"overview", "parts", "risk", "risk_edit", "material", "files"}:
            service.preparation(db, request, card, version, action, form)
        elif action in {"review", "approve", "revise"}:
            service.agreement(db, request, card, version, action, form)
        elif action in {"filing", "decision"}:
            service.regulatory(db, request, card, version, action, form)
        elif action in {"plan", "plan_edit"}:
            service.plan_change(db, request, card, details, action, form)
        else:
            service.activity_change(db, request, card, details, version, action, form)
    except ValueError as exc:
        db.rollback()
        return show_card(request, db, record(db, RMP, card_id), form.get("version_id"),
                         "new_version" if action == "version" else tab, prep,
                         task_id or (form.get("item") if action == "plan_edit" else None),
                         str(exc), form, action)
    card.details = details
    db.commit()
    path = "/rmp?section=plan" if tab == "plan" else card_url(card, version, tab, prep)
    return redirect_with_message(path, message=service.ACTIONS[action])


@router.post("/{card_id}/approve", dependencies=[Depends(require_permission("approve")), Depends(require_csrf)])
@atomic_write
def approve(card_id: str, request: Request, form=Depends(posted), db: Session = Depends(get_db)):
    return mutate(card_id, "approve", request, form, db)


@router.post("/{card_id}/{action}", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
@atomic_write
def change(card_id: str, action: str, request: Request, form=Depends(posted), db: Session = Depends(get_db)):
    if action == "approve":
        raise HTTPException(404, "Действие ПУР не найдено.")
    return mutate(card_id, action, request, form, db)


@router.get("/{card_id}/files/{file_id}", dependencies=[Depends(require_permission("view"))])
def file(card_id: str, file_id: str, request: Request, db: Session = Depends(get_db)):
    card = record(db, RMP, card_id)
    version = db.get(DocumentVersion, file_id)
    if (not version or version.is_deleted or version.attachment.is_deleted
            or version.attachment.related_object_type != "RMP" or version.attachment.related_object_id != card.id):
        raise HTTPException(404, "Файл ПУР не найден.")
    path = resolve_document_path(version.storage_path)
    if not path or not path.is_file():
        raise HTTPException(404, "Файл ПУР не найден.")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != version.checksum_sha256:
            raise HTTPException(409, "Контрольная сумма файла ПУР не совпадает.")
    log_audit(db, entity_type="DocumentVersion", entity_id=file_id, action="download",
              user_id=request.state.current_user.id, source_module="RMP")
    db.commit()
    return FileResponse(path, filename=version.file_name)
