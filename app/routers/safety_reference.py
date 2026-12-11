from datetime import date
from pathlib import Path
import re
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app import crud
from app.audit import log_audit
from app.auth import require_any_permission
from app.concurrency import lock_snapshot_inputs, protect_record, require_version
from app.database import get_db
from app.models import (
    ProductRegistrationCertificate, PSURReport, SafetyReferenceDocument, SafetyReferenceFile, SafetyReferenceRevision,
)
from app.product_register import build_product_register
from app.product_search import picker_card_label, product_search_names
from app.psur_workspace import registration_successors, report_scope
from app.routers.placeholders import pdf_page_count, safe_display_name, store_document_file
from app.safety_reference import (
    ANNEX, ATTACHMENT_OBJECT, KINDS, REGISTER_PATH, STATUSES, reference_documents, scope_matches, set_revision_status,
)
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import contains_search, redirect_with_message
from app.unit_of_work import atomic_write

router = APIRouter()
WRITE = [
    Depends(require_any_permission("upload", "manage_document_versions")),
    Depends(require_csrf),
]
MIME_TYPES = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def register_url(**filters) -> str:
    query = urlencode({key: value for key, value in filters.items() if value})
    return f"{REGISTER_PATH}?{query}" if query else REGISTER_PATH


def document_product_choices(products):
    choices = []
    for group in build_product_register(products):
        product = group.products[0]
        names = dict.fromkeys(name for card in group.products for name in product_search_names(card))
        substances = dict.fromkeys(
            link.substance.inn_name or link.substance.substance_name
            for link in product.substance_links
            if not link.is_deleted and link.substance and not link.substance.is_deleted
        )
        label = " · ".join(filter(None, (
            picker_card_label(product), product.dosage_form_name_ru,
            ", ".join(filter(None, substances)),
            product.mah_partner.partner_name if product.mah_partner else "",
        )))
        registrations = []
        for card in group.products:
            for row in crud.product_registration_certificates(card):
                registrations.append({
                    "id": row.id,
                    "product_id": card.id,
                    "label": " · ".join(filter(None, (
                        row.registration_number, row.country_code, row.dosage_form, row.strength,
                    ))),
                })
        choices.append({
            "id": product.id, "product_ids": [card.id for card in group.products],
            "label": label, "names": list(names), "registrations": registrations,
        })
    return choices


@router.get(REGISTER_PATH, response_class=HTMLResponse)
def register_page(
    request: Request,
    product_id: str = "",
    partner_id: str = "",
    kind: str = "",
    search: str = "",
    psur_report: int | None = None,
    include_successors: bool = False,
    psmf: bool = False,
    db: Session = Depends(get_db),
):
    products = crud.list_products_for_partner(db, partner_id) if partner_id else crud.list_products(db)
    scope = None
    if psur_report is not None:
        report = db.get(PSURReport, psur_report)
        if report is None or report.plan.is_deleted or report.duplicate_of:
            raise HTTPException(404, "ПООБ не найден.")
        by_id = {row.id: row for row in products}
        scope = report_scope(report, by_id)
        if include_successors:
            scope = [*scope, *registration_successors(scope, by_id)]
        product_ids = {item["product_id"] for item in scope}
        products = [row for row in products if row.id in product_ids]
    selected_product = next((row for row in products if row.id == product_id), None)
    scoped_products = {row.id for row in products if not product_id or row.id == product_id}
    documents = [row for row in reference_documents(db, scoped_products, psmf=psmf) if
                 (scope is None or any(scope_matches(row, item) for item in scope))
                 and (not kind or row.kind == kind)
                 and contains_search(search, row.product.product_name, row.title, row.country_code,
                                     row.registration.registration_number if row.registration else "")]
    return templates.TemplateResponse(request, "safety_reference.html", {
        "active_page": "safety_reference", "documents": documents, "kinds": KINDS, "statuses": STATUSES,
        "products": products, "selected_product": selected_product, "product_id": product_id,
        "product_choices": document_product_choices(products)
        if {"upload", "manage_document_versions"} & request.state.permission_codes else [],
        "partners": crud.list_partners(db), "partner_id": partner_id, "kind": kind, "search": search,
        "psur_report": psur_report, "psmf": psmf and bool(partner_id),
        "message": request.query_params.get("message"), "validation": request.query_params.get("validation"),
    })


@router.post(REGISTER_PATH + "/revisions", dependencies=WRITE)
@atomic_write
def add_revision(
    request: Request,
    files: list[UploadFile] = File(...),
    document_id: str = Form(""),
    expected_version: int | None = Form(None, gt=0),
    product_id: str = Form(""),
    kind: str = Form(""),
    title: str = Form("", max_length=255),
    country_code: str = Form("", max_length=8),
    registration_id: str = Form(""),
    label: str = Form("", max_length=50),
    revision_status: str = Form("active"),
    effective_from: date | None = Form(None),
    effective_until: date | None = Form(None),
    source: str = Form("", max_length=255),
    change_summary: str = Form("", max_length=12000),
    db: Session = Depends(get_db),
):
    target = register_url(product_id=product_id)
    actor_id = request.state.current_user.id
    try:
        if revision_status not in STATUSES:
            raise ValueError("Выберите статус редакции.")
        if effective_from and effective_until and effective_until < effective_from:
            raise ValueError("Дата окончания действия должна быть не раньше даты начала.")
        upload_names = [safe_display_name(file.filename) for file in files]
        if not upload_names or any(Path(name).suffix.lower() not in MIME_TYPES for name in upload_names):
            raise ValueError("Выберите один или несколько файлов .doc, .docx или .pdf.")
        lock_snapshot_inputs(db, ("Attachment", "DocumentVersion", "Product",
                                  "ProductRegistrationCertificate", "SafetyReferenceDocument"))
        if document_id:
            if expected_version is None:
                raise HTTPException(422, "Обновите карточку документа.")
            document = protect_record(db, SafetyReferenceDocument, document_id, expected_version)
            if document.product.is_deleted:
                raise HTTPException(404, "Препарат не найден.")
        else:
            document = create_document(db, product_id, kind, title, country_code, registration_id)
        target = register_url(product_id=document.product_id, kind=document.kind,
                              open_document=document.id if document_id else None)
        number = max((row.number for row in document.revisions), default=0) + 1
        label = label.strip() or str(number)
        if any(row.label.casefold() == label.casefold() for row in document.revisions):
            raise ValueError("Редакция с таким обозначением уже есть.")
        row = SafetyReferenceRevision(document=document, number=number, label=label, status="draft",
                                      effective_from=effective_from, effective_until=effective_until,
                                      source=source.strip() or None, change_summary=change_summary.strip() or None,
                                      created_by=actor_id)
        db.add(row)
        db.flush()
        for position, (upload, name) in enumerate(zip(files, upload_names, strict=True)):
            stored = store_document_file(upload)
            mime = MIME_TYPES[Path(name).suffix.lower()]
            attachment = crud.create_attachment(
                db, **stored, file_name=name, document_title=document.title,
                attachment_type="safety reference information", document_type="safety reference information",
                related_object_type=ATTACHMENT_OBJECT, related_object_id=row.id,
                product_id=document.product_id, mime_type=mime, document_version=label,
                page_count=pdf_page_count(stored["storage_path"], mime, name), status="active",
                uploaded_by_user_id=actor_id, commit=False,
            )
            attachment.registration_certificate_id = document.registration_id
            db.add(SafetyReferenceFile(document_version=attachment.versions[0], revision=row, position=position))
        set_revision_status(db, document, row, revision_status, actor_id)
        log_audit(db, entity_type=ATTACHMENT_OBJECT, entity_id=row.id, action="create",
                  new_value={"label": label, "document_id": document.id, "status": row.status},
                  user_id=actor_id, source_module="SafetyReference")
        db.commit()
    except ValueError as exc:
        return redirect_with_message(target, validation=str(exc))
    return redirect_with_message(target, message="Редакция сохранена.")


def create_document(db, product_id, kind, title, country_code, registration_id):
    product = crud.get_product(db, product_id)
    if not product or product.is_deleted:
        raise ValueError("Выберите препарат.")
    if kind not in KINDS:
        raise ValueError("Выберите вид документа.")
    title = " ".join(title.split()) or (KINDS[kind] if kind != "other" else "")
    if not title:
        raise ValueError("Укажите наименование документа.")
    country_code = country_code.strip().upper()
    if country_code and not re.fullmatch(r"[A-Z]{2}", country_code):
        raise ValueError("Укажите двухбуквенный код страны, например RU или KZ.")
    registration = db.get(ProductRegistrationCertificate, registration_id) if registration_id else None
    if registration_id and (not registration or registration.is_deleted or registration.product_id != product.id):
        raise ValueError("Выберите РУ этого препарата.")
    if not country_code and registration:
        country_code = (registration.country_code or "").strip().upper()
    fields = dict(product_id=product.id, kind=kind, title_key=title.casefold(),
                  country_code=country_code, registration_key=registration_id)
    if db.query(SafetyReferenceDocument).filter_by(**fields).first():
        raise ValueError("Документ с такой областью применения уже есть. Добавьте редакцию в его карточке.")
    document = SafetyReferenceDocument(**fields, title=title, registration=registration)
    db.add(document)
    db.flush()
    return document


@router.post(REGISTER_PATH + "/{document_id}/revisions/{revision_id}/status", dependencies=WRITE)
@atomic_write
def change_status(
    document_id: str,
    revision_id: str,
    request: Request,
    expected_version: int = Form(..., gt=0),
    revision_status: str = Form(...),
    db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, ("SafetyReferenceDocument",))
    document = protect_record(db, SafetyReferenceDocument, document_id, expected_version)
    revision = next((row for row in document.revisions if row.id == revision_id), None)
    if not revision or document.product.is_deleted:
        raise HTTPException(404, "Редакция не найдена.")
    target = register_url(product_id=document.product_id, kind=document.kind, open_document=document.id)
    if revision_status not in STATUSES:
        return redirect_with_message(target, validation="Выберите статус редакции.")
    if revision_status == "draft" or (revision_status == "archived" and revision.status == "draft"):
        return redirect_with_message(target, validation="Проект можно назначить действующей редакцией.")
    set_revision_status(db, document, revision, revision_status, request.state.current_user.id)
    db.commit()
    return redirect_with_message(target, message="Статус редакции сохранён.")


@router.post(
    REGISTER_PATH + "/files/{file_id}/psmf",
    dependencies=[Depends(require_any_permission("edit", "manage_document_versions")), Depends(require_csrf)],
)
@atomic_write
def set_psmf_file(
    file_id: str,
    request: Request,
    partner_id: str = Form(...),
    included: bool = Form(...),
    expected_version: int = Form(..., gt=0),
    db: Session = Depends(get_db),
):
    lock_snapshot_inputs(db, ("Attachment", "PSMFDocumentLink", "SafetyReferenceDocument"))
    file = db.get(SafetyReferenceFile, file_id)
    if not file or Path(file.document_version.file_name).suffix.lower() != ".pdf":
        raise HTTPException(404, "PDF-файл не найден.")
    document = file.revision.document
    if document.product.is_deleted or partner_id not in crud.product_partner_ids(document.product):
        raise HTTPException(404, "Препарат не связан с выбранным партнёром.")
    target = register_url(product_id=document.product_id, partner_id=partner_id, psmf="true",
                          open_document=document.id)
    if included and file.revision.status == "draft":
        return redirect_with_message(target, validation="Для сборки выберите подтверждённую редакцию.")
    attachment = file.document_version.attachment
    require_version(attachment, expected_version)
    crud.upsert_psmf_document_link(db, attachment, document_version=file.document_version, annex_code=ANNEX,
                                  partner_id=partner_id, scope="PARTNER_SPECIFIC", is_included=included,
                                  inclusion_order=0)
    db.expire(attachment, ["psmf_links"])
    attachment.include_in_psmf = any(row.is_included and not row.is_deleted for row in attachment.psmf_links)
    attachment.updated_by = request.state.current_user.id
    attachment.version += 1
    log_audit(db, entity_type="Attachment", entity_id=attachment.id,
              action="include_in_psmf" if included else "exclude_from_psmf", new_value=partner_id,
              user_id=attachment.updated_by, source_module="SafetyReference")
    db.commit()
    return redirect_with_message(target, message="Состав приложения З‑3 обновлён.")
