from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from io import BytesIO
from urllib.parse import unquote
import uuid

from xml.etree import ElementTree as ET
from zipfile import ZipFile

from tests.test_concurrent_forms import Forms
from tests.test_psur_plan_workspace import catalog, create_plan


def form(client, page, action):
    response = client.get(page)
    assert response.status_code == 200
    fields = Forms(response.text).forms[action]
    if action.endswith("/versions"):
        fields.pop("files", None)
    return fields


def upload(client, base, name, content, note=""):
    url = base + "/versions"
    response = client.post(url, data={**form(client, base, url), "note": note},
                           files={"file": (name, content)}, follow_redirects=False)
    assert "message=" in response.headers.get("location", ""), response.text


def filing_form(base, client, **overrides):
    from app.database import SessionLocal
    from app.models import PSURReport

    with SessionLocal() as db:
        plan_version = db.get(PSURReport, int(base.rsplit("/", 1)[-1])).plan.version
    text = client.get(base).text
    csrf = Forms(text).forms[base + "/materials"]["csrf"]
    return dict(csrf=csrf, expected_version=plan_version, request_key=str(uuid.uuid4()),
                version_number=1, filing_date="2026-08-06", delivery="submitted",
                ais_number="AIS-77", acknowledgement_code="NOTICE-77", **overrides)


def create_report(client):
    from app.database import SessionLocal
    from app.models import PSURReport

    holder, _, substance, scope = catalog()
    create_plan(client, holder, substance, scope[0], 2026, "individual")
    with SessionLocal() as db:
        report = db.query(PSURReport).filter_by(holder_id=holder).one()
        return f"/psur/reports/{report.number}", holder


def test_delete_report_from_overview_records_reason_and_allows_replacement(client):
    from app.database import SessionLocal
    from app.models import AuditTrail, PSURReport

    base, holder = create_report(client)
    upload(client, base, "test-report.docx", b"synthetic report")
    number = int(base.rsplit("/", 1)[-1])
    with SessionLocal() as db:
        report = db.get(PSURReport, number)
        plan_id = report.plan_id
        substance = report.plan.active_substance_id
        scope = report.scope[0]["key"]
        document_id = report.latest.document_id

    action = f"/psur/{plan_id}/delete"
    page = client.get(base)
    assert 'data-psur-card-panel="overview"' in page.text
    assert '<option value="Дубликат">Дубликат</option>' in page.text
    legacy = client.get("/psur/legacy")
    assert f'href="{base}?delete=1#psur-delete"' in legacy.text
    assert action not in Forms(legacy.text).forms

    reason = "Дубликат · Зарегистрировано повторно"
    response = client.post(action, data={
        **Forms(page.text).forms[action],
        "delete_reason": "Дубликат",
        "delete_explanation": "  Зарегистрировано повторно  ",
    }, follow_redirects=False)
    assert response.status_code == 303
    assert "ПООБ удалён." in unquote(response.headers["location"]).replace("+", " ")
    assert client.get(base).status_code == 404
    assert client.get(f"/api/psur/{plan_id}").status_code == 404
    assert base not in client.get("/psur", params={"holder": holder, "expand": True}).text
    audit = client.get("/audit-log", params={"entity_type": "PSURPlan", "action": "soft_delete", "search": reason})
    assert audit.status_code == 200
    assert f"Карточка ПООБ № {number}" in audit.text and reason in audit.text

    with SessionLocal() as db:
        report = db.get(PSURReport, number)
        entry = db.query(AuditTrail).filter_by(entity_type="PSURPlan", entity_id=plan_id, action="soft_delete").one()
        assert report.plan.is_deleted and report.plan.delete_reason == entry.change_reason == reason
        assert report.plan.deleted_by == entry.user_id == entry.changed_by and entry.user.login == "test-admin"
        assert entry.changed_at and report.plan.deleted_at
        assert report.latest.document_id == document_id and not report.latest.document.is_deleted
        assert report.scope and report.scope_key is None

    replacement = create_plan(client, holder, substance, scope, 2026, "individual", number="1")
    assert "message=" in replacement.headers["location"]


def test_delete_report_requires_valid_reason_csrf_and_permission(client):
    from app.database import SessionLocal
    from app.models import AuditTrail, PSURReport
    from tests.test_access_control_matrix import set_permissions

    base, _ = create_report(client)
    with SessionLocal() as db:
        plan_id = db.get(PSURReport, int(base.rsplit("/", 1)[-1])).plan_id
    action = f"/psur/{plan_id}/delete"
    fields = form(client, base, action)
    for reason in ("", "Произвольное значение", "Другое"):
        response = client.post(action, data={**fields, "delete_reason": reason, "delete_explanation": "  "})
        assert response.status_code == 200
        assert 'id="psur-delete" open' in response.text
        assert "Выберите причину удаления" in response.text
    assert client.post(action, data={**fields, "delete_reason": "Дубликат", "csrf": ""}).status_code == 403

    set_permissions(["view", "edit"])
    assert action not in Forms(client.get(base).text).forms
    assert client.post(action, data={**fields, "delete_reason": "Дубликат"}).status_code == 403
    with SessionLocal() as db:
        assert not db.query(AuditTrail).filter_by(entity_id=plan_id, action="soft_delete").count()


def test_preparation_shows_all_psur_sections_in_number_order(client):
    from html import unescape
    from re import findall

    from app.psur_sections import PSUR_SECTIONS_20261125

    base, _ = create_report(client)
    response = client.get(base, params={"tab": "preparation", "section": "sections"})
    assert response.status_code == 200
    titles = findall(r'#section-text"[^>]*>(\d+)\. ([^<]+)</a>', response.text)
    assert [(code, unescape(title)) for code, title in titles] == list(PSUR_SECTIONS_20261125)


def test_case_decisions_csv_remains_available_to_existing_callers(client):
    from app.database import SessionLocal
    from app.models import Case, PSURCase, PSURReport
    from tests.test_access_control_matrix import set_permissions

    base, holder = create_report(client)
    with SessionLocal() as db:
        plan_id = db.query(PSURReport).filter_by(holder_id=holder).one().plan_id

    requests_page = base + "?tab=preparation&section=requests"
    line_listing = f"/api/psur/{plan_id}/cases/export.csv"
    csv_url = f"{line_listing}?layout=decisions"
    assert csv_url not in client.get(requests_page).text
    assert client.get(csv_url).content == "Случай;Решение".encode("utf-8-sig")

    with SessionLocal() as db:
        for number, data in [
            ("SYNTH-03", {"case_included": False, "reason_excluded": "Вне состава отчёта"}),
            ("SYNTH-01", {"case_included": True}),
            ("SYNTH-02", {"case_included": False, "assessment_comment": "Требует проверки: состав"}),
            ("SYNTH-04", {"case_included": True, "is_deleted": True}),
            ("=SYNTH-05", {"case_included": True}),
        ]:
            db.add(PSURCase(psur_plan_id=plan_id, case=Case(case_number=number), **data))
        db.add(Case(case_number="SYNTH-OUTSIDE"))
        db.commit()

    response = client.get(csv_url)
    assert response.status_code == 200
    assert response.content == (
        "Случай;Решение\n'=SYNTH-05;Включён\nSYNTH-01;Включён\n"
        "SYNTH-02;На проверке\nSYNTH-03;Исключён"
    ).encode("utf-8-sig")
    assert unquote(response.headers["content-disposition"]).endswith("Случаи_ПООБ.csv")
    assert response.headers["cache-control"] == "no-store"
    assert client.get(line_listing).text.startswith("case_number,received_date")
    assert csv_url not in client.get(base + "?tab=preparation&section=cases").text

    set_permissions(["view"])
    assert "Выгрузить случаи CSV" not in client.get(requests_page).text
    assert client.get(csv_url).status_code == 403


def test_postmarketing_reaction_workbook_from_requests(client, tmp_path):
    import json

    from lxml import html

    from app.config import get_settings
    from app.database import SessionLocal
    from app.journal_template import NS
    from app.models import Case, CaseClinicalRecord, CaseProduct, CaseProductReactionAssessment, PSURCase, PSURReport, Reaction
    from tests.test_access_control_matrix import set_permissions

    def worksheet_rows(payload, sheet=1):
        with ZipFile(BytesIO(payload)) as workbook:
            root = ET.fromstring(workbook.read(f"xl/worksheets/sheet{sheet}.xml"))
            strings = ["".join(cell.itertext()) for cell in ET.fromstring(workbook.read("xl/sharedStrings.xml"))]
        rows = []
        for row in root.findall("x:sheetData/x:row", NS):
            cells = []
            for cell in row:
                val = cell.findtext("x:v", namespaces=NS)
                if cell.get("t") == "s":
                    val = strings[int(val)]
                elif cell.get("t") == "n":
                    val = int(val)
                elif cell.get("t") == "inlineStr":
                    val = cell.findtext("x:is/x:t", namespaces=NS)
                cells.append(val)
            rows.append(cells)
        return rows

    storage = get_settings().storage_root
    assert storage.is_relative_to(tmp_path)
    for directory, language, labels in (
        ("meddra", "Russian", ("Система", "Реакция A", "Реакция B")),
        ("meddra-en", "English", ("System", "Reaction A", "Reaction B")),
    ):
        catalog_path = storage / directory
        catalog_path.mkdir(parents=True)
        (catalog_path / "meddra_release.asc").write_text(f"29.0${language}$$$$\n", encoding="utf-8")
        (catalog_path / "soc.asc").write_text(f"99990001${labels[0]}$Test$$$$$$$$\n", encoding="utf-8")
        (catalog_path / "pt.asc").write_text(
            f"99991000${labels[1]}$$99990001$$$$$$$$\n99992000${labels[2]}$$99990001$$$$$$$$\n", encoding="utf-8",
        )
        (catalog_path / "llt.asc").write_text("99991001$Synthetic LLT$99991000$$$$$$$Y$$\n", encoding="utf-8")

    base, holder = create_report(client)
    with SessionLocal() as db:
        report = db.query(PSURReport).filter_by(holder_id=holder).one()
        plan_id = report.plan_id
        report.international_birth_date = date(2024, 1, 1)
        report.plan.reporting_period_start = date(2026, 1, 1)
        report.plan.reporting_period_end = report.plan.data_lock_point = date(2026, 6, 30)
        scope_row = report.scope[0]

        def add_case(number, received, **fields):
            case = Case(case_number=number, initial_received_date=received, **fields)
            drug = CaseProduct(case=case, product_id=scope_row["product_id"], drug_role="suspect",
                               authorization_number=scope_row["registration"], authorization_country_code=scope_row["country"])
            db.add(case)
            return case, drug

        onsite, _ = add_case("SYNTH-INTERVAL", date(2026, 1, 1), report_type="spontaneous")
        db.add_all([
            Reaction(case=onsite, is_serious=True, meddra_llt_code="99991001", meddra_version="29.0"),
            Reaction(case=onsite, is_serious=False, meddra_pt_code="99991000"),
            Reaction(case=onsite, is_serious=False, meddra_pt_code="99992000"),
            Reaction(case=onsite, is_serious=True, meddra_pt_code="99991000", is_deleted=True),
            Reaction(case=onsite, is_serious=False, reported_term="Not coded"),
        ])
        prior, _ = add_case("SYNTH-PRIOR", date(2025, 5, 1), report_type="literature")
        db.add(Reaction(case=prior, is_serious=True, meddra_pt_code="99991000"))
        excluded, _ = add_case("SYNTH-EXCLUDED", date(2026, 1, 2), report_type="spontaneous")
        db.add(Reaction(case=excluded, is_serious=True, meddra_pt_code="99991000"))
        db.add(PSURCase(psur_plan_id=plan_id, case=excluded, case_included=False, reason_excluded="Reviewed"))
        late, _ = add_case("SYNTH-LATE", date(2026, 7, 1), report_type="spontaneous")
        db.add(Reaction(case=late, is_serious=True, meddra_pt_code="99991000"))
        add_case("SYNTH-NARRATIVE", date(2026, 2, 1), report_type="spontaneous", narrative="Only a narrative")
        add_case("SYNTH-INVALID", date(2026, 2, 1), report_type="spontaneous", workflow_status="invalid")
        post_dlp, _ = add_case("SYNTH-FOLLOWUP", date(2026, 5, 1), report_type="spontaneous",
                               latest_received_date=date(2026, 7, 2))
        db.add(Reaction(case=post_dlp, is_serious=True, meddra_pt_code="99991000"))
        solicited, drug = add_case("SYNTH-SOLICITED", date(2026, 6, 30), report_type="e2b")
        event = Reaction(case=solicited, is_serious=True, meddra_pt_code="99991000")
        db.add_all([event, Reaction(case=solicited, is_serious=False, meddra_pt_code="99991000")])
        db.flush()
        db.add_all([
            CaseClinicalRecord(case_id=solicited.id, kind="report", fields_json=json.dumps({"C.1.3": {"value": "2"}})),
            CaseClinicalRecord(case_id=solicited.id, kind="study", fields_json=json.dumps({"C.5.4": {"value": "3"}})),
            CaseProductReactionAssessment(case_product_id=drug.id, reaction_id=event.id, relatedness="possible", causality_method="manual_text"),
        ])
        db.commit()

    url = f"/api/psur/{plan_id}/cases/tabulation.xlsx"
    requests_page = base + "?tab=preparation&section=requests"
    requests_tree = html.fromstring(client.get(requests_page).text)
    assert requests_tree.xpath(f'//a[@href="{url}"][.//span[text()="Выгрузка ИСНР для ПООБ"]]')
    assert url not in client.get(base + "?tab=preparation&section=cases").text
    legacy = html.fromstring(client.get(f"/psur/{plan_id}").text)
    assert legacy.xpath('//*[@id="partner-requests"]//a[contains(@href, "tabulation.xlsx")]/@href') == [url]
    response = client.get(url)
    assert response.status_code == 200, response.text[:500] if response.status_code != 200 else ""
    assert unquote(response.headers["content-disposition"]).endswith("Сводка_реакций_ПООБ.xlsx")
    rows = worksheet_rows(response.content)
    assert rows[0][:2] == ["SOC MedDRA", "PT Name"]
    assert rows[2][2:] == ["Interval", "Cumulative", "Interval", "Cumulative", "Cumulative All", "Interval", "Cumulative"]
    assert rows[3:] == [
        ["System", "Reaction A", 1, 2, 1, 1, 3, 1, 1],
        [None, "Reaction B", 0, 0, 1, 1, 1, 0, 0],
        [None, None, 1, 2, 2, 2, 4, 1, 1],
        [None, "Grand Total", 1, 2, 2, 2, 4, 1, 1],
    ]
    review = worksheet_rows(response.content, sheet=2)
    assert ["SYNTH-INTERVAL", "Проверьте код MedDRA LLT/PT и версию словаря.", 1] in review
    assert any(row[0] == "SYNTH-FOLLOWUP" and "follow-up" in row[1] for row in review)
    listed = {row[0]: row[-1] for row in worksheet_rows(response.content, sheet=3)[1:]}
    assert "SYNTH-LATE" not in listed
    assert listed["SYNTH-NARRATIVE"] == "В карточке отсутствуют структурированные реакции."
    assert listed["SYNTH-INVALID"] == "Требуется проверка статуса ИСНР"
    assert listed["SYNTH-EXCLUDED"] == "Исключён по решению в ПООБ"

    with SessionLocal() as db:
        db.query(PSURReport).filter_by(plan_id=plan_id).one().international_birth_date = None
        db.commit()
    missing_birth = client.get(url)
    assert worksheet_rows(missing_birth.content)[-1] == [None, "Grand Total", 1, None, 2, None, None, 1, None]
    with SessionLocal() as db:
        for reaction in db.query(Reaction):
            reaction.is_deleted = True
        db.commit()
    unstructured = client.get(url)
    assert worksheet_rows(unstructured.content)[-1] == [None, "Grand Total", *([None] * 7)]
    assert any(row[0] == "SYNTH-NARRATIVE" for row in worksheet_rows(unstructured.content, sheet=3))
    with ZipFile(BytesIO(unstructured.content)) as workbook:
        view = ET.fromstring(workbook.read("xl/workbook.xml")).find(".//{*}workbookView")
        assert view.get("activeTab") == "2"
    set_permissions(["view"])
    assert url not in client.get(requests_page).text
    assert client.get(url).status_code == 403


def test_requests_show_current_registrations_and_period_changes_in_report_scope(client):
    from lxml import html

    from app.database import SessionLocal
    from app.models import AuditTrail, ProductRegistrationCertificate, PSURReport
    from tests.test_access_control_matrix import set_permissions

    base, holder = create_report(client)
    with SessionLocal() as db:
        report = db.query(PSURReport).filter_by(holder_id=holder).one()
        selected = db.get(ProductRegistrationCertificate, report.scope[0]["key"])
        selected.registration_number = "RU-RENAMED"
        selected.registration_date = date(2026, 2, 1)
        selected.holder = "Актуальный держатель"
        excluded = db.query(ProductRegistrationCertificate).filter_by(
            product_id=selected.product_id, registration_number="RU-2",
        ).one()
        for row, timestamp, old in (
            (selected, datetime(2025, 12, 31, 21, tzinfo=timezone.utc), "Прежний держатель"),
            (selected, datetime(2026, 6, 30, 21, tzinfo=timezone.utc), "За пределами периода"),
            (excluded, datetime(2026, 3, 1, tzinfo=timezone.utc), "Держатель другого РУ"),
        ):
            db.add(AuditTrail(entity_type="ProductRegistrationCertificate", entity_id=row.id,
                              action="edit", field_name="holder", old_value=old, new_value=row.holder,
                              timestamp=timestamp))
        certificate_id = selected.id
        db.commit()

    requests_url = base + "?tab=preparation&section=requests"
    panel_url = requests_url + "&data=registrations"
    response = client.get(requests_url)
    assert response.status_code == 200
    assert html.fromstring(response.text).xpath(f'//a[@href="{panel_url}#psur-registrations"]')
    response = client.get(panel_url)
    assert response.status_code == 200
    panel = html.fromstring(response.text).get_element_by_id("psur-registrations")
    assert panel.xpath(f'.//a[contains(@href,"open_certificate={certificate_id}")][text()="RU-RENAMED"]')
    assert "Актуальный держатель" in panel.text_content()
    assert "Прежний держатель" in panel.text_content()
    assert "01.01.2026" in panel.text_content()
    assert "Дата регистрации по РУ" in panel.text_content()
    assert all(value not in panel.text_content() for value in ("За пределами периода", "Держатель другого РУ", "RU-2"))

    with SessionLocal() as db:
        db.get(ProductRegistrationCertificate, certificate_id).valid_until = date(2026, 5, 31)
        db.commit()
    response = client.get(panel_url)
    assert "действующие РУ в реестре не найдены" in response.text
    assert "Окончание срока действия по РУ" in response.text

    set_permissions(["view"])
    response = client.get(panel_url)
    assert response.status_code == 200
    assert "Прежний держатель" not in response.text
    assert "Для просмотра истории РУ нужен доступ к журналу аудита." in response.text


def test_approval_file_and_actual_filing_are_downloadable_separately(client):
    base, _ = create_report(client)
    versions = base + "?tab=versions"
    action = base + "/versions"
    fields = form(client, versions, action)
    assert "Загрузить на согласование" in client.get(versions).text
    response = client.post(action, data={**fields, "for_approval": "true"},
                           files={"file": ("approval.pdf", b"%PDF-1.7 approval file")}, follow_redirects=False)
    assert "message=" in response.headers["location"]
    decision = base + "/packages/1/decide"
    response = client.post(decision, data={**form(client, versions, decision), "result": "approved"},
                           follow_redirects=False)
    assert "message=" in response.headers["location"]
    approved = client.get(base + "/packages/1").json()
    assert approved["manifest"]["files"][0]["name"] == "approval.pdf"

    url = "/api" + base + "/filings"
    payload = {**filing_form(base, client), "delivery": "acknowledged", "acknowledgement_code": "РЗН/77"}
    files = {"final_report": ("as-sent.doc", b"final submitted report"),
             "receipt": ("message.eml", b"Subject: confirmation\r\n\r\nOriginal letter")}
    response = client.post(url, data=payload, files=files)
    assert response.status_code == 201, response.text
    filing = response.json()
    assert client.post(url, data=payload, files=files).json() == filing
    page = client.get(base + "?tab=filings")
    assert "as-sent.doc" in page.text and "РЗН-77.eml" in page.text
    file_url = f"{base}/filings/{filing['id']}/files"
    assert client.get(f"{file_url}/{filing['report_document_id']}").content == files["final_report"][1]
    receipt = client.get(f"{file_url}/{filing['receipt_id']}")
    assert receipt.content == files["receipt"][1] and "eml" in receipt.headers["content-disposition"]
    assert client.get(base + "/packages/1").json() == approved

    record, = client.get(url).json()
    replacement = client.post(url, data={**filing_form(base, client), "delivery": "acknowledged",
                              "acknowledgement_code": "РЗН/77", "submission_id": filing["id"],
                              "expected_submission_version": record["record_version"], "reason": "Приложена подписанная копия"},
                              files={"final_report": ("corrected.docx", b"correct report")})
    assert replacement.status_code == 200, replacement.text
    assert replacement.json()["report_document_id"] != filing["report_document_id"]
    assert client.get(f"{file_url}/{filing['report_document_id']}").content == files["final_report"][1]


def test_filing_can_upload_first_version_from_filings_tab(client):
    base, _ = create_report(client)
    action = base + "/filings"
    page = client.get(base + "?tab=filings")
    assert 'name="final_report" type="file" accept=".doc,.docx,.pdf" multiple' in page.text
    payload = {**form(client, base + "?tab=filings", action), "version_number": 1,
               "delivery": "submitted", "filing_date": "2026-08-01"}
    payload.pop("final_report")
    uploads = [("final_report", ("filed.docx", b"as filed in Word")),
               ("final_report", ("filed.pdf", b"%PDF-1.7 as filed"))]
    response = client.post(action, data=payload, files=uploads,
                           follow_redirects=False)
    assert "message=" in response.headers.get("location", ""), response.text
    filing, = client.get("/api" + action).json()
    word_id, pdf_id = filing["report_document_ids"]
    assert filing["version"] == 1 and filing["report_document_id"] == word_id
    download = f"{action}/{filing['id']}/files"
    assert client.get(f"{download}/{word_id}").content == b"as filed in Word"
    assert client.get(f"{download}/{pdf_id}").content == b"%PDF-1.7 as filed"
    page = client.get(base + "?tab=filings").text
    assert "filed.docx" in page and "filed.pdf" in page


def test_filing_selects_attached_documents_and_accepts_additional_uploads(client, tmp_path):
    from app.database import SessionLocal
    from app.models import PSURReport

    base, _ = create_report(client)
    upload(client, base, "attached.docx", b"attached Word")
    action = base + "/materials"
    fields = form(client, base, action)
    fields.pop("files")
    response = client.post(action, data=fields,
                           files={"files": ("attached.pdf", b"%PDF-1.7 attached")}, follow_redirects=False)
    assert "message=" in response.headers.get("location", ""), response.text
    with SessionLocal() as db:
        report = db.get(PSURReport, int(base.rsplit("/", 1)[-1]))
        original_ids = {document.file_name: document.id for document in report.plan.documents}

    page = base + "?tab=filings"
    action = base + "/filings"
    fields = form(client, page, action)
    assert all(f'name="report_document_ids" value="{value}"' in client.get(page).text for value in original_ids.values())
    fields = {key: fields[key] for key in ("csrf", "expected_version", "request_key")}
    fields.update(version_number=1, delivery="submitted", filing_date="2026-08-06")
    response = client.post(action, data=fields, follow_redirects=False)
    assert "validation=" in response.headers["location"]

    api = "/api" + action
    bad_selection = client.post(api, data={**fields, "report_document_ids": "unknown-id"})
    assert bad_selection.status_code == 422
    stored = {path for path in (tmp_path / "uploads").rglob("*") if path.is_file()}
    payload = {**fields, "report_document_ids": [original_ids[name] for name in ("attached.docx", "attached.pdf")]}
    empty_file = [("final_report", ("new.pdf", b"%PDF-1.7 additional")), ("final_report", ("empty.docx", b""))]
    assert client.post(api, data=payload, files=empty_file).status_code == 422
    assert client.get(api).json() == []
    assert {path for path in (tmp_path / "uploads").rglob("*") if path.is_file()} == stored

    extra = {"final_report": ("extra.doc", b"extra Word")}
    response = client.post(api, data=payload, files=extra)
    assert response.status_code == 201, response.text
    filing = response.json()
    assert client.post(api, data=payload, files=extra).json() == filing
    word, pdf, extra_word = filing["report_document_ids"]
    download = f"{action}/{filing['id']}/files"
    assert [client.get(f"{download}/{value}").content for value in (word, pdf, extra_word)] == [
        b"attached Word", b"%PDF-1.7 attached", b"extra Word",
    ]
    assert set(filing["report_document_ids"]).isdisjoint(original_ids.values())

    record, = client.get(api).json()
    correction = {**filing_form(base, client), "submission_id": record["id"],
                  "expected_submission_version": record["record_version"], "reason": "Уточнён комплект",
                  "report_document_ids": [extra_word, pdf]}
    response = client.post(api, data=correction)
    assert response.status_code == 200, response.text
    assert response.json()["report_document_ids"] == [extra_word, pdf]
    assert client.get(f"{download}/{word}").content == b"attached Word"
    assert "Предыдущий файл подачи" in client.get(page).text


def test_archive_outside_plan_saves_unknown_fields_without_a_file(client):
    from app.database import SessionLocal
    from app.models import PSURReport

    holder, _, substance, _ = catalog()
    action = "/psur/plans/new"
    page = client.get(action, params={"holder": holder, "origin": "ready"})
    assert 'name="archived"' in page.text
    payload = {"csrf": Forms(page.text).forms[action]["csrf"], "holder_id": holder,
               "include": substance, "origin": "ready"}
    assert "validation=" in client.post(action, data=payload, follow_redirects=False).headers["location"]
    response = client.post(action, data={**payload, "archived": "true"}, follow_redirects=False)
    assert "message=" in response.headers["location"], response.text
    with SessionLocal() as db:
        report = db.query(PSURReport).filter_by(holder_id=holder).one()
        assert report.status == "archived" and report.scope == []
        assert not report.official_number and not report.versions
        assert report.plan.reporting_period_start is None and report.plan.reporting_period_end is None
        assert report.plan.data_lock_point is None
        plan_id = report.plan_id
    assert "Период не указан" in client.get(response.headers["location"]).text
    assert client.get(f"/api/psur/{plan_id}").json()["reporting_period_end"] is None

    response = client.post(action, data={**payload, "archived": "true"},
                           files={"file": ("archive.pdf", b"archived report")}, follow_redirects=False)
    assert "message=" in response.headers["location"]
    base = response.headers["location"].split("?", 1)[0]
    from lxml import html
    versions = html.fromstring(client.get(base + "?tab=versions").text)
    link, = versions.xpath('//*[@data-psur-card-panel="versions"]//a[text()="archive.pdf"]/@href')
    assert client.get(link).content == b"archived report"
    assert "Номер версии не указан." in versions.text_content()


def test_psur_journal_package_and_receipt_history(client):
    from app.database import SessionLocal
    from app.models import Case, PSURCase, PSURPlan, PSURReport, PSURSection, Submission

    base, holder = create_report(client)
    upload(client, base, "version-one.txt", b"original report")
    with SessionLocal() as db:
        report = db.get(PSURReport, int(base.rsplit("/", 1)[-1]))
        plan = report.plan
        case = Case(case_number="PSUR-SYNTHETIC", narrative="before")
        db.add(case)
        db.flush()
        db.add(PSURCase(psur_plan_id=plan.id, case_id=case.id, case_included=True,
                       assessment_comment="Identified in approved scope"))
        section = db.query(PSURSection).filter_by(psur_plan_id=plan.id).first()
        section.section_text = "before"
        plan_id, case_id = plan.id, case.id
        db.commit()

    manage = base + "/manage"
    action = base + "/packages/1/submit"
    assert "message=" in client.post(action, data=form(client, manage, action), follow_redirects=False).headers["location"]
    api = "/api" + base + "/filings"
    payload = filing_form(base, client)
    assert client.post(api, data=payload).status_code == 422

    action = base + "/packages/1/decide"
    fields = form(client, manage, action)
    fields.update(result="approved", remarks="Checked")
    assert "message=" in client.post(action, data=fields, follow_redirects=False).headers["location"]
    original = client.get(base + "/packages/1").json()
    assert original["decision"]["result"] == "approved"
    assert original["manifest"]["cases"][0]["clinical"]["case"]["narrative"] == "before"
    pinned = original["manifest"]["files"][0]["document_version_id"]

    with SessionLocal() as db:
        db.get(Case, case_id).narrative = "edited later"
        db.get(PSURPlan, plan_id).due_date_internal = date(2026, 9, 1)
        db.commit()
    assert client.get(base + "/packages/1").json() == original
    assert client.get(base + f"/packages/1/files/{pinned}").content == b"original report"

    payload = filing_form(base, client)
    assert client.post(api, data={**payload, "csrf": ""}).status_code == 403
    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = [future.result() for future in (
            pool.submit(client.post, api, data=payload),
            pool.submit(client.post, api, data=payload),
        )]
    assert sorted([one.status_code, two.status_code]) == [200, 201]
    assert one.json()["id"] == two.json()["id"]
    assert client.post(api, data=payload).json()["id"] == one.json()["id"]
    assert client.post(api, data={**payload, "filing_date": "2026-08-07"}).status_code == 422
    assert "#filings\">06.08.2026" not in client.get("/psur", params={"holder": holder}).text

    payload = filing_form(base, client)
    payload.update(delivery="acknowledged", filing_date="2026-08-08")
    response = client.post(api, data=payload, files={"receipt": ("receipt.txt", b"confirmed")})
    assert response.status_code == 201, response.text
    filings = client.get(api).json()
    assert [row["confirmed"] for row in filings] == [False, True]
    assert all(row["regulatory_result"] is None for row in filings)
    assert "#filings\">08.08.2026" in client.get("/psur", params={"holder": holder}).text
    assert "AIS-77" in client.get("/submissions").text
    assert "NOTICE-77.txt" in client.get(base).text
    with ZipFile(BytesIO(client.get("/psur/export.xlsx", params={"holder": holder}).content)) as workbook:
        sheets = ET.fromstring(workbook.read("xl/workbook.xml")).findall(".//{*}sheet")
        assert [sheet.get("name") for sheet in sheets] == ["Реестр", "История"]
        register = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
        assert register.find(".//{*}c[@r='K2']/{*}v").text == str((date(2026, 8, 8) - date(1899, 12, 30)).days)

    row = filings[1]
    payload = filing_form(base, client)
    payload.update(delivery="acknowledged", filing_date="2026-08-07", submission_id=row["id"],
                   expected_submission_version=row["record_version"], reason="Уточнено на основании квитанции")
    response = client.post(api, data=payload, files={"receipt": ("replacement.txt", b"corrected")})
    assert response.status_code == 200, response.text
    changed = client.get(api).json()[1]
    assert len(changed["changes"]) == 1
    previous = changed["changes"][0]["before"]["receipt_id"]
    assert client.get(f"{base}/filings/{changed['id']}/files/{previous}").content == b"confirmed"
    assert client.post(api, data=payload, files={"receipt": ("replacement.txt", b"corrected")}).status_code == 409
    assert "#filings\">07.08.2026" in client.get("/psur", params={"holder": holder}).text

    action = base + "/result/1"
    fields = form(client, manage, action)
    fields.update(result="rejected", event_date="2026-08-09", reference="DEC-1", response_due="2026-09-01",
                  submission_id=changed["id"])
    assert "message=" in client.post(action, data=fields, follow_redirects=False).headers["location"]
    assert [row["regulatory_result"] is not None for row in client.get(api).json()] == [False, True]
    assert client.get(api).json()[1]["regulatory_result"]["result"] == "rejected"
    assert client.get(api).json()[1]["delivered"] == "acknowledged"

    upload(client, base, "version-two.txt", b"revised report", note="Regulatory comments addressed")
    payload = filing_form(base, client)
    payload.update(version_number=2, filing_date="2026-08-10")
    response = client.post(api, data=payload)
    assert response.status_code == 201, response.text
    assert client.get(base + "/packages/1").json() == original
    from app.accounting_activity_report import psur_section
    from app.crud import list_submissions
    with SessionLocal() as db:
        rows = psur_section(db, list_submissions(db)).rows
        assert [(row[0], row[4]) for row in rows] == [
            ("06.08.2026", "AIS-77"), ("07.08.2026", "AIS-77"), ("10.08.2026", "AIS-77"),
        ]
    assert [row["version"] for row in client.get(api).json()] == [1, 1, 2]
    with SessionLocal() as db:
        assert db.query(Submission).filter_by(pbrer_id=plan_id).count() == 3


def test_internal_return_keeps_version_and_previous_package_then_acceptance_blocks_upload(client):
    from app.database import SessionLocal
    from app.models import AuditTrail, PSURDocument, PSURReport
    from tests.test_access_control_matrix import set_permissions

    base, _ = create_report(client)
    upload(client, base, "first.txt", b"first")
    versions = base + "?tab=versions"
    submit = base + "/packages/1/submit"
    decision = base + "/packages/1/decide"
    assert "message=" in client.post(submit, data=form(client, versions, submit), follow_redirects=False).headers["location"]
    current = client.get(base + "/packages/1").json()
    old_file = current["manifest"]["files"][0]["document_version_id"]
    assert f'action="{base}/versions"' not in client.get(versions).text
    fields = {**form(client, versions, decision), "result": "rework", "remarks": "Исправить вывод"}
    assert "message=" in client.post(decision, data=fields, follow_redirects=False).headers["location"]
    upload(client, base, "revised.txt", b"revised")
    api = "/api" + base + "/filings"
    assert client.post(api, data=filing_form(base, client)).status_code == 422
    assert "message=" in client.post(submit, data=form(client, versions, submit), follow_redirects=False).headers["location"]
    approval = {**form(client, versions, decision), "result": "approved"}
    assert "message=" in client.post(decision, data=approval, follow_redirects=False).headers["location"]
    previous = client.get(base + "/packages/1", params={"revision": 1}).json()
    assert previous["decision"]["remarks"] == "Исправить вывод"
    assert current["sha256"] == previous["sha256"]
    assert client.get(base + f"/packages/1/files/{old_file}").content == b"first"
    assert client.get(base + "/versions/1/files/report").content == b"revised"
    assert client.get(base + "/packages/1", params={"revision": 2}).json()["decision"]["result"] == "approved"
    record = client.post(api, data=filing_form(base, client))
    assert record.status_code == 201
    result = base + "/result/1"
    accepted = {**form(client, base + "?tab=filings", result), "result": "accepted",
                "event_date": "2026-09-01", "submission_id": record.json()["id"]}
    assert "message=" in client.post(result, data=accepted, follow_redirects=False).headers["location"]
    assert 'id="upload-version"' not in client.get(versions).text
    with SessionLocal() as db:
        report = db.get(PSURReport, int(base.rsplit("/", 1)[-1]))
        assert report.version_numbers == [1]
        assert report.status == "accepted"
        tokens = {"expected_version": report.plan.version, "csrf": accepted["csrf"]}
    refused = client.post(base + "/versions", data=tokens, files={"file": ("extra.txt", b"wrong")}, follow_redirects=False)
    assert "validation=" in refused.headers["location"]

    previous_id = current["manifest"]["files"][0]["document_id"]
    previous_url = f"{base}/materials/{previous_id}"
    remove = f"{base}/versions/1/files/{previous_id}/delete"
    assert client.get(previous_url).content == b"first"
    fields = form(client, versions, remove)
    assert client.post(remove, data={**fields, "csrf": ""}).status_code == 403
    set_permissions(["view", "edit"])
    assert remove not in client.get(versions).text
    assert client.post(remove, data=fields).status_code == 403
    set_permissions(["view", "edit", "soft_delete"])

    with SessionLocal() as db:
        report = db.get(PSURReport, int(base.rsplit("/", 1)[-1]))
        report.schedule_document_id = previous_id
        db.commit()
        active_id = report.latest.document_id
    assert remove not in client.get(versions).text
    assert "validation=" in client.post(remove, data=fields, follow_redirects=False).headers["location"]
    assert client.get(previous_url).content == b"first"
    with SessionLocal() as db:
        report = db.get(PSURReport, int(base.rsplit("/", 1)[-1]))
        report.schedule_document_id = None
        db.commit()
    active_remove = f"{base}/versions/1/files/{active_id}/delete"
    assert active_remove not in client.get(versions).text
    assert "validation=" in client.post(active_remove, data=fields, follow_redirects=False).headers["location"]

    response = client.post(remove, data=form(client, versions, remove), follow_redirects=False)
    assert "message=" in response.headers["location"]
    assert client.get(previous_url).status_code == 404
    assert "Предыдущие рабочие файлы версии" not in client.get(versions).text
    assert client.get(base + "/versions/1/files/report").content == b"revised"
    assert client.get(base + f"/packages/1/files/{old_file}").content == b"first"
    assert "Удалён файл · first.txt" in client.get(base + "?tab=history").text
    assert client.post(remove, data=fields).status_code == 409
    with SessionLocal() as db:
        document = db.get(PSURDocument, previous_id)
        assert document.is_deleted and document.deleted_by and document.deleted_at
        assert db.query(AuditTrail).filter_by(entity_id=previous_id, action="document_deleted").count() == 1


def test_version_files_append_and_delete(client, tmp_path):
    from app.database import SessionLocal
    from app.models import PSURReport

    base, _ = create_report(client)
    number = int(base.rsplit("/", 1)[-1])
    versions = base + "?tab=versions"
    action = base + "/versions"
    page = client.get(versions).text
    assert 'name="files" class="form-control form-control-sm" multiple required' in page
    files = [("files", ("main.pdf", b"%PDF-1.7 main")), ("files", ("annex.txt", b"annex"))]
    response = client.post(action, data=form(client, versions, action), files=files, follow_redirects=False)
    assert "message=" in response.headers["location"]

    fields = form(client, versions, action)
    uploads = tmp_path / "uploads"
    stored = {path for path in uploads.rglob("*") if path.is_file()}
    batch = [("files", ("new.txt", b"new file")), ("files", ("invalid.exe", b"invalid type"))]
    response = client.post(action, data=fields, files=batch, follow_redirects=False)
    assert "validation=" in response.headers["location"]
    assert {path for path in uploads.rglob("*") if path.is_file()} == stored
    assert "new.txt" not in client.get(versions).text

    response = client.post(action, data=fields, files=[("files", ("third.txt", b"third"))], follow_redirects=False)
    assert "message=" in response.headers["location"]
    with SessionLocal() as db:
        report = db.get(PSURReport, number)
        assert report.version_numbers == [1]
        docs = {document.file_name: document.id for document in report.plan.documents}
    prefix = base + "/versions/1/files/"
    assert client.get(prefix + "report").content == b"%PDF-1.7 main"
    assert client.get(prefix + docs["third.txt"]).content == b"third"
    assert "annex.txt" not in client.get(base + "?tab=preparation&section=materials").text

    remove = prefix + docs["annex.txt"] + "/delete"
    assert client.post(remove, data={**form(client, versions, remove), "csrf": ""}).status_code == 403
    response = client.post(remove, data=form(client, versions, remove), follow_redirects=False)
    assert "message=" in response.headers["location"]
    assert client.get(prefix + docs["annex.txt"]).status_code == 404
    assert client.get(prefix + docs["third.txt"]).content == b"third"
    assert "Удалён файл · annex.txt" in client.get(base + "?tab=history").text
    assert client.post(remove, data=fields, follow_redirects=False).status_code == 409

    for name in ("main.pdf", "third.txt"):
        remove = prefix + docs[name] + "/delete"
        response = client.post(remove, data=form(client, versions, remove), follow_redirects=False)
        assert "message=" in response.headers["location"]
        if name == "main.pdf":
            assert client.get(prefix + "report").content == b"third"
    assert client.get(prefix + "report").status_code == 404
    assert "Файлы не прикреплены." in client.get(versions).text
    assert client.post("/api" + base + "/filings", data=filing_form(base, client)).status_code == 422
    response = client.post(action, data=form(client, versions, action),
                           files=[("files", ("restored.txt", b"restored"))], follow_redirects=False)
    assert "message=" in response.headers["location"]
    assert client.get(prefix + "report").content == b"restored"
    with SessionLocal() as db:
        assert db.get(PSURReport, number).version_numbers == [1]


def test_approval_tracks_all_version_files_and_keeps_removed_copy(client):
    base, _ = create_report(client)
    versions = base + "?tab=versions"
    action = base + "/versions"
    response = client.post(
        action, data={**form(client, versions, action), "for_approval": "true"},
        files=[("files", ("main.pdf", b"%PDF-1.7 report")), ("files", ("annex.txt", b"annex"))],
        follow_redirects=False,
    )
    assert "message=" in response.headers["location"]
    package_url = base + "/packages/1"
    manifest = client.get(package_url).json()["manifest"]
    items = {item["name"]: item for item in manifest["files"]}
    assert set(items) == {"main.pdf", "annex.txt"}
    annex = items["annex.txt"]
    remove = f"{base}/versions/1/files/{annex['document_id']}/delete"
    assert remove not in client.get(versions).text
    response = client.post(remove, data=form(client, versions, package_url + "/decide"), follow_redirects=False)
    assert "validation=" in response.headers["location"]

    for revision in (1, 2):
        decide = package_url + "/decide"
        response = client.post(decide, data={**form(client, versions, decide), "result": "approved"},
                               follow_redirects=False)
        assert "message=" in response.headers["location"]
        if revision == 1:
            response = client.post(remove, data=form(client, versions, remove), follow_redirects=False)
            assert "message=" in response.headers["location"]
            assert client.post("/api" + base + "/filings", data=filing_form(base, client)).status_code == 422
            submit = package_url + "/submit"
            response = client.post(submit, data=form(client, versions, submit), follow_redirects=False)
            assert "message=" in response.headers["location"]

    revised = client.get(package_url).json()
    assert client.get(package_url, params={"revision": 2}).json() == revised
    assert [item["name"] for item in revised["manifest"]["files"]] == ["main.pdf"]
    pinned = package_url + f"/files/{annex['document_version_id']}"
    assert client.get(pinned).content == b"annex"
    assert client.get(package_url, params={"revision": 1}).json()["manifest"] == manifest
    assert client.post("/api" + base + "/filings", data=filing_form(base, client)).status_code == 201
    remove_main = f"{base}/versions/1/files/{items['main.pdf']['document_id']}/delete"
    assert remove_main not in client.get(versions).text


def test_remove_unfiled_approval_keeps_history_and_allows_a_new_package(client):
    from app.database import SessionLocal
    from app.models import AuditTrail, PSURReport
    from tests.test_access_control_matrix import set_permissions

    base, _ = create_report(client)
    versions = base + "?tab=versions"
    package_url = base + "/packages/1"
    submit, decide = package_url + "/submit", package_url + "/decide"
    for name, body in (("first.docx", b"first"), ("revised.docx", b"revised")):
        upload(client, base, name, body)
        response = client.post(submit, data=form(client, versions, submit), follow_redirects=False)
        assert "message=" in response.headers["location"]
        response = client.post(decide, data={**form(client, versions, decide), "result": "approved"}, follow_redirects=False)
        assert "message=" in response.headers["location"]

    original = client.get(package_url, params={"revision": 1}).json()
    removed = client.get(package_url, params={"revision": 2}).json()
    pinned, = removed["manifest"]["files"]
    pinned_url = f"{package_url}/files/{pinned['document_version_id']}"
    assert client.get(pinned_url).content == b"revised"
    action = package_url + "/2/delete"
    fields = form(client, versions, action)
    assert client.post(action, data={**fields, "csrf": ""}).status_code == 403
    set_permissions(["view", "edit"])
    assert action not in client.get(versions).text
    assert client.post(action, data=fields).status_code == 403
    set_permissions(["view", "edit", "soft_delete", "approve", "create", "upload"])

    response = client.post(action, data=fields, follow_redirects=False)
    assert "message=" in response.headers["location"]
    assert response.headers["location"].endswith("#approval")
    assert client.post(action, data=fields).status_code == 409
    assert client.get(package_url).status_code == 404
    assert client.get(package_url, params={"revision": 2}).status_code == 404
    assert client.get(pinned_url).status_code == 404
    assert client.get(package_url, params={"revision": 1}).json() == original
    assert client.get(base + "/versions/1/files/report").content == b"revised"
    assert action not in client.get(versions).text
    assert "Удалён комплект согласования · 2" in client.get(base + "?tab=history").text
    with SessionLocal() as db:
        report = db.get(PSURReport, int(base.rsplit("/", 1)[-1]))
        package = report.latest.packages[1]
        assert package.removal.actor_id and package.decision.result == "approved"
        assert package.checksum_sha256 == removed["sha256"]
        assert db.query(AuditTrail).filter_by(entity_id=report.plan_id, action="psur_package_deleted").count() == 1

    response = client.post(submit, data=form(client, versions, submit), follow_redirects=False)
    assert "message=" in response.headers["location"]
    assert client.get(package_url, params={"revision": 3}).status_code == 200
    response = client.post(decide, data={**form(client, versions, decide), "result": "approved"}, follow_redirects=False)
    assert "message=" in response.headers["location"]
    payload = filing_form(base, client)
    assert client.post("/api" + base + "/filings", data=payload).status_code == 201
    action = package_url + "/3/delete"
    assert action not in client.get(versions).text
    response = client.post(action, data=filing_form(base, client), follow_redirects=False)
    assert "validation=" in response.headers["location"]
    assert client.get(package_url, params={"revision": 3}).status_code == 200
