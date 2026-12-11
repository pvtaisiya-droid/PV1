"""Read-only views for activity, invoice preparation and manual handoff."""
from datetime import date
from decimal import Decimal
from urllib.parse import urlencode

from app import crud
from app.accounting_activity_report import SERVICE_CODES, SERVICE_LABELS, build_activity_report, previous_quarter_bounds, validate_period


def money(value):
    return f"{Decimal(str(value or 0)):,.2f}".replace(",", " ").replace(".", ",")


def selection(db, params):
    start, end = previous_quarter_bounds(date.today())
    year, quarter = params.get("year", ""), params.get("quarter", "")
    if year and quarter:
        try:
            start, end = crud.accounting_quarter_dates(int(year), int(quarter))
        except (ValueError, OverflowError):
            raise ValueError("Укажите корректные год и квартал.")
    try:
        start = date.fromisoformat(params.get("date_from") or start.isoformat())
        end = date.fromisoformat(params.get("date_to") or end.isoformat())
    except ValueError:
        raise ValueError("Укажите корректные даты периода.")
    validate_period(start, end)
    filters = {key: (params.get(key) or "").strip() for key in (
        "partner_id", "contract_id", "status", "responsible_user_id")}
    if filters["partner_id"] and not crud.get_partner(db, filters["partner_id"]):
        raise ValueError("Выбранный партнёр не найден.")
    if filters["contract_id"]:
        contract = crud.get_contract(db, filters["contract_id"])
        if not contract or (filters["partner_id"] and filters["partner_id"] != contract.partner_id):
            raise ValueError("Выберите договор выбранного партнёра.")
        filters["partner_id"] = contract.partner_id
    periods = crud.list_accounting_periods(db, **{k: v or None for k, v in filters.items()})
    # An overlapping quarter remains a whole invoice calculation, never prorated.
    periods = [p for p in periods if p.period_start <= end and p.period_end >= start]
    filters.update(date_from=start.isoformat(), date_to=end.isoformat())
    return start, end, filters, periods


def period_summary(period):
    lines = [line for line in period.lines if not line.is_deleted]
    total = sum((Decimal(str(line.contract_amount or 0)) for line in lines), Decimal(0))
    info = period.partner.accounting_info if period.partner else None
    if info and info.is_deleted:
        info = None
    warnings = []
    if not lines:
        warnings.append("Не добавлены услуги для счёта.")
    if any(line.contract_price is None or line.contract_price <= 0 for line in lines):
        warnings.append("Есть услуги без положительной цены: проверьте условия договора.")
    if not info or not info.legal_entity_name:
        warnings.append("Не указано юридическое лицо для выставления счёта.")
    if abs(total - Decimal(str(period.total_contract_amount or 0))) > Decimal("0.009"):
        warnings.append("Итог отличается от суммы строк. Пересчитайте расчёт.")
    if period.period_end > date.today():
        warnings.append("Квартал ещё не завершён; расчёт предварительный.")
    return {"period": period, "lines": lines, "total": total, "info": info, "warnings": warnings}


def workspace(db, params):
    start, end, filters, periods = selection(db, params)
    selected = params.getlist("service") if "services_selected" in params or params.getlist("service") else SERVICE_CODES
    report = build_activity_report(db, date_from=start, date_to=end, services=selected,
                                   partner_id=filters["partner_id"] or None)
    query = urlencode({**filters, "services_selected": "1", "service": list(report.selected_services)}, doseq=True)
    invoices = [period_summary(p) for p in periods]
    partner = crud.get_partner(db, filters["partner_id"]) if filters["partner_id"] else None
    return {"periods": periods, "invoices": invoices, "filters": filters, "report": report,
            "selected_partner": partner, "selection_query": query, "money": money,
            "ready_count": sum(p.status == "ready_for_accounting" for p in periods),
            "sent_count": sum(p.status == "sent_to_accounting" for p in periods),
            "review_count": sum(p.status not in {"ready_for_accounting", "sent_to_accounting"} for p in periods),
            "activity_default_date_from": start, "activity_default_date_to": end}


def handoff_text(summary, report):
    period, info, lines = summary["period"], summary["info"], summary["lines"]
    text = ["Задание на подготовку счёта", f"Партнёр: {period.partner.partner_name if period.partner else 'Не указан'}",
            f"Получатель счёта: {info.legal_entity_name if info and info.legal_entity_name else 'Уточнить'}",
            f"Договор: {period.contract.contract_number if period.contract else 'Не указан'}",
            f"Период: {period.period_start:%d.%m.%Y}–{period.period_end:%d.%m.%Y}",
            f"Статус расчёта: {crud.ACCOUNTING_STATUSES.get(period.status, period.status)}", "",
            "Фактическая активность по партнёру за период:"]
    for section in report.sections:
        text.append(f"• {SERVICE_LABELS[section.code]}: {len(section.rows)} записей")
    text.extend(["Активность приведена по партнёру; распределение по договору проверяется по составу счёта.",
                 "", "Состав счёта:"])
    for index, line in enumerate(lines, 1):
        text.append(f"{index}. {line.service.name if line.service else 'Услуга'}"
                    f"{(' / ' + line.product_or_inn) if line.product_or_inn else ''}: "
                    f"{line.quantity:g} {line.unit} × {money(line.contract_price)} = {money(line.contract_amount)}")
        if line.source:
            text.append(f"   Основание: {line.source}")
        if line.comment:
            text.append(f"   Комментарий: {line.comment}")
    if not lines:
        text.append("Услуги ещё не добавлены.")
    text.extend([f"Итого по строкам: {money(summary['total'])}",
                 "Валюта и порядок учёта НДС: уточнить по договору."])
    if info:
        text.extend([f"ИНН: {info.inn or 'Уточнить'}; КПП: {info.kpp or 'Уточнить'}",
                     f"Контакт для счетов: {info.billing_contact_name or 'Не указан'}",
                     f"E-mail для счетов: {info.billing_email or 'Не указан'}"])
        if info.comment:
            text.append(f"Порядок направления документов: {info.comment}")
    if period.comment:
        text.append(f"Комментарий к расчёту: {period.comment}")
    if summary["warnings"]:
        text.extend(["", "Перед выставлением проверить:"] + [f"• {warning}" for warning in summary["warnings"]])
    text.extend(["", "Приложить: Excel с расшифровкой расчёта и Excel с фактической активностью.",
                 "Номер и дата выставленного счёта фиксируются коллегами в Битриксе."])
    return "\n".join(text)
