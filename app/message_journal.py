"""One message journal shared by the work queues and journal downloads.

Keep the existing export columns until the journal format is agreed. Both
registration workflows remain represented; a processing route is not a second
message. Filters are applied once, before pagination or serialization.
"""
import csv
import io
from dataclasses import dataclass, field
from datetime import date
from typing import Literal
from urllib.parse import urlencode

from fastapi import HTTPException
from sqlalchemy.orm import selectinload

from app import crud
from app.models import Case, CaseProduct, E2BTransmission, Product, SafetyReport, SafetyReportProduct
from app.reconciliation_excel import build_xlsx
from app.message_journal_cards import JournalCard, load_cards


ROUTE_LABELS = {"quality": "Quality complaints", "medical": "Medical requests",
                "pv": "Adverse events and special situations", "other": "Other messages"}
SECTIONS = {
    "/quality-complaints": ("quality", "quality_complaints", "Quality complaints"),
    "/medical-requests": ("medical", "medical_requests", "Medical requests"),
    "/other-messages": ("other", "other_messages", "Other messages"),
}
# Only explicitly classified historical messages participate in a route shortcut.
# Ambiguous/unclassified historical records remain in the complete journal.
LEGACY_ROUTES = {
    "quality": "quality", "quality_complaint": "quality", "quality_complaint_only": "quality",
    "medical": "medical", "medical_info": "medical", "medical_information": "medical",
    "medical_information_only": "medical", "other": "other",
    "pv": "pv", "adverse_event": "pv", "safety_message": "pv", "possible icsr": "pv",
}


@dataclass(frozen=True)
class JournalFilters:
    route_kind: str = ""
    search: str = ""
    partner_id: str = ""
    product_id: str = ""
    date_from: date | None = None
    date_to: date | None = None
    status_filter: str = ""
    channel: str = ""
    preset: str = ""
    request_type: str = ""

    def params(self):
        return {key: str(value) for key, value in vars(self).items() if value}

    def export_url(self, extension="xlsx"):
        query = urlencode(self.params())
        return f"/message-journal/export.{extension}" + (f"?{query}" if query else "")


def journal_filters(route_kind: Literal["", "quality", "medical", "pv", "other"] = "",
                    search: str = "", partner_id: str = "", product_id: str = "",
                    date_from: str = "", date_to: str = "", status_filter: str = "", channel: str = "",
                    preset: Literal["", "incoming", "pv", "medical", "quality", "other", "hotline", "email", "new"] = "",
                    request_type: Literal["", "medical_question", "followup", "regulatory", "not_specified"] = ""):
    try:
        start = date.fromisoformat(date_from) if date_from else None
        end = date.fromisoformat(date_to) if date_to else None
    except ValueError:
        raise HTTPException(422, "Укажите корректные даты периода.")
    if start and end and start > end:
        raise HTTPException(422, "Дата начала периода не может быть позже даты окончания.")
    if preset in ROUTE_LABELS:
        route_kind = preset
    elif preset:
        route_kind = ""
    return JournalFilters(route_kind, search.strip(), partner_id, product_id, start, end, status_filter,
                          channel, preset, request_type)


def normalize_channel(value):
    value = (value or "").strip().casefold()
    if value in {"email", "e-mail", "mail", "outlook", "почта", "электронная почта"}:
        return "email"
    if value in {"hotline", "hot_line", "hot line", "phone", "telephone", "горячая линия", "телефон"}:
        return "hotline"
    return value


@dataclass
class JournalEntry:
    number: str
    received_date: date | None
    partner_name: str
    product_names: list[str]
    route_kinds: tuple[str, ...]
    summary: str
    status: str
    href: str
    export_row: list
    partner_id: str | None
    product_ids: set[str]
    search_text: str
    created_at: object
    received_time: str = ""
    sender: str = ""
    channel: str = ""
    is_unprocessed: bool = False
    cards: list[JournalCard] = field(default_factory=list)


def journal_entries(db, filters=JournalFilters(), *, dosage_form_language="ru"):
    entries = []
    reports = crud.safety_reports_query(db).options(
        selectinload(SafetyReport.processing_routes),
        selectinload(SafetyReport.case).selectinload(Case.case_products).joinedload(CaseProduct.product)
        .joinedload(Product.dosage_form_ref),
        selectinload(SafetyReport.product_links).joinedload(SafetyReportProduct.product)
        .joinedload(Product.dosage_form_ref),
    ).all()
    case_ids = {report.case_id for report in reports if report.case_id}
    cases = {case.id: case for case in db.query(Case).filter(
        Case.id.in_(case_ids), Case.is_deleted.is_(False)).options(
            selectinload(Case.case_products).joinedload(CaseProduct.product).joinedload(Product.dosage_form_ref)).all()}
    requests = crud.list_incoming_requests(db)
    report_cards, request_cards = load_cards(db, reports, requests)
    rows = crud.incoming_request_export_rows(db, dosage_form_language=dosage_form_language, requests=requests)
    legacy_rows = {record.id: row for record, row in zip(requests, rows)}
    # E2B creates two storage records for one receipt. Only an explicit
    # transmission link can merge them; sharing a case alone is insufficient.
    mirrors = db.query(E2BTransmission.incoming_request_id, E2BTransmission.safety_report_id).filter(
        E2BTransmission.is_deleted.is_(False),
        E2BTransmission.safety_report_id.in_([report.id for report in reports])).all()
    source_rows = {report_id: dict(zip(crud.INCOMING_REQUEST_EXPORT_HEADERS, legacy_rows[request_id]))
                   for request_id, report_id in mirrors if request_id in legacy_rows}
    for report in reports:
        routes = [route for route in report.processing_routes if route.is_active and not route.is_deleted]
        kinds = tuple(kind for kind in ROUTE_LABELS if any(route.route_kind == kind for route in routes))
        case = cases.get(report.case_id) or (report.case if report.case and not report.case.is_deleted else None)
        if case and not any(route.route_kind == "pv" for route in report.processing_routes):
            kinds = tuple(kind for kind in ROUTE_LABELS if kind == "pv" or kind in kinds)
        products = list(report.linked_products)
        names = list(report.product_names)
        if case:
            for link in case.case_products:
                if link.is_deleted:
                    continue
                name = link.reported_product_name or (link.product.product_name if link.product else None)
                if name and name not in names:
                    names.append(name)
                if link.product and link.product not in products:
                    products.append(link.product)
        partner_name = report.partner.partner_name if report.partner else ""
        values = dict(source_rows.get(report.id, {}))
        values.update({
            "message number": report.safety_report_number, "received date": report.received_date,
            "created at": report.created_at, "status": report.triage_status,
            "triage status": report.triage_status, "validity status": "valid_icsr" if report.is_valid_icsr else "",
            "source type": report.source_type, "source name": report.sender_name or report.reporter_name or values.get("source name", ""),
            "channel": report.source_type, "message category": "; ".join(kinds),
            "partner code": (report.partner.partner_code or f"PARTNER{report.partner.id}") if report.partner else "UNASSIGNED",
            "partner": partner_name, "products": "; ".join(names),
            "dosage forms": "; ".join(dict.fromkeys(filter(None, (
                crud.product_dosage_form_name(product, dosage_form_language) for product in products)))),
            "possible ICSR": "yes" if case or "pv" in kinds else "",
            "seriousness": case.seriousness if case else "", "case number": case.case_number if case else "",
            "case creation status": "ИСНР создан" if case else "ИСНР не создан",
            "source text": report.original_text or report.raw_text or values.get("source text", ""),
        })
        entries.append(JournalEntry(
            report.safety_report_number, report.received_date, partner_name, names, kinds,
            report.raw_text or report.raw_subject or "", report.triage_status,
            f"/safety-reports/{report.id}/intake" + (f"?step={filters.route_kind}" if filters.route_kind else ""),
            [values.get(header) or "" for header in crud.INCOMING_REQUEST_EXPORT_HEADERS],
            report.partner_id, {product.id for product in products},
            " ".join(str(value or "") for value in [report.safety_report_number, report.raw_subject,
                report.raw_text, report.reporter_name, report.reporter_email, partner_name, *names,
            *(route.route_number for route in routes)]).casefold(), report.created_at,
            received_time=report.received_time.strftime("%H:%M") if report.received_time else "",
            sender=report.sender_name or report.reporter_name or values.get("source name", ""),
            channel=normalize_channel(report.source_type),
            is_unprocessed=report.triage_status in {"new", "not_started", "registered"}
                and not report.triaged_at and not report.triaged_by_user_id and not report.triage_comment,
            cards=report_cards[report.id],
        ))

    mirrored_requests = {identifier for identifier, _ in mirrors}
    for record, row in zip(requests, rows):
        if record.id in mirrored_requests:
            continue
        kinds = tuple(dict.fromkeys(LEGACY_ROUTES[value.casefold().strip()]
            for value in [record.message_category, record.request_type, record.triage_result]
            if value and value.casefold().strip() in LEGACY_ROUTES))
        partner_name = record.partner.partner_name if record.partner else ""
        entries.append(JournalEntry(
            record.message_number or "", record.received_date, partner_name, record.product_names, kinds,
            record.source_text, record.status, "/incoming-requests" + ("?" + urlencode({"search": record.message_number}) if record.message_number else ""),
            row, record.partner_id, set(record.product_ids),
            " ".join(str(value or "") for value in [record.message_number, record.source_text,
                record.reporter_name, record.reporter_contact, partner_name, *record.product_names]).casefold(),
            record.created_at, received_time=record.received_time or "",
            sender=record.source_name or record.reporter_name or "", channel=normalize_channel(record.channel or record.source_type),
            is_unprocessed=record.status in {"new", "not_started", "registered"}
                and record.triage_status in {"new", "not_started", "registered"} and not record.triaged_at
                and not record.triaged_by and not record.human_confirmed and not record.triage_comment,
            cards=request_cards[record.id],
        ))

    for entry in entries:
        entry.route_kinds = tuple(dict.fromkeys([*entry.route_kinds, *(card.kind for card in entry.cards)]))
        for card in entry.cards:
            entry.product_ids.update(card.product_ids)
            entry.product_names.extend(name for name in card.product_names if name not in entry.product_names)
        entry.search_text += " " + " ".join(card.number + " " + card.summary for card in entry.cards).casefold()
        if any(card.status and card.status not in {"new", "not_started", "registered"} for card in entry.cards):
            entry.is_unprocessed = False

    result = [entry for entry in entries
        if (not filters.route_kind or filters.route_kind in entry.route_kinds)
        and (filters.route_kind != "medical" or filters.request_type
             or not any(card.kind == "medical" for card in entry.cards)
             or any(card.kind == "medical" and card.request_type not in {"followup", "regulatory"} for card in entry.cards))
        and (not filters.search or filters.search.casefold() in entry.search_text)
        and (not filters.partner_id or filters.partner_id == entry.partner_id)
        and (not filters.product_id or filters.product_id in entry.product_ids)
        and (not filters.date_from or entry.received_date and entry.received_date >= filters.date_from)
        and (not filters.date_to or entry.received_date and entry.received_date <= filters.date_to)
        and (not filters.status_filter or (any(card.kind == filters.route_kind and card.status == filters.status_filter
                                               for card in entry.cards) if filters.route_kind else filters.status_filter == entry.status))
        and (not filters.channel or normalize_channel(filters.channel) == entry.channel)
        and (filters.preset not in {"hotline", "email"} or entry.channel == filters.preset)
        and (filters.preset != "new" or entry.is_unprocessed)
        and (not filters.request_type or any(card.kind == "medical" and card.request_type == filters.request_type
                                             for card in entry.cards))]
    return sorted(result, key=lambda entry: (entry.received_date or date.min, str(entry.created_at), entry.number), reverse=True)


def export_journal(db, filters=JournalFilters(), *, extension="xlsx", dosage_form_language="ru"):
    rows = [crud.INCOMING_REQUEST_EXPORT_HEADERS,
            *(entry.export_row for entry in journal_entries(db, filters, dosage_form_language=dosage_form_language))]
    if extension == "csv":
        output = io.StringIO()
        csv.writer(output).writerows(rows)
        return output.getvalue()
    return build_xlsx([("Safety message journal", rows)])
