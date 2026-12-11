from datetime import date, datetime, timezone
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest


PATH = "/journals/reconciliation"
NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def seed_journal():
    from app.database import SessionLocal
    from app.models import Partner, PartnerReconciliation

    with SessionLocal() as db:
        partners = [Partner(partner_code=f"RECON-{i}", partner_name=f"Партнёр сверки {i}",
                            is_deleted=i == 2) for i in range(3)]
        db.add_all(partners)
        db.flush()
        records = []
        for index, (partner, day, status) in enumerate([
            (0, 10, "confirmed"), (0, 20, "draft"), (1, 20, "discrepancy"),
            (0, 21, "closed"), (0, 20, "sent"), (2, 20, "confirmed"),
        ]):
            record = PartnerReconciliation(
                partner_id=partners[partner].id, reconciliation_date=date(2026, 11, day),
                period_start=date(2026, 10, 1), period_end=date(2026, 10, 31),
                reconciliation_status=status, prepared_by="Сотрудник сверки",
                our_case_count=index, partner_case_count=0, discrepancy_count=1 if partner == 1 else 0,
                confirmed_at=datetime(2026, 11, 9, 22, 30, tzinfo=timezone.utc) if index == 0 else None,
                confirmed_by_user="Проверяющий" if index == 0 else None,
                is_deleted=index == 4, comments="=literal comment <&>",
            )
            db.add(record)
            records.append(record)
        db.commit()
        return [record.id for record in records], [partner.id for partner in partners]


def test_journal_reads_existing_forms_and_distinguishes_drafts_and_confirmation(client):
    ids, _ = seed_journal()
    response = client.get(PATH)
    assert response.status_code == 200
    assert response.context["pagination"].total == 4
    assert {record.id for record in response.context["records"]} == set(ids[:4])
    assert response.context["records"][0].id == ids[3]
    assert f'/partner-reconciliation?reconciliation_id={ids[0]}' in response.text
    assert "Черновик" in response.text and "Подтверждена" in response.text
    assert "10.11.2026" in response.text and "Проверяющий" in response.text
    assert "01.10.2026" in response.text and "31.10.2026" in response.text
    assert 'href="/journals/reconciliation"' in client.get("/partner-reconciliation").text


def test_date_and_partner_filters_are_inclusive_and_use_reconciliation_date(client):
    ids, partners = seed_journal()
    response = client.get(PATH, params={"date_from": "2026-11-10", "date_to": "2026-11-20",
                                        "partner_id": partners[0]})
    assert {record.id for record in response.context["records"]} == set(ids[:2])
    assert response.context["pagination"].total == 2
    assert f'value="{partners[0]}" selected' in response.text
    assert client.get(PATH, params={"date_to": "2026-11-10"}).context["pagination"].total == 1
    assert client.get(PATH, params={"date_from": "2026-11-21"}).context["pagination"].total == 1
    assert client.get(PATH, params={"date_from": "2026-10-01", "date_to": "2026-10-31"}).context["pagination"].total == 0
    exact = client.get(PATH, params={"date_from": "2026-11-20", "date_to": "2026-11-20",
                                     "partner_id": partners[1], "status_filter": "discrepancy"})
    assert [record.id for record in exact.context["records"]] == [ids[2]]
    assert client.get(PATH, params={"status_filter": "confirmed"}).context["pagination"].total == 1


@pytest.mark.parametrize("query", ["date_from=invalid", "date_to=2026-02-30",
                                  "date_from=2026-11-21&date_to=2026-11-20", "status_filter=unknown"])
def test_page_and_export_reject_invalid_filters(client, query):
    assert client.get(PATH + "?" + query).status_code == 422
    assert client.get(PATH + "/export.xlsx?" + query).status_code == 422


def test_export_contains_entire_filtered_selection_with_excel_dates_and_numbers(client):
    _, partners = seed_journal()
    response = client.get(PATH + "/export.xlsx", params={
        "date_from": "2026-11-10", "date_to": "2026-11-20", "partner_id": partners[0],
        "page": 2, "per_page": 1,
    })
    assert response.status_code == 200
    assert "reconciliation_journal.xlsx" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    with ZipFile(BytesIO(response.content)) as archive:
        for name in archive.namelist():
            ET.fromstring(archive.read(name))
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert len(sheet.findall("x:sheetData/x:row", NS)) == 7  # Five header rows and both matches.
        assert sheet.find('.//x:c[@r="A6"]', NS).get("t") == "n"
        assert sheet.find('.//x:c[@r="A6"]', NS).get("s") == "2"
        assert sheet.find('.//x:c[@r="G6"]/x:v', NS).text == "1"
        assert sheet.find('.//x:c[@r="H6"]/x:v', NS).text == "0"
        assert sheet.find('.//x:c[@r="M6"]/x:v', NS) is None
        assert sheet.find('.//x:c[@r="M7"]', NS).get("s") == "3"
        serial = float(sheet.find('.//x:c[@r="M7"]/x:v', NS).text)
        assert serial == pytest.approx((datetime(2026, 11, 10, 1, 30) - datetime(1899, 12, 30)).total_seconds() / 86400)
        assert sheet.find('.//x:c[@r="P6"]/x:is/x:t', NS).text == "=literal comment <&>"
        assert not sheet.findall('.//x:f', NS)
        assert sheet.find("x:autoFilter", NS).get("ref") == "A5:P7"
        assert sheet.find("x:sheetViews/x:sheetView/x:pane", NS).get("topLeftCell") == "A6"
        values = " ".join(node.text or "" for node in sheet.findall(".//x:t", NS))
        assert "Партнёр сверки 0" in values
        assert "Партнёр сверки 1" not in values
        assert "Черновик" in values and "Подтверждена" in values
        assert "2026-11-10" not in values  # Filter metadata uses readable local dates.
    status_export = client.get(PATH + "/export.xlsx?status_filter=closed")
    with ZipFile(BytesIO(status_export.content)) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert len(sheet.findall("x:sheetData/x:row", NS)) == 6


def test_empty_page_and_export_are_usable(client):
    response = client.get(PATH + "?date_from=&date_to=&partner_id=&status_filter=")
    assert response.status_code == 200
    assert "Сверки не найдены" in response.text
    assert response.context["pagination"].total == 0
    response = client.get(PATH + "/export.xlsx?partner_id=missing")
    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert sheet.find("x:autoFilter", NS).get("ref") == "A5:P5"


def test_imported_completed_reconciliations_are_named_and_filterable(client):
    from app.database import SessionLocal
    from app.models import PartnerReconciliation

    ids, _ = seed_journal()
    with SessionLocal() as db:
        record = db.get(PartnerReconciliation, ids[3])
        record.reconciliation_status = "completed"
        db.commit()
    response = client.get(PATH + "?status_filter=completed")
    assert response.status_code == 200
    assert [record.id for record in response.context["records"]] == [ids[3]]
    assert "Завершена" in response.text
    response = client.get(PATH + "/export.xlsx?status_filter=completed")
    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        assert sheet.find('.//x:c[@r="E6"]/x:is/x:t', NS).text == "Завершена"


def test_page_pagination_preserves_filters_and_export_submits_current_form(client):
    _, partners = seed_journal()
    page = client.get(PATH, params={"partner_id": partners[0], "per_page": 1})
    assert len(page.context["records"]) == 1
    assert page.context["pagination"].total == 3
    assert f"partner_id={partners[0]}&amp;per_page=1&amp;page=2" in page.text
    assert 'form="reconciliation-filters" formaction="/journals/reconciliation/export.xlsx"' in page.text


def test_register_and_download_require_the_existing_permissions(client):
    from tests.test_access_control_matrix import set_permissions

    set_permissions(["view"])
    page = client.get(PATH)
    assert page.status_code == 200
    assert "Выгрузить Excel" not in page.text
    assert client.get(PATH + "/export.xlsx").status_code == 403
    set_permissions([])
    assert client.get(PATH).status_code == 403
    assert client.get(PATH + "/export.xlsx").status_code == 403
    client.cookies.clear()
    assert client.get(PATH, follow_redirects=False).status_code == 303
    assert client.get(PATH + "/export.xlsx", follow_redirects=False).status_code == 303
