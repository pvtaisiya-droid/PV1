"""Data and queries for the PSUR register and holder plans."""

import csv
import json
from collections import defaultdict
from datetime import date
from hashlib import sha256
from io import StringIO

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload, selectinload

from app import crud
from app.models import PSURFiling, PSURFilingReportFile, PSURPlan, PSURProduct, PSURReport, PSURReportEvent, PSURReportVersion, Product
from app.product_register import Registration, build_product_register, card_registrations, normalized_strength, normalized_text


STATUSES = {
    "planned": "В плане",
    "drafting": "В разработке",
    "submitted": "Отправлен",
    "rejected": "Отклонён",
    "accepted": "Принят",
    "archived": "Архив",
}
LEGACY_STATUS = {
    "approved": "Согласован",
    "data collection": "Сбор данных",
    "case selection": "Отбор случаев",
    "under review": "На проверке",
    "qa review": "На проверке качества",
}
PLAN_STATUS = {"planned": "Planned", "drafting": "Drafting", "submitted": "Submitted",
               "accepted": "accepted", "rejected": "rejected"}
PLAN_REASONS = (
    "Новый ЛП", "Новое РУ или лекарственная форма", "Изменение графика ДРУ",
    "Изменение состава отчёта", "Исправление данных", "Другое",
)
DELETE_REASONS = ("Дубликат", "Создан по ошибке", "Отчёт не требуется", "Другое")
REPORT_TYPES = {"PSUR": "ПООБ", "PBRER": "PBRER", "Local Safety Report": "РООБ"}
RETIRED_REGISTRATION_STATUSES = {"inactive", "archived", "cancelled", "replaced"}


def canonical_status(code):
    key = (code or "").strip().casefold()
    return "drafting" if key in LEGACY_STATUS else key


def report_stage(plan, report=None):
    return report.status if report else canonical_status(plan.status)


def filing_overdue(plan, report, today):
    deadline = plan.due_date_submission
    if not deadline:
        return False
    first = next((filing for filing in report.filings
                  if filing.submission.submission_status.casefold() in {"submitted", "acknowledged"}), None) if report else None
    if first:
        return first.filing_date > deadline
    return deadline < today and report_stage(plan, report) not in {"submitted", "accepted", "rejected", "archived"}


def internal_overdue(plan, report, today):
    return bool(plan.due_date_internal and plan.due_date_internal < today
                and report_stage(plan, report) in {"planned", "drafting"})


def status_label(code):
    key = (code or "").casefold()
    return STATUSES.get(key, LEGACY_STATUS.get(key, code or "—"))


def substance_name(substance):
    return (substance.inn_name or substance.substance_name) if substance else "—"


def report_kind(report):
    return REPORT_TYPES.get(report.plan.psur_type, report.plan.psur_type)


def report_label(report):
    kind = report_kind(report)
    if report.official_number:
        return f"{kind} № {report.official_number}"
    if report.status in {"accepted", "archived"}:
        return f"{kind} · номер на согласовании"
    return f"{kind} · номер на подтверждении"


VERSION_ATTACHMENT_TYPE = "Version Attachment"


def version_documents(report, version):
    """Return the primary report and the other active files of this version."""
    primary = version.document
    files = sorted(
        (row for row in report.plan.documents if not row.is_deleted
         and row.id != version.document_id and row.document_type == VERSION_ATTACHMENT_TYPE
         and row.version_number == str(version.number)),
        key=lambda row: ((row.uploaded_at or row.created_at).isoformat(), row.id),
    )
    if primary and not primary.is_deleted and primary.psur_plan_id == report.plan_id:
        files.insert(0, primary)
    return files


def version_upload_mode(report):
    status, version = report.status, report.latest
    if status == "rejected":
        return "next" if report.version_numbers else None
    if status not in {"planned", "drafting"}:
        return None
    if version and (any(row.version_id == version.id for row in report.filings) or (
        version.package and (version.package.manifest["purpose"] == "filing" or not version.package.decision)
    )):
        return None
    return "revision" if version and (version.document or version.status == "drafting") else "first"


def preparation_locked(report):
    latest = report.latest
    package = latest.package if latest else None
    return report.status in {"submitted", "accepted", "archived"} or bool(
        package and package.manifest["purpose"] == "approval" and not package.decision
    )


def preparation_url(report, section="cases"):
    return f"/psur/reports/{report.number}?tab=preparation&section={section}"


def case_decision(row):
    if (row.assessment_comment or "").startswith("Требует проверки:"):
        return "review"
    if row.case_included:
        return "include"
    return "exclude" if row.reason_excluded else "review"


def export_case_decisions_csv(plan: PSURPlan) -> bytes:
    labels = {"include": "Включён", "review": "На проверке", "exclude": "Исключён"}
    cases = sorted(
        (row.case.case_number if row.case else row.case_id, labels[case_decision(row)])
        for row in plan.psur_cases
        if not row.is_deleted
    )
    output = StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    writer.writerow(("Случай", "Решение"))
    for number, decision in cases:
        if number.lstrip().startswith(("=", "+", "-", "@")):
            number = "'" + number
        writer.writerow((number, decision))
    return output.getvalue().replace("\r\n", "\n").removesuffix("\n").encode("utf-8-sig")


def date_label(value):
    return value.strftime("%d.%m.%Y") if value else "—"


def period_label(report):
    plan = report.plan
    if not plan.reporting_period_start and not plan.reporting_period_end:
        return "Период не указан"
    return f"{date_label(plan.reporting_period_start)} — {date_label(plan.reporting_period_end)}"


def report_query():
    return (
        select(PSURReport)
        .join(PSURReport.plan)
        .where(PSURPlan.is_deleted.is_(False))
        .options(
            joinedload(PSURReport.holder),
            joinedload(PSURReport.plan).joinedload(PSURPlan.active_substance),
            joinedload(PSURReport.plan).joinedload(PSURPlan.product).joinedload(Product.mah_partner),
            joinedload(PSURReport.plan).selectinload(PSURPlan.psur_products)
            .joinedload(PSURProduct.product).joinedload(Product.mah_partner),
            selectinload(PSURReport.versions).joinedload(PSURReportVersion.document),
            selectinload(PSURReport.versions).joinedload(PSURReportVersion.receipt),
            selectinload(PSURReport.events).joinedload(PSURReportEvent.version),
            selectinload(PSURReport.filing_records).joinedload(PSURFiling.submission),
            selectinload(PSURReport.filing_records).joinedload(PSURFiling.version),
            selectinload(PSURReport.filing_records).joinedload(PSURFiling.receipt),
            selectinload(PSURReport.filing_records).joinedload(PSURFiling.report_document),
            selectinload(PSURReport.filing_records).selectinload(PSURFiling.additional_report_files)
            .joinedload(PSURFilingReportFile.document),
        )
        .order_by(PSURReport.number)
    )


def report_scope(report, products):
    if report.scope is not None:
        return report.scope
    if report.history_reference and report.plan.product:
        product = report.plan.product
        return [{"key": product.id, "product_id": product.id, "product_name": product.product_name,
                 "registration": "", "country": "", "form": ""}]
    legacy = defaultdict(list)
    for row in report.plan.psur_products:
        if not row.is_deleted and row.included_in_report:
            legacy[row.product_id].append(row)
    if report.plan.product_id:
        legacy.setdefault(report.plan.product_id, [])
    result = []
    for product_id, rows in legacy.items():
        product = products.get(product_id) or next((row.product for row in rows), report.plan.product)
        if not product:
            continue
        certificates = scope_choices(product)
        for row in rows or [None]:
            number = row.marketing_authorisation_number if row else None
            matches = [
                item for item in certificates
                if not number or registration_key(item["registration"], item["country"])
                == registration_key(number, item["country"])
            ]
            result.extend(matches or [scope_entry(product, None, number)])
    return list({scope_identity(item): item for item in result}.values())


def scope_source(report, scope):
    return report.scope_provenance or ("confirmed" if report.scope is not None else ("reconstructed" if scope else "unknown"))


def scope_identity(item):
    return item["product_id"], item["registration"], item["country"], item["form"]


def registration_key(number, country):
    return Registration(number, country.strip().upper(), None).key


def scope_history_key(item):
    if item["key"] != item["product_id"]:
        return item["product_id"], item["key"]
    return item["product_id"], registration_key(item["registration"], item["country"]), normalized_strength(item["form"])


def archived_scope_keys(products):
    replacements = {}
    for row in build_product_register(list(products.values())):
        preferred_id = row.preferred_product_id
        if not preferred_id and len(row.products) == 1 and row.products[0].is_active:
            preferred_id = row.products[0].id
        if not preferred_id:
            continue
        retired = []
        current = defaultdict(set)
        for product in row.products:
            statuses = {item.key: item.status for item in card_registrations(product)}
            for item in scope_choices(product):
                reg = registration_key(item["registration"], item["country"])
                country, _ = reg
                form = normalized_strength(item["form"])
                if not form:
                    continue
                signature = (country, form)
                status = statuses.get(reg)
                if product.id == preferred_id and status == "registration_active":
                    current[signature].add(scope_history_key(item))
                elif status in RETIRED_REGISTRATION_STATUSES:
                    retired.append((signature, scope_history_key(item)))
        for signature, old_key in retired:
            candidates = current[signature]
            if len(candidates) == 1:
                replacements[old_key] = next(iter(candidates))
    return replacements


def registration_successors(scope, products):
    if not scope:
        return []
    replacements = archived_scope_keys(products)
    selected = {scope_history_key(item) for item in scope}
    sources = {
        replacements[key]: item
        for item in scope
        if (key := scope_history_key(item)) in replacements and replacements[key] not in selected
    }
    return [
        {**item, "previous_registration": sources[key]["registration"]}
        for product_id in dict.fromkeys(key[0] for key in sources)
        for item in scope_choices(products[product_id])
        if (key := scope_history_key(item)) in sources
    ]


def report_holder(report, products):
    if report.holder:
        return report.holder
    product_ids = crud.psur_product_ids(report.plan)
    holders = {
        product.mah_partner
        for product in (products.get(pid) or next(
            (row.product for row in report.plan.psur_products if row.product_id == pid),
            report.plan.product if report.plan.product_id == pid else None,
        ) for pid in product_ids)
        if product and product.mah_partner
    }
    return next(iter(holders)) if len(holders) == 1 else None


def scope_entry(product, certificate, legacy_number=None):
    registration = legacy_number or product.authorization_number
    if certificate:
        registration = certificate.registration_number
    form = (certificate.dosage_form if certificate else None) or product.dosage_form_name_ru
    strength = (certificate.strength if certificate else None) or product.strength
    return {
        "key": certificate.id if certificate else product.id,
        "product_id": product.id,
        "product_name": product.product_name,
        "registration": registration or "",
        "country": (certificate.country_code if certificate else None) or product.authorization_country_code or "",
        "form": " · ".join(value for value in (form, strength) if value),
    }


def scope_choices(product):
    certificates = crud.product_registration_certificates(product)
    return [scope_entry(product, certificate) for certificate in certificates] or [scope_entry(product, None)]


def holder_catalog(products, holder_id):
    groups = {}
    for product in products.values():
        if not product.is_active or product.mah_partner_id != holder_id:
            continue
        for link in product.substance_links:
            substance = link.substance
            if link.is_deleted or not link.is_active or not substance or substance.is_deleted:
                continue
            if link.substance_role not in {"active", ""}:
                continue
            group = groups.setdefault(substance.id, {"id": substance.id, "name": substance_name(substance), "choices": []})
            group["choices"].extend(scope_choices(product))
    return dict(sorted(groups.items(), key=lambda item: normalized_text(item[1]["name"])))


def scope_key(holder_id, substance_id, start, end, scope):
    identity = (holder_id, substance_id, str(start), str(end), sorted(item["key"] for item in scope))
    return sha256(json.dumps(identity).encode("utf-8")).hexdigest()


def plan_subjects(entries, today, search="", status=""):
    subjects = defaultdict(list)
    for entry in entries:
        report, holder = entry["report"], entry["holder"]
        key = (holder.id, report.plan.active_substance_id) if holder else report.number
        subjects[key].append(entry)

    terms = normalized_text(search).split()
    rows = []
    for history in subjects.values():
        holder, inn = history[0]["holder"], history[0]["inn"]
        products = list(dict.fromkeys(item["product_name"] for entry in history for item in entry["scope"]))
        searchable = normalized_text(" ".join([
            inn, *products, holder.partner_name if holder else "", (holder.partner_code or "") if holder else "",
        ]))
        if not all(term in searchable for term in terms):
            continue

        active, sent, archive = [], [], []
        waiting = 0
        overdue = 0
        for entry in history:
            report = entry["report"]
            stage = report.status
            if stage == "submitted":
                waiting += 1
            if stage == "archived" or (stage in {"submitted", "accepted"} and not report.official_number
                                       and not report.version_numbers):
                archive.append(entry)
            elif stage in {"submitted", "accepted"}:
                sent.append(entry)
            else:
                active.append(entry)
                deadline = report.plan.due_date_submission
                overdue += bool(deadline and deadline < today)

        if (status == "overdue" and not overdue or status == "waiting" and not waiting
                or status == "unplanned" and active):
            continue
        active.sort(key=lambda entry: (
            entry["report"].plan.due_date_submission or date.max, entry["report"].number,
        ))
        sent.sort(key=_plan_period_order, reverse=True)
        archive.sort(key=_plan_period_order, reverse=True)
        rows.append({
            "anchor": f"periods-{history[0]['report'].number}", "holder": holder, "inn": inn,
            "substance_id": history[0]["report"].plan.active_substance_id, "products": products,
            "nearest": active[0] if active else None, "active": active, "sent": sent, "archive": archive,
            "overdue": overdue, "waiting": waiting, "entries": history,
            "next_due": active[0]["report"].plan.due_date_submission if active else None,
        })
    return sorted(rows, key=lambda row: (row["next_due"] or date.max, normalized_text(row["inn"])))


def _plan_period_order(entry):
    report = entry["report"]
    return report.plan.reporting_period_end or date.min, report.number


def workspace_register(db, holder_id="", substance_id="", product_id="", search="", plan_only=False, holder_search="",
                       *, include_history=False, include_archived=False):
    products = {product.id: product for product in crud.list_products(db)}
    replacements = archived_scope_keys(products) if include_history else None
    query = report_query()
    if plan_only:
        query = query.where(PSURPlan.psur_type != "Local Safety Report")
    if substance_id:
        query = query.where(PSURPlan.active_substance_id == substance_id)
    if holder_id:
        query = query.where(or_(PSURReport.holder_id.is_(None), PSURReport.holder_id == holder_id))
    terms = normalized_text(search).split()
    holder_terms = normalized_text(holder_search).split()
    matches = []
    for report in db.scalars(query):
        if report.duplicate_of:
            continue
        holder = report_holder(report, products)
        if holder_id and (not holder or holder.id != holder_id):
            continue
        if holder_terms and not matches_holder(holder, holder_terms, include_archived=include_archived):
            continue
        inn = substance_name(report.plan.active_substance)
        scope = report_scope(report, products)
        if (terms or product_id) and not any(
            (not product_id or item["product_id"] == product_id)
            and all(term in normalized_text(f"{item['product_name']} {inn}") for term in terms)
            for item in scope
        ):
            continue
        entry = {"report": report, "holder": holder, "scope": scope, "inn": inn}
        if replacements is not None:
            keys = (scope_history_key(item) for item in scope)
            entry["history_scope"] = frozenset(replacements.get(key, key) for key in keys)
        matches.append(entry)
    if include_history:
        by_number = {entry["report"].number: entry for entry in matches}
        for entry in matches:
            reference = by_number.get(entry["report"].history_reference)
            if reference and reference["holder"] == entry["holder"] and (
                reference["report"].plan.active_substance_id == entry["report"].plan.active_substance_id
            ):
                entry["history_scope"] = reference["history_scope"]
    return matches


def matches_holder(holder, terms, *, include_archived=False):
    if not holder or (holder.partner_type == "archive" and not include_archived):
        return False
    value = normalized_text(f"{holder.partner_name} {holder.partner_code}")
    return all(term in value for term in terms)


def add_event(db, report, version, actor_id, event_date, previous, note, filing=None):
    db.flush()
    db.add(PSURReportEvent(
        report_number=report.number, version_id=version.id if version else None,
        actor_id=actor_id, event_date=event_date, status_before=previous,
        status_after=version.status if version else report.status,
        file_name=version.document.file_name if version and version.document else None,
        filing_date=filing.filing_date if filing else None,
        receipt_name=filing.receipt.file_name if filing and filing.receipt else None,
        note=note,
    ))
