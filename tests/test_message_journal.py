import csv
import re
from datetime import date
from io import BytesIO, StringIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest


def csv_rows(response):
    assert response.status_code == 200, response.text[:300]
    return list(csv.DictReader(StringIO(response.text)))


def xlsx_rows(response):
    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        root = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    ns = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    return [["".join(cell.itertext()) for cell in row] for row in root.findall("x:sheetData/x:row", ns)]


def seed(db):
    from app import crud, schemas
    from app.models import SafetyReportRoute

    partner = crud.create_partner(db, schemas.PartnerCreate(partner_code="JOURNAL", partner_name="Journal partner"))
    product = crud.create_product(db, schemas.ProductCreate(product_name="Journal product"))
    identifiers = {}
    for index, (name, kinds) in enumerate([
        ("Quality and medical", ["quality", "medical"]),
        ("Medical only", ["medical"]), ("Other message", ["other"]),
        ("Inactive quality", ["quality"]), ("Deleted route", ["quality"]),
        ("Deleted report", ["quality"]),
    ]):
        report = crud.create_safety_report(db, schemas.SafetyReportCreate(
            received_date=date(2026, 11, index + 1), raw_text=name,
            message_direction="our_company_to_partner", partner_id=partner.id,
            product_ids=[product.id]))
        for kind in kinds:
            db.add(SafetyReportRoute(report=report, route_kind=kind,
                route_number=f"{report.safety_report_number}/{kind}",
                is_active=name != "Inactive quality", is_deleted=name == "Deleted route"))
        if name == "Deleted report":
            report.is_deleted = True
        identifiers[name] = (report.id, report.safety_report_number)
    historical = crud.create_incoming_request(db, schemas.IncomingRequestCreate(
        received_date=date(2026, 11, 1), source_text="Legacy quality entry",
        message_category="quality", partner_id=partner.id, product_ids=[product.id]))
    db.commit()
    return identifiers, historical.message_number, partner.id, product.id


def test_work_sections_and_journal_use_same_filters_and_export(client):
    from app.database import SessionLocal
    with SessionLocal() as db:
        identifiers, historical, partner_id, product_id = seed(db)
    section = client.get("/quality-complaints")
    assert section.status_code == 200
    expected = {identifiers["Quality and medical"][1], historical}
    assert {entry.number for entry in section.context["entries"]} == expected
    assert section.context["active_page"] == "quality_complaints"
    assert '?step=quality' in section.text
    assert '/safety-reports/new?route_kind=quality' in section.text
    assert 'form="journal-filters" formaction="/message-journal/export.xlsx"' in section.text
    assert 'name="route_kind" value="quality"' in section.text
    incoming = client.get("/incoming-requests")
    assert 'href="/message-journal/export.xlsx"' in incoming.text
    assert 'href="/incoming-requests/export.xlsx"' not in incoming.text
    # A section stays scoped even if a conflicting query is supplied.
    assert {entry.number for entry in client.get("/quality-complaints?route_kind=other").context["entries"]} == expected
    filtered = client.get("/message-journal", params={"route_kind": "quality"})
    assert {entry.number for entry in filtered.context["entries"]} == expected
    query = {"route_kind": "quality", "partner_id": partner_id, "product_id": product_id,
             "date_from": "2026-11-01", "date_to": "2026-11-01"}
    rows = csv_rows(client.get("/message-journal/export.csv", params=query))
    assert {row["message number"] for row in rows} == expected
    assert len(rows) == 2  # The message with two routes is still one row.
    rows = csv_rows(client.get("/message-journal/export.csv", params={**query, "search": "legacy"}))
    assert [row["message number"] for row in rows] == [historical]
    for path, number in [("/medical-requests", identifiers["Medical only"][1]),
                         ("/other-messages", identifiers["Other message"][1])]:
        page = client.get(path)
        assert page.status_code == 200
        assert number in {entry.number for entry in page.context["entries"]}


def test_classic_download_includes_every_page_and_old_export_alias_matches(client):
    from app.database import SessionLocal
    with SessionLocal() as db:
        identifiers, historical, _, _ = seed(db)
    page = client.get("/message-journal?per_page=1&page=2")
    assert len(page.context["entries"]) == 1
    assert page.context["pagination"].total == 6
    rows = xlsx_rows(client.get("/message-journal/export.xlsx?layout=classic&per_page=1&page=2"))
    assert len(rows) == 7  # Header and all six nondeleted messages.
    numbers = {row[0] for row in rows[1:]}
    assert historical in numbers
    assert identifiers["Deleted report"][1] not in numbers
    assert rows == xlsx_rows(client.get("/incoming-requests/export.xlsx"))
    assert csv_rows(client.get("/message-journal/export.csv")) == csv_rows(client.get("/incoming-requests/export.csv"))
    response = client.get("/message-journal/export.csv?route_kind=other&search=absent")
    assert csv_rows(response) == []


def test_case_only_product_filter_and_deleted_associations(client):
    from app import crud, schemas
    from app.database import SessionLocal
    with SessionLocal() as db:
        product = crud.create_product(db, schemas.ProductCreate(product_name="Case-only journal product"))
        report = crud.create_safety_report(db, schemas.SafetyReportCreate(message_direction="our_company_to_partner"))
        case = crud.create_case_from_report(db, report)
        link = crud.add_case_product(db, case, schemas.CaseProductCreate(product_id=product.id))
        product_id, number, link_id = product.id, report.safety_report_number, link.id
    params = {"route_kind": "pv", "product_id": product_id}
    rows = csv_rows(client.get("/message-journal/export.csv", params=params))
    assert [row["message number"] for row in rows] == [number]
    assert rows[0]["products"] == "Case-only journal product"
    with SessionLocal() as db:
        from app.models import CaseProduct
        db.get(CaseProduct, link_id).is_deleted = True
        db.commit()
    assert csv_rows(client.get("/message-journal/export.csv", params=params)) == []


def test_only_explicit_e2b_mirrors_are_merged_and_followup_uses_case_id(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import E2BImportBatch, E2BImportItem, E2BTransmission
    with SessionLocal() as db:
        report = crud.create_safety_report(db, schemas.SafetyReportCreate(message_direction="our_company_to_partner"))
        case = crud.create_case_from_report(db, report)
        report.case_id = case.id
        mirror = crud.create_incoming_request(db, schemas.IncomingRequestCreate(source_text="E2B mirror", case_id=case.id,
            patient_information="Synthetic patient summary", adverse_event="Synthetic event"))
        separate = crud.create_incoming_request(db, schemas.IncomingRequestCreate(source_text="Separate follow-up", case_id=case.id))
        batch = E2BImportBatch(source_filename="synthetic.xml", zip_checksum_sha256="a" * 64, status="imported")
        db.add(batch)
        db.flush()
        item = E2BImportItem(batch_id=batch.id, original_path="synthetic.xml", file_name="synthetic.xml", file_role="xml")
        db.add(item)
        db.flush()
        db.add(E2BTransmission(batch_id=batch.id, case_id=case.id, safety_report_id=report.id,
                              import_item_id=item.id, incoming_request_id=mirror.id))
        followup = crud.create_safety_report(db, schemas.SafetyReportCreate(
            message_direction="our_company_to_partner", raw_text="Follow-up receipt"))
        followup.case_id = case.id
        numbers = report.safety_report_number, separate.message_number, followup.safety_report_number
        case_number = case.case_number
        db.commit()
    rows = csv_rows(client.get("/message-journal/export.csv"))
    assert {row["message number"] for row in rows} == set(numbers)
    imported = next(row for row in rows if row["message number"] == numbers[0])
    assert imported["patient information"] == "Synthetic patient summary"
    assert imported["adverse event"] == "Synthetic event"
    assert imported["source text"] == "E2B mirror"
    assert next(row for row in rows if row["message number"] == numbers[2])["case number"] == case_number


@pytest.mark.parametrize("query", ["route_kind=unknown", "date_from=invalid", "date_from=2026-11-10&date_to=2026-11-01"])
def test_invalid_journal_filters_are_rejected(client, query):
    assert client.get("/message-journal?" + query).status_code == 422
    assert client.get("/message-journal/export.xlsx?" + query).status_code == 422


def test_new_message_preselects_work_section_and_can_be_saved(client):
    response = client.get("/safety-reports/new?route_kind=quality")
    assert response.status_code == 200
    assert response.context["values"]["routes"] == ["quality"]
    values = dict(response.context["values"])
    values.update(csrf=re.search(r'name="csrf" value="([^"]+)"', response.text).group(1),
                  received_date="2026-11-18", raw_text="Quality intake from work section")
    result = client.post("/safety-reports/intake", data=values, follow_redirects=False)
    assert result.status_code == 303, result.text[:500]
    assert client.get("/quality-complaints").context["pagination"].total == 1


def test_view_only_hides_downloads_and_cannot_export(client):
    from tests.test_access_control_matrix import set_permissions
    set_permissions(["view"])
    for path in ["/message-journal", "/quality-complaints", "/medical-requests", "/other-messages", "/safety-reports"]:
        response = client.get(path)
        assert response.status_code == 200
        assert '/message-journal/export.xlsx' not in response.text
    for path in ["/message-journal/export.xlsx", "/message-journal/export.csv", "/incoming-requests/export.xlsx"]:
        assert client.get(path).status_code == 403
    set_permissions(["export"])
    assert client.get("/message-journal/export.xlsx").status_code == 403
