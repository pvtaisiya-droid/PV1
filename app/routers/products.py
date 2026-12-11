from collections import defaultdict
from datetime import date
from itertools import zip_longest
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import FormData, UploadFile

from app import crud, models, schemas
from app.auth import require_any_permission, require_permission
from app.concurrency import lock_snapshot_inputs, protect_record, require_version
from app.database import get_db
from app.pagination import paginate_items
from app.product_card import product_card_context
from app.product_register import build_product_register, normalize_product_status, normalized_text
from app.product_search import product_search_names
from app.routers.placeholders import safe_display_name, store_document_file
from app.safety_reference import ATTACHMENT_OBJECT, reference_documents
from app.security import require_csrf
from app.templating import templates
from app.ui_helpers import active_filters, contains_search, redirect_with_message
from app.unit_of_work import atomic_write


router = APIRouter()

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

PRODUCT_STATUS_OPTIONS = ["registration_active", "registration_in_progress", "archived", "ma_change"]
REGISTRATION_STATUS_OPTIONS = [
    "active",
    "registration_active",
    "registration_in_progress",
    "suspended",
    "cancelled",
    "replaced",
    "archived",
]
PRODUCT_SETUP_DOCUMENTS = (
    ("smpc", "SmPC", "SmPC", None),
    ("pil", "PIL", "PIL", None),
    ("pi", "PI", "PI", None),
    ("rmp", "RMP", "risk management plan", "rmp_not_previously_developed"),
    ("psur", "PSUR/PBRER Local", "PSUR/PBRER", "psur_not_previously_developed"),
)
PRODUCT_SETUP_STEPS = ("agreements", "status", "inn", "details", "ru", "documents")


def optional_int(value: str | None) -> int | None:
    value = (value or "").strip()
    return int(value) if value else None


def optional_date(value: str | None) -> date | None:
    value = (value or "").strip()
    return date.fromisoformat(value) if value else None


def product_return_url(product_id: str, detail_form: bool, *, edit: bool = False) -> str:
    if not detail_form:
        return "/products"
    return f"/products/{product_id}" + ("?edit=1" if edit else "")


def product_registration_form_url(product_id: str) -> str:
    return f"/products/registrations/new?{urlencode({'product_id': product_id})}"


def prepare_product_row(product):
    product.partner_link_ids = crud.product_partner_ids(product)
    product.has_partner_links = bool(product.partner_link_ids)
    product.registration_certificate_rows = crud.product_registration_certificates(product)
    product.current_registration = crud.current_product_registration(product)
    product.display_status = normalize_product_status(product.authorization_status) or (
        normalize_product_status(product.current_registration.status) if product.current_registration else ""
    )


@router.get("/registration-certificates", response_class=HTMLResponse)
def registration_register_page(
    request: Request,
    search: str = "",
    product_id: str = "",
    partner_id: str = "",
    status_filter: str = "",
    open_certificate: str = "",
    page: int = 1,
    per_page: int | None = None,
    db: Session = Depends(get_db),
):
    products = crud.list_products(db)
    registrations = [
        (product, certificate)
        for product in products
        if not partner_id or partner_id in crud.product_partner_ids(product)
        for certificate in crud.product_registration_certificates(product)
    ]
    statuses = sorted({normalize_product_status(certificate.status) for _, certificate in registrations} - {None})
    matching = []
    for product, certificate in registrations:
        certificate_status = normalize_product_status(certificate.status)
        if product_id and product.id != product_id:
            continue
        if status_filter and certificate_status != status_filter:
            continue
        if not (
            contains_search(
                search,
                certificate.registration_number, certificate.holder, certificate.country_code,
                certificate.dosage_form, certificate.strength,
            )
            or contains_search(normalized_text(search), *product_search_names(product))
        ):
            continue
        matching.append((product, certificate, certificate_status))
    matching.sort(key=lambda row: (
        normalized_text(row[0].product_name), row[1].registration_number.casefold(), row[1].id,
    ))
    rows, pagination = paginate_items(matching, page, per_page)
    documents = defaultdict(list)
    if rows:
        for document in (
            db.query(models.Attachment)
            .filter(
                models.Attachment.registration_certificate_id.in_([certificate.id for _, certificate, _ in rows]),
                models.Attachment.is_deleted.is_(False),
                models.Attachment.related_object_type.is_distinct_from(ATTACHMENT_OBJECT),
            )
            .order_by(models.Attachment.uploaded_at.desc(), models.Attachment.id)
        ):
            documents[document.registration_certificate_id].append(document)
    filters = dict(product_id=product_id, partner_id=partner_id, status_filter=status_filter, search=search)
    return templates.TemplateResponse(request, "registration_certificates.html", {
        "active_page": "registration_certificates",
        "rows": rows,
        "documents": documents,
        "products": products,
        "partners": crud.list_partners(db),
        "statuses": statuses,
        "filters": filters,
        "pagination": pagination,
        "open_certificate": open_certificate,
        "register_query": urlencode({
            key: value for key, value in dict(filters, page=page, per_page=per_page).items() if value
        }),
        "message": request.query_params.get("message"),
        "validation": request.query_params.get("validation"),
    })


@router.get("/products", response_class=HTMLResponse)
def products_page(
    request: Request,
    search: str | None = None,
    status_filter: str | None = None,
    partner_id: str | None = None,
    include_archived: bool = False,
    created_product_id: str | None = None,
    open_product_id: str | None = None,
    registration_next: bool = False,
    repeated_registrations: bool = False,
    db: Session = Depends(get_db),
):
    if open_product_id:
        return redirect_with_message(f"/products/{open_product_id}?edit=1")
    if registration_next:
        return redirect_with_message("/products/new")
    all_products = crud.list_products(db)
    for product in all_products:
        prepare_product_row(product)

    def matches_text_and_status(product) -> bool:
        registration_numbers = ", ".join(
            certificate.registration_number
            for certificate in product.registration_certificate_rows
        )
        return (
            contains_search(normalized_text(search), *product_search_names(product))
            or contains_search(
                search,
                product.product_code,
                crud.product_dosage_form_name(product),
                product.authorization_number,
                registration_numbers,
                product.comment,
            )
        ) and (
            not status_filter
            or normalize_product_status(product.display_status) == status_filter
        )

    rows = [
        row for row in build_product_register(all_products)
        if (not repeated_registrations or any(registration.repeated for registration in row.registrations))
        and any(
            matches_text_and_status(product) and (not partner_id or partner_id in product.partner_link_ids)
            for product in row.products
        )
    ]
    unlinked_products = [
        product
        for product in all_products
        if not repeated_registrations and matches_text_and_status(product) and not product.has_partner_links
    ]
    filters = {
        "search": search or "",
        "status_filter": status_filter or "",
        "partner_id": partner_id or "",
        "include_archived": include_archived,
        "repeated_registrations": repeated_registrations,
        "active": repeated_registrations or active_filters(
            search=search,
            status_filter=status_filter,
            partner_id=partner_id,
        ),
    }
    return templates.TemplateResponse(
        request,
        "products.html",
        {
            "request": request,
            "product_rows": rows,
            "partners": crud.list_partners(db),
            "unlinked_products": unlinked_products,
            "status_options": ["registration_active", "inactive", *PRODUCT_STATUS_OPTIONS[1:]],
            "filters": filters,
            "total_count": len(all_products),
            "filtered_count": len(rows),
            "card_count": sum(len(row.products) for row in rows),
            "message": request.query_params.get("message"),
            "error": request.query_params.get("error"),
            "validation": request.query_params.get("validation"),
            "active_page": "products",
            "created_product": next(
                (product for product in all_products if product.id == created_product_id), None
            ),
        },
    )


@router.get(
    "/products/new", response_class=HTMLResponse,
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
def new_product_page(
    request: Request,
    search: str = "",
    substance_id: str = "",
    register_inn: bool = False,
    registered: str = "",
    partner_id: str = "",
    onboarding_id: str = "",
    db: Session = Depends(get_db),
):
    substance = crud.get_substance(db, substance_id) if substance_id else None
    onboarding = product_onboarding(db, onboarding_id)
    return render_product_setup(
        request, db, substance, registered,
        search=search.strip(), register_inn=register_inn,
        values={"mah_partner_id": onboarding.partner_id if onboarding else partner_id},
        onboarding=onboarding,
        validation="Substance not found." if substance_id and not substance else request.query_params.get("validation"),
    )


def product_onboarding(db, wizard_id):
    if not wizard_id:
        return None
    wizard = crud.get_partner_onboarding_wizard(db, wizard_id)
    if not wizard or not wizard.partner or wizard.partner.is_deleted:
        raise HTTPException(status_code=404, detail="Partner onboarding not found.")
    return wizard


def render_product_setup(
    request, db, substance, registered, *, search="", register_inn=False,
    values, validation=None, status_code=200, onboarding=None,
):
    context = product_setup_context(
        db, substance, registered, search=search, register_inn=register_inn,
        values=values, onboarding=onboarding,
    )
    if onboarding:
        from app.routers.partner_onboarding import render_step

        return render_step(
            request, db, onboarding, 4,
            product_setup=context, validation=validation, status_code=status_code,
        )
    return templates.TemplateResponse(request, "product_new.html", {
        **context,
        "active_page": "products",
        "message": request.query_params.get("message"),
        "validation": validation,
        "error": request.query_params.get("error"),
    }, status_code=status_code)


def product_setup_context(
    db, substance=None, registered="", *, search="", register_inn=False, values, onboarding=None,
):
    substances = crud.list_substances(db)
    if not substance and search and not register_inn and "active_substance_id" not in values:
        query = normalized_text(search)
        matches = [
            row for row in substances
            if contains_search(query, normalized_text(row.substance_name), normalized_text(row.inn_name))
        ]
        if len(matches) == 1:
            substance = matches[0]
    registered = registered if registered in {"yes", "no"} else ""
    requested_step = values.get("setup_step")
    setup_steps = PRODUCT_SETUP_STEPS[1:] if onboarding else PRODUCT_SETUP_STEPS
    if requested_step not in setup_steps or (requested_step == "ru" and registered == "no"):
        requested_step = "inn" if register_inn or search or (substance and not registered) else setup_steps[0]
    dates = substance.international_registration_dates if substance else []
    date_id = values.get("international_registration_date_id")
    date_choice = next((row for row in dates if row.id == date_id), None)
    if date_id is None and len(dates) == 1:
        date_choice = dates[0]
    return {
        "substance": substance,
        "search": search,
        "register_inn": register_inn,
        "registered": registered,
        "setup_step": requested_step,
        "setup_steps": setup_steps,
        "onboarding": onboarding,
        "date_choice": date_choice,
        "wizard_substances": substances,
        "partners": [] if onboarding else crud.list_partners(db),
        "contracts": [] if onboarding else crud.list_contracts(db),
        "dosage_forms": crud.list_active_dosage_forms(db),
        "document_types": PRODUCT_SETUP_DOCUMENTS,
        "values": values,
    }


async def product_setup_form_data(request: Request) -> FormData:
    return await request.form()


def foreign_name_rows(countries, names):
    return [
        {"country": country.strip(), "name": name.strip()}
        for country, name in zip_longest(countries, names, fillvalue="")
        if isinstance(country, str) and isinstance(name, str) and (country.strip() or name.strip())
    ]


def validated_foreign_names(rows):
    seen = set()
    result = []
    for row in rows:
        country, name = row["country"], row["name"]
        if not country or not name:
            raise ValueError("Enter both the country and its trade name.")
        if normalized_text(country) in {"ru", "rus", "рф", "россия", "российская федерация", "russia", "russian federation"}:
            raise ValueError("Enter the Russian trade name in the main field.")
        key = (normalized_text(country), normalized_text(name))
        if key not in seen:
            result.append(schemas.ForeignTradeName(country=country, name=name))
            seen.add(key)
    return result


def product_setup_agreement_rows(values):
    rows = {}
    for key, value in values.items():
        field, _, number = key.partition("_row_")
        if field in {"contract", "addendum"} and number.isascii() and number.isdecimal():
            row = rows.setdefault(number, {"contract_id": "", "addendum_id": ""})
            row[f"{field}_id"] = value
    return list(rows.values())


def product_setup_contracts(db, partner_id, rows):
    selected = {}
    for row in rows:
        contract_id, addendum_id = row["contract_id"], row["addendum_id"]
        if not (contract_id or addendum_id):
            continue
        contract = crud.get_contract(db, contract_id)
        if not contract or contract.partner_id != partner_id or contract.contract_type != "pharmacovigilance_agreement":
            raise ValueError("Choose a pharmacovigilance agreement of the selected DRA.")
        selected[contract.id] = contract
        if addendum_id:
            addendum = crud.get_contract(db, addendum_id)
            if (not addendum or addendum.partner_id != partner_id
                    or addendum.contract_type != "additional_agreement" or addendum.parent_contract_id != contract.id):
                raise ValueError("Choose an additional agreement of the selected contract.")
            selected[addendum.id] = addendum
    return selected.values()


@router.post(
    "/products/new",
    dependencies=[Depends(require_any_permission("manage_reference_data", "create")), Depends(require_csrf)],
)
@atomic_write
def create_product_setup(
    request: Request,
    form: FormData = Depends(product_setup_form_data),
    db: Session = Depends(get_db),
):
    values = {key: value.strip() for key, value in form.items() if isinstance(value, str)}
    values["foreign_trade_names"] = foreign_name_rows(form.getlist("foreign_country"), form.getlist("foreign_name"))
    if values.get("onboarding_id"):
        lock_snapshot_inputs(db, ("Partner", "PartnerOnboardingWizard", "Product"))
    onboarding = product_onboarding(db, values.get("onboarding_id"))
    if onboarding:
        values["mah_partner_id"] = onboarding.partner_id
    values["agreements"] = [] if onboarding else product_setup_agreement_rows(values)

    def fields(key):
        return values.get(key, "")

    onboarding_next_step = 5 if fields("save_action") == "save_to_services" else 4
    files = {key: value for key, value in form.items() if isinstance(value, UploadFile) and value.filename}
    not_applicable = not onboarding and fields("pv_contract_not_applicable") == "true"
    has_agreements = not not_applicable and any(
        row["contract_id"] or row["addendum_id"] for row in values["agreements"]
    )
    if has_agreements:
        require_any_permission("manage_reference_data", "edit")(request)
    entered_date = fields("entered_registration_date")
    date_scope = fields("registration_date_scope")
    share_date = bool(entered_date) and date_scope == "substance"
    if share_date:
        require_any_permission("manage_reference_data", "edit")(request)
    if entered_date:
        inputs = ("Product", "ProductSubstance", "Substance", "SubstanceRegistrationDate")
        lock_snapshot_inputs(db, (*inputs, "Contract") if has_agreements else inputs)
    elif has_agreements:
        lock_snapshot_inputs(db, ("Contract", "Product"))
    substance = crud.get_substance(db, fields("active_substance_id"))
    registered = fields("registered")
    is_registered = registered == "yes"
    product_status = "registration_active" if is_registered else "registration_in_progress"
    try:
        if onboarding and fields("expected_onboarding_version"):
            require_version(onboarding, int(fields("expected_onboarding_version")))
        if not substance:
            raise ValueError("Choose an INN before adding a product.")
        if registered not in {"yes", "no"}:
            raise ValueError("Choose the product registration status.")
        if not fields("product_name"):
            raise ValueError("Product name is required.")
        date_id = fields("international_registration_date_id")
        if entered_date:
            if date_scope not in {"product", "substance"} or date_id:
                values["setup_step"] = "details"
                raise ValueError("Choose where to save the entered registration date.")
            try:
                registration_date = date.fromisoformat(entered_date)
            except ValueError as exc:
                values["setup_step"] = "details"
                raise ValueError("Enter a valid international registration date.") from exc
        else:
            registration_date = None
            dates = substance.international_registration_dates
            if not date_id and len(dates) == 1:
                date_id = dates[0].id
        partner = None
        if fields("mah_partner_id"):
            partner = crud.get_partner(db, fields("mah_partner_id"))
            if not partner or partner.is_deleted:
                raise ValueError("Selected partner was not found.")
        contracts = product_setup_contracts(db, fields("mah_partner_id"), values["agreements"]) if has_agreements else ()

        number = fields("registration_number") if is_registered else ""
        registration_file = files.get("ru_file") if is_registered else None
        registration_fields = ("registration_date", "valid_until", "country_code")
        if is_registered and not number and (registration_file or any(fields(key) for key in registration_fields)):
            raise ValueError("Registration certificate number is required.")

        history = {}
        documents = []
        for key, label, document_type, history_field in PRODUCT_SETUP_DOCUMENTS:
            if not is_registered and key == "psur":
                continue
            upload = files.get(f"{key}_file")
            document_date = optional_date(fields(f"{key}_date"))
            version = fields(f"{key}_version")
            if is_registered and history_field:
                marked = fields(history_field) == "true"
                if marked and (upload or document_date or version):
                    raise ValueError("Clear the document fields or remove the previously undeveloped mark.")
                history[history_field] = marked
            if upload or document_date or version:
                documents.append((label, document_type, upload, document_date, version))
        if registration_file or documents:
            require_any_permission("upload", "create", "manage_document_versions")(request)

        product = crud.create_product(db, schemas.ProductCreate(
            product_name=fields("product_name"),
            product_name_en=fields("product_name_en") or None,
            foreign_trade_names=validated_foreign_names(values["foreign_trade_names"]),
            active_substance_id=substance.id,
            international_registration_date_id=date_id,
            dosage_form_id=optional_int(fields("dosage_form_id")),
            strength=fields("strength"),
            mah_partner_id=fields("mah_partner_id"),
            authorization_number=number or None,
            authorization_country_code=fields("country_code").upper() if number else None,
            authorization_status=product_status,
            comment=fields("comment"),
            **history,
        ), pv_contract_not_applicable=not_applicable, entered_registration_date=registration_date,
            share_registration_date=share_date)
        for contract in contracts:
            crud.link_product_to_contract(db, product, contract)
        if number:
            certificate = crud.create_product_registration_certificate(db, schemas.ProductRegistrationCertificateCreate(
                product_id=product.id, registration_number=number, status=product_status,
                registration_date=optional_date(fields("registration_date")),
                valid_until=optional_date(fields("valid_until")),
                holder=partner.partner_name if partner else None, country_code=fields("country_code"),
                dosage_form=crud.product_dosage_form_name(product) or product.dosage_form,
                strength=product.strength,
            ))
            if registration_file:
                save_setup_document(
                    db, product, f"РУ {number}", "registration document", registration_file,
                    certificate.registration_date, "", "active", certificate=certificate,
                )
        for label, document_type, upload, document_date, version in documents:
            save_setup_document(
                db, product, label, document_type, upload, document_date, version,
                "active" if is_registered else "draft",
            )
        if onboarding:
            crud.update_partner_onboarding_wizard(
                db, onboarding,
                current_step=onboarding_next_step if onboarding.status != "completed" else None,
                completed_step=4,
            )
    except (ValueError, IntegrityError, OSError) as exc:
        db.rollback()
        validation = str(exc) if isinstance(exc, ValueError) else "Product could not be saved."
        return render_product_setup(
            request, db, substance, registered, values=values, validation=validation, status_code=422,
            onboarding=onboarding,
        )
    if onboarding:
        return redirect_with_message(
            f"/partner-onboarding/{onboarding.id}/step/{onboarding_next_step}", message="Препарат добавлен.",
        )
    return redirect_with_message(f"/products/{product.id}", message="Product saved.")


def save_setup_document(db, product, label, document_type, upload, document_date, version, status, *, certificate=None):
    stored = store_document_file(upload) if upload else {}
    crud.create_attachment(
        db,
        file_name=safe_display_name(upload.filename) if upload else label,
        document_title=label,
        attachment_type=document_type,
        related_object_type="ProductRegistrationCertificate" if certificate else "Product",
        related_object_id=certificate.id if certificate else product.id,
        registration_certificate_id=certificate.id if certificate else None,
        product_id=product.id,
        partner_id=product.mah_partner_id,
        mime_type=upload.content_type if upload else None,
        document_version=version or None,
        document_date=document_date,
        status=status,
        uploaded_by_user_id=crud.audit_user_id(db) if upload else None,
        **stored,
    )


@router.get(
    "/products/registrations/new",
    response_class=HTMLResponse,
    dependencies=[Depends(require_any_permission("edit", "manage_reference_data"))],
)
def new_product_registration_page(
    request: Request, product_id: str | None = None, db: Session = Depends(get_db)
):
    product = crud.get_product(db, product_id) if product_id else None
    if product and product.is_deleted:
        product = None
    return render_product_registration_form(request, db, product, missing_product=bool(product_id and not product))


def render_product_registration_form(
    request: Request,
    db: Session,
    product: models.Product | None,
    *,
    missing_product: bool = False,
    form_values: dict | None = None,
    validation: str | None = None,
    error: str | None = None,
):
    return templates.TemplateResponse(request, "product_registration_new.html", {
        "active_page": "product_registration_new",
        "product": product,
        "products": crud.list_products(db) if not product else [],
        "missing_product": missing_product,
        "registration_status_options": REGISTRATION_STATUS_OPTIONS,
        "replacement_options": crud.list_product_registration_certificates(db) if product else [],
        "registration_partner_ids": crud.registration_partner_ids,
        "form_values": form_values or {},
        "message": request.query_params.get("message"),
        "validation": validation or request.query_params.get("validation"),
        "error": error or request.query_params.get("error"),
    }, status_code=422 if validation else 409 if error else 200)


@router.get("/products/{product_id}", response_class=HTMLResponse)
def product_detail_page(
    product_id: str,
    request: Request,
    edit: bool = False,
    edit_registration: str = "",
    add_registration: bool = False,
    db: Session = Depends(get_db),
):
    product = crud.get_product(db, product_id)
    if not product or product.is_deleted:
        return redirect_with_message("/products", error="Product not found.")
    if add_registration and request.state.permission_codes.intersection({"edit", "manage_reference_data"}):
        return redirect_with_message(
            product_registration_form_url(product.id),
            message=request.query_params.get("message"),
            error=request.query_params.get("error"),
            validation=request.query_params.get("validation"),
        )
    edit = edit and not add_registration
    prepare_product_row(product)
    references = reference_documents(db, {product.id})
    card_context = product_card_context(db, product, references)
    registration_ids = {row.id for row in product.registration_certificate_rows}
    documents = [
        document for rows in card_context["card_documents"].values() for document in rows
        if document.product_id == product.id
        or (document.related_object_type == "Product" and document.related_object_id == product.id)
        or document.registration_certificate_id in registration_ids
    ]
    filter_partner = card_context["card_partner"]
    source_partner_id = request.query_params.get("partner_id") if request.query_params.get("psmf") == "1" else None
    if source_partner_id and source_partner_id not in crud.product_partner_ids(product):
        source_partner_id = None
    return templates.TemplateResponse(
        request,
        "product_detail.html",
        {
            "request": request,
            "active_page": "products",
            "product": product,
            "edit_mode": edit,
            "edit_registration": edit_registration,
            "psmf_partner_id": source_partner_id,
            "registration_form_url": product_registration_form_url(product.id),
            "partners": crud.list_partners(db) if edit else [],
            "contracts": crud.list_contracts(db, partner_id=filter_partner.id) if edit and filter_partner else [],
            "substances": crud.list_substances(db) if edit else [],
            "dosage_forms": crud.list_dosage_forms(db) if edit else [],
            "registration_rows": product.registration_certificate_rows,
            "replacement_options": crud.list_product_registration_certificates(db) if edit and
            request.state.permission_codes.intersection({"edit", "manage_reference_data"}) else [],
            "registration_partner_ids": crud.registration_partner_ids,
            "current_registration": product.current_registration,
            "registration_status_options": REGISTRATION_STATUS_OPTIONS,
            "status_options": PRODUCT_STATUS_OPTIONS,
            "documents_by_product": {product.id: documents},
            "current_safety_references": [row for row in references if row.active_revision],
            "message": request.query_params.get("message"),
            "error": request.query_params.get("error"),
            "validation": request.query_params.get("validation"),
            **card_context,
        },
    )


@router.post(
    "/products",
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
@atomic_write
def create_product_form(
    product_name: str = Form(...),
    dosage_form_id: str | None = Form(None),
    strength: str | None = Form(None),
    active_substance_id: str | None = Form(None),
    international_registration_date_id: str | None = Form(None),
    mah_partner_id: str | None = Form(None),
    authorization_number: str | None = Form(None),
    authorization_status: str | None = Form(None),
    comment: str | None = Form(None),
    registration_next: bool = Form(False),
    db: Session = Depends(get_db),
):
    form_url = "/products/new" if registration_next else "/products"
    if not product_name.strip():
        return redirect_with_message(form_url, validation="Product name is required.")
    try:
        product = crud.create_product(
            db,
            schemas.ProductCreate(
                product_name=product_name.strip(),
                dosage_form_id=optional_int(dosage_form_id),
                strength=strength,
                active_substance_id=active_substance_id,
                international_registration_date_id=international_registration_date_id,
                mah_partner_id=mah_partner_id,
                authorization_number=authorization_number,
                authorization_status=normalize_product_status(authorization_status),
                comment=comment,
            ),
        )
        if authorization_number and authorization_number.strip():
            crud.create_product_registration_certificate(
                db,
                schemas.ProductRegistrationCertificateCreate(
                    product_id=product.id,
                    registration_number=authorization_number.strip(),
                    status=normalize_product_status(authorization_status) or "active",
                    dosage_form=crud.product_dosage_form_name(product) or product.dosage_form,
                    strength=strength,
                    comment=comment,
                ),
            )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(form_url, validation=str(exc))
    except IntegrityError:
        db.rollback()
        return redirect_with_message(form_url, error="Product could not be saved.")
    if registration_next:
        return redirect_with_message(product_registration_form_url(product.id), message="Product saved.")
    return redirect_with_message(
        f"/products?created_product_id={product.id}", message="Product saved."
    )


@router.post(
    "/products/{product_id}/registrations",
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
@atomic_write
def create_product_registration_form(
    product_id: str,
    request: Request,
    registration_number: str = Form(...),
    registration_date: str | None = Form(None),
    valid_until: str | None = Form(None),
    status: str | None = Form("active"),
    holder: str | None = Form(None),
    country_code: str | None = Form(None),
    dosage_form: str | None = Form(None),
    strength: str | None = Form(None),
    comment: str | None = Form(None),
    detail_form: bool = Form(False),
    add_registration: bool = Form(False),
    expected_version: int = Form(..., gt=0),
    replacement_field: bool = Form(False),
    replaces: bool = Form(False),
    replaces_registration_id: str | None = Form(None),
    csrf: str = Form(""),
    db: Session = Depends(get_db),
):
    if replacement_field or replaces or replaces_registration_id:
        require_csrf(request, csrf)
    product = protect_record(db, models.Product, product_id, expected_version)
    target_url = product_return_url(product_id, detail_form, edit=True)
    form_values = dict(
        registration_number=registration_number,
        registration_date=registration_date,
        valid_until=valid_until,
        status=status or "active",
        holder=holder,
        country_code=country_code,
        dosage_form=dosage_form,
        strength=strength,
        comment=comment,
        replaces_registration_id=replaces_registration_id if replaces else None,
    )
    try:
        if replaces and not replaces_registration_id:
            raise ValueError("Выберите предыдущее регистрационное удостоверение.")
        registration_data = {
            **form_values,
            "registration_date": optional_date(registration_date),
            "valid_until": optional_date(valid_until),
        }
        if not (replacement_field or replaces):
            registration_data.pop("replaces_registration_id")
        certificate = crud.create_product_registration_certificate(
            db,
            schemas.ProductRegistrationCertificateCreate(product_id=product_id, **registration_data),
        )
    except ValueError as exc:
        db.rollback()
        if add_registration:
            return render_product_registration_form(request, db, product, form_values=form_values, validation=str(exc))
        return redirect_with_message(target_url, validation=str(exc))
    except IntegrityError:
        db.rollback()
        error = "Registration certificate could not be saved."
        if add_registration:
            return render_product_registration_form(request, db, product, form_values=form_values, error=error)
        return redirect_with_message(target_url, error=error)
    if add_registration:
        target_url = f"/products/{product_id}#registration-{certificate.id}"
    return redirect_with_message(target_url, message="Registration certificate saved.")


@router.post(
    "/products/registrations/{certificate_id}/edit",
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
def edit_product_registration_form(
    certificate_id: str,
    request: Request,
    registration_number: str = Form(...),
    registration_date: str | None = Form(None),
    valid_until: str | None = Form(None),
    status: str | None = Form("active"),
    holder: str | None = Form(None),
    country_code: str | None = Form(None),
    dosage_form: str | None = Form(None),
    strength: str | None = Form(None),
    comment: str | None = Form(None),
    detail_form: bool = Form(False),
    expected_version: int = Form(..., ge=1),
    replacement_field: bool = Form(False),
    replaces: bool = Form(False),
    replaces_registration_id: str | None = Form(None),
    csrf: str = Form(""),
    db: Session = Depends(get_db),
):
    if replacement_field or replaces or replaces_registration_id:
        require_csrf(request, csrf)
    certificate = crud.get_product_registration_certificate(db, certificate_id)
    if not certificate:
        return redirect_with_message("/products", error="Registration certificate not found.")
    require_version(certificate, expected_version)
    target_url = product_return_url(certificate.product_id, detail_form, edit=True)
    error_url = product_return_url(certificate.product_id, detail_form, edit=True)
    try:
        if replaces and not replaces_registration_id:
            raise ValueError("Выберите предыдущее регистрационное удостоверение.")
        replacement = {"replaces_registration_id": replaces_registration_id if replaces else None} if replacement_field or replaces else {}
        crud.update_product_registration_certificate(
            db,
            certificate,
            schemas.ProductRegistrationCertificateCreate(
                product_id=certificate.product_id,
                registration_number=registration_number,
                registration_date=optional_date(registration_date),
                valid_until=optional_date(valid_until),
                status=status or "active",
                holder=holder,
                country_code=country_code,
                dosage_form=dosage_form,
                strength=strength,
                comment=comment,
                **replacement,
            ),
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(error_url, validation=str(exc))
    except IntegrityError:
        db.rollback()
        return redirect_with_message(error_url, error="Registration certificate could not be saved.")
    return redirect_with_message(target_url, message="Registration certificate saved.")


@router.post(
    "/products/registrations/{certificate_id}/delete",
    dependencies=[Depends(require_any_permission("manage_reference_data", "soft_delete"))],
)
def delete_product_registration_form(
    certificate_id: str,
    request: Request,
    delete_reason: str | None = Form(None),
    detail_form: bool = Form(False),
    expected_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    certificate = crud.get_product_registration_certificate(db, certificate_id)
    if not certificate:
        return redirect_with_message("/products", error="Registration certificate not found.")
    require_version(certificate, expected_version)
    target_url = product_return_url(certificate.product_id, detail_form, edit=True)
    error_url = product_return_url(certificate.product_id, detail_form, edit=True)
    current_user = getattr(request.state, "current_user", None)
    try:
        crud.delete_product_registration_certificate(
            db,
            certificate,
            deleted_by_user_id=current_user.id if current_user else None,
            delete_reason=delete_reason,
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(error_url, validation=str(exc))
    return redirect_with_message(target_url, message="Registration certificate deleted.")


@router.post(
    "/products/{product_id}/edit",
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
def edit_product_form(
    product_id: str,
    product_name: str = Form(...),
    product_name_en: str | None = Form(None),
    edit_trade_names: bool = Form(False),
    foreign_country: list[str] | None = Form(None),
    foreign_name: list[str] | None = Form(None),
    dosage_form_id: str | None = Form(None),
    strength: str | None = Form(None),
    active_substance_id: str | None = Form(None),
    international_registration_date_id: str | None = Form(None),
    mah_partner_id: str | None = Form(None),
    authorization_number: str | None = Form(None),
    authorization_status: str | None = Form(None),
    comment: str | None = Form(None),
    detail_form: bool = Form(False),
    rmp_not_previously_developed: bool | None = Form(None),
    psur_not_previously_developed: bool | None = Form(None),
    expected_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    product = crud.get_product(db, product_id)
    if not product:
        return redirect_with_message("/products", error="Product not found.")
    require_version(product, expected_version)
    target_url = product_return_url(product_id, detail_form, edit=False)
    error_url = product_return_url(product_id, detail_form, edit=True)
    if not product_name.strip():
        return redirect_with_message(error_url, validation="Product name is required.")
    try:
        product_payload = {
            "product_name": product_name.strip(),
            "strength": strength,
            "mah_partner_id": mah_partner_id,
            "authorization_number": product.authorization_number,
            "authorization_status": product.authorization_status,
            "comment": comment,
        }
        if edit_trade_names:
            product_payload.update(
                product_name_en=product_name_en,
                foreign_trade_names=validated_foreign_names(foreign_name_rows(foreign_country or [], foreign_name or [])),
            )
        if rmp_not_previously_developed is not None:
            product_payload["rmp_not_previously_developed"] = rmp_not_previously_developed
        if psur_not_previously_developed is not None:
            product_payload["psur_not_previously_developed"] = psur_not_previously_developed
        if authorization_status is not None:
            product_status = normalize_product_status(authorization_status)
            if (
                product_status
                and product_status not in PRODUCT_STATUS_OPTIONS
                and product_status != normalize_product_status(product.authorization_status)
            ):
                raise ValueError("Invalid product status.")
            product_payload["authorization_status"] = product_status
        if dosage_form_id or product.dosage_form_id:
            product_payload["dosage_form_id"] = optional_int(dosage_form_id)
        else:
            product_payload["dosage_form"] = product.dosage_form
        product = crud.update_product(
            db,
            product,
            schemas.ProductCreate(**product_payload),
            commit=False,
        )
        crud.set_product_active_substance(
            db, product, active_substance_id,
            international_registration_date_id="" if international_registration_date_id == "none" else international_registration_date_id,
            commit=False,
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(error_url, validation=str(exc))
    except IntegrityError:
        db.rollback()
        return redirect_with_message(error_url, error="Product could not be saved.")
    return redirect_with_message(target_url, message="Product saved.")


@router.post(
    "/products/{product_id}/contract-links",
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
def link_product_contract_form(
    product_id: str,
    contract_id: str = Form(...),
    detail_form: bool = Form(False),
    expected_version: int = Form(..., ge=1),
    expected_contract_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    product = crud.get_product(db, product_id)
    if not product or product.is_deleted:
        return redirect_with_message("/products", error="Product not found.")
    contract = crud.get_contract(db, contract_id)
    if not contract:
        return redirect_with_message("/products", error="Contract not found.")
    require_version(product, expected_version)
    require_version(contract, expected_contract_version)
    target_url = product_return_url(product_id, detail_form, edit=True)
    error_url = product_return_url(product_id, detail_form, edit=True)
    try:
        scope_partner_id = product.mah_partner_id
        related_partners = crud.product_partner_ids(product)
        if not scope_partner_id and len(related_partners) == 1:
            scope_partner_id = next(iter(related_partners))
        if detail_form and not scope_partner_id:
            raise ValueError("Select a partner before linking a contract.")
        if scope_partner_id and contract.partner_id != scope_partner_id:
            raise ValueError("Choose a contract of this product's partner.")
        crud.link_product_to_contract(db, product, contract)
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(error_url, validation=str(exc))
    return redirect_with_message(target_url, message="Product saved.")


@router.post(
    "/products/{product_id}/partner-link",
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
def link_product_partner_form(
    product_id: str,
    mah_partner_id: str = Form(...),
    expected_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    product = crud.get_product(db, product_id)
    if not product or product.is_deleted:
        return redirect_with_message("/products", error="Product not found.")
    if not crud.get_partner(db, mah_partner_id):
        return redirect_with_message("/products", error="Partner not found.")
    require_version(product, expected_version)
    try:
        crud.update_product(
            db,
            product,
            schemas.ProductCreate(
                product_code=product.product_code,
                product_name=product.product_name,
                product_name_normalized=product.product_name_normalized,
                dosage_form=product.dosage_form,
                strength=product.strength,
                route=product.route,
                mah_partner_id=mah_partner_id,
                authorization_number=product.authorization_number,
                authorization_country_code=product.authorization_country_code,
                authorization_status=product.authorization_status,
                is_company_product=product.is_company_product,
            ),
        )
    except IntegrityError:
        db.rollback()
        return redirect_with_message("/products", error="Product could not be saved.")
    return redirect_with_message("/products", message="Product saved.")


@router.post(
    "/products/{product_id}/contract-links/{contract_id}/delete",
    dependencies=[Depends(require_any_permission("manage_reference_data", "edit"))],
)
def unlink_product_contract_form(
    product_id: str,
    contract_id: str,
    request: Request,
    detail_form: bool = Form(False),
    expected_version: int = Form(..., ge=1),
    expected_contract_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    product = crud.get_product(db, product_id)
    if not product or product.is_deleted:
        return redirect_with_message("/products", error="Product not found.")
    contract = crud.get_contract(db, contract_id)
    if not contract:
        return redirect_with_message("/products", error="Contract not found.")
    require_version(product, expected_version)
    require_version(contract, expected_contract_version)
    target_url = product_return_url(product_id, detail_form, edit=True)
    error_url = product_return_url(product_id, detail_form, edit=True)
    current_user = getattr(request.state, "current_user", None)
    try:
        crud.unlink_product_from_contract(
            db,
            product,
            contract,
            deleted_by_user_id=current_user.id if current_user else None,
        )
    except ValueError as exc:
        db.rollback()
        return redirect_with_message(error_url, validation=str(exc))
    return redirect_with_message(target_url, message="Product saved.")


@router.post(
    "/products/{product_id}/delete",
    dependencies=[Depends(require_any_permission("manage_reference_data", "soft_delete"))],
)
def delete_product_form(
    product_id: str,
    request: Request,
    delete_reason: str | None = Form(None),
    expected_version: int = Form(..., ge=1),
    db: Session = Depends(get_db),
):
    product = crud.get_product(db, product_id)
    if not product or product.is_deleted:
        return redirect_with_message("/products", error="Product not found.")
    require_version(product, expected_version)
    current_user = getattr(request.state, "current_user", None)
    crud.delete_product(
        db,
        product,
        deleted_by_user_id=current_user.id if current_user else None,
        delete_reason=delete_reason,
    )
    return redirect_with_message("/products", message="Product deleted.")


@router.get("/api/products", response_model=list[schemas.ProductRead])
def api_list_products(db: Session = Depends(get_db)):
    return crud.list_products(db)


@router.get(
    "/api/products/export.xlsx",
    dependencies=[Depends(require_permission("export"))],
)
def api_export_partner_products_xlsx(
    partner_id: str,
    db: Session = Depends(get_db),
):
    partner = crud.get_partner(db, partner_id)
    if not partner:
        raise HTTPException(status_code=404, detail="Partner not found.")
    return Response(
        crud.export_partner_products_xlsx(db, partner),
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": "attachment; filename=dra_product_list.xlsx"},
    )


@router.post(
    "/api/products",
    response_model=schemas.ProductRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_any_permission("manage_reference_data", "create"))],
)
def api_create_product(payload: schemas.ProductCreate, db: Session = Depends(get_db)):
    try:
        return crud.create_product(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
