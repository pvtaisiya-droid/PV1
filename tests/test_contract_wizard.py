from datetime import date
from pathlib import Path

from lxml import html


def test_contract_wizard_saves_contacts_products_financial_terms_and_files(client):
    from app import crud, models, schemas
    from app.database import SessionLocal

    with SessionLocal() as db:
        partner_id = crud.create_partner(db, schemas.PartnerCreate(
            partner_code="WIZARD-TEST", partner_name="Agreement wizard test partner",
        )).id
        base_product, added_product = [
            crud.create_product(db, schemas.ProductCreate(product_name=name)).id
            for name in ("Existing agreement medicine", "Added agreement medicine")
        ]
        base_id = crud.create_contract(db, schemas.ContractCreate(
            partner_id=partner_id, contract_number="WIZARD-BASE", contract_date="2026-01-01",
            valid_until="2027-01-01", product_ids=[base_product],
        )).id
        services = [
            models.AccountingService(name=name, default_unit=unit, is_active=True)
            for name, unit in (("Wizard quarterly service", "quarter"), ("Wizard review", "review"))
        ]
        db.add_all(services)
        db.flush()
        quarter_service, review_service = [service.id for service in services]
        crud.upsert_contract_accounting_tariff(
            db, partner_id=partner_id, contract_id=base_id,
            service_id=quarter_service, unit="quarter", price=100,
        )

    new_url = f"/contracts/new?partner_id={partner_id}"
    legacy = client.get(f"/contracts?quick_add=1&partner_id={partner_id}", follow_redirects=False)
    assert legacy.headers["location"] == new_url
    register = html.fromstring(client.get(f"/contracts?partner_id={partner_id}").text)
    assert register.xpath(f'//a[@href="{new_url}"]/@target') == ["_blank"]
    assert not register.xpath('//*[@data-contract-wizard]')
    page = html.fromstring(client.get(new_url).text)
    wizard, = page.xpath('//form[@id="add-contract" and @enctype="multipart/form-data"]')
    assert wizard.xpath('.//*[@data-wizard-panel="details"]//input[@type="file" and @multiple]/@accept') == [
        ".pdf,.doc,.docx",
    ]
    csrf, = wizard.xpath('.//input[@name="csrf"]/@value')
    content_kinds = [
        "postmarketing_pv", "contact_change", "product_change", "financial_change", "other",
    ]
    assert wizard.xpath('.//input[@type="checkbox" and @name="content_kind"]/@value') == content_kinds

    details = {
        "csrf": csrf, "partner_id": partner_id, "contract_type": "additional_agreement",
        "parent_contract_id": base_id, "contract_date": "2026-02-01", "valid_until": "2027-01-01",
    }

    def save(kind, number, *, files=None, **fields):
        return client.post("/contracts/new", data={
            **details, "content_kind": kind, "contract_number": number, **fields,
        }, files=files, follow_redirects=False)

    assert save("other", "WIZARD-OTHER", csrf="").status_code == 403
    missing_subject = save("other", "WIZARD-OTHER", subject=" ")
    assert missing_subject.status_code == 422
    invalid_wizard, = html.fromstring(missing_subject.text).xpath('//*[@id="add-contract"]')
    assert invalid_wizard.xpath('.//input[@name="contract_number"]/@value') == ["WIZARD-OTHER"]
    pdf = ("agreement.pdf", b"%PDF-1.7\nSynthetic document", "application/pdf")
    word = ("appendix.docx", b"Synthetic Word file", "application/octet-stream")
    assert save("other", "WIZARD-OTHER", subject="Scope of periodic reconciliation",
                files=[("agreement_files", pdf), ("agreement_files", word)]).status_code == 303
    assert save("postmarketing_pv", "WIZARD-PV", contract_type="pharmacovigilance_agreement",
                files=[("agreement_files", ("main.doc", b"Legacy Word file", "application/msword"))]).status_code == 303
    assert save("product_change", "WIZARD-PRODUCTS", product_ids=[base_product, added_product]).status_code == 303
    assert save("contact_change", "WIZARD-CONTACT", contact_side="partner",
                contact_name="Wizard Partner Contact", contact_email="wizard-partner@example.test").status_code == 303
    assert save("contact_change", "WIZARD-OWN", contact_side="own",
                contact_name="Wizard Own Contact").status_code == 303
    assert save("contact_change", "WIZARD-FAIL", contact_side="partner",
                contact_name="Wizard Duplicate Contact", contact_email="wizard-partner@example.test").status_code == 422
    assert save([], "WIZARD-NO-CONTENT").status_code == 422
    assert save(["contact_change", "unknown"], "WIZARD-UNKNOWN").status_code == 422
    incomplete = save(content_kinds, "WIZARD-MULTI", subject="Combined changes", product_ids=[added_product])
    assert incomplete.status_code == 422
    incomplete_page = html.fromstring(incomplete.text)
    assert incomplete_page.xpath('//input[@name="content_kind" and @checked]/@value') == content_kinds
    assert save(
        content_kinds + ["contact_change"], "WIZARD-MULTI", subject="Combined changes",
        contact_side="partner", contact_name="Wizard Combined Contact", product_ids=[added_product],
        financial_terms="Payment within 30 days.\nUse the new billing details.",
        tariff_service_id=[quarter_service, review_service], tariff_price=["125,50", "30"],
        tariff_unit=["", "report"],
    ).status_code == 303
    assert save("financial_change", "WIZARD-FINANCIAL", financial_terms="New payment schedule").status_code == 303
    repeated_tariff = save(
        "financial_change", "WIZARD-BAD-TARIFF",
        tariff_service_id=[quarter_service, quarter_service], tariff_price=["10", "20"],
    )
    assert repeated_tariff.status_code == 422
    tariff_page = html.fromstring(repeated_tariff.text)
    assert tariff_page.xpath('//*[@data-tariff-rows]//input[@name="tariff_price"]/@value') == ["10", "20"]
    assert save(
        "financial_change", "WIZARD-BAD-TARIFF", tariff_service_id=[quarter_service], tariff_price=["nan"],
    ).status_code == 422
    for rejected in [("empty.pdf", b"", "application/pdf"), ("invalid.txt", b"Text", "text/plain")]:
        invalid_files = save(
            "other", "WIZARD-BAD-FILES", subject="Rejected agreement",
            files=[("agreement_files", pdf), ("agreement_files", rejected)],
        )
        assert invalid_files.status_code == 422
        assert 'data-start-step="details"' in invalid_files.text

    with SessionLocal() as db:
        contracts = {row.contract_number: row for row in crud.list_contracts(db, partner_id=partner_id)}
        assert contracts["WIZARD-OTHER"].subject == "Scope of periodic reconciliation"
        assert contracts["WIZARD-PV"].content_kind == "postmarketing_pv"
        assert contracts["WIZARD-PV"].content_kinds == ["postmarketing_pv"]
        assert contracts["WIZARD-PRODUCTS"].product_ids == [base_product, added_product]
        assert contracts["WIZARD-BASE"].product_ids == [base_product]
        assert "WIZARD-FAIL" not in contracts
        assert "WIZARD-BAD-FILES" not in contracts
        assert "WIZARD-NO-CONTENT" not in contracts
        assert "WIZARD-UNKNOWN" not in contracts
        assert "WIZARD-BAD-TARIFF" not in contracts
        combined_contract = contracts["WIZARD-MULTI"]
        assert combined_contract.content_kinds == content_kinds
        assert combined_contract.subject == "Combined changes"
        assert combined_contract.product_ids == [base_product, added_product]
        assert combined_contract.financial_terms == "Payment within 30 days.\nUse the new billing details."
        assert contracts["WIZARD-FINANCIAL"].financial_terms == "New payment schedule"
        combined_id = combined_contract.id
        tariffs = {row.service_id: (row.price, row.unit) for row in crud.list_contract_accounting_tariffs(db, combined_id)}
        assert tariffs == {quarter_service: (125.5, "quarter"), review_service: (30, "report")}
        assert crud.get_contract_accounting_tariff(db, base_id, quarter_service).price == 100
        period_id = crud.create_accounting_period(
            db, partner_id=partner_id, contract_id=combined_id, year=2026, quarter=2,
        ).id
        contacts = {row.display_name: row for row in crud.list_contract_contacts(db)}
        assert contacts["Wizard Partner Contact"].partner_id == partner_id
        assert contacts["Wizard Own Contact"].partner_id is None
        assert contacts["Wizard Combined Contact"].partner_id == partner_id
        attachments = {row.file_name: row for row in crud.list_attachments(db) if row.partner_id == partner_id}
        assert set(attachments) == {"agreement.pdf", "appendix.docx", "main.doc"}
        for filename, contents, _ in (pdf, word):
            attachment = attachments[filename]
            assert attachment.related_object_type == "Contract"
            assert attachment.related_object_id == contracts["WIZARD-OTHER"].id
            assert attachment.document_type == "additional agreement"
            assert Path(attachment.storage_path).read_bytes() == contents
        assert attachments["main.doc"].related_object_id == contracts["WIZARD-PV"].id
        assert attachments["main.doc"].document_type == "PV agreement"
        assert len(list(Path(attachments["main.doc"].storage_path).parent.iterdir())) == 3

    found = client.get("/contracts", params={"search": "periodic reconciliation"})
    assert found.status_code == 200 and "WIZARD-OTHER" in found.text
    assert "agreement.pdf" in found.text and "appendix.docx" in found.text
    assert client.get(f"/api/contracts/{combined_id}").json()["content_kinds"] == content_kinds
    combined_page = client.get("/contracts", params={"search": "Combined changes", "lang": "en"})
    assert combined_page.status_code == 200 and "WIZARD-MULTI" in combined_page.text
    for label in ("Post-marketing pharmacovigilance agreement", "Change of contact person",
                  "Change to the list of medicines", "Change to financial terms", "Other", "Payment within 30 days."):
        assert label in combined_page.text
    period = html.fromstring(client.get(f"/accounting-data/{period_id}").text)
    assert period.xpath(f'//option[@value="{quarter_service}" and @data-unit="quarter"]/@data-price') == ["125.5"]


def test_financial_revision_uses_current_terms_and_preserves_previous_documents(client):
    from app import crud, models, schemas
    from app.database import SessionLocal

    with SessionLocal() as db:
        partner_id = crud.create_partner(db, schemas.PartnerCreate(
            partner_code="REVISION-TEST", partner_name="Financial revision test",
        )).id
        services = [models.AccountingService(name=name, default_unit="service", is_active=True)
                    for name in ("Revision keep", "Revision remove", "Revision add")]
        db.add_all(services)
        db.flush()
        keep, remove, add = [service.id for service in services]

        base_id = crud.create_contract(db, schemas.ContractCreate(
            partner_id=partner_id, contract_number="REVISION-BASE", contract_date="2026-01-01",
            valid_until="2027-01-01", financial_terms="Base payment terms",
        )).id

        def earlier_addendum(number, start, end, terms):
            return crud.create_contract(db, schemas.ContractCreate(
                partner_id=partner_id, parent_contract_id=base_id, contract_type="additional_agreement",
                contract_number=number, contract_date=start, valid_until=end, financial_terms=terms,
            )).id

        legacy_id = earlier_addendum("REVISION-LEGACY", "2026-02-01", None, "Terms from the last addendum")
        future_id = earlier_addendum("REVISION-FUTURE", "2026-12-01", "2027-01-01", "Future terms")

        for contract_id, service_id, price, comment in (
            (base_id, keep, 10, None), (base_id, remove, 20, None),
            (legacy_id, keep, 15, "Preserve the tariff comment"), (future_id, add, 90, None),
        ):
            crud.upsert_contract_accounting_tariff(
                db, partner_id=partner_id, contract_id=contract_id,
                service_id=service_id, unit="service", price=price, comment=comment,
            )

    csrf, = html.fromstring(client.get("/contracts/new").text).xpath('//input[@name="csrf"]/@value')
    params = {"partner_id": partner_id, "parent_contract_id": base_id, "effective_on": "2026-03-01"}
    snapshot = client.get("/contracts/financial-revision", params=params).json()
    assert snapshot["terms"] == "Terms from the last addendum"
    assert {row["service_id"]: row["price"] for row in snapshot["tariffs"]} == {keep: 15, remove: 20}
    assert client.get("/contracts/financial-revision", params={**params, "partner_id": "wrong"}).status_code == 404

    draft = {
        "csrf": csrf, "partner_id": partner_id, "parent_contract_id": base_id,
        "contract_type": "additional_agreement", "content_kind": "financial_change",
        "contract_number": "REVISION-NEW", "contract_date": "2026-03-01", "valid_until": "2027-01-01",
        "financial_revision_token": snapshot["token"], "financial_terms": "Revised payment terms",
        "tariff_service_id": [keep, add], "tariff_price": ["17,50", "30"], "tariff_unit": ["service", "report"],
    }

    def submit(values):
        return client.post("/contracts/new", data=values, follow_redirects=False)

    assert submit(draft).status_code == 303
    updated = client.get("/contracts/financial-revision", params=params).json()
    assert updated["terms"] == "Revised payment terms"
    assert {row["service_id"]: row["price"] for row in updated["tariffs"]} == {keep: 17.5, add: 30}
    stale = submit({**draft, "contract_number": "REVISION-STALE"})
    assert stale.status_code == 422 and "Действующие финансовые условия изменились" in stale.text
    assert submit({
        **draft, "contract_number": "REVISION-CLEAR", "financial_revision_token": updated["token"],
        "financial_terms": "", "tariff_service_id": [], "tariff_price": [], "tariff_unit": [],
    }).status_code == 303
    cleared = client.get("/contracts/financial-revision", params=params).json()
    assert cleared["terms"] == "" and cleared["tariffs"] == []

    with SessionLocal() as db:
        contracts = {row.contract_number: row for row in crud.list_contracts(db, partner_id=partner_id)}
        assert "REVISION-STALE" not in contracts
        revision = contracts["REVISION-NEW"]
        assert revision.is_financial_revision
        tariffs = {row.service_id: row for row in crud.list_contract_accounting_tariffs(db, revision.id)}
        assert tariffs[keep].comment == "Preserve the tariff comment"
        assert remove not in tariffs
        assert crud.get_contract_accounting_tariff(db, base_id, remove).price == 20
        assert crud.get_contract_accounting_tariff(db, legacy_id, keep).price == 15


def test_indefinite_contract_and_addendum_have_no_end_date_and_can_be_edited(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.reconciliation import products_for_partner

    with SessionLocal() as db:
        partner_id = crud.create_partner(db, schemas.PartnerCreate(
            partner_code="INDEFINITE-TEST", partner_name="Indefinite agreement test",
        )).id
        product_id = crud.create_product(db, schemas.ProductCreate(product_name="Indefinite agreement medicine")).id
        crud.create_product_registration_certificate(db, schemas.ProductRegistrationCertificateCreate(
            product_id=product_id, registration_number="INDEFINITE-RU",
        ))
        original_active_count = crud.dashboard_stats(db).active_pv_agreements

    csrf, = html.fromstring(client.get("/contracts/new").text).xpath('//input[@name="csrf"]/@value')
    details = {
        "csrf": csrf, "partner_id": partner_id, "contract_number": "INDEFINITE-BASE",
        "content_kind": "product_change", "contract_date": date.today().isoformat(),
        "product_ids": [product_id],
    }
    assert client.post("/contracts/new", data=details).status_code == 422
    response = client.post("/contracts/new", data={**details, "is_indefinite": "true"}, follow_redirects=False)
    assert response.status_code == 303

    with SessionLocal() as db:
        base, = crud.list_contracts(db, partner_id=partner_id)
        assert base.valid_until is None and base.is_current
        assert {product.id for product in products_for_partner(db, partner_id)} == {product_id}
        assert crud.dashboard_stats(db).active_pv_agreements == original_active_count + 1
        base_id = base.id

    response = client.post("/contracts/new", data={
        **details, "contract_number": "INDEFINITE-DS", "contract_type": "additional_agreement",
        "parent_contract_id": base_id, "is_indefinite": "true",
    }, follow_redirects=False)
    assert response.status_code == 303
    page = html.fromstring(client.get(f"/contracts?partner_id={partner_id}").text)
    assert len(page.xpath('//input[@name="is_indefinite" and @checked]')) == 2
    assert "Бессрочно" in page.text_content()
    with SessionLocal() as db:
        addendum, = crud.get_contract(db, base_id).additional_agreements
        assert addendum.valid_until is None and addendum.is_current
        addendum_id, version = addendum.id, addendum.version

    edit = client.post(f"/contracts/{addendum_id}/edit", data={
        **details, "contract_number": "INDEFINITE-DS", "contract_type": "additional_agreement",
        "parent_contract_id": base_id, "is_active": "true", "expected_version": version,
        "valid_until": "2099-01-01",
    }, follow_redirects=False)
    assert edit.status_code == 303 and "message=" in edit.headers["location"]
    stored = client.get(f"/api/contracts/{addendum_id}").json()
    assert stored["valid_until"] == "2099-01-01"
