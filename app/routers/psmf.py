from app.concurrency import snapshot_token, require_snapshot, PSMF_INPUTS
from app import models
from app.concurrency import protect_record
from app.unit_of_work import atomic_write
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlalchemy.orm import Session

from app import crud
from app import psmf as psmf_service
from app import psmf_docx_import, psmf_sources, psmf_text
from app.auth import require_any_permission, require_permission
from app.concurrency import require_version
from sqlalchemy.orm.exc import StaleDataError
from app.database import get_db
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import in_date_range, redirect_with_message, unique_values


router = APIRouter()


def require_text_versions(record, text_version, expected_version, expected_content_version):
    require_version(record, expected_version)
    if text_version is None:
        raise StaleDataError("Text version no longer exists. Reload before saving.")
    require_version(text_version, expected_content_version)


def draft_save_response(request, path, *, message=None, record=None, version=None,
                        expected_version=None, expected_content_version=None, error=None, status_code=422):
    if request.headers.get("accept") != "application/json":
        if status_code == 422 and error:
            return redirect_with_message(path, validation=error)
        return redirect_with_message(path, message=message, error=error)
    if error:
        return JSONResponse({"detail": error}, status_code=status_code)
    if record.version != expected_version + 1 or version.row_version != expected_content_version + 1:
        raise StaleDataError("Draft changed again after saving.")
    return JSONResponse({
        "message": message,
        "expected_version": record.version,
        "expected_content_version": version.row_version,
        "content": psmf_text.source_text(version.content),
        "formatted": psmf_text.is_formatted(version.content),
        "change_summary": version.change_summary or "",
        "rendered": str(psmf_text.render_html(version.content)),
    })


def current_user_id(request: Request) -> str | None:
    user = getattr(request.state, "current_user", None)
    return user.id if user else None


def current_actor_name(request: Request) -> str:
    return psmf_service.actor_name(getattr(request.state, "current_user", None))


SECTION_LABELS = {
    "0": "Сокращения",
    "ВВЕДЕНИЕ": "Введение",
    "1": "Уполномоченное лицо",
    "2": "Организационная структура",
    "3": "Делегируемая деятельность",
    "4": "Источники данных",
    "5": "Системы и базы данных",
    "6": "Процессы фармаконадзора",
    "7": "Функционирование системы",
    "8": "Система качества",
    "9": "Приложения",
}
SUBSECTION_LABELS = {
    "В.1": "Структура",
    "В.2": "Конфиденциальность",
    "В.3": "Управление",
    "1.1": "Обязанности",
    "1.2": "Квалификация",
    "1.3": "Контакты",
    "1.4": "Назначение",
    "1.5": "Заместители",
    "1.6": "Ответственность",
    "2.1": "Оборудование и средства",
    "3.1": "Со стороны компании",
    "3.2": "Со стороны партнёра",
    "6.1": "Польза — риск",
    "6.2": "Управление рисками",
    "6.3": "ИСНР",
    "6.4": "ПООБ",
    "6.5": "Информирование",
    "6.6": "Изменения информации",
    "8.1": "Общие принципы",
    "8.2": "Документы и записи",
    "8.3": "Процедуры",
    "8.4": "Обучение",
    "8.5": "Аудиты",
    "Приложение А": "Сведения об УЛФ",
    "Приложение А-3": "Ответственные лица партнёра",
    "Приложение Б": "Организационная структура",
    "Приложение Б-2": "Место осуществления деятельности",
    "Приложение Б-3": "Договоры и соглашения",
    "Приложение В-1": "Взаимодействие при получении сообщений",
    "Приложение В-2": "Исследования, регистры и программы",
    "Приложение Д-2": "Перечень процедурных документов",
    "Приложение Е-2": "Результаты оценки",
    "Приложение Е-3": "План по качеству",
    "Приложение Ж-2": "Проведённые аудиты",
    "Приложение Ж-3": "Замечания по аудитам",
    "Приложение Ж-4": "Обучение сотрудников",
    "Приложение З-1": "Перечень препаратов",
    "Приложение З-2": "Мониторинг безопасности",
    "Приложение З-3": "Информация по безопасности",
    "Приложение З-4": "ПООБ",
    "Приложение З-5": "ИСНР",
    "Приложение З-6": "Сигналы",
    "Приложение И-1": "Изменения содержания МФСФ",
    "Приложение И-2": "Изменения приложений",
    "Приложение Л": "Держатели РУ",
}
WORKSPACE_TABS = {"chapters", "annexes"}
PANES = {"common", "partner"}


def psmf_url(tab, component_id=None, partner_id=None, pane=None, version_id=None):
    query = {"tab": tab}
    for key, value in (
        ("component_id", component_id),
        ("partner_id", partner_id),
        ("pane", pane if pane in PANES else None),
        ("version_id", version_id),
    ):
        if value:
            query[key] = value
    return "/psmf?" + urlencode(query)


def component_return_path(request, component_id):
    return psmf_url(
        "chapters", component_id,
        request.query_params.get("partner_id"), request.query_params.get("pane"),
    )


def block_editor_path(block_id, partner_id=None, pane=None):
    query = {}
    if partner_id:
        query["partner_id"] = partner_id
    if pane in PANES:
        query["pane"] = pane
    suffix = "?" + urlencode(query) if query else ""
    return f"/psmf/blocks/{block_id}/edit{suffix}"


def block_return_path(request, block):
    pane = request.query_params.get("pane")
    partner_id = request.query_params.get("partner_id")
    if request.query_params.get("workspace") == "1" and block.block_type == psmf_service.PSMF_PARTNER_TEXT_BLOCK:
        return psmf_url("chapters", block.component_id, block.partner_id, pane)
    return block_editor_path(block.id, partner_id, pane)


def is_individual_block(block):
    return bool(block.partner_id or block.scope == "PARTNER_SPECIFIC" or psmf_service.is_partner_specific_block(block))


def workspace_blocks(component, partner):
    common, individual = [], []
    for block in component.blocks:
        if block.is_deleted or (block.partner_id and (not partner or block.partner_id != partner.id)):
            continue
        if is_individual_block(block):
            if partner:
                individual.append(block)
        else:
            common.append(block)
    return common, individual


def annex_documents(db, component, common_blocks, partner_blocks, partner):
    codes = {component.code, component.original_code}
    for block in [*common_blocks, *partner_blocks]:
        codes.update((block.original_code, psmf_service.psmf_annex_code_for_block(block)))
    block_ids = {block.id for block in [*common_blocks, *partner_blocks]}
    documents = (
        db.query(models.Attachment)
        .outerjoin(models.Attachment.psmf_links)
        .filter(
            models.Attachment.is_deleted.is_(False),
            (models.Attachment.psmf_annex_code.in_(codes - {None, ""}))
            | (models.PSMFDocumentLink.annex_code.in_(codes - {None, ""})
               & models.PSMFDocumentLink.is_deleted.is_(False))
            | ((models.Attachment.related_object_type == "PSMFBlock")
               & models.Attachment.related_object_id.in_(block_ids)),
        )
        .order_by(models.Attachment.inclusion_order, models.Attachment.document_title, models.Attachment.id)
        .all()
    )
    common, individual = [], []
    for document in documents:
        if (component.code == psmf_sources.CONTACT_ANNEX
                and document.related_object_type in psmf_sources.CONTACT_DOCUMENT_TYPES):
            continue
        if document.scope == "PARTNER_SPECIFIC" or document.partner_id:
            if partner and document.partner_id == partner.id:
                individual.append(document)
        else:
            common.append(document)
    if component.code == psmf_sources.CONTACT_ANNEX and partner:
        individual.extend(psmf_sources.annex_contact_documents(db, partner.id))
    return common, individual


@router.post("/psmf/import-docx", dependencies=[Depends(require_permission("edit")), Depends(require_csrf)])
def preview_psmf_docx(document: UploadFile = File(...)):
    if Path(document.filename or "").suffix.lower() != ".docx":
        raise HTTPException(422, "Выберите документ Word в формате DOCX.")
    try:
        imported = psmf_docx_import.import_docx(document.file)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"content": imported.source, "notices": imported.notices}


@router.get("/psmf", response_class=HTMLResponse)
def psmf_page(
    request: Request,
    tab: str = "chapters",
    warning_level: str | None = None,
    component_id: str | None = None,
    annex_code: str | None = None,
    root_component_id: str | None = None,
    component_filter: str | None = None,
    block_id: str | None = None,
    version_id: str | None = None,
    partner_id: str | None = None,
    pane: str | None = None,
    preview: bool = False,
    audit_action: str | None = None,
    audit_date_from: date | None = None,
    audit_date_to: date | None = None,
    db: Session = Depends(get_db),
):
    if tab == "audit":
        require_permission("audit_view")(request)
    if tab == "partner_annexes":
        tab = "annexes"
    elif tab in {"components", "blocks", "structure"}:
        tab = "chapters"

    partners = crud.list_partners(db)
    selected_partner = next((partner for partner in partners if partner.id == partner_id), None)
    settings = psmf_service.get_psmf_settings(db)
    context = {
        "component_current_version": psmf_service.current_version,
        "block_current_version": psmf_service.current_block_version,
        "psmf_url": psmf_url,
        "block_editor_path": block_editor_path,
        "active_page": "psmf",
        "partners": partners,
        "selected_partner": selected_partner,
        "tab": tab,
        "settings": settings,
        "status_labels": psmf_service.PSMF_STATUS_LABELS,
        "block_type_labels": psmf_service.PSMF_BLOCK_TYPE_LABELS,
        "partner_text_block_type": psmf_service.PSMF_PARTNER_TEXT_BLOCK,
        "warning_labels": psmf_service.PSMF_WARNING_LABELS,
        "action_labels": psmf_service.PSMF_ACTION_LABELS,
        "message": request.query_params.get("message"),
        "error": request.query_params.get("error"),
        "validation": request.query_params.get("validation"),
    }
    if tab in WORKSPACE_TABS:
        all_components = psmf_service.list_psmf_components(db)
        components = {component.id: component for component in all_components}
        children = {}
        for row in psmf_service.psmf_structure_rows(all_components):
            component = row["component"]
            children.setdefault(component.parent_component_id, []).append(component)
        roots = children.get(None, [])
        annex = next((root for root in roots if root.code == "9"), None)
        groups = children.get(annex.id, []) if annex else []
        selection = components.get(component_id or component_filter or root_component_id)
        if not selection and tab == "annexes" and annex_code:
            selection = next((item for item in all_components
                              if item.code == annex_code and item.component_type == "ANNEX"), None)
        if not selection and block_id:
            block = psmf_service.get_psmf_block(db, block_id)
            selection = components.get(block.component_id) if block else None
        if not selection:
            if tab == "annexes" and annex:
                group = next(iter(groups), annex)
                selection = next(iter(children.get(group.id, [])), group)
            else:
                section = next((root for root in roots if root.code == "1"), next(iter(roots), None))
                if section:
                    selection = next(iter(children.get(section.id, [])), section)

        context.update(
            section_labels=SECTION_LABELS,
            subsection_labels=SUBSECTION_LABELS,
            section_choices=[
                (root, next(iter(children.get(root.id, [])), root)) for root in roots
            ],
            annex_groups=groups,
            selected_component=selection,
            pane=pane if pane in PANES else None,
        )
        if selection:
            path = [selection]
            while path[-1].parent_component_id in components:
                path.append(components[path[-1].parent_component_id])
            path.reverse()
            root = path[0]
            is_annex = root == annex
            group = path[1] if is_annex and len(path) > 1 else root
            navigation_depth = path.index(group) + 1
            base_node = path[navigation_depth] if len(path) > navigation_depth else group
            common_blocks, partner_blocks = workspace_blocks(selection, selected_partner)
            common_documents, partner_documents = (
                annex_documents(db, selection, common_blocks, partner_blocks, selected_partner)
                if is_annex else ([], [])
            )
            partner_text = next(
                (block for block in partner_blocks if block.block_type == psmf_service.PSMF_PARTNER_TEXT_BLOCK),
                None,
            )
            block_sources = {
                block.id: psmf_service.source_data_for_block(
                    db, block, selected_partner if block in partner_blocks else None,
                )
                for block in [*common_blocks, *partner_blocks] if block.block_type == "AUTO_TABLE_BLOCK"
            }
            current = psmf_service.current_version(selection)
            selected_version = next(
                (version for version in selection.versions if version.id == version_id and not version.is_deleted),
                current,
            )
            context.update(
                tab="annexes" if is_annex else "chapters",
                root=root,
                group=group,
                group_choices=[
                    (item, next(iter(children.get(item.id, [])), item)) for item in groups
                ],
                base_node=base_node,
                subsections=[] if is_annex and group == root else children.get(group.id, []),
                nested_levels=[
                    (parent, children[parent.id], path[index + 1] if len(path) > index + 1 else parent)
                    for index, parent in enumerate(path) if index >= navigation_depth and children.get(parent.id)
                ],
                common_blocks=common_blocks,
                partner_blocks=[block for block in partner_blocks if block != partner_text],
                common_documents=common_documents,
                partner_documents=partner_documents,
                linked_source=psmf_sources.linked_annex_source(
                    db, selection.code, selected_partner.id if selected_partner else None,
                ),
                block_sources=block_sources,
                partner_text=partner_text,
                can_have_partner_text=psmf_service.is_main_text_component(selection),
                selected_version=selected_version,
                current_component_version=current,
                selected_version_is_archive=bool(selected_version and selected_version != current),
            )
    elif tab == "overview":
        warnings = psmf_service.collect_psmf_warnings(db, partner_id=partner_id)
        context["warnings"] = [warning for warning in warnings if not warning_level or warning["level"] == warning_level]
    elif tab == "partner":
        builds = psmf_service.list_partner_builds(db, partner_id=partner_id) if selected_partner else []
        context.update(
            expected_snapshot=snapshot_token(db, PSMF_INPUTS),
            partner_preview=psmf_service.build_partner_psmf(db, partner_id) if selected_partner else None,
            partner_builds=builds,
            build_card_documents=[
                document for document in crud.list_attachments(db)
                if document.related_object_type == "PSMFBuild" and document.related_object_id == builds[0].id
            ] if builds else [],
            show_preview=preview,
        )
    elif tab == "approval":
        context.update(all_components=psmf_service.list_psmf_components(db), all_blocks=psmf_service.list_psmf_blocks(db),
                       partner_builds=psmf_service.list_partner_builds(db, partner_id=partner_id))
    elif tab == "inspection":
        context["inspection_package"] = psmf_service.inspection_package(db, partner_id=partner_id)
    elif tab == "audit":
        entries = psmf_service.list_psmf_audit_entries(db)
        context.update(
            audit_entries=[
                entry for entry in entries
                if (not audit_action or entry.action == audit_action)
                and in_date_range(entry.changed_at or entry.timestamp, audit_date_from, audit_date_to)
            ],
            audit_action_options=unique_values([entry.action for entry in entries]),
            audit_filters={
                "audit_action": audit_action or "",
                "audit_date_from": audit_date_from or "",
                "audit_date_to": audit_date_to or "",
            },
        )
    return templates.TemplateResponse(request, "psmf.html", context)


@router.post(
    "/psmf/components/{component_id}/partner-text",
    dependencies=[Depends(require_permission("edit"))],
)
def create_psmf_partner_text_block(
    component_id: str,
    request: Request,
    partner_id: str = Form(...),
    db: Session = Depends(get_db),
):
    in_workspace = request.query_params.get("workspace") == "1"
    workspace_path = psmf_url("chapters", component_id, partner_id if in_workspace else None,
                              request.query_params.get("pane"))
    try:
        block = psmf_service.create_partner_text_block(
            db,
            component_id=component_id,
            partner_id=partner_id,
            created_by=current_actor_name(request),
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(
            workspace_path, error=str(exc),
        )
    if in_workspace:
        return redirect_with_message(workspace_path)
    return redirect_with_message(block_editor_path(block.id))


@router.post(
    "/psmf/components/{component_id}/save",
    dependencies=[Depends(require_permission("edit"))],
)
def save_psmf_component(
    component_id: str,
    request: Request,
    content: str = Form(...),
    formatted: bool = Form(False),
    change_summary: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    component = psmf_service.get_psmf_component(db, component_id)
    if not component:
        return draft_save_response(request, "/psmf?tab=chapters", error="Глава МФСФ не найдена.", status_code=404)
    return_path = component_return_path(request, component_id)
    version = psmf_service.current_version(component)
    require_text_versions(component, version, expected_version, expected_content_version)
    if not content.strip():
        return draft_save_response(request, return_path, error="Текст компонента не должен быть пустым.")
    try:
        psmf_service.save_component_draft(
            db,
            component,
            content=psmf_text.store_text(content, formatted=formatted),
            change_summary=change_summary,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return draft_save_response(request, return_path, error=str(exc), status_code=409)
    return draft_save_response(
        request, return_path, message="Компонент МФСФ сохранен.", record=component, version=version,
        expected_version=expected_version, expected_content_version=expected_content_version,
    )


@router.post(
    "/psmf/components/{component_id}/submit",
    dependencies=[Depends(require_permission("edit"))],
)
def submit_psmf_component(
    component_id: str,
    request: Request,
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    component = psmf_service.get_psmf_component(db, component_id)
    if not component:
        return redirect_with_message("/psmf?tab=chapters", error="Глава МФСФ не найдена.")
    require_text_versions(component, psmf_service.current_version(component),
                          expected_version, expected_content_version)
    try:
        psmf_service.submit_component_for_review(
            db,
            component,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(
            component_return_path(request, component_id),
            error=str(exc),
        )
    return redirect_with_message(
        component_return_path(request, component_id),
        message="Компонент отправлен на проверку.",
    )


@router.post(
    "/psmf/components/{component_id}/approve",
    dependencies=[Depends(require_any_permission("approve", "edit"))],
)
def approve_psmf_component(
    component_id: str,
    request: Request,
    approval_comment: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    component = psmf_service.get_psmf_component(db, component_id)
    if not component:
        return redirect_with_message("/psmf?tab=chapters", error="Глава МФСФ не найдена.")
    require_text_versions(component, psmf_service.current_version(component),
                          expected_version, expected_content_version)
    try:
        psmf_service.approve_component(
            db,
            component,
            approved_by=current_actor_name(request),
            approval_comment=approval_comment,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(
            component_return_path(request, component_id),
            error=str(exc),
        )
    return redirect_with_message(
        component_return_path(request, component_id),
        message="Компонент утвержден.",
    )


@router.post(
    "/psmf/components/{component_id}/return-revision",
    dependencies=[Depends(require_any_permission("approve", "edit"))],
)
def return_psmf_component_for_revision(
    component_id: str,
    request: Request,
    return_comment: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    component = psmf_service.get_psmf_component(db, component_id)
    if not component:
        return redirect_with_message("/psmf?tab=approval", error="Глава МФСФ не найдена.")
    require_text_versions(component, psmf_service.current_version(component),
                          expected_version, expected_content_version)
    try:
        psmf_service.return_component_for_revision(
            db,
            component,
            returned_by=current_actor_name(request),
            return_comment=return_comment,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message("/psmf?tab=approval", error=str(exc))
    return redirect_with_message("/psmf?tab=approval", message="Глава возвращена на доработку.")


@router.post(
    "/psmf/components/{component_id}/new-version",
    dependencies=[Depends(require_any_permission("create", "edit"))],
)
def create_psmf_component_version(
    component_id: str,
    request: Request,
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    component = psmf_service.get_psmf_component(db, component_id)
    if not component:
        return redirect_with_message("/psmf?tab=chapters", error="Глава МФСФ не найдена.")
    require_text_versions(component, psmf_service.current_version(component),
                          expected_version, expected_content_version)
    try:
        psmf_service.create_new_component_version(
            db,
            component,
            created_by=current_actor_name(request),
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(
            component_return_path(request, component_id),
            error=str(exc),
        )
    return redirect_with_message(
        component_return_path(request, component_id),
        message="Создана новая версия компонента.",
    )


@router.post(
    "/psmf/blocks/{block_id}/save",
    dependencies=[Depends(require_permission("edit"))],
)
def save_psmf_block(
    block_id: str,
    request: Request,
    content: str = Form(...),
    formatted: bool = Form(False),
    change_summary: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    block = psmf_service.get_psmf_block(db, block_id)
    if not block:
        return draft_save_response(request, "/psmf?tab=chapters", error="Блок МФСФ не найден.", status_code=404)
    return_path = block_return_path(request, block)
    version = psmf_service.current_block_version(block)
    require_text_versions(block, version, expected_version, expected_content_version)
    if not content.strip():
        return draft_save_response(request, return_path, error="Текст блока не должен быть пустым.")
    try:
        psmf_service.save_block_draft(
            db,
            block,
            content=psmf_text.store_text(content, formatted=formatted),
            change_summary=change_summary,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return draft_save_response(request, return_path, error=str(exc), status_code=409)
    return draft_save_response(
        request, return_path, message="Блок МФСФ сохранен.", record=block, version=version,
        expected_version=expected_version, expected_content_version=expected_content_version,
    )


@router.post(
    "/psmf/blocks/{block_id}/submit",
    dependencies=[Depends(require_permission("edit"))],
)
def submit_psmf_block(
    block_id: str,
    request: Request,
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    block = psmf_service.get_psmf_block(db, block_id)
    if not block:
        return redirect_with_message("/psmf?tab=chapters", error="Блок МФСФ не найден.")
    require_text_versions(block, psmf_service.current_block_version(block),
                          expected_version, expected_content_version)
    try:
        psmf_service.submit_block_for_review(db, block, user_id=current_user_id(request))
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(block_return_path(request, block), error=str(exc))
    return redirect_with_message(
        block_return_path(request, block),
        message="Блок отправлен на проверку.",
    )


@router.post(
    "/psmf/blocks/{block_id}/approve",
    dependencies=[Depends(require_any_permission("approve", "edit"))],
)
def approve_psmf_block(
    block_id: str,
    request: Request,
    approval_comment: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    block = psmf_service.get_psmf_block(db, block_id)
    if not block:
        return redirect_with_message("/psmf?tab=chapters", error="Блок МФСФ не найден.")
    require_text_versions(block, psmf_service.current_block_version(block),
                          expected_version, expected_content_version)
    try:
        psmf_service.approve_block(
            db,
            block,
            approved_by=current_actor_name(request),
            approval_comment=approval_comment,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(block_return_path(request, block), error=str(exc))
    return redirect_with_message(
        block_return_path(request, block),
        message="Блок утвержден.",
    )


@router.post(
    "/psmf/blocks/{block_id}/return-revision",
    dependencies=[Depends(require_any_permission("approve", "edit"))],
)
def return_psmf_block_for_revision(
    block_id: str,
    request: Request,
    return_comment: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    block = psmf_service.get_psmf_block(db, block_id)
    if not block:
        return redirect_with_message("/psmf?tab=approval", error="Блок МФСФ не найден.")
    require_text_versions(block, psmf_service.current_block_version(block),
                          expected_version, expected_content_version)
    try:
        psmf_service.return_block_for_revision(
            db,
            block,
            returned_by=current_actor_name(request),
            return_comment=return_comment,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message("/psmf?tab=approval", error=str(exc))
    return redirect_with_message("/psmf?tab=approval", message="Блок возвращен на доработку.")


@router.post(
    "/psmf/blocks/{block_id}/new-version",
    dependencies=[Depends(require_any_permission("create", "edit"))],
)
def create_psmf_block_version(
    block_id: str,
    request: Request,
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    block = psmf_service.get_psmf_block(db, block_id)
    if not block:
        return redirect_with_message("/psmf?tab=chapters", error="Блок МФСФ не найден.")
    require_text_versions(block, psmf_service.current_block_version(block),
                          expected_version, expected_content_version)
    try:
        psmf_service.create_new_block_version(
            db,
            block,
            created_by=current_actor_name(request),
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(block_return_path(request, block), error=str(exc))
    return redirect_with_message(
        block_return_path(request, block),
        message="Создана новая версия блока.",
    )


@router.post(
    "/psmf/blocks/{block_id}/partner-review",
    dependencies=[Depends(require_permission("edit"))],
)
def review_psmf_partner_block(
    block_id: str,
    request: Request,
    partner_review_comment: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    expected_content_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    block = psmf_service.get_psmf_block(db, block_id)
    if not block:
        return redirect_with_message("/psmf?tab=chapters", error="Блок МФСФ не найден.")
    require_text_versions(block, psmf_service.current_block_version(block),
                          expected_version, expected_content_version)
    try:
        psmf_service.partner_review_block(
            db,
            block,
            reviewed_by=current_actor_name(request),
            comment=partner_review_comment,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(block_return_path(request, block), error=str(exc))
    return redirect_with_message(
        block_return_path(request, block),
        message="Партнерский блок согласован.",
    )


@router.get("/psmf/blocks/{block_id}/edit", response_class=HTMLResponse)
def edit_psmf_block_page(
    block_id: str,
    request: Request,
    block_version_id: str | None = None,
    partner_id: str | None = None,
    pane: str | None = None,
    db: Session = Depends(get_db),
):
    block = psmf_service.get_psmf_block(db, block_id)
    if not block:
        return redirect_with_message("/psmf?tab=chapters", error="Блок МФСФ не найден.")
    current_block_version = psmf_service.current_block_version(block)
    block_version = current_block_version
    if block_version_id:
        block_version = next(
            (
                version
                for version in block.versions
                if version.id == block_version_id
            ),
            current_block_version,
        )
    block_version_is_archive = bool(
        block_version and current_block_version and block_version.id != current_block_version.id
    )
    is_partner_text = block.block_type == psmf_service.PSMF_PARTNER_TEXT_BLOCK
    is_partner_block = is_individual_block(block)
    partner = crud.get_partner(db, block.partner_id or partner_id) if block.partner_id or partner_id else None
    context_partner_id = partner.id if partner else None
    block_attachments = [] if is_partner_text else [
        attachment
        for attachment in crud.list_attachments(db)
        if attachment.related_object_type == "PSMFBlock"
        and attachment.related_object_id == block.id
        and (not context_partner_id or attachment.partner_id == (context_partner_id if is_partner_block else None))
    ]
    return_tab = "chapters"
    parent = block.component.parent if block.component else None
    while parent:
        if parent.code == "9":
            return_tab = "annexes"
            break
        parent = parent.parent
    return templates.TemplateResponse(
        request,
        "psmf_block_edit.html",
        {
            "block_current_version": psmf_service.current_block_version,
            "request": request,
            "expected_snapshot": snapshot_token(db, PSMF_INPUTS),
            "active_page": "psmf",
            "block": block,
            "block_version": block_version,
            "current_block_version": current_block_version,
            "block_version_is_archive": block_version_is_archive,
            "block_attachments": block_attachments,
            "block_is_partner_specific": is_partner_block,
            "context_partner": partner,
            "editor_url": block_editor_path(block.id, context_partner_id if partner_id else None, pane),
            "return_url": psmf_url(return_tab, block.component_id, context_partner_id, pane),
            "is_partner_text": is_partner_text,
            "partners": crud.list_partners(db),
            "return_tab": return_tab,
            "status_labels": psmf_service.PSMF_STATUS_LABELS,
            "block_type_labels": psmf_service.PSMF_BLOCK_TYPE_LABELS,
            "message": request.query_params.get("message"),
            "error": request.query_params.get("error"),
            "validation": request.query_params.get("validation"),
        },
    )


@router.post(
    "/psmf/blocks/{block_id}/attachments",
    dependencies=[Depends(require_any_permission("upload", "edit"))],
)
@atomic_write
def upload_psmf_block_attachment(
    block_id: str,
    request: Request,
    document_file: UploadFile = File(...),
    document_title: str | None = Form(None),
    document_version: str | None = Form(None),
    document_date: str | None = Form(None),
    partner_id: str | None = Form(None),
    expected_version: int = Form(..., gt=0),
    db: Session = Depends(get_db),
):
    protect_record(db, models.PSMFBlock, block_id, expected_version)
    from app.routers.placeholders import optional_date, safe_display_name, store_document_file

    block = psmf_service.get_psmf_block(db, block_id)
    if not block:
        return redirect_with_message("/psmf?tab=annexes", error="Блок МФСФ не найден.")
    return_path = block_return_path(request, block)
    if block.block_type == psmf_service.PSMF_PARTNER_TEXT_BLOCK:
        return redirect_with_message(return_path, validation="Загрузка PDF доступна в приложениях МФСФ.")
    original_name = safe_display_name(document_file.filename)
    if Path(original_name).suffix.lower() != ".pdf":
        return redirect_with_message(return_path, validation="Для приложения можно загрузить только PDF-файл.")
    is_partner_specific = is_individual_block(block)
    if is_partner_specific and not partner_id:
        return redirect_with_message(return_path, validation="Для партнерского приложения выберите партнера.")
    if partner_id and not crud.get_partner(db, partner_id):
        return redirect_with_message(return_path, validation="Партнер не найден.")
    if block.partner_id and block.partner_id != partner_id:
        return redirect_with_message(return_path, validation="Блок относится к другому партнёру.")
    try:
        parsed_document_date = optional_date(document_date)
    except ValueError:
        return redirect_with_message(return_path, validation="Укажите корректную дату документа.")
    try:
        stored_file = store_document_file(document_file)
    except ValueError as exc:
        return redirect_with_message(return_path, validation=str(exc))
    current_user = getattr(request.state, "current_user", None)
    crud.create_attachment(
        db,
        file_name=original_name,
        attachment_type="PSMF",
        document_title=(document_title or "").strip() or original_name,
        document_type="PSMF",
        related_object_type="PSMFBlock",
        related_object_id=block.id,
        partner_id=partner_id if is_partner_specific else None,
        mime_type=document_file.content_type or "application/pdf",
        file_size_bytes=stored_file["file_size_bytes"],
        storage_path=stored_file["storage_path"],
        document_version=(document_version or "").strip() or None,
        document_date=parsed_document_date,
        status="approved",
        scope="PARTNER_SPECIFIC" if is_partner_specific else "GLOBAL",
        psmf_annex_code=psmf_service.psmf_annex_code_for_block(block),
        include_in_psmf=True,
        checksum_sha256=stored_file["checksum_sha256"],
        uploaded_by_user_id=current_user.id if current_user else None,
    )
    return redirect_with_message(return_path, message="PDF-документ добавлен в приложение МФСФ.")


@router.post("/psmf/partner-preview", dependencies=[Depends(require_permission("view"))])
def generate_partner_psmf_preview(
    request: Request,
    partner_id: str = Form(...),
    db: Session = Depends(get_db),
):
    preview = psmf_service.build_partner_psmf(db, partner_id)
    if not preview:
        return redirect_with_message("/psmf?tab=partner", error="Партнер не найден.")
    psmf_service.log_partner_preview(
        db,
        partner=preview["partner"],
        row_count=len(preview["rows"]),
        warning_count=len(preview["warnings"]),
        user_id=current_user_id(request),
    )
    return redirect_with_message(
        f"/psmf?tab=partner&partner_id={partner_id}&preview=true",
        message="Предварительная сборка МФСФ сформирована.",
    )


@router.post("/psmf/partner-build", dependencies=[Depends(require_permission("export"))])
@atomic_write(serialize=True)
def create_partner_psmf_build(
    request: Request,
    partner_id: str = Form(...),
    build_type: str = Form("DRAFT"),
    confirm_warnings: bool = Form(False),
    expected_snapshot: str = Form(..., min_length=64, max_length=64),
    db: Session = Depends(get_db),
):
    require_snapshot(db, PSMF_INPUTS, expected_snapshot)
    try:
        build = psmf_service.create_partner_build(
            db,
            partner_id=partner_id,
            build_type=build_type,
            generated_by=current_actor_name(request),
            confirm_warnings=confirm_warnings,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(
            f"/psmf?tab=partner&partner_id={partner_id}&preview=true",
            error=str(exc),
        )
    return redirect_with_message(
        f"/psmf?tab=partner&partner_id={partner_id}&preview=true",
        message=f"{build.build_type} комплект МФСФ сформирован.",
    )


@router.post(
    "/psmf/builds/{build_id}/approve",
    dependencies=[Depends(require_any_permission("approve", "edit"))],
)
@atomic_write
def approve_psmf_build(
    build_id: str,
    request: Request,
    approval_comment: str | None = Form(None),
    expected_version: int = Form(..., gt=0),
    db: Session = Depends(get_db),
):
    protect_record(db, models.PSMFPartnerBuild, build_id, expected_version)
    build = psmf_service.get_partner_build(db, build_id)
    if not build:
        return redirect_with_message("/psmf?tab=approval", error="Сборка МФСФ не найдена.")
    try:
        psmf_service.approve_partner_build(
            db,
            build,
            approved_by=current_actor_name(request),
            approval_comment=approval_comment,
            user_id=current_user_id(request),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message("/psmf?tab=approval", error=str(exc))
    return redirect_with_message("/psmf?tab=approval", message="Финальная сборка утверждена.")


@router.get("/psmf/builds/{build_id}/download", dependencies=[Depends(require_permission("export"))])
def download_psmf_build_docx(build_id: str, db: Session = Depends(get_db)):
    build = psmf_service.get_partner_build(db, build_id)
    if not build or not build.docx_file_path:
        return redirect_with_message("/psmf?tab=partner", error="DOCX сборки не найден.")
    path = Path(build.docx_file_path)
    if not path.exists():
        return redirect_with_message("/psmf?tab=partner", error="Файл DOCX отсутствует на диске.")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=path.name,
    )


@router.get("/psmf/builds/{build_id}/download.pdf", dependencies=[Depends(require_permission("export"))])
def download_psmf_build_pdf(build_id: str, db: Session = Depends(get_db)):
    build = psmf_service.get_partner_build(db, build_id)
    if not build or not build.pdf_file_path:
        return redirect_with_message("/psmf?tab=partner", error="PDF-сборка не найдена.")
    path = Path(build.pdf_file_path)
    if not path.exists():
        return redirect_with_message("/psmf?tab=partner", error="Файл PDF отсутствует на диске.")
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@router.get("/psmf/builds/{build_id}/download-package", dependencies=[Depends(require_permission("export"))])
def download_psmf_build_package(build_id: str, db: Session = Depends(get_db)):
    build = psmf_service.get_partner_build(db, build_id)
    if not build or not build.package_file_path:
        return redirect_with_message("/psmf?tab=partner", error="PDF-комплект не найден.")
    path = Path(build.package_file_path)
    if not path.exists():
        return redirect_with_message("/psmf?tab=partner", error="ZIP-комплект отсутствует на диске.")
    return FileResponse(path, media_type="application/zip", filename=path.name)


@router.post("/psmf/settings", dependencies=[Depends(require_permission("edit"))])
@atomic_write
def save_psmf_settings(
    request: Request,
    company_name: str = Form(...),
    psmf_template_version: str = Form(...),
    default_empty_state_text: str = Form(...),
    enable_docx_export: bool = Form(False),
    enable_pdf_export: bool = Form(False),
    include_optional_annex_k_if_has_content: bool = Form(False),
    skip_empty_partner_specific_blocks: bool = Form(False),
    final_build_requires_all_required_components_approved: bool = Form(False),
    allow_final_build_with_warnings_after_confirmation: bool = Form(False),
    expected_version: int = Form(..., gt=0),
    db: Session = Depends(get_db),
):
    settings_record = psmf_service.get_psmf_settings(db)
    if settings_record.id is None:
        raise HTTPException(409, "Настройки МФСФ недоступны. Обратитесь к администратору.")
    protect_record(db, models.PSMFSettings, settings_record.id, expected_version)
    settings = psmf_service.get_psmf_settings(db)
    psmf_service.update_settings(
        db,
        settings,
        company_name=company_name,
        psmf_template_version=psmf_template_version,
        default_empty_state_text=default_empty_state_text,
        enable_docx_export=enable_docx_export,
        enable_pdf_export=enable_pdf_export,
        include_optional_annex_k_if_has_content=include_optional_annex_k_if_has_content,
        skip_empty_partner_specific_blocks=skip_empty_partner_specific_blocks,
        final_build_requires_all_required_components_approved=final_build_requires_all_required_components_approved,
        allow_final_build_with_warnings_after_confirmation=allow_final_build_with_warnings_after_confirmation,
        user_id=current_user_id(request),
    )
    return redirect_with_message("/psmf?tab=settings", message="Настройки МФСФ сохранены.")


@router.get("/psmf/partner-preview/download", dependencies=[Depends(require_permission("export"))])
def download_partner_psmf_html(
    request: Request,
    partner_id: str,
    db: Session = Depends(get_db),
):
    preview = psmf_service.build_partner_psmf(db, partner_id)
    if not preview:
        return redirect_with_message("/psmf?tab=partner", error="Партнер не найден.")
    psmf_service.log_partner_export(
        db,
        partner=preview["partner"],
        row_count=len(preview["rows"]),
        user_id=current_user_id(request),
    )
    filename = f"psmf_{preview['partner'].id}.html"
    return Response(
        psmf_service.render_partner_psmf_html(preview),
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
