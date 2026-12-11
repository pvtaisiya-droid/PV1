from collections import defaultdict
from datetime import timezone
from urllib.parse import urlencode

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app import models
from app.case_numbering import business_timezone
from app.product_register import normalized_text
from app.psur_workspace import report_label, version_documents
from app.rmp_model import RMP
from app.safety_reference import ATTACHMENT_OBJECT


DOCUMENT_GROUPS = (
    ("ru", "РУ"),
    ("smpc", "ОХЛП"),
    ("leaflet", "ЛВ"),
    ("instruction", "ИМП"),
    ("icsr", "ИСНР"),
    ("rmp", "ПУР"),
    ("psur", "ПООБ"),
)
DOCUMENT_TYPES = {
    "registration document": "ru", "ру": "ru",
    "smpc": "smpc", "охлп": "smpc",
    "pil": "leaflet", "лв": "leaflet",
    "pi": "instruction", "имп": "instruction",
    "icsr": "icsr", "иснр": "icsr",
    "risk management plan": "rmp", "rmp": "rmp", "пур": "rmp",
    "psur/pbrer": "psur", "psur": "psur", "пооб": "psur",
}


def product_card_context(db, product, references):
    product_id = product.id
    contracts = {
        row.id: row for row in [
            *product.contracts,
            *(link.contract for link in product.contract_links if not link.is_deleted and link.contract),
        ] if not row.is_deleted
    }
    partners = {
        row.id: row for row in [
            product.mah_partner,
            *(link.partner for link in product.partner_registration_links if not link.is_deleted),
            *(row.partner for row in contracts.values()),
        ] if row and not row.is_deleted
    }
    contacts = db.scalars(select(models.ContractContact).where(
        models.ContractContact.partner_id.in_(partners),
        models.ContractContact.is_deleted.is_(False),
        models.ContractContact.is_current.is_(True),
    ).order_by(models.ContractContact.is_primary.desc(), models.ContractContact.is_pv_contact.desc(),
               models.ContractContact.last_name, models.ContractContact.first_name)).all() if partners else []
    primary = partners.get(product.mah_partner_id)
    if not primary and len(partners) == 1:
        primary = next(iter(partners.values()))

    cases = db.scalars(select(models.Case).where(
        models.Case.is_deleted.is_(False),
        models.Case.case_products.any(
            (models.CaseProduct.product_id == product_id) & models.CaseProduct.is_deleted.is_(False)
        ),
    ).order_by(models.Case.created_at.desc())).all()
    plans = db.scalars(select(models.PSURPlan).options(
        selectinload(models.PSURPlan.documents),
        selectinload(models.PSURPlan.workspace_report).selectinload(models.PSURReport.versions),
    ).where(
        models.PSURPlan.is_deleted.is_(False),
        or_(models.PSURPlan.product_id == product_id, models.PSURPlan.psur_products.any(
            (models.PSURProduct.product_id == product_id) & models.PSURProduct.is_deleted.is_(False)
        )),
    ).order_by(models.PSURPlan.reporting_period_end.desc())).all()
    plan_links = []
    for plan in plans:
        report = plan.workspace_report
        url = f"/psur/reports/{report.number}" if report else f"/psur/{plan.id}"
        files = {
            row.id: (row.file_name, url) for row in plan.documents if not row.is_deleted
        }
        if report:
            for version in report.versions:
                for row in version_documents(report, version):
                    if row.file_path:
                        files[row.id] = (row.file_name, f"{url}/versions/{version.number}/files/{row.id}")
        plan_links.append((report_label(report) if report else plan.psur_type, url, plan.reporting_period_end, files.values()))
    rmp_links = [
        (version["number"], f"/rmp/{card.id}?{urlencode({'version': version['id']})}", card.inn, [
            (row["name"], f"/rmp/{card.id}/files/{row['id']}")
            for row in [*version.get("files", {}).values(), *version.get("materials", [])]
        ])
        for card in db.scalars(select(RMP).where(RMP.is_deleted.is_(False)).order_by(RMP.updated_at.desc()))
        for version in reversed(card.details.get("versions", []))
        if any(item.get("id") == product_id for item in version.get("scope", []))
    ]
    registration_ids = [row.id for row in product.registration_certificate_rows]
    case_ids = [row.id for row in cases]
    attachments = db.scalars(select(models.Attachment).where(
        models.Attachment.is_deleted.is_(False),
        models.Attachment.related_object_type.is_distinct_from(ATTACHMENT_OBJECT),
        or_(
            models.Attachment.product_id == product_id,
            (models.Attachment.related_object_type == "Product") & (models.Attachment.related_object_id == product_id),
            models.Attachment.registration_certificate_id.in_(registration_ids),
            (models.Attachment.related_object_type == "ProductRegistrationCertificate")
            & models.Attachment.related_object_id.in_(registration_ids),
            models.Attachment.case_id.in_(case_ids),
            (models.Attachment.related_object_type == "Case") & models.Attachment.related_object_id.in_(case_ids),
        ),
    ).order_by(models.Attachment.uploaded_at.desc())).all()
    documents = defaultdict(list)
    for row in attachments:
        category = DOCUMENT_TYPES.get(normalized_text(row.document_type or row.attachment_type), "other")
        if row.registration_certificate_id in registration_ids or (
            row.related_object_type == "ProductRegistrationCertificate" and row.related_object_id in registration_ids
        ):
            category = "ru"
        elif category == "other" and (
            row.case_id in case_ids or (row.related_object_type == "Case" and row.related_object_id in case_ids)
        ):
            category = "icsr"
        documents[category].append(row)
    references_by_kind = defaultdict(list)
    for row in references:
        references_by_kind[row.kind if row.kind in {"smpc", "leaflet", "instruction"} else "other"].append(row)

    parts = {
        "ru": len(registration_ids), "icsr": len(cases), "rmp": len(rmp_links), "psur": len(plan_links),
    }
    groups = [
        (key, title, parts.get(key, 0) + len(documents.get(key, ())) + len(references_by_kind.get(key, ())))
        for key, title in DOCUMENT_GROUPS
    ]
    if documents.get("other") or references_by_kind.get("other"):
        groups.append(("other", "Другие документы", len(documents["other"]) + len(references_by_kind["other"])))

    missing = [
        label for complete, label in [
            (product.product_name_en, "ТН на английском"),
            (any(link.substance and not link.is_deleted and not link.substance.is_deleted
                 for link in product.substance_links), "действующее вещество"),
            (product.dosage_form_name_ru, "лекарственная форма"),
            (product.strength, "дозировка"),
            (product.international_registration_date, "МДР"),
            (partners, "партнёр"),
            (contracts, "договор или ДС"),
            (contacts, "контактное лицо"),
            (registration_ids or product.authorization_number or product.display_status == "registration_in_progress", "РУ"),
        ] if not complete
    ]
    in_registration = product.display_status == "registration_in_progress"
    if in_registration or product.display_status == "registration_active":
        complete_by_history = {
            "rmp": product.rmp_not_previously_developed,
            "psur": product.psur_not_previously_developed or in_registration,
        }
        missing.extend(
            title for key, title, count in groups
            if key in {"smpc", "leaflet", "instruction", "rmp", "psur"}
            and not count and not complete_by_history.get(key)
        )
    updated = product.updated_at
    if updated:
        updated = (updated if updated.tzinfo else updated.replace(tzinfo=timezone.utc)).astimezone(business_timezone())

    return {
        "card_partners": partners,
        "card_partner": primary,
        "card_contracts": sorted(contracts.values(), key=lambda row: (row.contract_date, row.contract_number), reverse=True),
        "card_contacts": contacts,
        "card_groups": groups,
        "card_cases": cases,
        "card_plans": plan_links,
        "card_rmps": rmp_links,
        "card_documents": documents,
        "card_references": references_by_kind,
        "card_missing": missing,
        "card_updated": updated,
    }
