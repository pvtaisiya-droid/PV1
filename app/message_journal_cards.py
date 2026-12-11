"""Read real direction cards without creating or reclassifying source records."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import or_
from sqlalchemy.orm import selectinload

from app.models import Case, CaseProduct, E2BTransmission, IncomingRequestCaseLink, Product, User


@dataclass
class JournalCard:
    kind: str
    number: str
    href: str
    summary: str = ""
    status: str = ""
    product_names: list[str] = field(default_factory=list)
    product_ids: set[str] = field(default_factory=set)
    due_date: date | None = None
    result: str = ""
    request_type: str = ""
    direction: str = ""
    responsible: str = ""
    batch: str = ""
    seriousness: str = ""
    version: int | None = None
    report_type: str = ""
    validity_status: str = ""
    related_numbers: list[str] = field(default_factory=list)


def stored_date(value):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value) if value else None
    except (ValueError, TypeError):
        return None


def case_card(case):
    products = [link for link in case.case_products if not link.is_deleted]
    return JournalCard(
        "pv", case.case_number, f"/cases/{case.id}",
        summary="; ".join(reaction.reported_term for reaction in case.reactions if not reaction.is_deleted)
                or case.narrative or "",
        status=case.workflow_status,
        product_names=list(dict.fromkeys(filter(None, (link.reported_product_name or
            (link.product.product_name if link.product else "") for link in products)))),
        product_ids={link.product_id for link in products if link.product_id},
        due_date=case.due_date, seriousness=case.seriousness or "", version=case.case_version,
        report_type=case.case_type or "",
        validity_status="valid_icsr" if case.safety_report and case.safety_report.is_valid_icsr else "",
        responsible=case.assigned_to.full_name or case.assigned_to.login if case.assigned_to else "",
    )


def load_cards(db, reports, requests):
    """Resolve explicit case links, including multiple cases in an imported package."""
    report_ids = {report.id for report in reports}
    request_ids = {record.id for record in requests}
    report_links, request_links = defaultdict(set), defaultdict(set)
    for report in reports:
        if report.case_id:
            report_links[report.id].add(report.case_id)
    for record in requests:
        if record.case_id:
            request_links[record.id].add(record.case_id)
    transmissions = db.query(E2BTransmission).filter(
        E2BTransmission.is_deleted.is_(False),
        or_(E2BTransmission.safety_report_id.in_(report_ids),
            E2BTransmission.incoming_request_id.in_(request_ids))).all()
    for transmission in transmissions:
        if transmission.case_id:
            if transmission.safety_report_id in report_ids:
                report_links[transmission.safety_report_id].add(transmission.case_id)
            if transmission.incoming_request_id in request_ids:
                request_links[transmission.incoming_request_id].add(transmission.case_id)
    for link in db.query(IncomingRequestCaseLink).filter(
            IncomingRequestCaseLink.incoming_request_id.in_(request_ids),
            IncomingRequestCaseLink.is_deleted.is_(False), IncomingRequestCaseLink.is_active.is_(True)).all():
        request_links[link.incoming_request_id].add(link.case_id)
    # A mirrored request may carry additional case links from the same receipt.
    for transmission in transmissions:
        if transmission.safety_report_id in report_ids:
            report_links[transmission.safety_report_id].update(request_links[transmission.incoming_request_id])
    linked_ids = set().union(*report_links.values(), *request_links.values())
    cases = db.query(Case).filter(Case.is_deleted.is_(False),
        or_(Case.id.in_(linked_ids), Case.safety_report_id.in_(report_ids))).options(
        selectinload(Case.case_products).joinedload(CaseProduct.product).joinedload(Product.dosage_form_ref),
        selectinload(Case.reactions), selectinload(Case.assigned_to)).all()
    by_id = {case.id: case for case in cases}
    for case in cases:
        if case.safety_report_id in report_ids:
            report_links[case.safety_report_id].add(case.id)
    all_product_ids = {identifier for report in reports for route in report.processing_routes
                       if not route.is_deleted and route.is_active
                       for identifier in (route.details or {}).get("product_ids", [])}
    products = {product.id: product.product_name for product in db.query(Product).filter(Product.id.in_(all_product_ids))}
    owners = {user.id: user.full_name or user.login or "" for user in db.query(User).filter(User.id.in_(
        {(route.details or {}).get(key, {}).get("owner_id") for report in reports for route in report.processing_routes
         for key in ("medical_workflow", "quality_workflow")})).all()}
    report_cards = {}
    for report in reports:
        routes = [route for route in report.processing_routes if not route.is_deleted and route.is_active]
        include_cases = any(route.route_kind == "pv" for route in routes) or not any(
            route.route_kind == "pv" for route in report.processing_routes)
        cards = [case_card(by_id[identifier]) for identifier in sorted(report_links[report.id])
                 if identifier in by_id] if include_cases else []
        for route in routes:
            if route.route_kind == "pv" and any(card.kind == "pv" for card in cards):
                continue
            details = route.details or {}
            product_ids = set(details.get("product_ids", [])) if details.get("products_overridden") else set(report.product_ids)
            names = [products[identifier] for identifier in product_ids if identifier in products]
            if not details.get("products_overridden"):
                names = report.product_names
            related = details.get("related_card_numbers") or []
            cards.append(JournalCard(
                route.route_kind, route.route_number,
                f"/medical-requests/{route.id}" if route.route_kind == "medical" and details.get("request_type") not in {"followup", "regulatory"}
                    else f"/quality-complaints/{route.id}" if route.route_kind == "quality"
                    else f"/safety-reports/{report.id}/intake?step={route.route_kind}",
                summary=details.get("question") or details.get("description") or details.get("event_text")
                    or "; ".join(details.get("complaints", [])) or report.raw_text or "",
                status=details.get("status") or report.triage_status, product_names=names, product_ids=product_ids,
                due_date=stored_date(details.get("due_date")), result=details.get("result") or details.get("action") or "",
                request_type=details.get("request_type") or "not_specified" if route.route_kind == "medical" else "",
                direction=details.get("direction") or "",
                responsible=owners.get(details.get("medical_workflow", {}).get("owner_id")) or owners.get(details.get("quality_workflow", {}).get("owner_id")) or details.get("responsible") or "",
                batch=details.get("batch") or "", seriousness=details.get("seriousness") or "",
                related_numbers=related if isinstance(related, list) else [str(related)],
            ))
        report_cards[report.id] = sorted(cards, key=lambda card: (card.kind, card.number))
    request_cards = {record.id: [case_card(by_id[identifier]) for identifier in sorted(request_links[record.id])
                                if identifier in by_id] for record in requests}
    return report_cards, request_cards
