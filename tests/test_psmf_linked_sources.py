import json
from datetime import date
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode
from zipfile import ZipFile

from pypdf import PdfReader, PdfWriter

from tests.test_concurrent_forms import Forms


def test_linked_annexes_use_the_selected_partner_and_pin_sources(client):
    from app import crud, psmf
    from app.config import get_settings
    from app.database import SessionLocal
    from app.models import (
        Contract, ContractContact, ContractProduct, Partner, Product,
        PSURPlan, PSURReport, PSMFPartnerBuild, Substance,
    )

    assert client.get("/psmf").status_code == 200
    with SessionLocal() as db:
        alpha = Partner(partner_code="LINKED-ALPHA", partner_name="Связанный партнёр Альфа")
        beta = Partner(partner_code="LINKED-BETA", partner_name="Связанный партнёр Бета")
        substance = Substance(substance_name="МНН тест")
        db.add_all([alpha, beta, substance])
        db.flush()
        alpha_product = Product(product_code="LINKED-PRODUCT-A", product_name="Препарат Альфа", mah_partner_id=alpha.id)
        beta_product = Product(product_code="LINKED-PRODUCT-B", product_name="Препарат Бета", mah_partner_id=beta.id)
        uncontracted = Product(product_code="LINKED-PRODUCT-C", product_name="Без договора ФН", mah_partner_id=alpha.id)
        out_of_scope = Product(product_code="LINKED-PRODUCT-D", product_name="Договор ФН не применяется", mah_partner_id=alpha.id,
                               pv_contract_not_applicable=True)
        db.add_all([alpha_product, beta_product, uncontracted, out_of_scope])
        db.flush()
        alpha_contract = Contract(partner_id=alpha.id, contract_type="Договор на осуществление фармаконадзора",
                                  contract_number="СВ-А", product_id=alpha_product.id,
                                  contract_date=date(2020, 1, 1))
        beta_contract = Contract(partner_id=beta.id, contract_type="pharmacovigilance_agreement",
                                 contract_number="СВ-Б", product_id=beta_product.id,
                                 contract_date=date(2020, 1, 1))
        expired_contract = Contract(partner_id=alpha.id, contract_type="pharmacovigilance_agreement",
                                    contract_number="СВ-ПРОСРОЧЕН", product_id=uncontracted.id,
                                    contract_date=date(2020, 1, 1), valid_until=date(2021, 1, 1))
        contacts = [
            ContractContact(partner_id=alpha.id, last_name="Контакт Альфа", is_pv_contact=True, is_current=True),
            ContractContact(partner_id=beta.id, last_name="Контакт Бета", is_pv_contact=True, is_current=True),
            ContractContact(partner_id=alpha.id, last_name="Старый контакт", is_pv_contact=True, is_current=False),
        ]
        db.add_all([alpha_contract, beta_contract, expired_contract, *contacts])
        db.flush()
        amendment = Contract(partner_id=alpha.id, contract_type="additional_agreement", parent_contract_id=alpha_contract.id,
                             contract_number="СВ-ДС", contract_date=date(2021, 1, 1))
        db.add_all([amendment, ContractProduct(contract_id=alpha_contract.id, product_id=out_of_scope.id)])
        reports = []
        for holder, product, year in ((alpha, alpha_product, 2031), (beta, beta_product, 2032)):
            plan = PSURPlan(active_substance_id=substance.id, product_id=product.id, psur_type="PSUR",
                            reporting_period_start=date(year - 1, 1, 1), reporting_period_end=date(year, 1, 1),
                            due_date_submission=date(year, 4, 1))
            report = PSURReport(plan=plan, holder_id=holder.id)
            db.add(report)
            reports.append(report)
        settings = psmf.get_psmf_settings(db)
        settings.enable_pdf_export = settings.enable_docx_export = True
        db.flush()
        alpha_id, beta_id = alpha.id, beta.id
        contract_id, product_id, report_number = alpha_contract.id, alpha_product.id, reports[0].number
        contact_ids = [row.id for row in contacts]
        db.commit()

    storage = get_settings().storage_root / "documents"
    storage.mkdir(parents=True, exist_ok=True)
    pdf = storage / "alpha-contact.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with pdf.open("wb") as stream:
        writer.write(stream)
    document = storage / "alpha-extra.txt"
    document.write_text("Файл приложения А-3", encoding="utf-8")

    with SessionLocal() as db:
        def attach(contact_id, filename, *, partner_id=None, annex=None, included=False):
            return crud.create_attachment(
                db, file_name=filename, document_title=filename, status="active",
                related_object_type="PartnerResponsiblePerson", related_object_id=contact_id,
                partner_id=partner_id, scope="PARTNER_SPECIFIC", psmf_annex_code=annex,
                storage_path=str(storage / filename), include_in_psmf=included,
            ).id

        alpha_pdf = attach(contact_ids[0], pdf.name, partner_id=alpha_id,
                           annex="Приложение А-3", included=True)
        alpha_extra = attach(contact_ids[0], document.name, included=True)
        not_included = attach(contact_ids[0], "alpha-view-only.pdf")
        attach(contact_ids[1], "beta-contact.pdf", partner_id=beta_id,
               annex="Приложение А-3", included=True)
        attach(contact_ids[2], "alpha-expired-contact.pdf", partner_id=alpha_id,
               annex="Приложение А-3", included=True)

    def appendix(code, partner_id=alpha_id):
        return "/psmf?" + urlencode({"tab": "annexes", "annex_code": "Приложение " + code,
                                      "partner_id": partner_id})

    document_page = client.get(appendix("А-3"))
    assert document_page.status_code == 200
    assert f"/documents/{alpha_pdf}/view" in document_page.text
    assert f"/documents/{alpha_extra}/view" in document_page.text
    assert f"/documents/{not_included}/view" in document_page.text
    assert "beta-contact.pdf" not in document_page.text
    assert "alpha-expired-contact.pdf" not in document_page.text
    assert "alpha-contact.pdf" not in client.get(appendix("А-3", beta_id)).text
    assert "К МФСФ · А-3" in client.get(f"/contract-contacts/{contact_ids[0]}").text

    contract_page = client.get(appendix("Б-3"))
    assert "СВ-А" in contract_page.text and "СВ-ДС" in contract_page.text
    assert "СВ-Б" not in contract_page.text and "СВ-ПРОСРОЧЕН" not in contract_page.text
    contract_card = client.get(f"/contracts?partner_id={alpha_id}&contract_id={contract_id}&psmf=1")
    assert f'class="collapse contract-inline-panel show" id="selected-contract-view-{contract_id}"' in contract_card.text
    assert "К МФСФ · Б-3" in contract_card.text
    product_page = client.get(appendix("З-1"))
    assert "Препарат Альфа" in product_page.text
    assert all(value not in product_page.text for value in ("Препарат Бета", "Без договора ФН", "Договор ФН не применяется"))
    assert "К МФСФ · З-1" in client.get(f"/products/{product_id}?partner_id={alpha_id}&psmf=1").text

    report_page = client.get(appendix("З-4"))
    assert f"/psur/reports/{report_number}?psmf=1" in report_page.text
    assert "01.04.2031" in report_page.text and "01.04.2032" not in report_page.text
    assert "К МФСФ · З-4" in client.get(f"/psur/reports/{report_number}?psmf=1").text

    form = Forms(client.get(f"/psmf?tab=partner&partner_id={alpha_id}").text).forms["/psmf/partner-build"]
    response = client.post("/psmf/partner-build", data={
        **form, "partner_id": alpha_id, "build_type": "DRAFT",
    }, follow_redirects=False)
    assert "message=" in response.headers["location"], response.headers["location"]
    with SessionLocal() as db:
        build = db.query(PSMFPartnerBuild).filter_by(partner_id=alpha_id).one()
        saved = {item.code: json.loads(item.source_data_snapshot_json) for item in build.items
                 if item.source_data_snapshot_json}
        assert saved["Приложение З-1"]["rows"][0][0] == "Препарат Альфа"
        assert saved["Приложение З-4"]["rows"][0][4] == "01.04.2031"
        assert {file.attachment_id for file in build.documents} == {alpha_pdf, alpha_extra}
        zip_path = Path(build.package_file_path)

    with ZipFile(zip_path) as package:
        [annex_pdf] = [name for name in package.namelist() if name.endswith("/Приложение А-3.pdf")]
        assert len(PdfReader(BytesIO(package.read(annex_pdf))).pages) >= 2
        [original] = [name for name in package.namelist() if name.endswith("-alpha-extra.txt")]
        assert package.read(original) == document.read_bytes()
