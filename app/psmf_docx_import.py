"""Convert the editable body of a Word document into PSMF text."""

import re
from collections import defaultdict
from dataclasses import dataclass
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
NS = {"w": W[1:-1]}
MAX_XML_BYTES = 8 * 1024 * 1024
MAX_SOURCE_CHARS = 500_000
SOURCE_MARKS = re.compile(r"[\\*|]")
LIST_START = re.compile(r"^(?:[-+] |[0-9]{1,6}\. )")
ON_VALUES = {"1", "on", "true"}
CONTENT_CONTAINERS = {W + name for name in ("hyperlink", "fldSimple", "smartTag", "ins", "customXml")}


@dataclass(frozen=True)
class ImportedText:
    source: str
    notices: tuple[str, ...]


class WordXML(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("Файл содержит неподдерживаемые определения XML.")


def _read_xml(archive, name, *, required=False):
    try:
        entry = archive.getinfo(name)
    except KeyError:
        if required:
            raise ValueError("В файле отсутствует основной текст Word.") from None
        return ET.Element(W + "empty")
    if entry.file_size > MAX_XML_BYTES:
        raise ValueError("Внутренний раздел DOCX превышает допустимый размер.")
    return ET.fromstring(archive.read(entry), parser=ET.XMLParser(target=WordXML()))


def _value(element, path, attribute="val"):
    node = element.find(path, NS)
    return node.get(W + attribute) if node is not None else None


def _content(parent, kinds):
    for element in parent:
        if element.tag in kinds:
            yield element
        elif element.tag == W + "sdt":
            content = element.find("w:sdtContent", NS)
            if content is not None:
                yield from _content(content, kinds)
        elif element.tag in CONTENT_CONTAINERS:
            yield from _content(element, kinds)


class WordText:
    def __init__(self, styles, numbering):
        self.styles = {style.attrib[W + "styleId"]: style for style in styles.findall("w:style", NS)
                       if W + "styleId" in style.attrib}
        self.paragraph_style = next(
            (style_id for style_id, style in self.styles.items()
             if style.get(W + "type") == "paragraph" and style.get(W + "default") in ON_VALUES),
            None,
        )
        self.default_style = styles.find("w:docDefaults/w:rPrDefault", NS)
        self.abstract = {node.get(W + "abstractNumId"): node for node in numbering.findall("w:abstractNum", NS)}
        self.numbers = {node.get(W + "numId"): node for node in numbering.findall("w:num", NS)}
        self.counters = defaultdict(dict)
        self.notices = set()

    def style_chain(self, style_id):
        chain = []
        seen = set()
        while style_id in self.styles and style_id not in seen:
            seen.add(style_id)
            style = self.styles[style_id]
            chain.append(style)
            style_id = _value(style, "w:basedOn")
        return chain

    def run_text(self, paragraph, styles):
        runs = []
        for run in _content(paragraph, {W + "r"}):
            text = "".join(
                node.text or "" if node.tag == W + "t" else "\n" if node.tag in {W + "br", W + "cr"} else " "
                for node in run
                if node.tag in {W + "t", W + "br", W + "cr", W + "tab"}
            )
            if not text:
                continue
            sources = [run, *self.style_chain(_value(run, "w:rPr/w:rStyle")), *styles, self.default_style]
            flags = []
            for name in ("b", "i"):
                node = next(
                    (prop for item in sources if item is not None
                     if (prop := item.find(f"w:rPr/w:{name}", NS)) is not None),
                    None,
                )
                flags.append(node is not None and node.get(W + "val", "true") in ON_VALUES)
            marker = ("**" if flags[0] else "") + ("*" if flags[1] else "")
            if runs and runs[-1][0] == marker:
                runs[-1][1].append(text)
            else:
                runs.append((marker, [text]))
        output = []
        for marker, chunks in runs:
            escaped = SOURCE_MARKS.sub(lambda match: "\\" + match[0], "".join(chunks))
            output.append("\n".join(f"{marker}{line}{marker}" if marker and line.strip() else line for line in escaped.split("\n")))
        return "".join(output)

    def list_marker(self, paragraph, chain):
        settings = [item.find("w:pPr/w:numPr", NS) for item in [paragraph, *chain]]
        num_id = next((value for item in settings if item is not None if (value := _value(item, "w:numId")) is not None), None)
        if not num_id or num_id == "0":
            return ""
        level = next((value for item in settings if item is not None if (value := _value(item, "w:ilvl")) is not None), "0")
        number = self.numbers.get(num_id)
        abstract = self.abstract.get(_value(number, "w:abstractNumId")) if number is not None else None
        if abstract is None:
            self.notices.add("Часть списков перенесена маркированными.")
            return "- "
        override = next((row for row in number.findall("w:lvlOverride", NS) if row.get(W + "ilvl") == level), None)
        definition = override.find("w:lvl", NS) if override is not None else None
        if definition is None:
            definition = next((row for row in abstract.findall("w:lvl", NS) if row.get(W + "ilvl") == level), None)
        if level != "0":
            self.notices.add("Вложенные уровни списков перенесены в один уровень.")
        if definition is None or _value(definition, "w:numFmt") == "bullet":
            return "- "
        if _value(definition, "w:numFmt") not in {"decimal", "decimalZero"}:
            self.notices.add("Буквенная или римская нумерация преобразована в арабскую.")
        start = (_value(override, "w:startOverride") if override is not None else None) or _value(definition, "w:start") or "1"
        initial = int(start) if start.isdecimal() and len(start) <= 6 else 1
        counter = self.counters[num_id].get(level, initial)
        self.counters[num_id][level] = counter + 1
        return f"{min(counter, 999999)}. "

    def paragraph(self, paragraph):
        style_id = _value(paragraph, "w:pPr/w:pStyle")
        chain = self.style_chain(style_id or self.paragraph_style)
        content = self.run_text(paragraph, chain).strip()
        if not content:
            return ""
        styles = [paragraph, *chain]
        heading = any(
            _value(item, "w:pPr/w:outlineLvl") in set("012345678")
            for item in styles
        ) or bool(re.fullmatch(r"heading[1-9]", style_id or "", re.IGNORECASE))
        return ("### " if heading else self.list_marker(paragraph, chain)) + content

    def table(self, table):
        rows = []
        for row in table.findall("w:tr", NS):
            cells = []
            for cell in row.findall("w:tc", NS):
                if cell.find("w:tbl", NS) is not None:
                    self.notices.add("Текст из вложенных таблиц перенесён в родительскую ячейку.")
                    paragraphs = cell.iter(W + "p")
                else:
                    paragraphs = _content(cell, {W + "p"})
                paragraphs = list(paragraphs)
                if len(paragraphs) > 1:
                    self.notices.add("Абзацы внутри ячеек объединены.")
                text = " ".join(self.run_text(para, self.style_chain(_value(para, "w:pPr/w:pStyle"))).strip() for para in paragraphs)
                cells.append(" ".join(text.splitlines()))
                span = _value(cell, "w:tcPr/w:gridSpan") or "1"
                if span != "1" or cell.find("w:tcPr/w:vMerge", NS) is not None:
                    self.notices.add("Объединённые ячейки перенесены в обычную сетку.")
                if span.isdecimal() and len(span) <= 2:
                    cells.extend([""] * (max(1, int(span)) - 1))
            if cells:
                rows.append(cells)
        if not rows or not any(cell.strip() for row in rows for cell in row):
            return ""
        width = max(map(len, rows))
        if width > 32 or width * len(rows) > MAX_SOURCE_CHARS // 3:
            raise ValueError("Таблица DOCX слишком велика для одной части МФСФ.")
        rows.insert(1, ["---"] * width)
        return "\n".join("| " + " | ".join(row + [""] * (width - len(row))) + " |" for row in rows)

    def body(self, document):
        body = document.find("w:body", NS)
        if body is None:
            raise ValueError("В файле отсутствует основной текст Word.")
        if any(node.tag in {W + "drawing", W + "pict", W + "object", W + "altChunk"} for node in body.iter()):
            self.notices.add("Изображения и вложенные объекты остаются в исходном DOCX.")
        if any(node.tag in {W + "ins", W + "del"} for node in body.iter()):
            self.notices.add("Исправления Word перенесены в итоговом виде.")
        if any(node.tag in {W + "footnoteReference", W + "endnoteReference"} for node in body.iter()):
            self.notices.add("Сноски остаются в исходном DOCX.")
        output = []
        in_list = False
        for element in _content(body, {W + "p", W + "tbl"}):
            text = self.paragraph(element) if element.tag == W + "p" else self.table(element)
            if not text:
                continue
            list_item = bool(LIST_START.match(text))
            if output:
                output.append("\n" if in_list and list_item else "\n\n")
            output.append(text)
            in_list = list_item
        return "".join(output)


def import_docx(file) -> ImportedText:
    try:
        with ZipFile(file) as archive:
            document = _read_xml(archive, "word/document.xml", required=True)
            styles = _read_xml(archive, "word/styles.xml")
            numbering = _read_xml(archive, "word/numbering.xml")
    except (BadZipFile, ET.ParseError, OSError, EOFError, RuntimeError, NotImplementedError, ZlibError):
        raise ValueError("Не удалось прочитать DOCX. Проверьте, что файл открывается в Word.") from None

    reader = WordText(styles, numbering)
    try:
        source = reader.body(document)
    except RecursionError:
        raise ValueError("Структура DOCX слишком сложна. Скопируйте нужную часть в отдельный документ.") from None
    if not source.strip():
        raise ValueError("В документе нет текста или таблиц для переноса.")
    if len(source) > MAX_SOURCE_CHARS:
        raise ValueError("Текст DOCX слишком длинный для одной части МФСФ. Разделите документ на несколько частей.")
    return ImportedText(source, tuple(sorted(reader.notices)))
