from collections import defaultdict
from datetime import datetime, time, timezone

from sqlalchemy import func, or_, select

from app.case_numbering import business_timezone
from app.models import AuditTrail
from app.product_register import card_registrations, normalize_product_status
from app.psur_workspace import registration_key


REGISTRATION_FIELDS = {
    "registration_number": "Номер РУ",
    "status": "Статус РУ",
    "registration_date": "Дата регистрации",
    "valid_until": "Срок действия",
    "holder": "Держатель РУ",
    "country_code": "Страна",
    "dosage_form": "Лекарственная форма",
    "strength": "Дозировка",
    "comment": "Комментарий к РУ",
}
REGISTRATION_ACTIONS = {"create": "Добавлено в базу", "soft_delete": "Архивировано в базе"}


def matches_registration(scope, row_id, number, country):
    for item in scope:
        if item["key"] == row_id:
            return True
        scope_country = (item.get("country") or "").strip().upper()
        if scope_country and country and scope_country != country.strip().upper():
            continue
        if not item.get("registration") or registration_key(number, "") == registration_key(item["registration"], ""):
            return True
    return False


def report_registrations(db, plan, products, scope, *, include_audit, successors=()):
    by_product = defaultdict(list)
    for item in (*scope, *successors):
        by_product[item["product_id"]].append(item)
    zone = business_timezone()
    today = datetime.now(zone).date()
    current, previous, certificates = [], [], {}
    for product_id, selected in by_product.items():
        product = products.get(product_id)
        if product is None:
            continue
        for certificate in product.registration_certificates:
            country = certificate.country_code or product.authorization_country_code or ""
            if not matches_registration(selected, certificate.id, certificate.registration_number, country):
                continue
            certificates[certificate.id] = (product, certificate)
            previous_number = next((item.get("previous_registration") for item in selected
                                    if item["key"] == certificate.id and "previous_registration" in item), None)
            expired = certificate.valid_until and certificate.valid_until < today
            pending = certificate.registration_date and certificate.registration_date > today
            status = certificate.status
            if normalize_product_status(status) == "registration_active":
                if expired:
                    status = "Срок истёк"
                elif pending:
                    status = "Ещё не действует"
            row = dict(product=product, certificate=certificate, number=certificate.registration_number,
                       country=country, status=status, previous_registration=previous_number)
            if (
                not certificate.is_deleted and certificate.is_active
                and normalize_product_status(certificate.status) == "registration_active"
                and not pending and not expired
            ):
                current.append(row)
            elif not certificate.is_deleted and previous_number is None:
                previous.append(row)
        if not product.registration_certificates:
            for row in card_registrations(product):
                if row.status == "registration_active" and matches_registration(selected, None, row.number, row.country):
                    current.append(dict(product=product, certificate=None, number=row.number, country=row.country))
    for rows in (current, previous):
        rows.sort(key=lambda row: (row["product"].product_name.casefold(), row["number"].casefold()))
    start, end = plan.reporting_period_start, plan.reporting_period_end
    history = registration_history(db, certificates, start, end, zone) if include_audit and start and end else []
    return dict(current=current, previous=previous, history=history, has_period=bool(start and end))


def registration_history(db, certificates, start, end, zone):
    history = []
    for product, certificate in certificates.values():
        for event_date, label in (
            (certificate.registration_date, "Дата регистрации по РУ"),
            (certificate.valid_until, "Окончание срока действия по РУ"),
        ):
            if event_date and start <= event_date <= end:
                history.append(dict(date=event_date, product=product, certificate=certificate,
                                    label=label, old=None, new=None, status_change=False))
    if certificates:
        changed_at = func.coalesce(AuditTrail.changed_at, AuditTrail.timestamp)
        entries = db.scalars(
            select(AuditTrail).where(
                AuditTrail.entity_type == "ProductRegistrationCertificate",
                AuditTrail.entity_id.in_(certificates),
                AuditTrail.is_deleted.is_(False),
                changed_at >= datetime.combine(start, time.min, zone).astimezone(timezone.utc),
                changed_at <= datetime.combine(end, time.max, zone).astimezone(timezone.utc),
                or_(AuditTrail.field_name.in_(REGISTRATION_FIELDS), AuditTrail.action.in_(REGISTRATION_ACTIONS)),
            ).order_by(changed_at.desc(), AuditTrail.id)
        )
        for entry in entries:
            product, certificate = certificates[entry.entity_id]
            moment = entry.changed_at or entry.timestamp
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            action = REGISTRATION_ACTIONS.get(entry.action)
            history.append(dict(
                date=moment.astimezone(zone).date(), product=product, certificate=certificate,
                label=action or REGISTRATION_FIELDS[entry.field_name],
                old=entry.old_value if not action else None, new=entry.new_value if not action else None,
                status_change=entry.field_name == "status",
            ))
    history.sort(key=lambda row: row["date"], reverse=True)
    return history
