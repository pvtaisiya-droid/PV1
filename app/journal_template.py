"""Populate the supplied journal workbook, preserving its native Excel layout."""
from copy import deepcopy
from datetime import date, datetime, time
from functools import lru_cache
from io import BytesIO
from math import ceil
from pathlib import Path
from posixpath import dirname, basename, join, normpath
from threading import RLock
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from app.reconciliation_excel import column_name


TEMPLATE_PATH = Path(__file__).parent / "resources" / "message_journal_template.xlsx"
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"x": MAIN}
tag = lambda name: f"{{{MAIN}}}{name}"
_namespace_lock = RLock()


def xml_bytes(root):
    # OPC package readers require the package roots to use a default namespace.
    with _namespace_lock:
        ET.register_namespace("x", MAIN)
        ET.register_namespace("r", REL)
        for namespace in ("http://schemas.openxmlformats.org/package/2006/content-types",
                          "http://schemas.openxmlformats.org/package/2006/relationships"):
            if root.tag.startswith("{" + namespace + "}"):
                ET.register_namespace("", namespace)
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@lru_cache(maxsize=1)
def template_bytes():
    return TEMPLATE_PATH.read_bytes()


def cell_text(cell):
    return "".join(cell.itertext()) if cell is not None else ""


@lru_cache(maxsize=1)
def template_sheets():
    with ZipFile(BytesIO(template_bytes())) as archive:
        relations = {node.get("Id"): node.get("Target") for node in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))}
        result = {}
        for sheet in ET.fromstring(archive.read("xl/workbook.xml")).find(tag("sheets")):
            target = relations[sheet.get(f"{{{REL}}}id")]
            path = target.lstrip("/") if target.startswith("/") else normpath(join("xl", target))
            result[sheet.get("name")] = (path, archive.read(path))
        return result


def template_headers(name):
    root = ET.fromstring(template_sheets()[name][1])
    return [cell_text(cell) for cell in root.findall("x:sheetData/x:row[@r='6']/x:c", NS)]


def write_cell(cell, value):
    for child in list(cell):
        cell.remove(child)
    cell.attrib.pop("t", None)
    if value is None or value == "":
        return
    if isinstance(value, datetime):
        value = (value.replace(tzinfo=None) - datetime(1899, 12, 30)).total_seconds() / 86400
    elif isinstance(value, date):
        value = (value - date(1899, 12, 30)).days
    elif isinstance(value, time):
        value = (value.hour * 3600 + value.minute * 60 + value.second + value.microsecond / 1e6) / 86400
    if isinstance(value, (int, float)):
        cell.set("t", "n")
        ET.SubElement(cell, tag("v")).text = str(value)
    else:
        cell.set("t", "inlineStr")
        text = ET.SubElement(ET.SubElement(cell, tag("is")), tag("t"))
        text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        text.text = str(value)


def update_cell(root, address, value):
    cell = root.find(f"x:sheetData/x:row/x:c[@r='{address}']", NS)
    if cell is None:
        raise ValueError(f"Template cell missing: {address}")
    write_cell(cell, value)


def export_template(sheets):
    selected = {name: rows for name, rows in sheets}
    if not selected or not set(selected) <= template_sheets().keys():
        raise ValueError("Unknown journal workbook sheet.")
    parameters = dict(selected["Параметры"][1:])
    start, end = parameters.get("Начало периода"), parameters.get("Конец периода")
    date_label = lambda value: value.strftime("%d.%m.%Y") if isinstance(value, date) else "…"
    period = f"Период: {date_label(start)}–{date_label(end)}. {parameters.get('Партнёр', '')}."
    changed, omitted = {}, set()
    with ZipFile(BytesIO(template_bytes())) as original:
        workbook = ET.fromstring(original.read("xl/workbook.xml"))
        for sheet in list(workbook.find(tag("sheets"))):
            name = sheet.get("name")
            path, source = template_sheets()[name]
            relation_path = join(dirname(path), "_rels", basename(path) + ".rels")
            tables = []
            if relation_path in original.namelist():
                for relation in ET.fromstring(original.read(relation_path)):
                    if relation.get("Type", "").endswith("/table"):
                        target = relation.get("Target")
                        tables.append(target.lstrip("/") if target.startswith("/") else normpath(join(dirname(path), target)))
            if name not in selected:
                workbook.find(tag("sheets")).remove(sheet)
                omitted.update([path, relation_path, *tables])
                continue
            root = ET.fromstring(source)
            sheet_data = root.find(tag("sheetData"))
            prototypes = {int(row.get("r")): deepcopy(row) for row in sheet_data}
            headers, *data = selected[name]
            if headers != template_headers(name):
                raise ValueError(f"Columns differ from the supplied template: {name}")
            for row in list(sheet_data):
                if int(row.get("r")) >= 7:
                    sheet_data.remove(row)
            update_cell(root, "A3", parameters.get("Сценарий") if name == "Параметры" else period)
            description = ("Параметры текущей выборки" if name == "Параметры" else
                           f"{parameters.get('Сценарий', '')}. Записей: {len(data)}.")
            update_cell(root, "A4", description)
            widths = {int(col.get("min")): float(col.get("width")) for col in root.findall("x:cols/x:col", NS)}
            # Native tables retain a single blank, styled body row for empty selections.
            for index, values in enumerate(data or [[None] * len(headers)]):
                if len(values) != len(headers):
                    raise ValueError(f"Wrong journal row width: {name}")
                row_number = index + 7
                prototype_number = row_number if name == "Параметры" and row_number in prototypes else 7 + index % 2
                row = deepcopy(prototypes.get(prototype_number, prototypes[7]))
                row.set("r", str(row_number))
                for column, (cell, value) in enumerate(zip(row, values), 1):
                    cell.set("r", f"{column_name(column)}{row_number}")
                    write_cell(cell, value)
                if name != "Параметры":
                    lines = max(sum(max(1, ceil(len(line) / max(6, widths.get(column, 20))))
                                    for line in str(value or "").split("\n"))
                                for column, value in enumerate(values, 1))
                    row.set("ht", str(min(409, max(float(row.get("ht", 40)), 14 * lines + 10))))
                    row.set("customHeight", "1")
                sheet_data.append(row)
            last = 6 + max(1, len(data))
            reference = f"A6:{column_name(len(headers))}{last}"
            for path_to_table in tables:
                table = ET.fromstring(original.read(path_to_table))
                table.set("ref", reference)
                table.find(tag("autoFilter")).set("ref", reference)
                changed[path_to_table] = xml_bytes(table)
            changed[path] = xml_bytes(root)
        for view in workbook.findall("x:bookViews/x:workbookView", NS):
            view.set("activeTab", "0")
        changed["xl/workbook.xml"] = xml_bytes(workbook)
        relations = ET.fromstring(original.read("xl/_rels/workbook.xml.rels"))
        for relation in list(relations):
            target = relation.get("Target")
            path = target.lstrip("/") if target.startswith("/") else normpath(join("xl", target))
            if path in omitted:
                relations.remove(relation)
        changed["xl/_rels/workbook.xml.rels"] = xml_bytes(relations)
        content_types = ET.fromstring(original.read("[Content_Types].xml"))
        for content_type in list(content_types):
            if content_type.get("PartName", "").lstrip("/") in omitted:
                content_types.remove(content_type)
        changed["[Content_Types].xml"] = xml_bytes(content_types)
        output = BytesIO()
        with ZipFile(output, "w", ZIP_DEFLATED) as archive:
            for item in original.infolist():
                if item.filename not in omitted:
                    archive.writestr(item, changed.get(item.filename, original.read(item.filename)))
        return output.getvalue()
