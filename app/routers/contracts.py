from datetime import date
from itertools import zip_longest
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import crud, schemas
from app.auth import require_any_permission
from app.concurrency import ONBOARDING_INPUTS, lock_snapshot_inputs, require_version
from app.contract_finances import base_contract_for_partner, current_finances
from app.database import get_db
from app.routers.placeholders import safe_display_name, store_document_file
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import redirect_with_message
from app.unit_of_work import atomic_write


router = APIRouter()

CONTRACT_CONTENT_LABELS = {
    "postmarketing_pv": ("Договор на пострегистрационный фармаконадзор", "Post-marketing pharmacovigilance agreement"),
    "contact_change": ("Смена контактного лица", "Change of contact person"),
    "product_change": ("Изменение списка ЛП", "Change to the list of medicines"),
    "financial_change": ("Изменение финансовых условий", "Change to financial terms"),
    "other": ("Другое", "Other"),
}
CONTRACT_FILE_TYPES = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class ContractDraft(BaseModel):
    csrf: str = ""
    content_kind: list[str] = Field(default_factory=list)
    subject: str = ""
    partner_id: str = ""
    contract_type: Literal["pharmacovigilance_agreement", "additional_agreement"] = "pharmacovigilance_agreement"
    parent_contract_id: str = ""
    contract_number: str = Field("", max_length=100)
    contract_date: date | None = None
    valid_until: date | None = None
    is_indefinite: bool = False
    contact_side: Literal["", "own", "partner"] = ""
    contact_name: str = Field("", max_length=255)
    contact_email: str = Field("", max_length=255)
    contact_phone: str = Field("", max_length=100)
    product_ids: list[str] = Field(default_factory=list)
    financial_terms: str = ""
    financial_revision_token: str = Field("", max_length=64)
    tariff_service_id: list[str] = Field(default_factory=list)
    tariff_unit: list[str] = Field(default_factory=list)
    tariff_price: list[str] = Field(default_factory=list)
    agreement_files: list[UploadFile] = Field(default_factory=list)

    def tariff_rows(self):
        return zip_longest(self.tariff_service_id, self.tariff_unit, self.tariff_price, fillvalue="")


def contract_content_labels(request: Request) -> dict[str, str]:
    label_index = 0 if request.state.lang == "ru" else 1
    return {key: labels[label_index] for key, labels in CONTRACT_CONTENT_LABELS.items()}


@router.get("/contracts", response_class=HTMLResponse)
def contracts_page(request: Request, db: Session = Depends(get_db)):
    if request.query_params.get("quick_add") == "1":
        parameters = {key: request.query_params[key] for key in ("partner_id", "lang") if key in request.query_params}
        query = urlencode(parameters)
        return RedirectResponse("/contracts/new" + (f"?{query}" if query else ""), status_code=303)
    search = (request.query_params.get("search") or "").strip()
    selected_partner_id = (request.query_params.get("partner_id") or "").strip()
    selected_partner = crud.get_partner(db, selected_partner_id) if selected_partner_id else None
    contracts = crud.list_contracts(
        db,
        partner_id=selected_partner_id or None,
        search=search or None,
    )
    all_documents = crud.list_attachments(db)
    return templates.TemplateResponse(
        request,
        "contracts.html",
        {
            "request": request,
            "contracts": contracts,
            "selected_contract_tree": build_contract_tree(contracts) if selected_partner else [],
            "selected_partner": selected_partner,
            "open_contract_id": request.query_params.get("contract_id"),
            "base_contracts": crud.list_base_contracts(db),
            "partners": crud.list_partners(db),
            "contract_content_labels": contract_content_labels(request),
            "accounting_services": crud.list_accounting_services(db),
            "accounting_tariffs_by_contract": {
                contract.id: crud.list_contract_accounting_tariffs(db, contract.id)
                for contract in contracts
            },
            "documents_by_contract": {
                contract.id: [
                    document
                    for document in all_documents
                    if document.related_object_type == "Contract"
                    and document.related_object_id == contract.id
                ]
                for contract in contracts
            },
            "filters": {
                "search": search,
                "partner_id": selected_partner_id,
            },
            "active_page": "contracts",
            "message": request.query_params.get("message"),
            "error": request.query_params.get("error"),
            "validation": request.query_params.get("validation"),
        },
    )


@router.get(
    "/contracts/new",
    response_class=HTMLResponse,
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
def new_contract_page(request: Request, partner_id: str = "", db: Session = Depends(get_db)):
    return render_contract_wizard(request, db, ContractDraft(partner_id=partner_id))


@router.get(
    "/contracts/financial-revision",
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
def current_contract_finances(
    partner_id: str, parent_contract_id: str, effective_on: date, db: Session = Depends(get_db),
):
    base = base_contract_for_partner(db, partner_id, parent_contract_id)
    if not base:
        raise HTTPException(status_code=404, detail="Base agreement not found")
    return current_finances(db, base, effective_on)


def render_contract_wizard(
    request: Request, db: Session, draft: ContractDraft, *, error: str | None = None, step: str = "content",
):
    return templates.TemplateResponse(
        request,
        "contract_new.html",
        {
            "active_page": "contracts",
            "contract_content_labels": contract_content_labels(request),
            "contract_draft": draft,
            "contract_wizard_error": error,
            "contract_wizard_step": step,
            "contract_file_extensions": ",".join(CONTRACT_FILE_TYPES),
            "reselect_files": bool(error and any(upload.filename for upload in draft.agreement_files)),
            "base_contracts": crud.list_base_contracts(db),
            "partners": crud.list_partners(db),
            "products": crud.list_products(db),
            "accounting_services": crud.list_accounting_services(db, active_only=False),
        },
        status_code=422 if error else 200,
    )


@router.post(
    "/contracts/wizard",
    include_in_schema=False,
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
@router.post(
    "/contracts/new",
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
@atomic_write
def create_contract_wizard(
    request: Request,
    draft: Annotated[ContractDraft, Form()],
    db: Session = Depends(get_db),
):
    require_csrf(request, draft.csrf)
    try:
        uploads = []
        for upload in draft.agreement_files:
            if not upload.filename:
                continue
            filename = safe_display_name(upload.filename)
            mime_type = CONTRACT_FILE_TYPES.get(Path(filename).suffix.lower())
            if not mime_type:
                raise ValueError("Attach agreement files in PDF, DOC or DOCX format.")
            uploads.append((upload, filename, mime_type))
    except ValueError as exc:
        return render_contract_wizard(request, db, draft, error=str(exc), step="details")

    try:
        lock_snapshot_inputs(db, ONBOARDING_INPUTS)
        contract = save_contract_draft(db, draft)
    except ValueError as exc:
        db.rollback()
        return render_contract_wizard(request, db, draft, error=str(exc), step="last")
    except IntegrityError:
        db.rollback()
        return render_contract_wizard(request, db, draft, error="Contract could not be saved.", step="last")

    try:
        document_type = "additional agreement" if contract.parent_contract_id else "PV agreement"
        for upload, filename, mime_type in uploads:
            crud.create_attachment(
                db,
                file_name=filename,
                document_title=filename,
                attachment_type=document_type,
                document_type=document_type,
                related_object_type="Contract",
                related_object_id=contract.id,
                partner_id=contract.partner_id,
                mime_type=mime_type,
                scope="PARTNER_SPECIFIC",
                status="active",
                **store_document_file(upload),
            )
    except ValueError as exc:
        db.rollback()
        return render_contract_wizard(request, db, draft, error=str(exc), step="details")
    except (IntegrityError, OSError):
        db.rollback()
        return render_contract_wizard(request, db, draft, error="Agreement files could not be saved.", step="details")

    return redirect_with_message(
        f"/contracts?{urlencode({'partner_id': contract.partner_id})}", message="Contract saved."
    )


def save_contract_draft(db: Session, draft: ContractDraft):
    content_kinds = selected_form_ids(draft.content_kind)
    if not content_kinds or any(kind not in CONTRACT_CONTENT_LABELS for kind in content_kinds):
        raise ValueError("Choose the content of the agreement.")
    number = draft.contract_number.strip()
    if not number or not draft.contract_date:
        raise ValueError("Enter the agreement number and date.")
    valid_until = contract_end_date(draft.valid_until, draft.is_indefinite)
    subject = draft.subject.strip() if "other" in content_kinds else None
    if subject == "":
        raise ValueError("Enter the subject of the agreement.")
    if not crud.get_partner(db, draft.partner_id):
        raise ValueError("Select partner")

    is_addendum = draft.contract_type == "additional_agreement"
    parent = base_contract_for_partner(db, draft.partner_id, draft.parent_contract_id) if is_addendum else None
    if is_addendum and parent is None:
        raise ValueError("Select parent contract for additional agreement.")

    product_ids = selected_form_ids(draft.product_ids) if "product_change" in content_kinds else []
    financial_change = "financial_change" in content_kinds
    current_tariffs = {}
    is_financial_revision = bool(financial_change and parent and draft.financial_revision_token)
    if is_financial_revision:
        current = current_finances(db, parent, draft.contract_date)
        if current["token"] != draft.financial_revision_token:
            raise ValueError("The current financial terms have changed. Review them before saving the revision.")
        current_tariffs = {row["service_id"]: row for row in current["tariffs"]}
    tariffs = contract_draft_tariffs(db, draft, current_tariffs) if financial_change else []
    contact = None
    if "contact_change" in content_kinds:
        if not draft.contact_side or not draft.contact_name.strip():
            raise ValueError("Choose whose contact is changing and enter their name.")
        contact = schemas.ContractContactCreate(
            partner_id=draft.partner_id if draft.contact_side == "partner" else None,
            display_name=draft.contact_name.strip(),
            email=draft.contact_email.strip() or None,
            work_phone=draft.contact_phone.strip() or None,
            is_reconciliation_recipient=False,
        )
    contract = crud.create_contract(
        db,
        schemas.ContractCreate(
            partner_id=draft.partner_id,
            parent_contract_id=draft.parent_contract_id if is_addendum else None,
            contract_type=draft.contract_type,
            contract_number=number,
            contract_date=draft.contract_date,
            valid_until=valid_until,
            content_kind=content_kinds[0],
            subject=subject,
            financial_terms=(draft.financial_terms.strip() or None) if financial_change else None,
            product_ids=product_ids if not is_addendum else [],
        ),
        addendum_product_ids=product_ids if is_addendum else None,
        additional_content_kinds=content_kinds[1:],
        is_financial_revision=is_financial_revision,
    )
    if contact is not None:
        crud.create_contract_contact(db, contact)
    for service_id, unit, price in tariffs:
        crud.upsert_contract_accounting_tariff(
            db, partner_id=contract.partner_id, contract_id=contract.id,
            service_id=service_id, unit=unit, price=price, comment=current_tariffs.get(service_id, {}).get("comment"),
        )
    return contract


def contract_draft_tariffs(db: Session, draft: ContractDraft, current_tariffs: dict) -> list[tuple[str, str, float]]:
    tariffs = []
    seen_services = set()
    for values in draft.tariff_rows():
        service_id, unit, price_text = (value.strip() for value in values)
        if not any((service_id, unit, price_text)):
            continue
        if not service_id or not price_text:
            raise ValueError("Select a service and enter a price for each tariff.")
        if service_id in seen_services:
            raise ValueError("Each service can have one tariff per agreement.")
        service = crud.get_accounting_service(db, service_id)
        if not service or (not service.is_active and service_id not in current_tariffs):
            raise ValueError("Select an active accounting service.")
        if len(unit) > 100:
            raise ValueError("The tariff unit must be 100 characters or fewer.")
        try:
            price = crud.parse_tariff_amount(price_text)
        except ValueError as exc:
            raise ValueError("Enter a nonnegative amount for each tariff.") from exc
        tariffs.append((service_id, unit or service.default_unit or "услуга", price))
        seen_services.add(service_id)
    return tariffs


def contract_end_date(valid_until: date | None, is_indefinite: bool) -> date | None:
    if is_indefinite:
        return None
    if valid_until is None:
        raise ValueError("Enter an end date or mark the agreement as indefinite.")
    return valid_until


@router.post(
    "/contracts",
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
def create_contract_form(
    partner_id: str = Form(...),
    product_id: str | None = Form(None),
    product_ids: list[str] | None = Form(None),
    contract_type: str = Form("pharmacovigilance_agreement"),
    parent_contract_id: str | None = Form(None),
    contract_number: str = Form(...),
    contract_date: date = Form(...),
    valid_until: date | None = Form(None),
    is_indefinite: bool = Form(False),
    db: Session = Depends(get_db),
):
    try:
        selected_product_ids = selected_form_ids(product_ids, product_id)
        if contract_type != "additional_agreement":
            validate_contract_references(db, partner_id, selected_product_ids)
        crud.create_contract(
            db,
            schemas.ContractCreate(
                partner_id=partner_id,
                product_id=selected_product_ids[0] if selected_product_ids else None,
                product_ids=selected_product_ids,
                parent_contract_id=parent_contract_id,
                contract_type=contract_type,
                contract_number=contract_number,
                contract_date=contract_date,
                valid_until=contract_end_date(valid_until, is_indefinite),
            ),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message("/contracts", validation=str(exc))
    except IntegrityError:
        db.rollback()
        return redirect_with_message("/contracts", error="Contract could not be saved.")
    return redirect_with_message("/contracts", message="Contract saved.")


@router.post(
    "/contracts/{contract_id}/edit",
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
def edit_contract_form(
    contract_id: str,
    partner_id: str = Form(...),
    product_id: str | None = Form(None),
    product_ids: list[str] | None = Form(None),
    contract_type: str = Form("pharmacovigilance_agreement"),
    parent_contract_id: str | None = Form(None),
    contract_number: str = Form(...),
    contract_date: date = Form(...),
    valid_until: date | None = Form(None),
    is_indefinite: bool = Form(False),
    is_active: bool = Form(False),
    expected_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    contract = crud.get_contract(db, contract_id)
    if not contract:
        return redirect_with_message("/contracts", error="Contract not found.")
    require_version(contract, expected_version)
    try:
        valid_until = contract_end_date(valid_until, is_indefinite)
        if is_active:
            today = date.today()
            if contract_date > today:
                contract_date = today
            if valid_until is not None and valid_until < today:
                valid_until = today
        selected_product_ids = selected_form_ids(product_ids, product_id)
        if contract_type != "additional_agreement":
            validate_contract_references(db, partner_id, selected_product_ids)
        crud.update_contract(
            db,
            contract,
            schemas.ContractUpdate(
                partner_id=partner_id,
                product_id=selected_product_ids[0] if selected_product_ids else None,
                product_ids=selected_product_ids,
                parent_contract_id=parent_contract_id,
                contract_type=contract_type,
                contract_number=contract_number,
                contract_date=contract_date,
                valid_until=valid_until,
            ),
            is_active=is_active,
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message("/contracts", validation=str(exc))
    except IntegrityError:
        db.rollback()
        return redirect_with_message("/contracts", error="Contract could not be saved.")
    return redirect_with_message("/contracts", message="Contract saved.")


@router.post(
    "/contracts/{contract_id}/delete",
    dependencies=[Depends(require_any_permission("manage_reference_data", "soft_delete"))],
)
def delete_contract_form(
    contract_id: str,
    request: Request,
    delete_reason: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    contract = crud.get_contract(db, contract_id)
    if not contract:
        return redirect_with_message("/contracts", error="Contract not found.")
    require_version(contract, expected_version)
    current_user = getattr(request.state, "current_user", None)
    try:
        crud.delete_contract(
            db,
            contract,
            deleted_by_user_id=current_user.id if current_user else None,
            delete_reason=delete_reason,
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message("/contracts", validation=str(exc))
    return redirect_with_message("/contracts", message="Contract deleted.")


@router.get("/api/contracts", response_model=list[schemas.ContractRead])
def api_list_contracts(db: Session = Depends(get_db)):
    return crud.list_contracts(db)


@router.post(
    "/api/contracts",
    response_model=schemas.ContractRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
def api_create_contract(payload: schemas.ContractCreate, db: Session = Depends(get_db)):
    try:
        if payload.contract_type != "additional_agreement":
            validate_contract_references(db, payload.partner_id, payload.product_ids)
        return crud.create_contract(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/contracts/{contract_id}", response_model=schemas.ContractRead)
def api_get_contract(contract_id: str, db: Session = Depends(get_db)):
    contract = crud.get_contract(db, contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")
    return contract


@router.put(
    "/api/contracts/{contract_id}",
    response_model=schemas.ContractRead,
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
def api_update_contract(
    contract_id: str,
    payload: schemas.ContractUpdate,
    expected_version: int = Query(..., ge=1),
    db: Session = Depends(get_db),
):
    contract = crud.get_contract(db, contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")
    require_version(contract, expected_version)
    try:
        if payload.contract_type != "additional_agreement":
            validate_contract_references(db, payload.partner_id, payload.product_ids)
        return crud.update_contract(db, contract, payload)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete(
    "/api/contracts/{contract_id}",
    response_model=schemas.ContractRead,
    dependencies=[Depends(require_any_permission("manage_reference_data", "soft_delete"))],
)
def api_delete_contract(
    contract_id: str,
    request: Request,
    expected_version: int = Query(..., ge=1),
    db: Session = Depends(get_db),
):
    contract = crud.get_contract(db, contract_id)
    if not contract:
        raise HTTPException(status_code=404, detail="Contract not found")
    require_version(contract, expected_version)
    current_user = getattr(request.state, "current_user", None)
    try:
        return crud.delete_contract(
            db,
            contract,
            deleted_by_user_id=current_user.id if current_user else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def selected_form_ids(values: list[str] | None, first_value: str | None = None) -> list[str]:
    selected_ids: list[str] = []
    first_value = (first_value or "").strip()
    if first_value:
        selected_ids.append(first_value)
    for value in values or []:
        value = (value or "").strip()
        if value and value not in selected_ids:
            selected_ids.append(value)
    return selected_ids


def build_contract_tree(contracts: list) -> list[dict]:
    additional_by_parent: dict[str, list] = {}
    unattached: list = []
    base_contracts: list = []
    for contract in contracts:
        if contract.contract_type == "additional_agreement":
            if contract.parent_contract_id:
                additional_by_parent.setdefault(contract.parent_contract_id, []).append(contract)
            else:
                unattached.append(contract)
            continue
        base_contracts.append(contract)

    tree = [
        {
            "contract": contract,
            "additional_agreements": additional_by_parent.pop(contract.id, []),
        }
        for contract in base_contracts
    ]
    for rows in additional_by_parent.values():
        unattached.extend(rows)
    if unattached:
        tree.append({"contract": None, "additional_agreements": unattached})
    return tree


def validate_contract_references(db: Session, partner_id: str, product_ids: list[str]) -> None:
    if not crud.get_partner(db, partner_id):
        raise HTTPException(status_code=404, detail="Partner not found")
    for product_id in product_ids:
        if not crud.get_product(db, product_id):
            raise HTTPException(status_code=404, detail="Product not found")
