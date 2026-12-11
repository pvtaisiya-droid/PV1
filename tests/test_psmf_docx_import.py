import re
from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document

from app import psmf_docx_import, psmf_text


def example_docx() -> bytes:
    document = Document()
    document.add_heading("Обязанности", level=2)
    paragraph = document.add_paragraph()
    paragraph.add_run("Выделенный текст").bold = True
    paragraph.add_run(" и ")
    paragraph.add_run("курсив").italic = True
    document.add_paragraph("Следующий абзац")
    document.add_paragraph("Первый маркер", style="List Bullet")
    document.add_paragraph("Первый номер", style="List Number")
    document.add_paragraph("Второй номер", style="List Number")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Роль"
    table.cell(0, 1).text = "Обязанности"
    table.cell(1, 0).text = "УЛФ | заместитель"
    table.cell(1, 1).paragraphs[0].add_run("Проверяет").bold = True
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def test_docx_preserves_structure_and_escapes_literal_pipes():
    imported = psmf_docx_import.import_docx(BytesIO(example_docx()))
    assert imported.notices == ()
    text = psmf_text.store_text(imported.source, formatted=True)
    html = psmf_text.render_html(text)
    assert "<h4>" in html and "Обязанности" in html
    assert "<p><strong>Выделенный текст</strong> и <em>курсив</em></p><p>Следующий абзац</p>" in html
    assert "<li>Первый маркер</li>" in html
    assert '<li value="2">Второй номер</li>' in html
    assert "<td>УЛФ | заместитель</td><td><strong>Проверяет</strong></td>" in html


def test_docx_rejects_embedded_xml_declarations():
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<!DOCTYPE document [<!ENTITY x "x">]><document>&x;</document>',
        )
    output.seek(0)
    with pytest.raises(ValueError, match="определения XML"):
        psmf_docx_import.import_docx(output)


def test_docx_upload_requires_csrf_and_returns_preview(client):
    endpoint = "/psmf/import-docx"
    page = client.get("/psmf")
    [token] = set(re.findall(r'data-csrf="([a-f0-9]{64})"', page.text))
    file = {"document": ("section.docx", example_docx())}
    assert client.post(endpoint, files=file).status_code == 403
    assert client.post(endpoint, data={"csrf": token}, files={"document": ("broken.docx", b"text")}).status_code == 422
    assert client.post(endpoint, data={"csrf": token}, files={"document": ("old.doc", b"text")}).status_code == 422
    response = client.post(endpoint, data={"csrf": token}, files=file)
    assert response.status_code == 200
    assert "**Выделенный текст**" in response.json()["content"]
    assert response.json()["notices"] == []
    assert "Выделенный текст" not in client.get("/psmf").text
