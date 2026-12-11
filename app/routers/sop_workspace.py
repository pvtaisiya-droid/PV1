from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

from app import crud, schemas
from app.auth import require_any_permission
from app.concurrency import require_version
from app.database import get_db
from app.models import SOP, SOPVersion
from app.routers.placeholders import resolve_document_path
from app.security import require_csrf
from app.ui_helpers import contains_search, redirect_with_message
from app.unit_of_work import atomic_write
from app.workflow_models import SOPApproval, SOPForm, SOPScope
from app.workspace_ui import (
    Field, expected_version, file_link, form_card, inputs, option_lists, partner_ref, posted, record, ref,
    rows, save, save_file, table, view,
)


router = APIRouter()
BASE = "/sops"
MODULE = "СОП и формы"
APPROVED = ("Effective", "Requires Review", "Archived")
OWNERS = (("internal", "Наша компания"), ("customer", "Заказчик"), ("partner", "Партнёр"))
FORM_STATES = (("active", "Действует"), ("archived", "Архив"))
EDIT_PERMISSIONS = ("manage_sop_versions", "manage_reference_data", "edit")
ADD_PERMISSIONS = ("manage_sop_versions", "manage_reference_data", "create")


def can(request, permission):
    return bool(set(permission) & request.state.permission_codes)


def scope_for(db, sop):
    return next(iter(rows(db, SOPScope, SOPScope.sop_id == sop.id)), None)


def scope_fields(db):
    return (ref("ownership", "Принадлежность", OWNERS, True),
            partner_ref("Компания", option_lists(db)["partner_records"]))


def scope_values(values):
    if values["ownership"] != "internal" and not values["partner_id"]:
        raise ValueError("Выберите компанию.")
    return {"ownership": values["ownership"],
            "partner_id": values["partner_id"] if values["ownership"] != "internal" else None}


def approved_versions(db, sop_id):
    return rows(db, SOPVersion, SOPVersion.sop_id == sop_id, SOPVersion.status.in_(APPROVED))


def approval_for(db, version):
    return next(iter(rows(db, SOPApproval, SOPApproval.sop_version_id == version.id)), None)


def active_version(sop, versions):
    effective = [row for row in versions if not row.is_deleted and row.status in APPROVED[:2]
                 and row.effective_date and row.effective_date <= date.today()]
    if sop.status != "Archived":
        return max(effective, key=lambda row: (row.effective_date, row.created_at), default=None)
    return None


def approval_fields(db):
    return [
        ("Реквизиты", (
            Field("sop_code", "Код СОП", required=True, limit=100), Field("title", "Название", required=True),
            Field("owner", "Ответственный за документ", required=True),
        ) + scope_fields(db)),
        ("Версия и файлы", (
            Field("label", "Версия", required=True, limit=50), Field("approval_date", "Дата утверждения", "date", True),
            Field("effective_date", "Дата введения", "date", True), Field("next_review_date", "Следующий пересмотр", "date", True),
            ref("status", "Состояние", (("Effective", "Утверждена"), ("Archived", "Архивная")), True),
            Field("document_id", "Файл утверждённой СОП", "file", True),
            Field("approval_file_id", "Подтверждение утверждения", "file"),
            Field("revision_reason", "Примечание к версии", "textarea", limit=12000),
        )),
    ]


@router.get(f"{BASE}/approved/new", response_class=HTMLResponse, dependencies=[Depends(require_any_permission(*ADD_PERMISSIONS))])
@router.get(f"{BASE}/{{sop_id}}/approved/new", response_class=HTMLResponse,
            dependencies=[Depends(require_any_permission(*EDIT_PERMISSIONS))])
def approval_page(request: Request, sop_id: str | None = None, db=Depends(get_db)):
    sop = record(db, SOP, sop_id) if sop_id else None
    scope = scope_for(db, sop) if sop else None
    path = f"{BASE}/{sop.id}" if sop else BASE
    values = {"ownership": scope.ownership if scope else "internal",
              "partner_id": scope.partner_id if scope else None, "status": "Effective"}
    return view(request, "Утверждённая версия СОП", "sops",
                actions=[("К карточке" if sop else "В реестр", path, False)],
                form=form_card(db, f"{path}/approved/new", approval_fields(db), row=sop, values=values,
                               hidden={"expected_version": sop.row_version} if sop else {}))


@router.post(f"{BASE}/approved/new", dependencies=[Depends(require_any_permission(*ADD_PERMISSIONS)), Depends(require_csrf)])
@router.post(f"{BASE}/{{sop_id}}/approved/new", dependencies=[Depends(require_any_permission(*EDIT_PERMISSIONS)), Depends(require_csrf)])
@atomic_write
def approval_save(request: Request, sop_id: str | None = None, raw=Depends(posted), db=Depends(get_db)):
    sop = record(db, SOP, sop_id) if sop_id else None
    path = f"{BASE}/{sop.id}" if sop else BASE
    fields = [field for _, group in approval_fields(db) for field in group]
    if sop:
        require_version(sop, expected_version(raw))
    try:
        values = inputs(raw, fields)
        ownership = scope_values(values)
        if not values["approval_date"] <= values["effective_date"] <= values["next_review_date"]:
            raise ValueError("Проверьте последовательность дат утверждения, введения и пересмотра.")
        label = values["label"]
        if sop and any(row.version_label == label for row in crud.list_sop_versions(db, sop.id)):
            raise ValueError("Эта версия уже есть в карточке СОП.")
        actor = request.state.current_user.id
        payload = schemas.SOPCreate(
            sop_code=values["sop_code"], title=values["title"], owner=values["owner"], version=label,
            status=values["status"], approval_date=values["approval_date"], effective_date=values["effective_date"],
            next_review_date=values["next_review_date"], revision_reason=values["revision_reason"],
            document_type=sop.document_type if sop else "SOP", process_area=sop.process_area if sop else "Other",
            reviewer=sop.reviewer if sop else None, approver=sop.approver if sop else None,
            description=sop.description if sop else None, training_required=sop.training_required if sop else False,
        )
        publish = sop is None or (values["status"] == "Effective" and values["effective_date"] >= sop.effective_date)
        if sop is None:
            sop = crud.create_sop(db, payload, created_by_user_id=actor)
        elif publish:
            sop = crud.update_sop(db, sop, payload, changed_by_user_id=actor, commit=False)
        if publish:
            version = next(row for row in crud.list_sop_versions(db, sop.id) if row.version_label == label)
        else:
            sop.row_version += 1
            version = save(db, request, SOPVersion(sop_id=sop.id, created_by=actor), {
                "version_label": label, "status": values["status"], "effective_date": values["effective_date"],
                "next_review_date": values["next_review_date"], "revision_reason": values["revision_reason"],
            })
        if publish or not scope_for(db, sop):
            save(db, request, scope_for(db, sop) or SOPScope(sop_id=sop.id), ownership)
        identity = {key: values[key] for key in ("sop_code", "title", "owner")}
        party = dict(scope_fields(db)[-1].choices).get(ownership["partner_id"])
        snapshot = identity | {"company": party or dict(OWNERS)[ownership["ownership"]]}
        approval = save(db, request, SOPApproval(sop_version_id=version.id, snapshot=snapshot),
                        {key: values[key] for key in ("approval_date", "document_id", "approval_file_id") if key in values}, fields, MODULE)
        doc = crud.get_attachment(db, approval.document_id)
        version.file_path = doc.storage_path
        if publish:
            sop.file_path = doc.storage_path
        db.commit()
    except ValueError as exc:
        return redirect_with_message(f"{path}/approved/new", validation=str(exc))
    return redirect_with_message(f"{BASE}/{sop.id}/versions/{version.id}", message="Версия СОП сохранена.")


def version_url(sop_id, version):
    return f"{BASE}/{sop_id}/versions/{version.id}"


def version_file(db, sop, version, approval):
    if approval and approval.document_id:
        return file_link(db, approval.document_id)
    if version.file_path and resolve_document_path(version.file_path):
        return ("Скачать СОП", f"{version_url(sop.id, version)}/file")
    if version.file_url and version.file_url.startswith(("https://", "http://")):
        return ("Открыть документ", version.file_url)
    return None


def workspace_tabs(sop, selected):
    return [(title, f"{BASE}/{sop.id}{suffix}", section == selected) for section, title, suffix in (
        ("card", "Карточка СОП", ""), ("versions", "Все утверждённые версии", "/versions"),
        ("forms", "Формы", "/forms"),
    )]


@router.get(f"{BASE}/{{sop_id}}/versions", response_class=HTMLResponse)
def versions_page(request: Request, sop_id: str, db=Depends(get_db)):
    sop = record(db, SOP, sop_id)
    versions = approved_versions(db, sop_id)
    current = active_version(sop, versions)
    entries = []
    for version in versions:
        approval = approval_for(db, version)
        state = "Действует" if current is version else "Вступит в действие" if (
            version.status != "Archived" and version.effective_date and version.effective_date > date.today()
        ) else "Архивная"
        entries.append(((version.version_label, version_url(sop_id, version)),
                        str((approval.approval_date if approval else sop.approval_date if current is version else None) or "—"),
                        str(version.effective_date or "—"), state, version_file(db, sop, version, approval),
                        ("Формы", f"{BASE}/{sop_id}/forms?sop_version_id={version.id}")))
    actions = [("В реестр", BASE, False)]
    if can(request, EDIT_PERMISSIONS):
        actions.append(("Добавить утверждённую версию", f"{BASE}/{sop_id}/approved/new", True))
    return view(request, "Все утверждённые версии", "sops", subtitle=f"{sop.sop_code} · {sop.title}",
                tabs=workspace_tabs(sop, "versions"), actions=actions,
                tables=[table("История утверждённых версий", ("Версия", "Утверждена", "Введена в действие",
                                                             "Состояние", "Файл", "Формы"), entries)])


@router.get(f"{BASE}/{{sop_id}}/versions/{{version_id}}", response_class=HTMLResponse)
def version_page(request: Request, sop_id: str, version_id: str, db=Depends(get_db)):
    sop = record(db, SOP, sop_id)
    version = find_version(db, sop_id, version_id)
    approval = approval_for(db, version)
    groups = [("Реквизиты версии", (
        Field("sop_code", "Код СОП"), Field("title", "Название"), Field("company", "Компания"), Field("owner", "Ответственный"),
        Field("version_label", "Версия"), Field("approval_date", "Дата утверждения", "date"),
        Field("effective_date", "Введена в действие", "date"), Field("next_review_date", "Следующий пересмотр", "date"),
        Field("revision_reason", "Примечание к версии", "textarea"),
    ))]
    return view(request, "Утверждённая версия", "sops", subtitle=f"{sop.sop_code} · {sop.title}",
                tabs=workspace_tabs(sop, "versions"),
                actions=[("Все версии", f"{BASE}/{sop.id}/versions", False),
                         ("Формы этой версии", f"{BASE}/{sop.id}/forms?sop_version_id={version.id}", False)],
                form=form_card(db, "", groups, row=version, readonly=True, values={
                    **(approval.snapshot if approval else {"sop_code": sop.sop_code, "title": sop.title, "owner": sop.owner}),
                    "approval_date": approval.approval_date if approval else sop.approval_date if sop.version == version.version_label else None,
                }),
                tables=[table("Документы", ("Утверждённая версия", "Подтверждение утверждения"),
                              [(version_file(db, sop, version, approval), file_link(db, approval.approval_file_id) if approval else None)])])


@router.get(f"{BASE}/{{sop_id}}/scope", response_class=HTMLResponse,
            dependencies=[Depends(require_any_permission(*EDIT_PERMISSIONS))])
def scope_page(request: Request, sop_id: str, db=Depends(get_db)):
    sop = record(db, SOP, sop_id)
    path = f"{BASE}/{sop.id}"
    return view(request, "Принадлежность СОП", "sops", subtitle=f"{sop.sop_code} · {sop.title}",
                actions=[("К карточке", path, False)], tabs=workspace_tabs(sop, "card"),
                form=form_card(db, f"{path}/scope", [("Компания", scope_fields(db))], row=scope_for(db, sop),
                               hidden={"expected_version": sop.row_version}))


@router.post(f"{BASE}/{{sop_id}}/scope",
             dependencies=[Depends(require_any_permission(*EDIT_PERMISSIONS)), Depends(require_csrf)])
@atomic_write
def scope_save(request: Request, sop_id: str, raw=Depends(posted), db=Depends(get_db)):
    sop = record(db, SOP, sop_id)
    require_version(sop, expected_version(raw))
    path = f"{BASE}/{sop.id}"
    try:
        ownership = scope_values(inputs(raw, scope_fields(db)))
        sop.row_version += 1
        save(db, request, scope_for(db, sop) or SOPScope(sop_id=sop.id), ownership)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(f"{path}/scope", validation=str(exc))
    return redirect_with_message(path, message="Принадлежность СОП сохранена.")


def find_version(db, sop_id, version_id):
    version = record(db, SOPVersion, version_id)
    if version.sop_id != sop_id or version.status not in APPROVED:
        raise HTTPException(404, "Версия не найдена.")
    return version


@router.get(f"{BASE}/{{sop_id}}/versions/{{version_id}}/file")
def download_version(sop_id: str, version_id: str, db=Depends(get_db)):
    record(db, SOP, sop_id)
    version = find_version(db, sop_id, version_id)
    path = resolve_document_path(version.file_path)
    if not path or not path.is_file():
        raise HTTPException(404, "Файл версии не найден.")
    return FileResponse(path, filename=path.name)


def form_fields(db, sop):
    return (ref("sop_version_id", "Утверждённая версия СОП",
                [(row.id, row.version_label) for row in approved_versions(db, sop.id)], True),
            Field("code", "Код формы", required=True, limit=100), Field("label", "Версия формы", required=True, limit=50),
            Field("title", "Название формы", required=True), Field("effective_date", "Введена в действие", "date"),
            ref("state", "Состояние", FORM_STATES, True), Field("document_id", "Шаблон формы", "file"))


@router.get(f"{BASE}/{{sop_id}}/forms", response_class=HTMLResponse)
def form_list(request: Request, sop_id: str, sop_version_id: str = "", search: str = "", db=Depends(get_db)):
    sop = record(db, SOP, sop_id)
    versions = approved_versions(db, sop.id)
    selection = f"?sop_version_id={sop_version_id}" if sop_version_id else ""
    version_ids = {row.id: row.version_label for row in versions if not sop_version_id or sop_version_id == row.id}
    entries = [
        ((f"{row.code} · {row.title}", f"{BASE}/{sop.id}/forms/{row.id}"), row.label,
         version_ids[row.sop_version_id], dict(FORM_STATES)[row.state], file_link(db, row.document_id))
        for row in rows(db, SOPForm, SOPForm.sop_version_id.in_(version_ids))
        if contains_search(search, row.code, row.title)]
    actions = [("Добавить форму", f"{BASE}/{sop.id}/forms/new{selection}", True)] if versions and can(request, EDIT_PERMISSIONS) else []
    return view(request, "Формы к СОП", "sops", subtitle=f"{sop.sop_code} · {sop.title}",
                tabs=workspace_tabs(sop, "forms"), actions=actions,
                filters=(ref("sop_version_id", "Версия СОП", [(row.id, row.version_label) for row in versions]),
                         Field("search", "Код или название формы", "search")),
                filter_values={"sop_version_id": sop_version_id, "search": search},
                tables=[table("Формы", ("Код / название", "Версия формы", "Версия СОП", "Состояние", "Файл"), entries)])


@router.get(f"{BASE}/{{sop_id}}/forms/{{form_id}}", response_class=HTMLResponse)
def form_page(request: Request, sop_id: str, form_id: str, sop_version_id: str = "", db=Depends(get_db)):
    sop = record(db, SOP, sop_id)
    row = None if form_id == "new" else record(db, SOPForm, form_id)
    if row:
        find_version(db, sop.id, row.sop_version_id)
    editable = can(request, EDIT_PERMISSIONS)
    if not row and not editable:
        raise HTTPException(403, "Нет права на добавление.")
    current = active_version(sop, approved_versions(db, sop.id))
    return view(request, "Форма к СОП", "sops", subtitle=f"{sop.sop_code} · {sop.title}", tabs=workspace_tabs(sop, "forms"),
                actions=[("К списку форм", f"{BASE}/{sop.id}/forms", False)],
                form=form_card(db, f"{BASE}/{sop.id}/forms/{form_id}", [("Реквизиты формы", form_fields(db, sop))],
                               row=row, readonly=not editable,
                               values=None if row else {"state": "active", "sop_version_id": sop_version_id or (current.id if current else "")},
                               hidden={"expected_version": row.version} if row else {}))


@router.post(f"{BASE}/{{sop_id}}/forms/{{form_id}}", dependencies=[Depends(require_any_permission(*EDIT_PERMISSIONS)), Depends(require_csrf)])
@atomic_write
def form_save(request: Request, sop_id: str, form_id: str, raw=Depends(posted), db=Depends(get_db)):
    sop = record(db, SOP, sop_id)
    row = SOPForm() if form_id == "new" else record(db, SOPForm, form_id)
    if row.id:
        find_version(db, sop.id, row.sop_version_id)
        require_version(row, expected_version(raw))
    path = f"{BASE}/{sop.id}/forms"
    fields = form_fields(db, sop)
    try:
        values = inputs(raw, fields)
        if row.id and values["sop_version_id"] != row.sop_version_id:
            raise ValueError("Для другой версии СОП добавьте отдельную форму.")
        save(db, request, row, values, fields, MODULE)
        db.commit()
    except ValueError as exc:
        return redirect_with_message(f"{path}/{form_id}", validation=str(exc))
    return redirect_with_message(f"{path}/{row.id}", message="Форма сохранена.")
