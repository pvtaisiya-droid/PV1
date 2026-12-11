from datetime import date, datetime, time, timezone
from io import BytesIO
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest


NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def seed_workspace(db):
    from app import crud, schemas
    from app.models import SafetyReportRoute

    partner = crud.create_partner(db, schemas.PartnerCreate(partner_code="WORKSPACE", partner_name="Synthetic journal partner"))
    email = crud.create_safety_report(db, schemas.SafetyReportCreate(
        received_date=date(2026, 11, 10), source_type="Email", sender_name="Synthetic sender",
        received_time=time(9, 30),
        raw_text="Synthetic multi-direction incoming", partner_id=partner.id,
        message_direction="our_company_to_partner"))
    numbers = []
    for kind, suffix, details in [
        ("medical", "МЗ-01", {"question": "Synthetic information request", "request_type": "followup",
                              "direction": "outgoing", "due_date": "2026-12-01", "related_card_numbers": ["STORED-CASE-1"]}),
        ("quality", "КЧ-01", {"complaints": ["Synthetic packaging issue"], "batch": "BATCH-TEST"}),
    ]:
        number = f"{email.safety_report_number}/{suffix}"
        numbers.append(number)
        db.add(SafetyReportRoute(report=email, route_kind=kind, route_number=number, details=details))
    hotline = crud.create_safety_report(db, schemas.SafetyReportCreate(
        received_date=date(2026, 11, 11), source_type="Hotline", raw_text="Synthetic hotline receipt",
        message_direction="our_company_to_partner"))
    processed = crud.create_safety_report(db, schemas.SafetyReportCreate(
        received_date=date(2026, 11, 12), source_type="Email", raw_text="Synthetic processed receipt",
        message_direction="our_company_to_partner"))
    processed.triaged_at = datetime(2026, 11, 12, tzinfo=timezone.utc)
    db.commit()
    return email.safety_report_number, hotline.safety_report_number, processed.safety_report_number, numbers, partner.id


def test_approved_navigation_and_quality_topics_have_explicit_placeholders(client):
    from app.journal_navigation import JOURNALS, QUALITY_TOPICS
    from app.menu import build_menu_state
    group = next(group for group in build_menu_state({"view"}, "message_journal").groups if group["key"] == "journals")
    assert len(group["children"]) == 10
    assert group["children"][0]["label"] == "Журналы входящих сообщений"
    assert group["children"][-1]["label"] == "Журнал доступа в офис"
    for key, title, _, href, active_page in JOURNALS[1:]:
        page = client.get(href)
        assert page.status_code == 200
        if key == "reconciliation":
            assert "Журнал сверки с партнёрами" in page.text
        else:
            assert "раздел находится в разработке" in page.text
        assert page.context["page_title"] == title
        assert page.context["active_page"] == active_page
    for topic, title in QUALITY_TOPICS.items():
        page = client.get("/journals/quality-control", params={"topic": topic})
        assert f"<h2>{title}</h2>" in page.text
    assert client.get("/journals/unknown").status_code == 404


def test_workspace_has_real_cards_and_preserves_period_and_partner(client):
    from app.database import SessionLocal
    with SessionLocal() as db:
        number, _, _, cards, partner = seed_workspace(db)
    response = client.get("/message-journal", params={"date_from": "2026-11-10", "date_to": "2026-11-10", "partner_id": partner})
    assert response.status_code == 200
    assert response.context["incoming_count"] == 1
    assert response.context["card_count"] == 2
    assert response.context["display_rows"][0][0].number == number
    assert {card.number for card in response.context["entries"][0].cards} == set(cards)
    assert "data-card-toggle" in response.text
    for _, _, href in response.context["scenarios"]:
        query = parse_qs(urlsplit(href).query)
        assert query["date_from"] == ["2026-11-10"]
        assert query["date_to"] == ["2026-11-10"]
        assert query["partner_id"] == [partner]


def test_new_and_channel_presets_use_receipt_state_even_with_cards(client):
    from app.database import SessionLocal
    with SessionLocal() as db:
        email, hotline, processed, _, _ = seed_workspace(db)
    new_page = client.get("/message-journal?preset=new")
    assert {entry.number for entry in new_page.context["entries"]} == {email, hotline}
    assert processed not in {entry.number for entry in new_page.context["entries"]}
    assert {entry.number for entry in client.get("/message-journal?preset=email").context["entries"]} == {email, processed}
    assert {entry.number for entry in client.get("/message-journal?preset=hotline").context["entries"]} == {hotline}
    medical = client.get("/message-journal?preset=medical&request_type=followup")
    assert len(medical.context["display_rows"]) == 1
    assert medical.context["display_rows"][0][1].direction == "outgoing"
    assert medical.context["incoming_count"] == 1  # An outgoing child is not another incoming receipt.
    assert client.get("/message-journal?preset=medical&request_type=regulatory").context["display_rows"] == []
    assert client.get("/message-journal?preset=unknown").status_code == 422
    assert client.get("/message-journal?request_type=unknown").status_code == 422


def test_multiple_linked_cases_have_individual_rows_without_duplicating_incoming(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import Case, IncomingRequestCaseLink
    with SessionLocal() as db:
        incoming = crud.create_incoming_request(db, schemas.IncomingRequestCreate(source_text="Synthetic two-case package"))
        for index in range(3):
            case = Case(case_number=f"STORED-CASE-{index}", case_version=index + 1,
                        workflow_status="in_progress" if index == 1 else "new")
            db.add(case)
            db.flush()
            db.add(IncomingRequestCaseLink(incoming_request_id=incoming.id, case_id=case.id, is_deleted=index == 2))
        db.commit()
    general = client.get("/message-journal")
    assert general.context["incoming_count"] == 1
    assert general.context["card_count"] == 2
    assert {card.number for card in general.context["entries"][0].cards} == {"STORED-CASE-0", "STORED-CASE-1"}
    private = client.get("/message-journal?preset=pv")
    assert private.context["row_pagination"].total == 2
    assert {card.number for _, card in private.context["display_rows"]} == {"STORED-CASE-0", "STORED-CASE-1"}
    filtered = client.get("/message-journal?preset=pv&status_filter=in_progress")
    assert {card.number for _, card in filtered.context["display_rows"]} == {"STORED-CASE-1"}
    assert filtered.context["incoming_count"] == 1
    assert client.get("/message-journal?status_filter=in_progress").context["incoming_count"] == 0


def test_new_workspace_routes_and_exports_respect_permissions(client):
    from tests.test_access_control_matrix import set_permissions
    set_permissions(["view"])
    assert client.get("/journals/office-access").status_code == 200
    assert 'value="workspace"' not in client.get("/message-journal").text
    assert client.get("/message-journal/export.xlsx?layout=workspace").status_code == 403
    set_permissions([])
    assert client.get("/journals/office-access").status_code == 403
    client.cookies.clear()
    assert client.get("/journals/office-access", follow_redirects=False).status_code == 303


@pytest.mark.parametrize("layout_query", ["", "layout=workspace&"])
def test_workspace_excel_has_full_selection_typed_dates_and_scoped_sheets(client, layout_query):
    from app.database import SessionLocal
    with SessionLocal() as db:
        email, hotline, _, cards, _ = seed_workspace(db)
    response = client.get(f"/message-journal/export.xlsx?{layout_query}preset=new&per_page=1&page=2")
    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        assert b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"' in archive.read('[Content_Types].xml')
        assert b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"' in archive.read('xl/_rels/workbook.xml.rels')
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        assert [sheet.get("name") for sheet in workbook.find("x:sheets", NS)] == [
            "Входящие", "ИСНР", "Медицинские запросы", "Качество", "Другое", "Параметры"]
        incoming = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert len(incoming.findall("x:sheetData/x:row", NS)) == 8
        assert {incoming.find(f'.//x:c[@r="A{row}"]/x:is/x:t', NS).text for row in [7, 8]} == {email, hotline}
        assert incoming.find('.//x:c[@r="B7"]', NS).get("t") == "n"
        assert incoming.find('.//x:c[@r="A7"]', NS).get("t") == "inlineStr"
        assert incoming.find('.//x:c[@r="C8"]', NS).get("t") == "n"
        assert float(incoming.find('.//x:c[@r="C8"]/x:v', NS).text) == 9.5 / 24
        table = ET.fromstring(archive.read("xl/tables/table1.xml"))
        assert table.find("x:autoFilter", NS).get("ref") == "A6:J8"
        assert incoming.find("x:sheetViews/x:sheetView/x:pane", NS).get("state") == "frozen"
        assert incoming.find("x:sheetViews/x:sheetView/x:pane", NS).get("topLeftCell") == "B7"
        from app.journal_template import template_bytes
        with ZipFile(BytesIO(template_bytes())) as template:
            assert archive.read("xl/styles.xml") == template.read("xl/styles.xml")
            original = ET.fromstring(template.read("xl/worksheets/sheet1.xml"))
            assert ET.tostring(incoming.find("x:cols", NS)) == ET.tostring(original.find("x:cols", NS))
        date_style = incoming.find('.//x:c[@r="B7"]', NS).get("s")
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        format_id = styles.find("x:cellXfs", NS)[int(date_style)].get("numFmtId")
        assert styles.find(f"x:numFmts/x:numFmt[@numFmtId='{format_id}']", NS).get("formatCode") == "dd.mm.yyyy"
        all_xml = b"\n".join(archive.read(name) for name in archive.namelist() if name.endswith('.xml'))
        assert "ВХ-2026-0123".encode() not in all_xml
        assert "Условный пример".encode() not in all_xml
    response = client.get(f"/message-journal/export.xlsx?{layout_query}preset=medical&request_type=followup")
    with ZipFile(BytesIO(response.content)) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        assert [sheet.get("name") for sheet in workbook.find("x:sheets", NS)] == ["Медицинские запросы", "Параметры"]
        text = archive.read("xl/worksheets/sheet3.xml").decode()
        assert cards[0] in text
        assert cards[1] not in text
        assert "STORED-CASE-1" in text
        assert "xl/worksheets/sheet1.xml" not in archive.namelist()


def test_compact_journal_removes_repeated_headings_banner_and_explanatory_copy(client):
    response = client.get('/message-journal')
    assert '<h1 id="journal-title">Входящие сообщения</h1>' in response.text
    assert 'journal-eyebrow' not in response.text
    assert 'Период — по дате получения входящего' not in response.text
    assert 'Одна строка — одно входящее.' not in response.text
    assert 'Объединённая рабочая версия — ваши данные' not in response.text
    assert 'data-page-guide-open' not in response.text
    assert 'user_guide.js' not in response.text


def test_template_export_expands_and_clears_example_rows():
    from types import SimpleNamespace
    from app.journal_workbook import workbook_sheets, export_workspace
    from app.message_journal import JournalFilters
    entries = [SimpleNamespace(number=f'CHECK-{index:02}', received_date=date(2026, 11, 19),
        received_time='10:15', channel='email', sender='Synthetic sender', partner_name='', partner_id=None,
        summary='Synthetic exported record', status='new', cards=[]) for index in range(40)]
    for count in [0, 40]:
        with ZipFile(BytesIO(export_workspace(workbook_sheets(entries[:count], JournalFilters())))) as archive:
            root = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
            table = ET.fromstring(archive.read('xl/tables/table1.xml'))
            assert table.get('ref') == f'A6:J{6 + max(count, 1)}'
            numbers = [cell.find('x:is/x:t', NS).text for cell in root.findall('x:sheetData/x:row/x:c', NS)
                       if cell.get('r').startswith('A') and cell.find('x:is/x:t', NS) is not None
                       and cell.find('x:is/x:t', NS).text.startswith('CHECK-')]
            assert len(numbers) == count
