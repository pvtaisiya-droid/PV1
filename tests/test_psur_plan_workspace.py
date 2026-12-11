from datetime import date
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from lxml import html

from tests.test_concurrent_forms import Forms


def cell_value(cell):
    return cell.findtext("{*}v") or cell.findtext("{*}is/{*}t")


def catalog():
    from app.database import SessionLocal
    from app.models import Partner, Product, ProductRegistrationCertificate, ProductSubstance, Substance

    with SessionLocal() as db:
        holder = Partner(partner_name="Тестовый держатель", partner_code="PSUR-TEST")
        other = Partner(partner_name="Другой держатель", partner_code="PSUR-OTHER")
        substance = Substance(substance_name="Test INN")
        db.add_all([holder, other, substance])
        db.flush()
        product = Product(product_code="TEST-LP", product_name="Тестовый ЛП", mah_partner_id=holder.id)
        db.add(product)
        db.flush()
        certificates = [
            ProductRegistrationCertificate(product_id=product.id, registration_number="RU-1", dosage_form="Таблетки"),
            ProductRegistrationCertificate(product_id=product.id, registration_number="RU-2", dosage_form="Раствор"),
        ]
        db.add_all([*certificates, ProductSubstance(product_id=product.id, substance_id=substance.id)])
        db.flush()
        result = (holder.id, other.id, substance.id, [row.id for row in certificates])
        db.commit()
        return result


def create_plan(client, holder, substance, scope, year, mode, *, number=None, confirm=True, origin="plans", file=None):
    url = "/psur/plans/new"
    page = client.get(url, params={"holder": holder, "origin": origin})
    assert page.status_code == 200
    fields = Forms(page.text).forms[url]
    response = client.post(url, data={
        "csrf": fields["csrf"],
        "holder_id": holder, "origin": origin, "include": substance,
        f"{substance}-scope": scope, f"{substance}-scope-mode": mode,
        f"{substance}-start": f"{year}-01-01", f"{substance}-end": f"{year}-06-30",
        f"{substance}-due": f"{year}-08-01",
        f"{substance}-number": number if number is not None else fields[f"{substance}-number"] or "1",
        "confirm_numbers": "true" if confirm else "",
        **({"outside_reason": "Получен готовый отчёт"} if origin == "ready" else {}),
    }, files={"file": file} if file else None, follow_redirects=False)
    assert response.status_code == 303
    return response


def report_numbers():
    from app.database import SessionLocal
    from app.models import PSURReport

    with SessionLocal() as db:
        return {tuple(sorted(item["registration"] for item in report.scope)): report.number
                for report in db.query(PSURReport).order_by(PSURReport.number)}


def test_holder_search_can_include_archive_and_preserves_existing_plans(client):
    from app.database import SessionLocal
    from app.models import Partner

    holder, current_holder, substance, scope = catalog()
    assert "message=" in create_plan(client, holder, substance, scope, 2025, "together").headers["location"]
    with SessionLocal() as db:
        db.get(Partner, holder).partner_type = "archive"
        db.commit()

    for url, select_id in (("/psur", "psur-filter-holder"), ("/psur/plans/new", "psur-plan-holder")):
        for include_archived in (False, True):
            response = client.get(url, params={"include_archived": include_archived, "lang": "ru"})
            assert response.status_code == 200
            page = html.fromstring(response.content, parser=html.HTMLParser(encoding="utf-8"))
            options = page.get_element_by_id(select_id).xpath("./option")
            by_value = {option.get("value"): option.text_content() for option in options}
            assert current_holder in by_value
            assert (holder in by_value) == include_archived
            if include_archived:
                assert "Архив" in by_value[holder]

    params = {"holder_search": "psur-test"}
    assert 'data-psur-subject' not in client.get("/psur").text
    assert 'data-psur-subject' not in client.get("/psur", params=params).text
    assert 'data-psur-subject' in client.get("/psur", params={**params, "include_archived": True}).text
    assert 'data-psur-subject' in client.get("/psur", params={"holder": holder}).text
    assert client.get("/psur/export.xlsx", params={"tab": "plans", **params}).status_code == 404
    assert client.get("/psur/export.xlsx", params={"tab": "plans", **params, "include_archived": True}).status_code == 200


def test_holder_plan_keeps_scope_and_exports_filtered_history(client):
    holder, other, substance, scope = catalog()
    before = client.get("/psur", params={"holder_search": "psur-test"})
    assert "Составить план" in before.text
    assert f"holder={holder}" in before.text

    response = create_plan(client, holder, substance, scope, 2026, "separate")
    assert "message=" in response.headers["location"]
    response = create_plan(client, holder, substance, scope, 2025, "together")
    assert "message=" in response.headers["location"]
    numbers = report_numbers()
    first, second, combined = (numbers[key] for key in (("RU-1",), ("RU-2",), ("RU-1", "RU-2")))

    plan = client.get("/psur", params={"holder_search": "PSUR-TEST"})
    assert plan.status_code == 200
    assert plan.text.count('class="nav-link active"') == 1
    assert 'aria-current="page">План ПООБ</a>' in plan.text
    assert "tab=reports" not in plan.text
    assert "Работа по отчётам" not in plan.text
    assert "Добавить в план" in plan.text and "Составить план" not in plan.text
    assert "МНН и препараты" in plan.text and "МДР и отсечение" in plan.text
    assert "Состояние по МНН" in plan.text
    assert '<small class="text-secondary">Факт</small> —' in " ".join(plan.text.split())
    assert 'data-stage="planned">В плане</span>' in plan.text
    assert plan.text.count('data-psur-subject') == 1
    assert 'В плане и в работе · 3' in plan.text
    assert all(f'/psur/reports/{number}#report-details' in plan.text for number in numbers.values())
    assert "/psur/plans/edit?" not in plan.text
    edit = client.get("/psur/plans/edit", params={"holder": holder}, follow_redirects=False)
    assert edit.status_code == 303 and edit.headers["location"] == f"/psur?holder={holder}&expand=true"
    edit_url = f"/psur/plans/{first}/edit"
    fields = Forms(client.get(edit_url).text).forms[edit_url]
    data = {
        "csrf": fields["csrf"], "expected_version": fields["expected_version"],
        "reason": "Изменение графика ДРУ", f"{substance}-scope": scope[0],
        f"{substance}-start": "2026-01-01", f"{substance}-end": "2026-06-30",
        f"{substance}-due": "2026-08-10",
    }
    updated = client.post(edit_url, data=data, follow_redirects=False)
    assert "message=" in updated.headers["location"]
    assert "Изменение графика ДРУ" not in client.get("/psur", params={"holder": holder}).text

    detail = client.get(f"/psur/reports/{first}")
    assert detail.status_code == 200
    assert "Изменение графика ДРУ" in detail.text
    assert "ПООБ № 1" in detail.text and "Test INN" in detail.text
    assert "Состав отчёта (1)" in detail.text
    history = client.get(f"/psur/reports/{first}", params={"tab": "history"})
    history_panel = history.text.split('data-psur-card-panel="history"', 1)[1].split('data-psur-card-panel="overview"', 1)[0]
    assert f'data-report-number="{combined}"' in history_panel
    assert f'data-report-number="{second}"' not in history_panel
    assert '<a ' not in history_panel and '#audit' not in history_panel
    from app.database import SessionLocal
    from app.models import PSURReport
    with SessionLocal() as db:
        legacy_id = db.get(PSURReport, first).plan_id
    legacy_page = client.get(f"/psur/{legacy_id}")
    assert legacy_page.status_code == 200
    assert 'id="audit"' not in legacy_page.text
    assert "История статусов" in detail.text
    assert "data-page-guide-open" not in detail.text
    assert "К отчётам" not in detail.text
    assert "Состав отчёта (2)" in client.get(f"/psur/reports/{combined}").text
    assert "Составить план" in client.get("/psur", params={"holder": other}).text

    base = f"/psur/reports/{first}"
    version_fields = Forms(detail.text).forms[f"{base}/versions"]
    version_fields.pop("files", None)
    upload = client.post(f"{base}/versions", data=version_fields,
                         files={"file": ("draft.txt", b"Draft report")}, follow_redirects=False)
    assert "message=" in upload.headers["location"]
    filing_url = f"{base}/versions/1"
    filing_fields = Forms(client.get(base, params={"legacy": "1"}).text).forms[filing_url]
    filed = client.post(filing_url, data={
        "csrf": filing_fields["csrf"], "expected_version": filing_fields["expected_version"],
        "status": "submitted", "event_date": "2026-08-06", "filing_date": "2026-08-06",
    }, files={"receipt": ("receipt.txt", b"Filing confirmation")}, follow_redirects=False)
    assert "message=" in filed.headers["location"]
    filed_plan = client.get("/psur", params={"holder": holder})
    filing = html.fromstring(filed_plan.content, parser=html.HTMLParser(encoding="utf-8")).xpath(
        f'//a[@href="{base}#filings"]'
    )
    assert [link.text_content() for link in filing] == ["06.08.2026"]
    assert 'data-stage="submitted">Отправлен</span>' in filed_plan.text
    assert "receipt.txt" in client.get(base).text

    download = client.get("/psur/export.xlsx", params={"tab": "plans", "holder_search": "PSUR-TEST"})
    assert download.status_code == 200
    with ZipFile(BytesIO(download.content)) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        assert [sheet.get("name") for sheet in workbook.findall(".//{*}sheet")] == ["Реестр", "История"]
        register = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        rows = register.findall(".//{*}sheetData/{*}row")
        assert len(rows[1:]) == len(numbers)
        assert {cell_value(row[0]) for row in rows[1:]} == {"1", "2", "3"}
    assert client.get("/psur/export.xlsx", params={"tab": "plans", "holder": other}).status_code == 404
    old_tab = client.get("/psur", params={"tab": "reports", "holder": holder})
    assert old_tab.status_code == 200
    assert 'aria-current="page">План ПООБ</a>' in old_tab.text
    assert old_tab.text.count('data-psur-subject') == 1


def test_working_materials_are_atomic_and_bound_to_report(client):
    from app.config import get_settings
    from app.database import SessionLocal
    from app.models import PSURDocument

    holder, _, substance, scope = catalog()
    create_plan(client, holder, substance, scope, 2026, "separate")
    first, second = (report_numbers()[(registration,)] for registration in ("RU-1", "RU-2"))
    url = f"/psur/reports/{first}/materials"
    fields = Forms(client.get(f"/psur/reports/{first}").text).forms[url]
    data = {key: fields[key] for key in ("csrf", "expected_version")}
    files = [("files", ("review.txt", b"working material")), ("files", ("notes.txt", b"notes"))]
    invalid = [files[0], ("files", ("empty.txt", b""))]
    response = client.post(url, data=data, files=invalid, follow_redirects=False)
    assert "validation=" in response.headers["location"]
    with SessionLocal() as db:
        assert db.query(PSURDocument).count() == 0
    assert not any(path.is_file() for path in get_settings().storage_root.rglob("*"))

    assert client.post(url, data={"expected_version": data["expected_version"]}, files=files).status_code == 403
    response = client.post(url, data={**data, "note": "Рабочая заметка"}, files=files, follow_redirects=False)
    assert "message=" in response.headers["location"] and response.headers["location"].endswith("#documents")
    with SessionLocal() as db:
        document_id = db.query(PSURDocument.id).filter_by(file_name="review.txt").scalar()
    detail = client.get(f"/psur/reports/{first}")
    assert "review.txt" in detail.text and "notes.txt" in detail.text and "Рабочая заметка" in detail.text
    assert client.get(f"{url}/{document_id}").content == b"working material"
    assert client.get(f"/psur/reports/{second}/materials/{document_id}").status_code == 404
    assert client.post(url, data=data, files=files, follow_redirects=False).status_code == 409


def test_plan_groups_periods_with_same_scope_and_follows_retired_registration(client):
    from app.database import SessionLocal
    from app.models import Product, ProductRegistrationCertificate, ProductSubstance, PSURPlan, PSURProduct, PSURReport

    holder, _, substance, scope = catalog()
    with SessionLocal() as db:
        product = db.query(Product).filter_by(product_code="TEST-LP").one()
        product.dosage_form = "Таблетки"
        product.strength = "10 мг"
        retired = Product(product_code="OLD-LP", product_name=product.product_name, mah_partner_id=holder,
                          dosage_form=product.dosage_form, strength=product.strength, is_active=False)
        db.add(retired)
        db.flush()
        db.add_all([
            ProductSubstance(product_id=retired.id, substance_id=substance),
            ProductRegistrationCertificate(product_id=retired.id, registration_number="RU-OLD",
                                           dosage_form="Таблетки", status="inactive"),
        ])
        archived = []
        for medicine, registration, status in (
            (retired, "RU-OLD", "accepted"),
            (product, "RU-2", "accepted"),
            (product, "RU-2", "planned"),
        ):
            plan = PSURPlan(product_id=medicine.id, active_substance_id=substance, status=status,
                            reporting_period_start=date(2020, 1, 1), reporting_period_end=date(2020, 6, 30),
                            data_lock_point=date(2020, 6, 30))
            db.add(plan)
            db.flush()
            db.add(PSURProduct(psur_plan_id=plan.id, product_id=medicine.id,
                               marketing_authorisation_number=registration, included_in_report=True))
            record = PSURReport(plan_id=plan.id)
            db.add(record)
            db.flush()
            archived.append(record.number)
        db.commit()

    for year in (2026, 2027):
        assert "message=" in create_plan(client, holder, substance, [scope[0]], year, "separate").headers["location"]
    with SessionLocal() as db:
        first, second = [record.number for record in db.query(PSURReport).filter(PSURReport.holder_id == holder)
                         .order_by(PSURReport.number)]

    obsolete, historical_filed, historical_planned = archived
    plan = client.get("/psur", params={"holder": holder})
    assert plan.status_code == 200
    assert plan.text.count('data-psur-subject') == 1
    assert all(f'/psur/reports/{number}#report-details"' in plan.text for number in (*archived, first, second))
    assert 'Архивные записи с неполными сведениями · 2' in plan.text
    detail = client.get(f"/psur/reports/{first}")
    assert 'aria-label="История ПООБ"' in detail.text
    assert 'aria-label="ПООБ в плане и в работе"' in detail.text
    assert detail.text.count('class="psur-history-row') == 3
    assert f'data-report-number="{obsolete}"' in detail.text
    assert f'data-report-number="{second}"' in detail.text
    assert f'data-report-number="{historical_filed}"' not in detail.text
    assert f'data-report-number="{historical_planned}"' in client.get(f"/psur/reports/{historical_filed}").text
    old_detail = client.get(f"/psur/reports/{obsolete}")
    assert "RU-OLD" in old_detail.text
    assert f'data-report-number="{first}"' in old_detail.text

    download = client.get("/psur/export.xlsx", params={"tab": "plans", "holder": holder})
    with ZipFile(BytesIO(download.content)) as archive:
        register = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        rows = register.findall(".//{*}sheetData/{*}row")
        assert len(rows[1:]) == len(archived) + 2
        assert [cell_value(row[0]) for row in rows[1:]] == [None, None, None, "1", "2"]


def test_historical_report_numbers_are_separate_from_card_ids(client):
    from app.database import SessionLocal
    from app.models import PSURPlan, PSURReport

    holder, _, substance, scope = catalog()
    create_plan(client, holder, substance, [scope[0]], 2026, "separate")
    original_number = report_numbers()[("RU-1",)]
    with SessionLocal() as db:
        original = db.get(PSURReport, original_number)
        original.historical_facts = {"report_number": 2, "version_numbers": [1, 2, 3, 4]}
        original.latest.status = "accepted"
        original.plan.status = "accepted"
        archived = PSURReport(
            holder_id=holder, historical_facts={
                "report_number": 3, "version_numbers": [1], "history_reference": original_number,
            },
            plan=PSURPlan(
                active_substance_id=substance, product_id=original.plan.product_id, status="archived",
                reporting_period_start=date(2026, 7, 1), reporting_period_end=date(2026, 11, 30),
            ),
        )
        duplicate = PSURReport(
            holder_id=holder, scope=original.scope, historical_facts={"duplicate_of": original_number},
            plan=PSURPlan(
                active_substance_id=substance, product_id=original.plan.product_id,
                reporting_period_start=date(2026, 1, 1), reporting_period_end=date(2026, 6, 30),
            ),
        )
        db.add_all([archived, duplicate])
        db.flush()
        archive_number, duplicate_number, archive_plan = archived.number, duplicate.number, archived.plan_id
        db.commit()

    path = f"/psur/reports/{original_number}"
    page = client.get(path)
    assert "ПООБ № 2" in page.text
    assert 'aria-label="История ПООБ"' in page.text
    assert page.text.count('class="psur-history-row') == 2
    assert "<td>2</td>" in page.text and "<td>1, 2, 3, 4</td>" in page.text
    assert "<td>3</td>" in page.text and f'data-report-number="{archive_number}"' in page.text
    archive_page = client.get(f"/psur/reports/{archive_number}")
    assert "ПООБ № 3" in archive_page.text
    assert "Сведения о подаче" not in archive_page.text
    assert "Записей о действиях пока нет" in archive_page.text
    assert 'id="upload-version"' not in archive_page.text
    assert "Версии по архивной таблице" not in archive_page.text
    old = client.get(f"/psur/reports/{duplicate_number}", follow_redirects=False)
    assert old.status_code == 303 and old.headers["location"] == path
    assert client.get(f"/api/psur/{archive_plan}").json()["data_lock_point"] is None

    download = client.get("/psur/export.xlsx", params={"tab": "plans", "holder": holder})
    with ZipFile(BytesIO(download.content)) as archive:
        register = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        rows = register.findall(".//{*}sheetData/{*}row")
        assert [(cell_value(row[0]), cell_value(row[11])) for row in rows[1:]] == [
            ("2", "1, 2, 3, 4"), ("3", "1"),
        ]

    create_plan(client, holder, substance, [scope[0]], 2027, "separate")
    plan = client.get("/psur", params={"holder": holder})
    assert plan.status_code == 200
    assert plan.text.count('data-psur-subject') == 1
    assert "ПООБ № 4" in plan.text
    assert all(f'href="/psur/reports/{number}#report-details"' in plan.text for number in (archive_number, original_number))


def test_proposed_number_requires_confirmation_and_ready_file_creates_its_own_report(client):
    from app.database import SessionLocal
    from app.models import PSURReport

    holder, _, substance, scope = catalog()
    first = create_plan(client, holder, substance, scope, 2025, "together", number=8)
    assert "message=" in first.headers["location"]
    page = client.get("/psur/plans/new", params={"holder": holder, "substance": substance})
    form = Forms(page.text).forms["/psur/plans/new"]
    assert form[f"{substance}-number"] == "9"
    unconfirmed = create_plan(client, holder, substance, scope, 2026, "together", confirm=False)
    assert "validation=" in unconfirmed.headers["location"]
    taken = create_plan(client, holder, substance, scope, 2026, "together", number=8)
    assert "validation=" in taken.headers["location"]
    with SessionLocal() as db:
        assert db.query(PSURReport).filter_by(holder_id=holder).count() == 1

    ready = create_plan(client, holder, substance, scope, 2026, "together", origin="ready", file=("ready.txt", b"Report"))
    assert "message=" in ready.headers["location"]
    with SessionLocal() as db:
        reports = db.query(PSURReport).filter_by(holder_id=holder).order_by(PSURReport.number).all()
        assert [(report.official_number, report.status) for report in reports] == [(8, "planned"), (9, "drafting")]
        assert reports[1].latest.number == 1
        path = f"/psur/reports/{reports[1].number}"
    assert client.get(f"{path}/versions/1/files/report").content == b"Report"
    assert "Создан вне плана" in client.get(path).text
    for tab in ("overview", "preparation", "versions", "filings", "history"):
        screen = client.get(path, params={"tab": tab})
        assert screen.status_code == 200
        parsed = html.fromstring(screen.content, parser=html.HTMLParser(encoding="utf-8"))
        assert parsed.xpath(f'//a[@data-psur-tab="{tab}"]')[0].get("aria-current") == "page"


def test_unconfirmed_current_number_is_suggested_and_requires_explicit_confirmation(client):
    from app.database import SessionLocal
    from app.models import PSURReport

    holder, _, substance, scope = catalog()
    create_plan(client, holder, substance, scope, 2025, "together", number=3)
    create_plan(client, holder, substance, scope, 2026, "together", number=4)
    with SessionLocal() as db:
        draft = db.query(PSURReport).filter_by(holder_id=holder).order_by(PSURReport.number.desc()).first()
        draft.historical_facts = None
        number = draft.number
        db.commit()

    base = f"/psur/reports/{number}"
    page = client.get(base)
    assert f"карточка {number}" not in page.text
    assert "номер на подтверждении" in page.text
    assert 'data-psur-suggest-number="4"' in page.text
    action = base + "/settings"
    data = {**Forms(page.text).forms[action], "official_number": "4", "reason": "Подтверждено по графику"}
    data.pop("confirm_official_number")
    refused = client.post(action, data=data, follow_redirects=False)
    assert "validation=" in refused.headers["location"]
    saved = client.post(action, data={**data, "confirm_official_number": "true"}, follow_redirects=False)
    assert "message=" in saved.headers["location"]
    assert "ПООБ № 4" in client.get(base).text


def test_preparation_uses_the_five_scoped_views_and_saves_work(client):
    from app.database import SessionLocal
    from app.models import Case, PSURCase, PSURReport

    holder, _, substance, scope = catalog()
    create_plan(client, holder, substance, scope, 2026, "together")
    with SessionLocal() as db:
        report = db.query(PSURReport).filter_by(holder_id=holder).one()
        case = Case(case_number="PSUR-PREPARATION-TEST")
        db.add(case)
        db.flush()
        link = PSURCase(psur_plan_id=report.plan_id, case_id=case.id, case_included=False)
        db.add(link)
        db.flush()
        number, link_id, plan_id = report.number, link.id, report.plan_id
        db.commit()
    base = f"/psur/reports/{number}"
    prep = base + "?tab=preparation&section="
    cases = client.get(prep + "cases")
    assert cases.status_code == 200 and "Сохранить решения" in cases.text
    assert 'id="audit-tab"' not in cases.text and 'id="general-tab"' not in cases.text
    action = base + "/preparation/cases"
    fields = Forms(cases.text).forms[action]
    included = {**fields, f"decision-{link_id}": "include", f"basis-{link_id}": ""}
    assert "validation=" in client.post(action, data=included, follow_redirects=False).headers["location"]
    included[f"basis-{link_id}"] = "Случай входит в утверждённый период"
    assert "message=" in client.post(action, data=included, follow_redirects=False).headers["location"]
    with SessionLocal() as db:
        assert db.get(PSURCase, link_id).case_included is True
    requests = client.get(prep + "requests")
    action = base + "/preparation/requests"
    fields = {**Forms(requests.text).forms[action], "subject": "Объём реализации", "due_date": "2026-12-15"}
    result = client.post(action, data=fields, files={"attachment": ("request.txt", b"request")}, follow_redirects=False)
    assert "message=" in result.headers["location"]
    assert "Объём реализации" in client.get(prep + "requests").text
    assert "request.txt" in client.get(prep + "materials").text
    sections = client.get(prep + "sections")
    action = next(url for url in Forms(sections.text).forms if url and url.startswith(f"/psur/{plan_id}/sections/"))
    fields = {**Forms(sections.text).forms[action], "section_text": "Текст раздела", "human_confirmed": "true"}
    result = client.post(action, data=fields, follow_redirects=False)
    assert "message=" in result.headers["location"] and "section=sections" in result.headers["location"]
    assert "Текст раздела" in client.get(result.headers["location"]).text
    tasks = client.get(prep + "tasks")
    action = f"/psur/{plan_id}/tasks"
    fields = {**Forms(tasks.text).forms[action], "title": "Проверить ПООБ", "due_date": "2026-12-15"}
    assert "message=" in client.post(action, data=fields, follow_redirects=False).headers["location"]
    assert "Проверить ПООБ" in client.get(prep + "tasks").text
