"""Interval and cumulative post-marketing reactions for the PSUR annex."""
from collections import Counter
from dataclasses import dataclass, field
from io import BytesIO
import json
from itertools import groupby
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload, selectinload

from app import crud, meddra
from app.clinical_values import meaningful
from app.config import get_settings
from app.i18n import translate
from app.journal_template import REL, tag, write_cell, xml_bytes
from app.models import Case, CaseClinicalRecord, CaseProduct, Product, Reaction
from app.psur_workspace import case_decision, report_scope
from app.reconciliation_excel import column_name


TEMPLATE = Path(__file__).parent / "resources" / "psur_reactions_template.xlsx"
SUSPECT_ROLES = {"suspect", "interacting"}
RELATED_RESULTS = {"certain", "probable_likely", "possible", "definite", "probable", "related"}
SPONTANEOUS_SOURCES = {"spontaneous", "literature", "competent_authority", "regulatory_authority"}
SOLICITED_SOURCES = {
    "solicited", "non_interventional", "non_interventional_study", "patient_support_program",
    "market_research_program",
}
INVALID_XML = dict.fromkeys([*range(9), 11, 12, *range(14, 32), 0xFFFE, 0xFFFF])
CASE_SHEET_PATH = "xl/worksheets/sheet3.xml"
CASE_SHEET_ID = "rIdPSURCases"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"


@dataclass
class ListedCase:
    case: Case
    interval: bool
    cumulative: bool
    status: str = "На проверке"
    needs_review: bool = True

    def resolved(self, status):
        self.status = status
        self.needs_review = False


@dataclass
class Tabulation:
    interval_available: bool
    cumulative_available: bool
    counts: dict = field(default_factory=dict)
    review: list = field(default_factory=list)
    counted_cases: set = field(default_factory=set)
    automatically_matched: set = field(default_factory=set)
    cases: list[ListedCase] = field(default_factory=list)
    catalog_available: bool = True

    def note(self, case_number, reason, count=1):
        self.review.append((case_number, reason, count if case_number else None))


def catalog_for_export():
    base = meddra.local_catalog()
    english = get_settings().storage_root / "meddra-en"
    if english.is_dir():
        translated = meddra.catalog_at(english)
        if translated.language.casefold() != "english" or translated.version != base.version:
            raise ValueError("Для английских названий нужен английский выпуск MedDRA той же версии.")
        return translated
    return base


def reaction_source(case, records):
    kinds = {}
    for kind, code, data in records:
        value = data.get(code, {})
        if meaningful(value):
            kinds.setdefault(kind, set()).add(str(value["value"]))
    report_types = kinds.get("report", set())
    if records and any(kind == "report" for kind, _, _ in records):
        if report_types == {"1"}:
            return "spontaneous"
        if report_types == {"2"}:
            studies = kinds.get("study", set())
            if studies == {"1"}:
                return "interventional"
            if len(studies) == 1 and studies <= {"2", "3", "4", "5", "6"}:
                return "solicited"
        return None

    origin, case_type = (crud.normalized_status(value) for value in (case.report_type, case.case_type))
    # Older E2B imports set case_type to spontaneous even when source type is absent.
    if origin == "e2b":
        return None
    if {origin, case_type} & {"clinical_trial", "interventional"}:
        return "interventional"
    if origin in SOLICITED_SOURCES or case_type in SOLICITED_SOURCES:
        return "solicited"
    if origin in SPONTANEOUS_SOURCES or case_type in SPONTANEOUS_SOURCES:
        return "spontaneous"
    return None


def preferred_term(catalog, reaction):
    pt = reaction.meddra_pt_code
    llt = reaction.meddra_llt_code
    if llt:
        linked = catalog.llt_to_pt.get(llt)
        if not linked or (pt and pt != linked):
            return None
        if not pt and reaction.meddra_version and reaction.meddra_version != catalog.version:
            return None
        pt = linked
    if pt not in catalog.pt_terms:
        return None
    pt_name, soc = catalog.pt_terms[pt]
    if soc not in catalog.soc_names:
        return None
    return (soc, catalog.soc_names[soc], pt, pt_name)


def tally_reactions(db, plan, report, catalog):
    start, end, cutoff = plan.reporting_period_start, plan.reporting_period_end, plan.data_lock_point
    birth = report.international_birth_date if report else None
    interval_end = min(end, cutoff) if end and cutoff else None
    result = Tabulation(bool(start and interval_end and start <= interval_end),
                        bool(birth and cutoff and birth <= cutoff))
    result.catalog_available = catalog is not None
    if not result.interval_available:
        result.note("", "Interval: проверьте начало, конец периода и дату отсечения.")
    if not result.cumulative_available:
        result.note("", "Cumulative: проверьте МДР и дату отсечения.")
    if not result.interval_available and not result.cumulative_available:
        return result

    # Explicit report decisions override product matching. Scope-less plans can
    # still export linked and included cases.
    decisions = {row.case_id: case_decision(row) for row in plan.psur_cases if not row.is_deleted}
    scope = None
    if report:
        scope = report.scope if report.scope is not None else report_scope(report, {p.id: p for p in crud.list_products(db)})
    if not scope:
        result.note("", "Состав отчёта не определён. Использованы сохранённые решения по случаям.")
    lower = min(day for day, available in ((start, result.interval_available), (birth, result.cumulative_available)) if available)
    candidates = db.scalars(
        select(Case).where(Case.is_deleted.is_(False), or_(
            Case.initial_received_date.between(lower, cutoff), Case.initial_received_date.is_(None),
        )).options(
            joinedload(Case.safety_report),
            selectinload(Case.case_products).joinedload(CaseProduct.product).selectinload(Product.substance_links),
            selectinload(Case.case_products).selectinload(CaseProduct.drug_substances),
            selectinload(Case.reactions).selectinload(Reaction.assessments),
        ).order_by(Case.case_number, Case.id)
    ).all()
    clinical = {}
    for record in db.scalars(select(CaseClinicalRecord).where(
        CaseClinicalRecord.kind.in_(("report", "study")), CaseClinicalRecord.is_deleted.is_(False),
    )):
        code = "C.1.3" if record.kind == "report" else "C.5.4"
        clinical.setdefault(record.case_id, []).append((record.kind, code, json.loads(record.fields_json)))

    for case in candidates:
        decision = decisions.get(case.id)
        drugs = [drug for drug in case.case_products if not drug.is_deleted and drug.drug_role in SUSPECT_ROLES]
        match = crud.psur_scope_match(case, plan, scope, drugs=drugs) if scope and drugs else None
        if decision is None and not match:
            continue
        received = case.initial_received_date
        interval = bool(received and result.interval_available and start <= received <= interval_end
                        and (not birth or birth <= received))
        cumulative = bool(received and result.cumulative_available and birth <= received <= cutoff)
        if received and not interval and not cumulative:
            continue
        listed = ListedCase(case, interval, cumulative)
        result.cases.append(listed)
        if decision == "exclude":
            listed.resolved("Исключён по решению в ПООБ")
            continue
        if not crud.case_is_valid_for_psur(case):
            listed.status = "Требуется проверка статуса ИСНР"
            result.note(case.case_number, listed.status)
            continue
        if decision == "review" or (decision is None and match and not match[0]):
            listed.status = "Требуется проверка состава ПООБ"
            result.note(case.case_number, "Случай на проверке по составу отчёта.")
            continue
        if not received:
            listed.status = "Уточните дату первоначального получения."
            result.note(case.case_number, listed.status)
            continue
        if case.latest_received_date and case.latest_received_date > cutoff:
            listed.status = "Требуется версия на дату отсечения"
            result.note(case.case_number, "После даты отсечения получен follow-up. Проверьте версию случая на дату отсечения.")
            continue
        source = reaction_source(case, clinical.get(case.id, []))
        if source == "interventional":
            listed.resolved("Интервенционное исследование")
            continue
        if not source:
            listed.status = "Уточните тип сообщения или тип исследования."
            result.note(case.case_number, listed.status)
            continue
        reactions = [reaction for reaction in case.reactions if not reaction.is_deleted]
        if not reactions:
            listed.status = "В карточке отсутствуют структурированные реакции."
            result.note(case.case_number, listed.status)
            continue
        if catalog is None:
            listed.status = "Справочник MedDRA недоступен"
            continue
        eligible = set()
        if source == "solicited":
            for drug in drugs:
                matched = crud.psur_scope_match(case, plan, scope, drugs=[drug]) if scope else (True, "")
                if matched and matched[0]:
                    eligible.add(drug.id)
        issues = Counter()
        for reaction in reactions:
            serious = reaction.is_serious
            if serious is None:
                issues["Уточните серьёзность реакции."] += 1
                continue
            if source == "solicited":
                if not serious:
                    continue
                if not any(not row.is_deleted and row.case_product_id in eligible
                           and crud.normalized_status(row.relatedness) in RELATED_RESULTS for row in reaction.assessments):
                    issues["Проверьте причинную связь серьёзной реакции в запрошенном сообщении."] += 1
                    continue
            term = preferred_term(catalog, reaction)
            if not term:
                issues["Проверьте код MedDRA LLT/PT и версию словаря."] += 1
                continue
            columns = result.counts.setdefault(term, [0] * 6)
            offset = 4 if source == "solicited" else 0 if serious else 2
            columns[offset] += int(interval)
            columns[offset + 1] += int(cumulative)
            result.counted_cases.add(case.id)
            if decision is None:
                result.automatically_matched.add(case.id)
        for issue, count in issues.items():
            result.note(case.case_number, issue, count)
        if case.id in result.counted_cases:
            listed.status = "Частично учтён в сводке" if issues else "Учтён в сводке"
            listed.needs_review = bool(issues)
        elif issues:
            listed.status = "Требуется проверка реакций"
        else:
            listed.resolved("Нет реакций, подходящих для этой сводки")
    return result


def count_values(tabulation, counts):
    si, sc, ni, nc, qi, qc = counts
    i, c = tabulation.interval_available, tabulation.cumulative_available
    return [si if i else None, sc if c else None, ni if i else None, nc if c else None,
            sc + nc if c else None, qi if i else None, qc if c else None]


def summary_rows(tabulation):
    entries = sorted(tabulation.counts.items(), key=lambda item: (item[0][1].casefold(), item[0][0], item[0][3].casefold(), item[0][2]))
    grand = [0] * 6
    for (_, soc), terms in groupby(entries, key=lambda item: item[0][:2]):
        subtotal = [0] * 6
        for index, ((_, _, _, pt), counts) in enumerate(terms):
            yield 4, [soc if index == 0 else None, pt, *count_values(tabulation, counts)]
            subtotal = [a + b for a, b in zip(subtotal, counts)]
        yield 5, [None, None, *count_values(tabulation, subtotal)]
        grand = [a + b for a, b in zip(grand, subtotal)]
    totals = count_values(tabulation, grand)
    for window, indices in (("interval", (0, 2, 5)), ("cumulative", (1, 3, 4, 6))):
        if not tabulation.catalog_available or (
            not any(totals[index] for index in indices)
            and any(row.needs_review and (getattr(row, window) or not row.case.initial_received_date)
                    for row in tabulation.cases)
        ):
            for index in indices:
                totals[index] = None
    yield 6, [None, "Grand Total", *totals]


def populate_sheet(source, header_rows, rows):
    sheet = ET.fromstring(source)
    data = sheet.find(tag("sheetData"))
    prototypes = {int(row.get("r")): row for row in list(data)[header_rows:]}
    for row in prototypes.values():
        data.remove(row)
    for index, (style, values) in enumerate(rows, header_rows + 1):
        prototype = prototypes[style]
        row = ET.SubElement(data, tag("row"), {**prototype.attrib, "r": str(index)})
        for column, (cell, value) in enumerate(zip(prototype, values, strict=True), 1):
            output = ET.SubElement(row, tag("c"), {**cell.attrib, "r": f"{column_name(column)}{index}"})
            write_cell(output, value.translate(INVALID_XML) if isinstance(value, str) else value)
    return xml_bytes(sheet)


def case_sheet(source, cases, *, active):
    sheet = ET.fromstring(source)
    if active:
        sheet.find(f"{tag('sheetViews')}/{tag('sheetView')}").set("tabSelected", "1")
    data = sheet.find(tag("sheetData"))
    columns = sheet.find(tag("cols"))
    data.clear()
    columns.clear()
    headings = ("Номер ИСНР", "Первичное получение", "Последние сведения", "Страна",
                "Серьёзность", "Период ПООБ", "Статус в сводке")
    for idx, width in enumerate((28, 24, 24, 13, 22, 37, 62), 1):
        ET.SubElement(columns, tag("col"), min=str(idx), max=str(idx), width=str(width), customWidth="1")
    rows = [headings]
    for row in cases:
        case = row.case
        periods = [label for included, label in (
            (row.interval, "Отчётный"), (row.cumulative, "Накопительный"),
        ) if included]
        rows.append((case.case_number, case.initial_received_date and case.initial_received_date.isoformat(),
                     case.latest_received_date and case.latest_received_date.isoformat(), case.country_of_occurrence,
                     translate(case.seriousness, "ru"), " / ".join(periods), row.status))
    for idx, values in enumerate(rows, 1):
        record = ET.SubElement(data, tag("row"), r=str(idx), ht="29", customHeight="1")
        for col, value in enumerate(values, 1):
            cell = ET.SubElement(record, tag("c"), r=f"{column_name(col)}{idx}", s="22" if idx == 1 else "10")
            write_cell(cell, value.translate(INVALID_XML) if isinstance(value, str) else value)
    sheet.insert(list(sheet).index(data) + 1, ET.Element(tag("autoFilter"), ref=f"A1:G{len(rows)}"))
    return xml_bytes(sheet)


def add_case_sheet_parts(template, cases, *, active):
    workbook = ET.fromstring(template.read("xl/workbook.xml"))
    sheets = workbook.find(tag("sheets"))
    if active:
        views = ET.Element(tag("bookViews"))
        ET.SubElement(views, tag("workbookView"), activeTab="2")
        workbook.insert(list(workbook).index(sheets), views)
    ET.SubElement(sheets, tag("sheet"),
                  {"name": "Перечень ИСНР", "sheetId": "3", f"{{{REL}}}id": CASE_SHEET_ID})
    relations = ET.fromstring(template.read("xl/_rels/workbook.xml.rels"))
    ET.SubElement(relations, f"{{{PKG_REL}}}Relationship", Id=CASE_SHEET_ID,
                  Target=f"/{CASE_SHEET_PATH}", Type=f"{REL}/worksheet")
    content_types = ET.fromstring(template.read("[Content_Types].xml"))
    ET.SubElement(content_types, f"{{{CONTENT_TYPES}}}Override", PartName=f"/{CASE_SHEET_PATH}",
                  ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml")
    return {
        "xl/workbook.xml": xml_bytes(workbook),
        "xl/_rels/workbook.xml.rels": xml_bytes(relations),
        "[Content_Types].xml": xml_bytes(content_types),
        CASE_SHEET_PATH: case_sheet(template.read("xl/worksheets/sheet2.xml"), cases, active=active),
    }


def export_postmarketing_reactions(db, plan, report):
    try:
        catalog = catalog_for_export()
        catalog_note = f"MedDRA {catalog.version} · {catalog.language}"
    except ValueError as exc:
        catalog = None
        catalog_note = f"Сводка MedDRA недоступна. {exc}"
    data = tally_reactions(db, plan, report, catalog)
    review = [
        (None, catalog_note, None),
        (None, f"Интервал {plan.reporting_period_start or '—'} — {plan.reporting_period_end or '—'}", None),
        (None, f"МДР {report.international_birth_date if report and report.international_birth_date else '—'} · Дата отсечения {plan.data_lock_point or '—'}", None),
        (None, "Учтено случаев", len(data.counted_cases)),
        (None, "Карточек на листе «Перечень ИСНР»", len(data.cases)),
        (None, "Карточек, требующих проверки для сводки", sum(row.needs_review for row in data.cases)),
        (None, "Из них подобраны по составу отчёта без сохранённого решения", len(data.automatically_matched)),
        (None, "Подсчитаны записи реакций по дате первоначального получения ИСНР.", None),
        (None, "Источник накопительных данных — доступные ИСНР в PV1.", None),
        *data.review,
    ]
    output = BytesIO()
    with ZipFile(TEMPLATE) as template, ZipFile(output, "w") as archive:
        parts = add_case_sheet_parts(template, data.cases, active=bool(data.cases and not data.counts))
        for entry in template.infolist():
            content = parts.pop(entry.filename) if entry.filename in parts else template.read(entry)
            if entry.filename == "xl/worksheets/sheet1.xml":
                content = populate_sheet(content, 3, summary_rows(data))
            elif entry.filename == "xl/worksheets/sheet2.xml":
                content = populate_sheet(content, 1, [(2, values) for values in review])
            archive.writestr(entry, content)
        archive.writestr(CASE_SHEET_PATH, parts[CASE_SHEET_PATH])
    return output.getvalue()
