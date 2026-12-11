"""Formatting shared by the PSMF editor, previews and exports."""

import re
from dataclasses import dataclass
from html import escape
from itertools import groupby

from markupsafe import Markup


# The prefix belongs to the stored version, so plain historical versions and
# already generated packages keep their original interpretation.
FORMAT_PREFIX = "<!-- pv1:psmf-text:v1 -->\n"
INLINE_TEXT = r"(?:\\[^\n]|[^*\\\n])+"
INLINE = re.compile(
    rf"\\[^\n]|\*\*\*(?P<both>{INLINE_TEXT})\*\*\*|\*\*(?P<bold>{INLINE_TEXT})\*\*|\*(?P<italic>{INLINE_TEXT})\*"
)
LINE = re.compile(r"^(?P<marker>###|[-+]|[0-9]{1,6}\.)[ \t]+(?P<text>\S.*)$")
ESCAPE = re.compile(r"\\([\\*#+.|\-])")
TABLE_CELL = re.compile(r"(?:\\[^\n]|[^|\\]|\\$)*")
TABLE_SEPARATOR = re.compile(r":?-{3,}:?")


@dataclass(frozen=True)
class Run:
    text: str
    bold: bool = False
    italic: bool = False


@dataclass(frozen=True)
class TextBlock:
    kind: str
    runs: tuple[Run, ...]
    number: int | None = None
    cells: tuple[tuple[tuple[Run, ...], ...], ...] = ()


def is_formatted(value: str | None) -> bool:
    return bool(value and value.startswith(FORMAT_PREFIX))


def source_text(value: str | None) -> str:
    return (value or "").removeprefix(FORMAT_PREFIX)


def store_text(text: str, *, formatted: bool) -> str:
    return FORMAT_PREFIX + text.strip() if formatted else text


def _runs(text: str) -> tuple[Run, ...]:
    runs = []
    start = 0
    for match in INLINE.finditer(text):
        if match.start() > start:
            runs.append(Run(ESCAPE.sub(r"\1", text[start:match.start()])))
        style = match.lastgroup
        runs.append(Run(
            ESCAPE.sub(r"\1", match[style] if style else match[0]),
            bold=style in {"bold", "both"},
            italic=style in {"italic", "both"},
        ))
        start = match.end()
    if start < len(text):
        runs.append(Run(ESCAPE.sub(r"\1", text[start:])))
    return tuple(runs)


def _line_parts(line: str) -> tuple[str, str, int | None]:
    if not line.strip():
        return "blank", "", None
    match = LINE.match(line)
    if not match:
        return "paragraph", line, None
    marker = match["marker"]
    if marker == "###":
        return "heading", match["text"], None
    if marker in {"-", "+"}:
        return "bullet", match["text"], None
    return "number", match["text"], int(marker[:-1])


def _text_blocks(lines: list[str]):
    for kind, group in groupby(map(_line_parts, lines), key=lambda line: line[0]):
        if kind == "paragraph":
            yield TextBlock(kind, _runs("\n".join(text for _, text, _ in group)))
        elif kind != "blank":
            yield from (TextBlock(kind, _runs(text), number) for _, text, number in group)
        else:
            yield TextBlock("blank", ())


def _table_row(line: str) -> list[str]:
    line = line.strip()
    if not line.startswith("|") or not line.endswith("|"):
        return []
    cells = []
    end = len(line) - 1
    index = 1
    while index <= end:
        cell = TABLE_CELL.match(line, index)
        if cell.end() > end or line[cell.end()] != "|":
            return []
        cells.append(cell[0].strip())
        index = cell.end() + 1
    return cells


def blocks(value: str) -> list[TextBlock]:
    lines = source_text(value).splitlines()
    result = []
    start = index = 0
    while index + 1 < len(lines):
        header = _table_row(lines[index])
        separator = _table_row(lines[index + 1]) if header else []
        if not header or len(separator) != len(header) or not all(TABLE_SEPARATOR.fullmatch(cell) for cell in separator):
            index += 1
            continue
        result.extend(_text_blocks(lines[start:index]))
        rows = [tuple(_runs(cell) for cell in header)]
        index += 2
        while index < len(lines):
            row = _table_row(lines[index])
            if len(row) != len(header):
                break
            rows.append(tuple(_runs(cell) for cell in row))
            index += 1
        result.append(TextBlock("table", (), cells=tuple(rows)))
        start = index
    result.extend(_text_blocks(lines[start:]))
    return result


def plain_text(value: str | None) -> str:
    if not is_formatted(value):
        return value or ""
    return "\n".join(
        " ".join("".join(run.text for run in cell) for row in block.cells for cell in row)
        if block.kind == "table" else "".join(run.text for run in block.runs)
        for block in blocks(value)
    )


def inline_html(runs: tuple[Run, ...], *, bold_tag: str = "strong", italic_tag: str = "em") -> str:
    output = []
    for run in runs:
        text = escape(run.text)
        if run.italic:
            text = f"<{italic_tag}>{text}</{italic_tag}>"
        if run.bold:
            text = f"<{bold_tag}>{text}</{bold_tag}>"
        output.append(text)
    return "".join(output)


def render_html(value: str | None) -> Markup:
    if not is_formatted(value):
        return Markup(escape(value or ""))

    output = []
    for kind, group in groupby(blocks(value), key=lambda block: block.kind):
        if kind in {"bullet", "number"}:
            tag = "ol" if kind == "number" else "ul"
            items = []
            for block in group:
                marker = f' value="{block.number}"' if kind == "number" else ""
                items.append(f"<li{marker}>{inline_html(block.runs)}</li>")
            output.append(f"<{tag}>{''.join(items)}</{tag}>")
        elif kind == "table":
            for block in group:
                header, *rows = block.cells
                head = "".join(f'<th scope="col">{inline_html(cell)}</th>' for cell in header)
                body = "".join(
                    "<tr>" + "".join(f"<td>{inline_html(cell)}</td>" for cell in row) + "</tr>"
                    for row in rows
                )
                output.append(f'<table class="psmf-formatted-table"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>')
        elif kind != "blank":
            tag = "h4" if kind == "heading" else "p"
            for block in group:
                text = inline_html(block.runs).replace("\n", "<br>")
                output.append(f"<{tag}>{text}</{tag}>")
    return Markup(f'<div class="psmf-formatted-text">{"".join(output)}</div>')
