"""Read-only partner reconciliation register and its filtered Excel export."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.orm import joinedload

from app.config import get_settings
from app.models import Partner, PartnerReconciliation
from app.reconciliation_excel import (
    column_name, content_types_xml, package_rels_xml, workbook_rels_xml, workbook_xml,
)


STATUS_LABELS = {
    "draft": "Черновик",
    "generated": "Форма подготовлена",
    "outlook_draft_created": "Черновик письма подготовлен",
    "sent": "Отправлена",
    "confirmed": "Подтверждена",
    "discrepancy": "Есть расхождения",
    "completed": "Завершена",
    "closed": "Закрыта",
    "error": "Ошибка",
}


@dataclass(frozen=True)
class ReconciliationJournalFilters:
    date_from: date | None = None
    date_to: date | None = None
    partner_id: str = ""
    status_filter: str = ""


def reconciliation_journal_filters(
    date_from: str = "", date_to: str = "", partner_id: str = "", status_filter: str = "",
) -> ReconciliationJournalFilters:
    try:
        start = date.fromisoformat(date_from) if date_from else None
        end = date.fromisoformat(date_to) if date_to else None
    except ValueError:
        raise HTTPException(422, "Укажите корректные даты сверки в формате ГГГГ-ММ-ДД.")
    if start and end and start > end:
        raise HTTPException(422, "Дата начала не может быть позже даты окончания.")
    if status_filter and status_filter not in STATUS_LABELS:
        raise HTTPException(422, "Неизвестный статус сверки.")
    return ReconciliationJournalFilters(start, end, partner_id, status_filter)


def reconciliation_journal_query(db, filters):
    query = (db.query(PartnerReconciliation)
             .join(PartnerReconciliation.partner)
             .options(joinedload(PartnerReconciliation.partner))
             .filter(PartnerReconciliation.is_deleted.is_(False), Partner.is_deleted.is_(False)))
    if filters.date_from:
        query = query.filter(PartnerReconciliation.reconciliation_date >= filters.date_from)
    if filters.date_to:
        query = query.filter(PartnerReconciliation.reconciliation_date <= filters.date_to)
    if filters.partner_id:
        query = query.filter(PartnerReconciliation.partner_id == filters.partner_id)
    if filters.status_filter:
        query = query.filter(PartnerReconciliation.reconciliation_status == filters.status_filter)
    return query.order_by(PartnerReconciliation.reconciliation_date.desc(),
                          PartnerReconciliation.created_at.desc(), PartnerReconciliation.id.desc())


def local_confirmation(value):
    if value is None:
        return None
    # SQLite returns naive timestamps even for DateTime(timezone=True); stored values are UTC.
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(ZoneInfo(get_settings().business_timezone))


HEADERS = ["Дата сверки", "Партнёр", "Начало периода сверки", "Конец периода сверки", "Статус",
           "Подготовил", "Сообщений нашей компании", "Сообщений партнёра", "Совпадений", "Расхождений",
           "Дата отправки", "Дата ответа", "Подтверждено", "Подтвердил", "Препараты", "Комментарии"]


def export_reconciliation_journal(records, filters, partner_name=""):
    generated = datetime.now(ZoneInfo(get_settings().business_timezone))
    filter_text = (
        f"Дата сверки: {filters.date_from.strftime('%d.%m.%Y') if filters.date_from else 'без нижней границы'}"
        f" — {filters.date_to.strftime('%d.%m.%Y') if filters.date_to else 'без верхней границы'}; "
        f"партнёр: {partner_name or filters.partner_id or 'все'}; "
        f"статус: {STATUS_LABELS.get(filters.status_filter, 'все')}. Границы включительно."
    )
    rows = [["Журнал сверки с партнёрами"], [filter_text],
            [f"Сформировано: {generated:%d.%m.%Y %H:%M} ({generated.tzinfo}); сверок: {len(records)}"],
            [], HEADERS]
    for record in records:
        confirmed = local_confirmation(record.confirmed_at)
        rows.append([
            record.reconciliation_date, record.partner.partner_name, record.period_start, record.period_end,
            STATUS_LABELS.get(record.reconciliation_status, record.reconciliation_status), record.prepared_by,
            record.our_case_count, record.partner_case_count, record.matched_count, record.discrepancy_count,
            record.sent_date, record.response_date, confirmed.replace(tzinfo=None) if confirmed else None,
            record.confirmed_by_user, record.products, record.comments,
        ])
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types_xml(1))
        archive.writestr("_rels/.rels", package_rels_xml())
        archive.writestr("xl/workbook.xml", workbook_xml([("Журнал сверки", rows)]))
        archive.writestr("xl/_rels/workbook.xml.rels", workbook_rels_xml(1))
        archive.writestr("xl/styles.xml", journal_styles_xml())
        archive.writestr("xl/worksheets/sheet1.xml", journal_worksheet_xml(rows))
    return output.getvalue()


def journal_cell_xml(reference, value, style=0):
    if value is None:
        return f'<c r="{reference}" s="{style}"/>'
    if isinstance(value, date):
        stamp = value if isinstance(value, datetime) else datetime.combine(value, datetime.min.time())
        serial = (stamp - datetime(1899, 12, 30)).total_seconds() / 86400
        style = 3 if isinstance(value, datetime) else 2
        return f'<c r="{reference}" s="{style}" t="n"><v>{serial}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{reference}" s="{style}" t="n"><v>{value}</v></c>'
    # Inline strings also keep partner names and comments beginning with '=' literal.
    value = escape(str(value))
    return f'<c r="{reference}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{value}</t></is></c>'


def journal_worksheet_xml(rows):
    cells = []
    for index, row in enumerate(rows, 1):
        style = 1 if index == 5 else (4 if index == 1 else 0)
        content = "".join(journal_cell_xml(f"{column_name(col)}{index}", value, style)
                          for col, value in enumerate(row, 1))
        height = ' ht="34" customHeight="1"' if index == 5 else ''
        cells.append(f'<row r="{index}"{height}>{content}</row>')
    widths = [15, 32, 18, 18, 28, 25, 18, 18, 14, 14, 17, 17, 23, 25, 40, 50]
    columns = "".join(f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>'
                      for i, width in enumerate(widths, 1))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:P{len(rows)}"/>'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="5" topLeftCell="A6" activePane="bottomLeft" state="frozen"/>'
        '</sheetView></sheetViews><sheetFormatPr defaultRowHeight="24"/>'
        f'<cols>{columns}</cols><sheetData>{"".join(cells)}</sheetData>'
        f'<autoFilter ref="A5:P{len(rows)}"/>'
        '<mergeCells count="3"><mergeCell ref="A1:P1"/><mergeCell ref="A2:P2"/>'
        '<mergeCell ref="A3:P3"/></mergeCells>'
        '<pageMargins left="0.3" right="0.3" top="0.5" bottom="0.5" header="0.2" footer="0.2"/>'
        '<pageSetup paperSize="8" orientation="landscape"/>'
        '</worksheet>'
    )


def journal_styles_xml():
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<numFmts count="2"><numFmt numFmtId="164" formatCode="dd.mm.yyyy"/>'
        '<numFmt numFmtId="165" formatCode="dd.mm.yyyy hh:mm"/></numFmts>'
        '<fonts count="3"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="16"/><color rgb="FF18365E"/><name val="Calibri"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FF2459AC"/><bgColor indexed="64"/></patternFill></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="5">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>'
        '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '</styleSheet>'
    )
