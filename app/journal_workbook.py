"""Build journal values in the exact columns of the supplied Excel template."""
from collections import Counter
from datetime import datetime, time
from zoneinfo import ZoneInfo

from app.i18n import translate
from app.journal_template import export_template, template_headers


CARD_LABELS = {"pv": "ИСНР", "medical": "Медицинские запросы", "quality": "Качество", "other": "Другое"}
REQUEST_TYPES = {"medical_question": "Медицинский запрос", "followup": "Запрос дополнительной информации",
                 "regulatory": "Запрос регуляторного органа", "not_specified": "Вид запроса не указан"}
PRESETS = [("incoming", "Все входящие"), ("pv", "Все ИСНР"), ("medical", "Медицинские запросы"),
           ("quality", "Качество"), ("other", "Другое"), ("hotline", "Горячая линия"),
           ("email", "Почта"), ("new", "Новые / необработанные")]
CHANNEL_LABELS = {"email": "Почта", "hotline": "Горячая линия"}


def selected_cards(entry, filters):
    return [card for card in entry.cards if (not filters.route_kind or card.kind == filters.route_kind)
            and (filters.route_kind != "medical" or filters.request_type or card.request_type not in {"followup", "regulatory"})
            and (not filters.route_kind or not filters.status_filter or card.status == filters.status_filter)
            and (not filters.request_type or card.kind != "medical" or card.request_type == filters.request_type)]


def workspace_rows(entries, filters):
    return [(entry, card) for entry in entries for card in selected_cards(entry, filters)] if filters.route_kind else [
        (entry, None) for entry in entries]


def received_time(value):
    try:
        return time.fromisoformat(value) if value else None
    except ValueError:
        return value


def seriousness(value):
    return {"serious": "Да", "yes": "Да", "non_serious": "Нет", "not_serious": "Нет", "no": "Нет",
            "unknown": "Не оценено", "not_assessed": "Не оценено"}.get(value, value)


def workbook_sheets(entries, filters, language="ru"):
    # Column labels and worksheet names belong to the user's Russian template.
    tr = lambda value: translate(value, "ru")
    sheets = []
    if not filters.route_kind:
        rows = [[entry.number, entry.received_date, received_time(entry.received_time),
                 tr(CHANNEL_LABELS.get(entry.channel, entry.channel)), entry.sender, entry.partner_name,
                 entry.summary, tr(entry.status), getattr(entry, "responsible", ""),
                 "\n".join(card.number for card in entry.cards)] for entry in entries]
        sheets.append(("Входящие", [template_headers("Входящие"), *rows]))
    counts = Counter()
    for kind, title in CARD_LABELS.items():
        if filters.route_kind and filters.route_kind != kind:
            continue
        rows = []
        for entry in entries:
            for card in selected_cards(entry, filters):
                if card.kind != kind:
                    continue
                row = [card.number, entry.number, entry.received_date,
                       tr(CHANNEL_LABELS.get(entry.channel, entry.channel)), entry.partner_name,
                       "\n".join(card.product_names), card.summary, tr(card.status), card.responsible]
                if kind == "pv":
                    row += [tr(card.report_type), card.version, seriousness(card.seriousness), tr(card.validity_status)]
                elif kind == "medical":
                    row += [tr(REQUEST_TYPES.get(card.request_type, card.request_type)), tr(card.direction),
                            card.due_date, card.result, "\n".join(card.related_numbers)]
                elif kind == "quality":
                    row += [card.batch, card.due_date, card.result, "\n".join(card.related_numbers)]
                else:
                    row += [card.responsible, card.due_date, card.result]
                rows.append(row)
        counts[kind] = len(rows)
        sheets.append((title, [template_headers(title), *rows]))
    preset = dict(PRESETS).get(filters.preset or filters.route_kind, "Все входящие")
    partner = next((entry.partner_name for entry in entries if entry.partner_id == filters.partner_id), filters.partner_id)
    parameters = [template_headers("Параметры"),
        ["Сценарий", preset], ["Начало периода", filters.date_from], ["Конец периода", filters.date_to],
        ["Дата отбора", "Дата получения исходного входящего"], ["Границы периода", "Обе границы включительно"],
        ["Партнёр", partner or "Все партнёры, включая записи без партнёра"],
        ["Канал", CHANNEL_LABELS.get(filters.channel or filters.preset, filters.channel) or "Все каналы"],
        ["Статус", tr(filters.status_filter) or "Все статусы"],
        ["Обработка", "Обработка не начата" if filters.preset == "new" else "Все этапы"],
        ["Вид медицинского запроса", REQUEST_TYPES.get(filters.request_type, filters.request_type)
            or ("Все виды запросов" if filters.route_kind == "medical" else "Не применяется к общей выборке")],
        ["Единица основной строки", "Карточка выбранного направления" if filters.route_kind else "Входящее сообщение"],
        ["Версии ИСНР", "Текущая версия каждого случая"],
        ["Сформировано", datetime.now(ZoneInfo("Europe/Moscow"))], ["Часовой пояс", "Москва, UTC+03:00"],
        ["Входящих сообщений", len(entries)], ["Дочерних карточек", sum(counts.values())],
        ["ИСНР", counts["pv"]], ["Медицинских запросов", counts["medical"]],
        ["Обращений по качеству", counts["quality"]], ["Других обращений", counts["other"]],
        ["Версия шаблона", "0.1 — проект для обсуждения"],
        ["Источник данных", "Отфильтрованные записи базы данных"],
        ["Пустые ячейки", "Значение отсутствует в исходной записи. Нулём не заменяется."],
        ["Поиск", filters.search], ["Препарат (ID)", filters.product_id]]
    sheets.append(("Параметры", parameters))
    return sheets


def export_workspace(sheets):
    return export_template(sheets)
