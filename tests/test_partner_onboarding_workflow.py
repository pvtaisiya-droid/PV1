from pathlib import Path

from tests.form_helpers import post_current
from tests.test_concurrent_forms import Forms


def test_partner_onboarding_repeatable_records_products_tariffs_and_documents(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import Attachment, Contract, ContractContact, PartnerOnboardingWizard, Product, PSMFDocumentLink

    start_url = "/partner-onboarding/new"
    initial = Forms(client.get(start_url).text).forms[start_url]
    saved = client.post(start_url, data={
        **initial, "partner_code": "WIZ-EXT", "partner_name": "Wizard extended workflows",
    }, follow_redirects=False)
    assert saved.status_code == 303
    wizard_url = saved.headers["location"].split("/step/")[0]
    wizard_id = wizard_url.rsplit("/", 1)[1]
    with SessionLocal() as db:
        partner_id = db.get(PartnerOnboardingWizard, wizard_id).partner_id
        substance = crud.create_substance(db, schemas.SubstanceCreate(substance_name="Wizard test INN"))
        substance_id = substance.id

    def save_step(step, data, files=None):
        return post_current(client, f"{wizard_url}/step/{step}", data=data, files=files, follow_redirects=False)

    contact = save_step(2, {
        "first_name": "Alex", "last_name": "Example", "email": "wizard-contact@example.test",
        "contact_document_type": "CV", "submit_action": "save_stay",
    }, files=[("contact_files", ("resume.pdf", b"%PDF-1.4 test", "application/pdf"))])
    assert contact.status_code == 303 and "/step/2" in contact.headers["location"]

    contract_dates = {"contract_date": "2026-01-01", "valid_until": "2028-01-01", "submit_action": "save_stay"}
    contract = save_step(3, {**contract_dates, "contract_number": "WIZ-PV"}, files={
        "contract_file": ("agreement.docx", b"test Word bytes", "application/octet-stream"),
    })
    assert contract.status_code == 303 and "/step/3" in contract.headers["location"]
    with SessionLocal() as db:
        agreement_id = db.query(Contract).filter_by(contract_number="WIZ-PV").one().id
        unrelated = crud.create_partner(db, schemas.PartnerCreate(
            partner_code="OTHER-WIZ", partner_name="Unrelated contract owner",
        ))
        unrelated_contract = crud.create_contract(db, schemas.ContractCreate(
            partner_id=unrelated.id, contract_number="OTHER-PV",
            contract_date="2026-01-01", valid_until="2028-01-01",
        ))
        unrelated_partner_id, unrelated_contract_id = unrelated.id, unrelated_contract.id
    addendum = save_step(3, {
        "contract_date": contract_dates["contract_date"], "submit_action": "save_stay",
        "contract_type": "additional_agreement", "parent_contract_id": agreement_id,
        "contract_number": "WIZ-DS", "is_indefinite": "true",
    }, files={"contract_file": ("addendum.pdf", b"%PDF-1.4 test", "application/pdf")})
    assert addendum.status_code == 303 and "/step/3" in addendum.headers["location"]
    invalid_contract = save_step(3, {**contract_dates, "contract_number": "WIZ-INVALID"}, files={
        "contract_file": ("invalid.txt", b"wrong type", "text/plain"),
    })
    assert "DOC, DOCX или PDF" in invalid_contract.text
    assert 'name="contract_number" value="WIZ-INVALID"' in invalid_contract.text
    wrong_parent = save_step(3, {
        **contract_dates, "contract_type": "additional_agreement", "parent_contract_id": unrelated_contract_id,
        "contract_number": "WIZ-WRONG-OWNER",
    })
    assert "Выберите основной договор этого партнёра" in wrong_parent.text
    contract_step = client.get(f"{wizard_url}/step/3").text
    assert all(value in contract_step for value in ("WIZ-PV", "WIZ-DS", "agreement.docx", "addendum.pdf"))
    assert "Бессрочно" in contract_step

    product_setup_url = f"{wizard_url}/step/4"
    product_setup = client.get(product_setup_url)
    assert product_setup.status_code == 200 and 'id="product-step-status-tab"' in product_setup.text
    assert 'id="product-step-agreements-tab"' not in product_setup.text
    assert 'form="onboarding-product-advance"' in product_setup.text
    repeat_button = product_setup.text.split('value="save_add_another"', 1)[1].split(">", 1)[0]
    assert "data-product-repeat=" in repeat_button and " disabled" in repeat_button
    assert " hidden" not in repeat_button
    product_form = Forms(product_setup.text).forms["/products/new"]
    assert product_form["onboarding_id"] == wizard_id and product_form["mah_partner_id"] == partner_id
    product_data = {
        "csrf": product_form["csrf"], "onboarding_id": wizard_id, "mah_partner_id": unrelated_partner_id,
        "expected_onboarding_version": product_form["expected_onboarding_version"],
        "registered": "no", "active_substance_id": substance_id,
    }
    invalid_product = client.post("/products/new", data={**product_data, "setup_step": "details"})
    assert invalid_product.status_code == 422
    assert 'class="nav-link active" id="product-step-details-tab"' in invalid_product.text
    assert 'aria-current="step"><span>4</span>' in invalid_product.text
    product_setup_post = client.post("/products/new", data={
        **product_data, "product_name": "Wizard product", "save_action": "save_add_another",
    }, follow_redirects=False)
    assert product_setup_post.status_code == 303 and "/step/4" in product_setup_post.headers["location"]
    refreshed_product_step = client.get(product_setup_url).text
    assert "Wizard product" in refreshed_product_step
    assert 'class="nav-link active" id="product-step-status-tab"' in refreshed_product_step
    assert client.post("/products/new", data={**product_data, "product_name": "Wizard product"}).status_code == 409
    assert "/step/4" in client.get(wizard_url, follow_redirects=False).headers["location"]
    advance = save_step(4, {"submit_action": "skip", "expected_snapshot": "0" * 64})
    assert advance.status_code == 303 and "/step/5" in advance.headers["location"]
    fresh_form = Forms(client.get(product_setup_url).text).forms["/products/new"]
    second_product = client.post("/products/new", data={
        **product_data, "expected_onboarding_version": fresh_form["expected_onboarding_version"],
        "registered": "yes", "product_name": "Wizard registered product", "registration_number": "WIZ-RU-2",
        "country_code": "RU", "save_action": "save_to_services",
    }, follow_redirects=False)
    assert second_product.status_code == 303 and "/step/5" in second_product.headers["location"]
    assert "/step/5" in client.get(wizard_url, follow_redirects=False).headers["location"]
    saved_products = client.get(product_setup_url).text
    assert all(value in saved_products for value in ("Wizard product", "Wizard registered product", "WIZ-RU-2"))

    tariff_data = {
        "service_contract_id": agreement_id, "standard_price": ["1500,50", "0", "", "", "300", ""],
        "custom_service_name": ["Additional review", "", "Special report"],
        "custom_service_price": ["125", "", "450"],
        "custom_service_unit": ["case", "", "report"],
        "custom_service_comment": ["", "", "On request"],
        "submit_action": "save_stay",
    }
    tariffs = save_step(5, tariff_data)
    assert tariffs.status_code == 303 and f"/step/5?tariff_contract_id={agreement_id}" in tariffs.headers["location"]
    with SessionLocal() as db:
        manual_tariff = next(row for row in crud.list_contract_accounting_tariffs(db, agreement_id)
                             if row.service.name == "Additional review")
        manual_tariff_id = manual_tariff.id
        crud.delete_contract_accounting_tariff(db, manual_tariff_id)
    assert save_step(5, tariff_data).status_code == 303
    assert all(value in client.get(f"{wizard_url}/step/5").text for value in ("Additional review", "Special report"))
    assert save_step(5, {
        "service_contract_id": agreement_id, "standard_price": ["1500,50", "0", "", "", "", ""],
        "submit_action": "save_stay",
    }).status_code == 303
    assert 'id="onboarding-tariff-psur" name="standard_price" inputmode="decimal"\n                                   value=""' in client.get(f"{wizard_url}/step/5").text

    other_documents = save_step(6, {"submit_action": "save_stay"}, files={
        "organization_chart_file": ("chart.pdf", b"%PDF-1.4 test", "application/pdf"),
        "sop_list_file": ("sops.docx", b"test Word bytes", "application/octet-stream"),
    })
    assert other_documents.status_code == 303 and "/step/6" in other_documents.headers["location"]
    with SessionLocal() as db:
        assert db.query(Contract).filter_by(partner_id=partner_id).count() == 2
        assert db.query(Contract).filter_by(partner_id=unrelated_partner_id).count() == 1
        contact_id = db.query(ContractContact).filter_by(partner_id=partner_id).one().id
        assert {product.product_name for product in db.query(Product).filter_by(mah_partner_id=partner_id)} == {
            "Wizard product", "Wizard registered product",
        }
        final_tariffs = crud.list_contract_accounting_tariffs(db, agreement_id)
        assert any(row.id == manual_tariff_id for row in final_tariffs)
        actual_tariffs = {row.service.name: row.price for row in final_tariffs if row.is_active}
        assert actual_tariffs == {
            "Ежеквартальные платежи за 1 МНН лекарственного препарата, подлежащего фармаконадзору": 1500.50,
            "Сбор и первичная оценка спонтанных сообщений": 0.0,
            "Additional review": 125.0,
            "Special report": 450.0,
        }
        inactive_tariffs = {row.service.name: row.price for row in final_tariffs if not row.is_active}
        assert inactive_tariffs == {"Подготовка и подача ПООБ": 300.0}
        report_tariff = next(row for row in final_tariffs if row.service.name == "Special report")
        assert (report_tariff.unit, report_tariff.comment) == ("report", "On request")
        documents = {row.file_name: row for row in db.query(Attachment).filter_by(partner_id=partner_id)}
        assert set(documents) == {"resume.pdf", "agreement.docx", "addendum.pdf", "chart.pdf", "sops.docx"}
        assert documents["resume.pdf"].related_object_id == contact_id
        assert documents["agreement.docx"].related_object_id == agreement_id
        assert documents["addendum.pdf"].document_type == "additional agreement"
        assert all(Path(row.storage_path).is_file() for row in documents.values())
        links = db.query(PSMFDocumentLink).filter_by(partner_id=partner_id).all()
        assert {row.annex_code for row in links} == {"Приложение А-3", "Приложение Б-1.1", "Приложение Д-1.1"}
        assert all(not row.is_included for row in links)
