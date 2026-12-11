import json
from pathlib import Path

from lxml import html

from tests.test_concurrent_forms import Forms
from tests.test_psur_plan_workspace import catalog, create_plan

REGISTER = "/safety-reference"
UPLOAD = REGISTER + "/revisions"


def product_with_certificates():
    from app.database import SessionLocal
    from app.models import ProductRegistrationCertificate

    partner_id, _, substance_id, registrations = catalog()
    with SessionLocal() as db:
        product_id = db.get(ProductRegistrationCertificate, registrations[0]).product_id
    return partner_id, substance_id, product_id, registrations


def csrf(client, product_id):
    page = client.get(REGISTER, params={"product_id": product_id})
    assert page.status_code == 200
    return Forms(page.text).forms[UPLOAD]["csrf"]


def upload(client, product_id, *, payload=None, files=None):
    data = {"csrf": csrf(client, product_id), "product_id": product_id, "kind": "smpc"}
    data.update(payload or {})
    return client.post(
        UPLOAD, data=data, files=files if files is not None else [
            ("files", ("document.docx", b"synthetic Word document")),
            ("files", ("document.pdf", b"%PDF-1.4 synthetic PDF")),
        ],
        follow_redirects=False,
    )


def test_add_document_picker_is_available_from_unfiltered_register(client):
    from app.database import SessionLocal
    from app.models import Substance
    from tests.test_access_control_matrix import set_permissions

    _, substance_id, product_id, registrations = product_with_certificates()
    with SessionLocal() as db:
        db.get(Substance, substance_id).inn_name = "Испытательный сартан"
        db.commit()

    page = client.get(REGISTER)
    assert page.status_code == 200
    rendered = html.fromstring(page.text)
    assert rendered.xpath('//button[@data-bs-target="#new-reference-dialog"][.//span[text()="Добавить"]]')
    assert rendered.xpath(f'//*[@id="new-reference-dialog"]//form[@action="{UPLOAD}"]')
    assert "нажмите «Найти»" not in page.text
    choices = json.loads(rendered.xpath('string(//*[@id="reference-product-choices"])'))
    choice = next(row for row in choices if product_id in row["product_ids"])
    assert {"тестовый лп", "испытательный сартан"} <= set(choice["names"])
    assert {row["id"] for row in choice["registrations"]} == set(registrations)

    set_permissions(["view"])
    rendered = html.fromstring(client.get(REGISTER).text)
    assert not rendered.xpath('//*[@id="new-reference-dialog" or @id="reference-product-choices"]')


def test_independent_scopes_and_immutable_files(client):
    from app.database import SessionLocal
    from app.models import SafetyReferenceDocument

    partner_id, _, product_id, registrations = product_with_certificates()
    assert REGISTER not in client.get("/").text.split("<main", 1)[-1]
    assert f"{REGISTER}?product_id={product_id}" in client.get(f"/products/{product_id}").text
    assert f"{REGISTER}?partner_id={partner_id}" in client.get(f"/partners/{partner_id}").text
    assert REGISTER in client.get("/documents").text

    for country, registration in zip(("RU", "KZ"), registrations, strict=True):
        response = upload(client, product_id, payload={"country_code": country, "registration_id": registration})
        assert "message=" in response.headers["location"], response.text

    with SessionLocal() as db:
        russia = db.query(SafetyReferenceDocument).filter_by(country_code="RU").one()
        document_id, old, version = russia.id, russia.active_revision, russia.version
        first_id = old.id
        attachments = [row.document_version.attachment_id for row in old.files]

    assert client.get(f"/documents/{attachments[0]}/download").content == b"synthetic Word document"
    assert client.get(f"/documents/{attachments[1]}/download").content.startswith(b"%PDF-1.4")
    blocked = client.post(f"/documents/{attachments[0]}/delete", data={"expected_version": 1})
    assert blocked.status_code == 409
    response = upload(client, product_id, payload={
        "document_id": document_id, "expected_version": version, "revision_status": "draft", "label": "2",
    })
    assert "message=" in response.headers["location"]
    with SessionLocal() as db:
        russia = db.get(SafetyReferenceDocument, document_id)
        assert russia.active_revision.id == first_id
        draft_id = russia.revisions[0].id
        assert russia.revisions[0].status == "draft"
        version = russia.version

    action = f"{REGISTER}/{document_id}/revisions/{draft_id}/status"
    data = {"csrf": csrf(client, product_id), "expected_version": version, "revision_status": "active"}
    location = client.post(action, data=data, follow_redirects=False).headers["location"]
    assert "message=" in location and f"open_document={document_id}" in location
    assert client.post(action, data=data).status_code == 409

    with SessionLocal() as db:
        russia = db.get(SafetyReferenceDocument, document_id)
        assert russia.active_revision.id == draft_id
        assert [row.status for row in russia.revisions] == ["active", "archived"]
        assert db.query(SafetyReferenceDocument).filter_by(country_code="KZ").one().active_revision.label == "1"
    page = client.get(REGISTER, params={"product_id": product_id})
    rendered = html.fromstring(page.text)
    assert not rendered.xpath('//*[@id="reference-smpc"]//input[@type="file"]')
    assert not rendered.xpath('//*[@id="reference-smpc"]//a[normalize-space(.)="Карточка ЛП"]')
    assert rendered.xpath('//*[@id="new-reference-dialog"]//input[@type="file"][@multiple]')
    revision_option = rendered.xpath(f'//*[@id="reference-revision-document"]/option[@value="{document_id}"]')
    assert revision_option and revision_option[0].get("data-product-id") == product_id
    assert int(revision_option[0].get("data-version")) > version
    rows = rendered.xpath('//*[@id="reference-smpc"]/details')
    assert len(rows) == 2 and all("open" not in row.attrib for row in rows)
    russia_row = rendered.get_element_by_id(f"reference-document-{document_id}")
    summary = russia_row.find("summary")
    assert "ОХЛП · Тестовый ЛП" in summary.text_content()
    assert "RU · РУ RU-1" in " ".join(summary.text_content().split())
    assert not summary.xpath(".//a | .//table | .//form")
    assert not rendered.xpath('//*[@id="reference-leaflet"]')
    assert len(russia_row.xpath(".//tbody/tr")) == 2
    reopened = client.get(REGISTER, params={"product_id": product_id, "open_document": document_id})
    tree = html.fromstring(reopened.text)
    assert tree.xpath(f'//details[@open and @id="reference-document-{document_id}"]')
    assert "RU-1" in page.text and "RU-2" in page.text
    assert all(label in page.text for label in ("ОХЛП", "ЛВ", "ИМП", "CCDS/CCSI", "Другое"))


def test_partial_upload_rolls_back_rows_and_files(client):
    from app.config import get_settings
    from app.database import SessionLocal
    from app.models import Attachment, SafetyReferenceDocument

    _, _, product_id, _ = product_with_certificates()
    storage = get_settings().storage_root
    upload_dir = Path(storage) / "documents"
    original = set(upload_dir.glob("*"))
    with SessionLocal() as db:
        count = db.query(Attachment).count()
    response = upload(client, product_id, files=[
        ("files", ("first.doc", b"Word")),
        ("files", ("empty.pdf", b"")),
    ])
    assert "validation=" in response.headers["location"]
    with SessionLocal() as db:
        assert db.query(SafetyReferenceDocument).count() == 0
        assert db.query(Attachment).count() == count
    assert set(upload_dir.glob("*")) == original


def test_historical_psur_requests_show_current_documents_and_both_certificates(client):
    from datetime import date

    from app.database import SessionLocal
    from app.models import Product, ProductRegistrationCertificate, ProductSubstance, PSURPlan, PSURReport

    holder, substance, product_id, registrations = product_with_certificates()
    with SessionLocal() as db:
        product = db.get(Product, product_id)
        product.dosage_form, product.strength = "Таблетки", "7 мг"
        old = Product(product_code="TERMINATED-TEST-LP", product_name=product.product_name, mah_partner_id=holder,
                      dosage_form=product.dosage_form, strength=product.strength, is_active=False)
        db.add(old)
        db.flush()
        db.add_all([
            ProductSubstance(product_id=old.id, substance_id=substance),
            ProductRegistrationCertificate(product_id=old.id, registration_number="RU-OLD", country_code="RU",
                                           dosage_form="Таблетки", status="inactive"),
        ])
        db.get(ProductRegistrationCertificate, registrations[0]).country_code = "RU"
        plan = PSURPlan(product_id=old.id, active_substance_id=substance, status="Submitted",
                        reporting_period_start=date(2018, 1, 1), reporting_period_end=date(2022, 12, 31),
                        data_lock_point=date(2022, 12, 31))
        db.add(plan)
        db.flush()
        report = PSURReport(plan_id=plan.id)
        db.add(report)
        db.flush()
        number = report.number
        db.commit()

    for kind, registration in (("smpc", registrations[0]), ("instruction", registrations[0]), ("leaflet", registrations[1])):
        response = upload(client, product_id, payload={"kind": kind, "registration_id": registration})
        assert "message=" in response.headers["location"]

    base = f"/psur/reports/{number}?tab=preparation&section=requests"
    response = client.get(base + "&data=safety")
    panel = html.fromstring(response.text).get_element_by_id("safety-reference")
    assert "ОХЛП" in panel.text_content() and "ИМП" in panel.text_content()
    assert "ЛВ" not in panel.text_content()
    assert "Действующая редакция по новому РУ" in panel.text_content()
    assert "На дату среза по данным реестра" not in panel.text_content()
    assert len(panel.xpath('.//a[contains(@href, "/download")]')) == 4
    registry_response = client.get(panel.xpath('.//a[contains(@href, "include_successors")]/@href')[0])
    assert registry_response.status_code == 200
    assert "ОХЛП" in registry_response.text and registry_response.text.count('id="reference-document-') == 2

    response = client.get(base + "&data=registrations")
    panel = html.fromstring(response.text).get_element_by_id("psur-registrations")
    assert panel.xpath('.//a[text()="RU-1"]') and panel.xpath('.//a[text()="RU-OLD"]')
    assert not panel.xpath('.//a[text()="RU-2"]')
    assert "Недействующий" in panel.text_content()


def test_psur_and_psmf_use_exact_selected_revision(client):
    from app.database import SessionLocal
    from app.models import (
        PSURReport, PSURSafetyReference, PSMFComponent, PSMFDocumentLink, SafetyReferenceDocument,
    )

    partner_id, substance_id, product_id, registrations = product_with_certificates()
    create_plan(client, partner_id, substance_id, registrations[0], 2026, "individual")
    for index, registration in enumerate(registrations):
        result = upload(client, product_id, payload={
            "registration_id": registration, "effective_from": "2026-05-10",
            "label": f"Initial-{index}", "change_summary": f"Revision changes {index}",
        })
        assert "message=" in result.headers["location"], result.text
    with SessionLocal() as db:
        report = db.query(PSURReport).filter_by(holder_id=partner_id).one()
        plan_id = report.plan_id
        number = report.number
        section_id = next(row.id for row in report.plan.sections if row.section_code == "4")
        document = db.query(SafetyReferenceDocument).filter_by(registration_id=registrations[0]).one()
        document_id, revision_id, expected = document.id, document.active_revision.id, document.version
        file = document.active_revision.files[1]
        version_id = file.document_version_id

    report_url = f"/psur/reports/{number}"
    page_url = f"{report_url}?tab=preparation&section=sections&edit_section={section_id}"
    action = f"{report_url}/preparation/safety-reference"
    page = client.get(page_url)
    assert page.status_code == 200
    assert "Initial-0" in page.text and "Initial-1" not in page.text
    assert f"/safety-reference?psur_report={number}" in page.text
    assert "Revision changes 0" in page.text
    requests_url = f"{report_url}?tab=preparation&section=requests"
    safety_url = requests_url + "&data=safety"
    requests_tree = html.fromstring(client.get(requests_url).text)
    assert requests_tree.xpath(f'//a[@href="{safety_url}#safety-reference"]')
    request_panel = html.fromstring(client.get(safety_url).text).get_element_by_id("safety-reference")
    assert "ОХЛП" in request_panel.text_content()
    assert "Revision changes 0" in request_panel.text_content()
    assert "Revision changes 1" not in request_panel.text_content()
    assert request_panel.xpath('.//li//a[contains(@href, "/download")]')
    assert not request_panel.xpath(".//form")
    fields = Forms(page.text).forms[action]
    response = client.post(action, data={**fields, "revision_ids": revision_id}, follow_redirects=False)
    assert "message=" in response.headers["location"], response.text

    client.get("/psmf")
    with SessionLocal() as db:
        component = db.query(PSMFComponent).filter_by(code="Приложение З-3").first()
        assert component is not None
        component_id = component.id
    annex = client.get("/psmf", params={"tab": "partner_annexes", "component_id": component_id, "partner_id": partner_id})
    assert f"/safety-reference?partner_id={partner_id}&amp;psmf=true" in annex.text
    psmf_register = client.get(REGISTER, params={"partner_id": partner_id, "psmf": "true"})
    freeze_action = f"{REGISTER}/files/{version_id}/psmf"
    fields = Forms(psmf_register.text).forms[freeze_action]
    response = client.post(freeze_action, data={**fields, "included": "true"}, follow_redirects=False)
    assert "message=" in response.headers["location"], response.text

    result = upload(client, product_id, payload={
        "document_id": document_id, "expected_version": expected,
        "effective_from": "2026-08-01", "label": "Later",
    })
    assert "message=" in result.headers["location"], result.text
    with SessionLocal() as db:
        assert db.get(PSURSafetyReference, (plan_id, revision_id)) is not None
        assert db.query(PSMFDocumentLink).filter_by(partner_id=partner_id, is_included=True).one().document_version_id == version_id
        assert db.get(SafetyReferenceDocument, document_id).active_revision.label == "Later"
    page = client.get(page_url)
    rendered = html.fromstring(page.text)
    assert rendered.xpath(f'//input[@name="revision_ids"][@value="{revision_id}"][@checked]')
    assert "по данным реестра — <strong>Initial-0</strong>" in page.text
