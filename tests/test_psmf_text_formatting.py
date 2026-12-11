from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from pypdf import PdfReader

from tests.test_concurrent_forms import Forms


def test_plain_psmf_text_keeps_its_original_interpretation():
    from app import psmf, psmf_export, psmf_text

    plain = "### Подзаголовок\n- **Сноска**\n<em>Литеральный HTML</em>"
    assert psmf_text.source_text(plain) == plain
    unformatted = str(psmf_text.render_html(plain))
    assert "### Подзаголовок\n- **Сноска**" in unformatted
    assert "&lt;em&gt;Литеральный HTML&lt;/em&gt;" in unformatted
    formatted = psmf_text.store_text(r"***Сноска \**** & <метка>", formatted=True)
    assert "<strong><em>Сноска *</em></strong> &amp; &lt;метка&gt;" in psmf_text.render_html(formatted)
    styled_placeholder = psmf_text.store_text(f"**{psmf.DEFAULT_EMPTY_STATE_TEXT}**", formatted=True)
    assert psmf.normalized_psmf_text(styled_placeholder) == psmf.DEFAULT_EMPTY_STATE_TEXT
    assert psmf_export.is_empty_export_text(styled_placeholder)


def test_psmf_section_and_partner_formatting_are_saved_and_exported(client):
    from app import psmf, psmf_text
    from app.database import SessionLocal
    from app.models import Partner, PSMFComponent, PSMFPartnerBuild

    assert client.get("/psmf").status_code == 200
    with SessionLocal() as db:
        component = db.query(PSMFComponent).filter_by(code="6.3.4", is_deleted=False).one()
        partner = Partner(partner_code="PSMF-FORMAT", partner_name="Тест форматирования")
        db.add(partner)
        settings = psmf.get_psmf_settings(db)
        settings.enable_pdf_export = settings.enable_docx_export = True
        db.commit()
        component_id, partner_id = component.id, partner.id

    component_url = f"/psmf?tab=chapters&component_id={component_id}"
    action = f"/psmf/components/{component_id}/save"
    fields = Forms(client.get(component_url).text).forms[action]
    common = (
        "### Подзаголовок требования\n"
        "**Полужирный текст** и *курсивный текст*.\n\n"
        "- Первый маркер\n- Второй маркер\n\n"
        "1. Первый пункт\n2. Второй пункт\n\n"
        "| Срок | Ответственный |\n| --- | --- |\n| **Ежегодно** | УЛФ \\| координатор |\n\n"
        "<em>Литеральный HTML</em>"
    )
    saved = client.post(action, data={**fields, "content": common, "formatted": "true"}, follow_redirects=False)
    assert "message=" in saved.headers["location"]

    created = client.post(
        f"/psmf/components/{component_id}/partner-text",
        data={"partner_id": partner_id},
        follow_redirects=False,
    )
    editor = created.headers["location"]
    action = editor.removesuffix("edit") + "save"
    fields = Forms(client.get(editor).text).forms[action]
    partner_text = "***Выделение партнёра***"
    saved = client.post(action, data={**fields, "content": partner_text, "formatted": "true"}, follow_redirects=False)
    assert "message=" in saved.headers["location"]
    combined_url = f"{component_url}&partner_id={partner_id}"
    for html in (
        client.get(combined_url).text,
        client.get(f"/psmf/partner-preview/download?partner_id={partner_id}").text,
    ):
        assert "<h4>Подзаголовок требования</h4>" in html
        assert "<strong>Полужирный текст</strong> и <em>курсивный текст</em>" in html
        assert "<li>Первый маркер</li>" in html
        assert '<li value="2">Второй пункт</li>' in html
        assert "<td><strong>Ежегодно</strong></td><td>УЛФ | координатор</td>" in html
        assert "<strong><em>Выделение партнёра</em></strong>" in html
        assert "&lt;em&gt;Литеральный HTML&lt;/em&gt;" in html
        assert psmf_text.FORMAT_PREFIX.strip() not in html

    build_url = f"/psmf?tab=partner&partner_id={partner_id}"
    fields = Forms(client.get(build_url).text).forms["/psmf/partner-build"]
    built = client.post(
        "/psmf/partner-build", data={**fields, "partner_id": partner_id, "build_type": "DRAFT"},
        follow_redirects=False,
    )
    assert "message=" in built.headers["location"]
    with SessionLocal() as db:
        build = db.query(PSMFPartnerBuild).filter_by(partner_id=partner_id).one()
        docx_path, package_path = Path(build.docx_file_path), Path(build.package_file_path)
    with ZipFile(docx_path) as docx:
        xml = docx.read("word/document.xml")
    word = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    root = ElementTree.fromstring(xml)
    runs = {run.findtext("w:t", namespaces=word): run for run in root.findall(".//w:r", word)}
    assert runs["Полужирный текст"].find("w:rPr/w:b", word) is not None
    assert runs["курсивный текст"].find("w:rPr/w:i", word) is not None
    assert runs["Выделение партнёра"].find("w:rPr/w:b", word) is not None
    assert runs["Выделение партнёра"].find("w:rPr/w:i", word) is not None
    assert "2." in runs
    table_cells = [
        "".join(node.text or "" for node in cell.findall(".//w:t", word))
        for cell in root.findall(".//w:tbl//w:tc", word)
    ]
    assert "Ежегодно" in table_cells and "УЛФ | координатор" in table_cells
    with ZipFile(package_path) as package:
        [main_pdf] = [name for name in package.namelist() if "основная_часть" in name]
        pdf = PdfReader(BytesIO(package.read(main_pdf)))
    pdf_text = "\n".join(page.extract_text() for page in pdf.pages)
    assert "Полужирный текст" in pdf_text and "курсивный текст" in pdf_text
    assert "Выделение партнёра" in pdf_text and "Второй пункт" in pdf_text
    assert "Ежегодно" in pdf_text and "УЛФ | координатор" in pdf_text
    assert "### Подзаголовок" not in pdf_text
