"""Populate the approved Excel layout for the PSUR history export."""

from datetime import date
from io import BytesIO
from math import ceil
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from app.journal_template import NS, tag, write_cell, xml_bytes
from app.reconciliation_excel import column_name


TEMPLATE_PATH = Path(__file__).parent / "resources" / "psur_history_template.xlsx"
WORKSHEETS = ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml")
INVALID_XML = dict.fromkeys([*range(9), 11, 12, *range(14, 32), 0xFFFE, 0xFFFF])


def populate_sheet(source, rows):
    sheet = ET.fromstring(source)
    data = sheet.find(tag("sheetData"))
    header = data.find(tag("row"))
    headings = [cell.findtext("x:is/x:t", namespaces=NS) for cell in header]
    if rows[0] != headings:
        raise ValueError("PSUR export columns differ from the approved workbook.")

    widths = [float(column.get("width")) for column in sheet.findall("x:cols/x:col", NS)]
    for index, values in enumerate(rows[1:], start=2):
        if len(values) != len(widths):
            raise ValueError("PSUR export row has an unexpected column count.")
        row = ET.SubElement(data, tag("row"), {"r": str(index), "customHeight": "1"})
        lines = 1
        for column, (value, width) in enumerate(zip(values, widths), start=1):
            if isinstance(value, str):
                value = value.translate(INVALID_XML)
                wrapped = sum(max(1, ceil(len(line) / (width - 2))) for line in value.split("\n"))
                lines = max(lines, wrapped)
            cell = ET.SubElement(row, tag("c"), {
                "r": f"{column_name(column)}{index}",
                "s": "2" if isinstance(value, date) else "3",
            })
            write_cell(cell, value)
        row.set("ht", str(min(409, 19 + 15 * (lines - 1))))

    used_range = f"A1:{column_name(len(widths))}{len(rows)}"
    sheet.find(tag("dimension")).set("ref", used_range)
    sheet.find(tag("autoFilter")).set("ref", used_range)
    return xml_bytes(sheet)


def build_psur_history_workbook(register, history):
    output = BytesIO()
    with ZipFile(TEMPLATE_PATH) as source, ZipFile(output, "w", ZIP_DEFLATED) as result:
        sheet_rows = dict(zip(WORKSHEETS, (register, history)))
        for name in source.namelist():
            content = source.read(name)
            if name in sheet_rows:
                content = populate_sheet(content, sheet_rows[name])
            result.writestr(name, content)
    return output.getvalue()
