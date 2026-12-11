from datetime import date

from sqlalchemy import select
from lxml import html


START = date(2026, 11, 30)
SUNDAY = date(2026, 12, 6)
NEXT = date(2026, 12, 7)
URL = "/literature-monitoring"


def catalog(monkeypatch):
    from app import literature_weekly
    from app.database import SessionLocal
    from app.models import (
        LiteratureMonitoringPlan, LiteratureMonitoringPlanProduct, Partner, Product,
        ProductRegistrationCertificate, ProductSubstance, Substance,
    )
    from app.workflow_models import MonitoringStrategyRevision

    monkeypatch.setattr(literature_weekly, "current_day", lambda: SUNDAY)
    with SessionLocal.begin() as db:
        a = Partner(partner_code="LIT-A", partner_name="Partner A")
        b = Partner(partner_code="LIT-B", partner_name="Partner B")
        same = Product(product_code="LIT-1", product_name="Test medicine")
        other = Product(product_code="LIT-2", product_name="Other medicine")
        inn = Substance(substance_name="Test INN")
        second_inn = Substance(substance_name="Other INN")
        db.add_all([a, b, same, other, inn, second_inn])
        db.flush()
        db.add_all([
            ProductSubstance(product_id=same.id, substance_id=inn.id),
            ProductSubstance(product_id=other.id, substance_id=second_inn.id),
            ProductRegistrationCertificate(product_id=same.id, registration_number="RU-FIRST"),
            ProductRegistrationCertificate(product_id=same.id, registration_number="RU-SECOND"),
        ])
        plan = LiteratureMonitoringPlan(partner_id=a.id, start_date=START, monitoring_sources="eLIBRARY\nJournal directory",
                                       products=[LiteratureMonitoringPlanProduct(product_id=product.id) for product in (same, other)])
        duplicate = LiteratureMonitoringPlan(partner_id=a.id, start_date=START, monitoring_sources="ELIBRARY",
                                            products=[LiteratureMonitoringPlanProduct(product_id=same.id)])
        another = LiteratureMonitoringPlan(partner_id=b.id, start_date=START, monitoring_sources="ELibrary",
                                          active_substance_id=inn.id,
                                          products=[LiteratureMonitoringPlanProduct(product_id=same.id)])
        db.add_all([plan, duplicate, another])
        db.flush()
        db.add(MonitoringStrategyRevision(plan_id=plan.id, label="2", title="Versioned strategy",
                                          effective_date=START, snapshot={"fields": {}, "products": []}))
        return {
            "a": a.id, "b": b.id, "inn": inn.id, "a1": f"{a.id}:{same.id}", "a2": f"{a.id}:{other.id}",
            "b1": f"{b.id}:{same.id}", "plans": [plan.id, duplicate.id, another.id],
        }


def card(page, name="elibrary"):
    return next(row for row in page.context["sources"] if row["name"].casefold() == name)


def statuses(source):
    return {row["key"]: row["state"] for row in source["rows"]}


def decide(client, page, action, *, source_name="elibrary", **options):
    source = card(page, source_name)
    return client.post(f"{URL}/weekly/decision", data={
        "csrf": page.context["csrf"], "week": page.context["week"].isoformat(),
        "source_key": source["key"], "token": source["token"], "action": action, **options,
    })


def follow(client, response):
    assert response.status_code == 200, response.text
    return client.get(response.json()["location"])


def test_source_scope_journal_undo_and_independent_weeks(client, monkeypatch):
    ids = catalog(monkeypatch)
    page = client.get(URL)
    assert page.context["week"] == START and page.context["week_end"] == SUNDAY
    assert len(page.context["sources"]) == 2
    assert statuses(card(page)) == {ids[key]: "unknown" for key in ("a1", "a2", "b1")}
    a1 = next(row for row in card(page)["rows"] if row["key"] == ids["a1"])
    assert set(a1["registrations"]) == {"RU-FIRST", "RU-SECOND"}
    assert any(strategy["label"] == "Versioned strategy · 2" for strategy in a1["strategies"].values())
    assert "К публикациям" not in page.text

    assert decide(client, page, "search_yes", inn=ids["inn"]).status_code == 422
    assert decide(client, page, "search_yes", inn=ids["inn"], scope="selected", selected=[ids["a2"]]).status_code == 422
    updated = follow(client, decide(client, page, "search_yes", inn=ids["inn"], scope="selected", selected=[ids["a1"]]))
    assert statuses(card(updated)) == {ids["a1"]: "yes", ids["a2"]: "unknown", ids["b1"]: "unknown"}
    assert updated.text.count("К публикациям") == 2  # Desktop column and compact layout.
    assert decide(client, page, "search_no", inn=ids["inn"]).status_code == 409
    assert decide(client, updated, "search_no", inn=ids["inn"]).status_code == 422

    updated = follow(client, decide(client, updated, "search_no", inn=ids["inn"], replace="true"))
    assert statuses(card(updated)) == {ids["a1"]: "no", ids["a2"]: "unknown", ids["b1"]: "no"}
    journal = client.get(URL, params={"tab": "weekly", "week": SUNDAY, "view": "journals", "journal_partner": ids["b"]})
    assert [(row["key"], row["state"]) for row in journal.context["journal"]] == [(ids["b1"], "no")]
    assert "Partner A ·" not in journal.text
    assert set(statuses(card(updated, "journal directory")).values()) == {"unknown"}

    undid = follow(client, decide(client, updated, "undo", scope=updated.context["undo"]["scope"]))
    assert statuses(card(undid)) == {ids["a1"]: "yes", ids["a2"]: "unknown", ids["b1"]: "unknown"}
    assert decide(client, undid, "undo", scope=updated.context["undo"]["scope"]).status_code == 409
    emptied = follow(client, decide(client, undid, "source_no", inn=ids["inn"], replace="true"))
    assert set(statuses(card(emptied)).values()) == {"no"}
    assert set(statuses(card(client.get(URL, params={"week": NEXT}))).values()) == {"unknown"}
    assert set(statuses(card(client.get(URL, params={"week": START}))).values()) == {"no"}

    from app.database import SessionLocal
    from app.models import AuditTrail, LiteratureSearchLog, LiteratureResult
    with SessionLocal() as db:
        changes = db.scalars(select(AuditTrail).where(AuditTrail.entity_type == "LiteratureWeeklySource")).all()
        assert len(changes) == 4 and all(row.changed_by for row in changes)
        assert db.scalar(select(LiteratureSearchLog)) is None
        assert db.scalar(select(LiteratureResult)) is None


def test_explicit_all_historical_composition_and_csrf(client, monkeypatch):
    from app import literature_weekly
    from app.database import SessionLocal
    from app.models import LiteratureMonitoringPlan

    ids = catalog(monkeypatch)
    page = client.get(URL)
    assert decide(client, page, "row_no", selected=[ids["a1"]], csrf="").status_code == 403
    marked = follow(client, decide(client, page, "search_yes", inn=ids["inn"], scope="all"))
    assert statuses(card(marked)) == {ids["a1"]: "yes", ids["a2"]: "unknown", ids["b1"]: "yes"}
    row = next(item for item in card(marked)["rows"] if item["key"] == ids["a1"])
    listing = client.get(row["publications"])
    assert listing.status_code == 200
    assert listing.context["filters"]["partner_id"] == ids["a"]

    with SessionLocal.begin() as db:
        for plan_id in ids["plans"]:
            db.get(LiteratureMonitoringPlan, plan_id).status = "archived"
    monkeypatch.setattr(literature_weekly, "current_day", lambda: NEXT)
    assert client.get(URL).context["sources"] == []
    historical = client.get(URL, params={"week": SUNDAY})
    assert statuses(card(historical)) == statuses(card(marked))
    changed = follow(client, decide(client, historical, "row_no", selected=[ids["a2"]]))
    assert statuses(card(changed))[ids["a2"]] == "no"


def test_registration_replacement_preserves_monitoring_and_checks_different_form(client, monkeypatch):
    from app import literature_weekly
    from app.database import SessionLocal
    from app.models import LiteratureMonitoringPlan, LiteratureMonitoringPlanProduct, Partner, Product, ProductRegistrationCertificate

    monkeypatch.setattr(literature_weekly, "current_day", lambda: SUNDAY)
    with SessionLocal.begin() as db:
        partner = Partner(partner_code="REISSUE", partner_name="Synthetic partner")
        db.add(partner)
        db.flush()
        old, new, gel = [
            Product(product_code=code, product_name="Reissued drug", mah_partner_id=partner.id, dosage_form=form)
            for code, form in (("RU-OLD", "tablets"), ("RU-NEW", "tablets"), ("RU-GEL", "gel"))
        ]
        db.add_all([old, new, gel])
        db.flush()
        previous = ProductRegistrationCertificate(product_id=old.id, registration_number="OLD-NUMBER", status="inactive")
        db.add(previous)
        db.add(LiteratureMonitoringPlan(
            partner_id=partner.id, monitoring_sources="eLIBRARY", start_date=START,
            products=[LiteratureMonitoringPlanProduct(product_id=old.id)],
        ))
        db.flush()
        initial = f"{partner.id}:{old.id}"
        old_id, new_id, gel_id, prev_id = old.id, new.id, gel.id, previous.id

    marked = follow(client, decide(client, client.get(URL), "row_yes", selected=[initial]))
    assert statuses(card(marked)) == {initial: "yes"}

    def add_certificate(product_id, number):
        source = client.get(f"/products/registrations/new?product_id={product_id}")
        form = html.fromstring(source.text).xpath('//form[.//*[@name="replacement_field"]]')[0]
        fields = {field.name: field.value for field in form.xpath('.//input[@type="hidden"]')}
        assert form.xpath('.//select[@name="replaces_registration_id" and @disabled]')
        assert form.xpath(f'.//select[@name="replaces_registration_id"]/option[@value="{prev_id}"]')
        data = {**fields, "registration_number": number, "replaces": "true", "replaces_registration_id": prev_id}
        assert client.post(form.action, data={**data, "csrf": ""}, follow_redirects=False).status_code == 403
        response = client.post(form.action, data=data, follow_redirects=False)
        assert response.status_code == 303 and "validation" not in response.headers["location"], response.text

    add_certificate(new_id, "NEW-NUMBER")
    row = card(client.get(URL))["rows"][0]
    assert (row["key"], row["product_id"], row["state"]) == (initial, new_id, "yes")
    assert row["registrations"] == ["NEW-NUMBER"]
    assert not row["review"]
    add_certificate(gel_id, "GEL-NUMBER")
    row = card(client.get(URL))["rows"][0]
    assert row["product_id"] == new_id
    assert [flag["current"] for flag in row["review"]] == ["GEL-NUMBER"]

    with SessionLocal() as db:
        next_ru = db.scalar(select(ProductRegistrationCertificate).where(
            ProductRegistrationCertificate.registration_number == "NEW-NUMBER"))
        assert next_ru.replaces_registration_id == prev_id
        next_id, previous_version = next_ru.id, db.get(ProductRegistrationCertificate, prev_id).version
    edit_page = client.get(f"/products/{old_id}?edit=1&edit_registration={prev_id}")
    edit = html.fromstring(edit_page.text).get_element_by_id(f"registration-edit-{prev_id}")
    token = edit.xpath('.//input[@name="csrf"]/@value')[0]
    response = client.post(edit.action, data={
        "registration_number": "OLD-NUMBER", "expected_version": previous_version, "replacement_field": "true",
        "replaces": "true", "replaces_registration_id": next_id, "csrf": token,
    }, follow_redirects=False)
    assert "validation=" in response.headers["location"]


def test_monitoring_forms_and_source_catalogue(client, monkeypatch):
    from app import literature_weekly
    from app.database import SessionLocal
    from app.models import LiteratureMonitoringPlan, LiteratureMonitoringPlanProduct, Partner, Product

    monkeypatch.setattr(literature_weekly, "current_day", lambda: SUNDAY)
    with SessionLocal.begin() as db:
        partner = Partner(partner_code="FORMS", partner_name="Synthetic partner")
        db.add(partner)
        db.flush()
        products = [
            Product(product_code=code, product_name="Test drug", mah_partner_id=partner.id, dosage_form=form)
            for code, form in (("TABLETS-1", "tablets"), ("TABLETS-2", "tablets"), ("GEL-1", "gel"))
        ]
        db.add_all(products)
        db.flush()
        plan = LiteratureMonitoringPlan(
            partner_id=partner.id, monitoring_sources="eLIBRARY", start_date=START,
            products=[LiteratureMonitoringPlanProduct(product_id=product.id) for product in products],
        )
        db.add(plan)
        db.flush()
        plan_id, plan_version = plan.id, plan.version
        partner_id, product_ids = partner.id, [product.id for product in products]
    first = client.get(URL)
    assert len(card(first)["rows"]) == 1
    assert set(card(first)["rows"][0]["forms"]) == {"tablets", "gel"}
    response = client.post(f"{URL}/plans/{plan_id}", data={
        "partner_id": partner_id, "product_ids": product_ids, "monitoring_sources": "eLIBRARY",
        "start_date": START.isoformat(), "separate_forms": ["false", "true"], "expected_version": plan_version,
    }, follow_redirects=False)
    assert response.status_code == 303 and "error=" not in response.headers["location"]
    second = client.get(URL)
    rows = card(second)["rows"]
    assert len(rows) == 2 and {row["form"] for row in rows} == {"tablets", "gel"}
    assert second.text.count("data-position-heading=") == 1
    gel = next(row for row in rows if row["form"] == "gel")
    updated = follow(client, decide(client, second, "row_no", selected=[gel["key"]]))
    assert {row["form"]: row["state"] for row in card(updated)["rows"]} == {"tablets": "unknown", "gel": "no"}

    catalogue = client.get(f"{URL}/sources")
    grls = next(row for row in catalogue.context["sources"] if row.name == "ГРЛС")
    assert "Информационные письма по безопасности" in grls.sections
    assert "eLIBRARY" in catalogue.text and "Проверка обновлений доступна каждую неделю." in catalogue.text
    token = html.fromstring(catalogue.text).xpath('//form[@action="/literature-monitoring/sources"]/input[@name="csrf"]/@value')[0]
    created = client.post(f"{URL}/sources", data={
        "name": "Source for a test", "category": "literature", "sections": "First section\nSecond section", "csrf": token,
    })
    assert created.status_code == 200 and "First section" in created.text
