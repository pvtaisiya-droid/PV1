"""Partner records used by the linked PSMF annexes."""
from datetime import date
from urllib.parse import urlencode

from sqlalchemy import or_
from sqlalchemy.orm import selectinload

from app import crud, psur_workspace
from app.i18n import translate
from app.models import Attachment, ContractContact
from app.product_register import normalize_product_status


CONTACT_ANNEX = "Приложение А-3"
CONTACT_DOCUMENT_TYPES = ("PartnerResponsiblePerson", "ContractContact")
CONTRACT_ANNEX = "Приложение Б-3"
PRODUCT_ANNEX = "Приложение З-1"
PSUR_ANNEX = "Приложение З-4"


def as_date(value):
    return value.strftime("%d.%m.%Y") if value else ""


def source(title, register_url, headers, rows, links):
    return {
        "title": title, "register_url": register_url, "headers": headers,
        "rows": rows, "links": links,
    }


def current_pv_contacts(db, partner_id):
    return (
        db.query(ContractContact)
        .filter(
            ContractContact.partner_id == partner_id,
            ContractContact.is_deleted.is_(False),
            ContractContact.is_current.is_(True),
            ContractContact.is_pv_contact.is_(True),
        )
        .order_by(ContractContact.last_name, ContractContact.first_name, ContractContact.id)
        .all()
    )


def annex_contact_documents(db, partner_id):
    if not partner_id:
        return []
    return (
        db.query(Attachment)
        .join(ContractContact, ContractContact.id == Attachment.related_object_id)
        .options(selectinload(Attachment.versions), selectinload(Attachment.psmf_links))
        .filter(
            ContractContact.partner_id == partner_id,
            ContractContact.is_deleted.is_(False),
            ContractContact.is_current.is_(True),
            ContractContact.is_pv_contact.is_(True),
            Attachment.related_object_type.in_(CONTACT_DOCUMENT_TYPES),
            Attachment.is_deleted.is_(False),
            or_(Attachment.partner_id.is_(None), Attachment.partner_id == partner_id),
            or_(Attachment.psmf_annex_code.is_(None), Attachment.psmf_annex_code.in_(("", CONTACT_ANNEX))),
        )
        .order_by(Attachment.inclusion_order, Attachment.document_title, Attachment.id)
        .all()
    )


def contract_scope(db, partner_id):
    current = [contract for contract in crud.list_contracts(db, partner_id=partner_id) if contract.is_current]
    base_ids = {
        row.id for row in current
        if not row.parent_contract_id
        and (row.contract_type == "pharmacovigilance_agreement"
             or "фармаконадзор" in row.contract_type.casefold()
             or "postmarketing_pv" in row.content_kinds)
    }
    return [row for row in current if row.id in base_ids or row.parent_contract_id in base_ids]


def product_row(product):
    registration = crud.current_product_registration(product)
    status = normalize_product_status(product.authorization_status)
    if not status and registration:
        status = normalize_product_status(registration.status)
    return (
        product.product_name,
        product.dosage_form_name_ru or "",
        registration.registration_number if registration and registration.registration_number
        else product.authorization_number or "",
        translate(status, "ru") if status else "",
    )


def linked_annex_source(db, annex_code, partner_id):
    if not partner_id:
        return None
    partner_filter = urlencode({"partner_id": partner_id})
    if annex_code == CONTACT_ANNEX:
        contacts = current_pv_contacts(db, partner_id)
        return source(
            "Контактные лица", f"/contract-contacts?{partner_filter}",
            ["Контактное лицо", "Должность", "Электронная почта", "Рабочий телефон"],
            [(row.known_name or "Контакт", row.position or "", row.email or "", row.work_phone or "")
             for row in contacts],
            [f"/contract-contacts/{row.id}?psmf=1" for row in contacts],
        )

    if annex_code == CONTRACT_ANNEX:
        contracts = contract_scope(db, partner_id)
        return source(
            "Договоры и соглашения", f"/contracts?{partner_filter}",
            ["Номер договора", "Вид", "Дата", "Действует до"],
            [(row.contract_number, "Допсоглашение" if row.parent_contract_id else "Договор ФН",
              as_date(row.contract_date), as_date(row.valid_until) or "Бессрочно") for row in contracts],
            [f"/contracts?{partner_filter}&contract_id={row.id}&psmf=1#selected-contract-view-{row.id}"
             for row in contracts],
        )

    if annex_code == PRODUCT_ANNEX:
        contracts = contract_scope(db, partner_id)
        contract_ids = {row.id for row in contracts}
        product_ids = {product_id for row in contracts for product_id in row.product_ids}
        products = [
            product for product in crud.list_products_for_partner(db, partner_id)
            if not product.pv_contract_not_applicable and (
                product.id in product_ids
                or any(not link.is_deleted and link.partner_id == partner_id and link.contract_id in contract_ids
                       for link in product.partner_registration_links)
            )
        ]
        return source(
            "Препараты по договорам ФН", f"/products?{partner_filter}",
            ["Препарат", "Лекарственная форма", "Номер РУ", "Статус регистрации"],
            [product_row(row) for row in products],
            [f"/products/{row.id}?{partner_filter}&psmf=1" for row in products],
        )

    if annex_code == PSUR_ANNEX:
        entries = psur_workspace.workspace_register(db, holder_id=partner_id, plan_only=True)
        entries.sort(key=lambda entry: (entry["report"].plan.due_date_submission or date.max,
                                        entry["report"].number))
        rows, links = [], []
        for entry in entries:
            report = entry["report"]
            plan = report.plan
            products = ", ".join(dict.fromkeys(item["product_name"] for item in entry["scope"]))
            rows.append((entry["inn"], products, as_date(plan.reporting_period_start),
                         as_date(plan.reporting_period_end), as_date(plan.due_date_submission),
                         psur_workspace.status_label(report.status)))
            links.append(f"/psur/reports/{report.number}?psmf=1")
        return source(
            "ПООБ", "/psur?" + urlencode({"holder": partner_id}),
            ["МНН", "Препараты", "Период с", "Период по", "Срок подачи", "Статус"], rows, links,
        )

    return None
