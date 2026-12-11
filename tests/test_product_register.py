from lxml import html


def test_product_edit_preserves_selected_archived_holder(client):
    from app import crud, schemas
    from app.database import SessionLocal

    with SessionLocal() as db:
        archived = crud.create_partner(db, schemas.PartnerCreate(
            partner_code="PRODUCT-ARCHIVE", partner_name="Archived holder", partner_type="archive",
        ))
        current = crud.create_partner(db, schemas.PartnerCreate(
            partner_code="PRODUCT-REGISTERING", partner_name="Registering holder",
            partner_type="registration_in_progress",
        ))
        product = crud.create_product(db, schemas.ProductCreate(
            product_name="Archived holder example", mah_partner_id=archived.id,
        ))
        archived_id, current_id, product_id, version = archived.id, current.id, product.id, product.version

    def options(response, select_id):
        assert response.status_code == 200
        return html.fromstring(response.text).get_element_by_id(select_id).xpath("./option")

    default = options(client.get("/products"), "product-filter-dra")
    assert current_id in {option.get("value") for option in default}
    assert archived_id not in {option.get("value") for option in default}
    inclusive = options(client.get("/products", params={"include_archived": True}), "product-filter-dra")
    assert any(option.get("value") == archived_id and "data-dra-archived" in option.attrib for option in inclusive)

    edit_path = f"/products/{product_id}/edit"
    edit = client.get(f"/products/{product_id}", params={"edit": 1})
    selected, = [option for option in options(edit, "edit-product-dra") if "selected" in option.attrib]
    assert selected.get("value") == archived_id
    assert "data-dra-archived" in selected.attrib
    response = client.post(edit_path, data={
        "product_name": "Edited example", "mah_partner_id": selected.get("value"),
        "expected_version": version, "detail_form": "true",
    }, follow_redirects=False)
    assert response.status_code == 303 and "message=" in response.headers["location"]
    with SessionLocal() as db:
        assert crud.get_product(db, product_id).mah_partner_id == archived_id


def test_register_groups_matching_cards_and_flags_shared_numbers(client):
    from app import crud, schemas
    from app.database import SessionLocal

    with SessionLocal() as db:
        holder = crud.create_partner(db, schemas.PartnerCreate(partner_code="GRP-FIRST", partner_name="Example MAH"))
        other = crud.create_partner(db, schemas.PartnerCreate(partner_code="GRP-SECOND", partner_name="Another MAH"))

        def add_card(holder_id, strength, number, status, country="RU"):
            card = crud.create_product(db, schemas.ProductCreate(
                product_name="Grouping example", mah_partner_id=holder_id,
                dosage_form="Tablets", strength=strength, active_substance="Example API",
            ))
            crud.create_product_registration_certificate(db, schemas.ProductRegistrationCertificateCreate(
                product_id=card.id, registration_number=number, status=status, country_code=country,
            ))
            return card.id

        previous = add_card(holder.id, "0.5 mg", "RU-PREVIOUS", "inactive")
        current = add_card(holder.id, "0,5 mg", "RU-CURRENT", "active")
        repeated = add_card(holder.id, "0.5mg", "ru–previous", "active")
        different_strength = add_card(holder.id, "5 mg", "RU-LARGER", "active")
        different_holder = add_card(other.id, "0.5 mg", "RU-PREVIOUS", "inactive")
        add_card(other.id, "5 mg", "RU-PREVIOUS", "active", country="KZ")

    def register(params):
        response = client.get("/products", params={"search": "Grouping example", "lang": "en", **params})
        assert response.status_code == 200
        return response.text, response.context["product_rows"]

    body, rows = register({})
    assert "4 entries · 6 cards" in body
    grouped = next(row for row in rows if len(row.products) > 1)
    assert {card.id for card in grouped.products} == {previous, current, repeated}
    assert len(grouped.registrations) == 2
    assert "Cards (3)" in body
    for card_id in (previous, current, repeated):
        assert f'href="/products/{card_id}"' in body
    assert {row.products[0].id for row in rows if len(row.products) == 1} >= {
        different_holder, different_strength,
    }
    assert "Conflicting statuses" in body
    assert grouped.preferred_product_id is None

    body, repeated_rows = register({"repeated_registrations": 1})
    assert "2 entries · 4 cards" in body
    assert len(repeated_rows) == 2
    assert {certificate.country for row in repeated_rows for certificate in row.registrations} == {"RU"}
    _, matching_rows = register({"search": "RU-CURRENT"})
    assert len(matching_rows) == 1
    assert len(matching_rows[0].registrations) == 2


def test_register_handles_missing_and_legacy_registration_numbers(client):
    from app import crud, schemas
    from app.database import SessionLocal

    with SessionLocal() as db:
        for name in ("Empty register first", "Empty register second"):
            card = crud.create_product(db, schemas.ProductCreate(product_name=name))
            crud.create_product_registration_certificate(db, schemas.ProductRegistrationCertificateCreate(
                product_id=card.id, registration_number="нет РУ", country_code="RU", status="inactive",
            ))
        crud.create_product(db, schemas.ProductCreate(
            product_name="Legacy register", authorization_number="RU-LEGACY", authorization_country_code="RU",
        ))

    response = client.get("/products", params={"search": "register", "lang": "en"})
    assert response.status_code == 200
    assert response.text.count("No registration number recorded") == 2
    assert "RU-LEGACY" in response.text
    assert "Repeated number" not in response.text


def test_bilingual_product_search_and_picker_default(client):
    from app import crud, schemas
    from app.database import SessionLocal

    with SessionLocal() as db:
        holder = crud.create_partner(db, schemas.PartnerCreate(partner_code="ISM-TEST", partner_name="Example MAH"))
        substance = crud.create_substance(db, schemas.SubstanceCreate(
            substance_name="Лизаты бактерий", inn_name="Bacterial lysates",
        ))
        ids = {}
        for strength, number, status in (("7mg", "RU-OLD", "inactive"), ("7 mg", "RU-NEW", "active")):
            product = crud.create_product(db, schemas.ProductCreate(
                product_name="ISMIGEN", dosage_form="Sublingual tablets", strength=strength,
                mah_partner_id=holder.id, active_substance_id=substance.id,
            ))
            product.substance_links[0].strength_value = strength
            db.commit()
            crud.create_product_registration_certificate(db, schemas.ProductRegistrationCertificateCreate(
                product_id=product.id, registration_number=number, status=status, country_code="RU",
            ))
            ids[status] = product.id

    for query in ("Исмиген", "ISMIGEN", "лизаты бактерий", "Bacterial lysates", "RU-OLD"):
        response = client.get("/products", params={"search": query})
        assert response.status_code == 200
        row, = response.context["product_rows"]
        assert row.preferred_product_id == ids["active"]
        assert {certificate.number for certificate in row.registrations} == {"RU-OLD", "RU-NEW"}

    import json
    response = client.get("/safety-reports/new")
    assert response.status_code == 200
    body = response.text.split('id="medicine-picker-catalog">', 1)[1].split("</script>", 1)[0]
    catalog = json.loads(body)
    for item_id in ids.values():
        meta = catalog[item_id]
        assert meta["preferred"] == ids["active"]
        assert meta["group"] == ids["active"]
        assert meta["label"] == "ISMIGEN — 7 mg"
        assert {"исмиген", "ismigen", "лизаты бактерий", "bacterial lysates"} <= set(meta["names"])
def test_product_setup_registered_saves_certificate_files_and_document_history(client):
    from lxml import html

    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import Attachment
    from tests.test_concurrent_forms import Forms

    with SessionLocal() as db:
        substance = crud.create_substance(db, schemas.SubstanceCreate(
            substance_name="Тёстовое МНН", inn_name="Synthetic INN",
        ))
        substance_id = substance.id
        crud.create_product(db, schemas.ProductCreate(product_name="Archived setup", authorization_status="archived"))
        partner = crud.create_partner(db, schemas.PartnerCreate(
            partner_code="SETUP-PV", partner_name="Synthetic DRA",
        ))
        contract = crud.create_contract(db, schemas.ContractCreate(
            partner_id=partner.id, contract_number="PV-SETUP", contract_date="2026-01-01", valid_until="2099-01-01",
        ))
        addendum = crud.create_contract(db, schemas.ContractCreate(
            partner_id=partner.id, parent_contract_id=contract.id, contract_type="additional_agreement",
            contract_number="DS-SETUP", contract_date="2026-02-01", valid_until="2099-01-01",
        ))
        partner_id, contract_id, addendum_id = partner.id, contract.id, addendum.id

    register = html.fromstring(client.get("/products").text)
    assert register.xpath('//*[@id="add-product"]/@href') == ["/products/new"]
    assert register.xpath('//*[@id="product-filter-status"]/option[@value="archived"]/text()') == ["Архив"]
    for query in ("тестовое", "synthetic inn"):
        page = html.fromstring(client.get("/products/new", params={"search": query}).text)
        assert page.xpath('//select[@name="active_substance_id"]/option[@selected]/@value') == [substance_id]

    status_page = client.get("/products/new", params={"substance_id": substance_id})
    assert "Препарат зарегистрирован?" in status_page.text
    params = {"substance_id": substance_id, "registered": "yes"}
    page = html.fromstring(client.get("/products/new", params=params).text)
    tab_names = [
        tab.xpath("normalize-space(text()[last()])")
        for tab in page.xpath('//*[@role="tablist"][@aria-label="Шаги добавления препарата"]/*[@role="tab"]')
    ]
    assert tab_names == ["ДРУ и договоры", "Статус", "МНН", "Сведения о ЛП", "РУ", "Документы"]
    assert not page.xpath('//*[@id="product-step-ru"]//input[@name="holder"]')
    assert page.xpath('normalize-space(//label[@for="new-ru-date"])') == "Дата"
    assert page.xpath('//*[@id="product-step-documents"]//label[contains(@for, "-date")]/text()') == ["Дата утверждения"] * 5
    form, = page.xpath('//form[@action="/products/new"]')
    data = {
        **dict(form.form_values()),
        "active_substance_id": substance_id,
        "mah_partner_id": partner_id,
        "contract_row_0": contract_id,
        "addendum_row_0": addendum_id,
        "contract_row_1": contract_id,
        "product_name": "Registered setup",
        "product_name_en": "Alternate English",
        "foreign_country": ["DE", "KZ"],
        "foreign_name": ["German Trade Name", "Kazakh Trade Name"],
        "registration_number": "RU-SETUP-1",
        "registration_date": "2026-03-10",
        "country_code": "RU",
        "pil_date": "2026-04-04",
        "smpc_version": "2",
        "rmp_not_previously_developed": "true",
        "psur_not_previously_developed": "true",
    }
    files = {"ru_file": ("ru.txt", b"certificate"), "smpc_file": ("smpc.txt", b"approved SmPC")}
    saved = client.post("/products/new", data=data, files=files)
    assert saved.status_code == 200 and saved.url.path.startswith("/products/")
    assert "ПУР · Ранее не разрабатывался" in saved.text
    assert "ПООБ · Ранее не разрабатывался" in saved.text
    assert "German Trade Name" in saved.text and "Kazakh Trade Name" in saved.text
    search = client.get("/products", params={"search": "german trade name"}).text
    assert "Registered setup" in search and "German Trade Name" not in search
    product_id = saved.url.path.rsplit("/", 1)[-1]
    with SessionLocal() as db:
        product = crud.get_product(db, product_id)
        assert product.authorization_status == "registration_active"
        assert product.product_name_en == "Alternate English"
        assert product.foreign_trade_names == [
            {"country": "DE", "name": "German Trade Name"}, {"country": "KZ", "name": "Kazakh Trade Name"},
        ]
        assert product.authorization_number == "RU-SETUP-1"
        assert product.substance_links[0].substance_id == substance_id
        certificate, = product.registration_certificates
        assert certificate.registration_date.isoformat() == "2026-03-10"
        assert certificate.holder == "Synthetic DRA"
        assert not product.pv_contract_not_applicable
        assert {link.contract_id for link in product.contract_links} == {contract_id, addendum_id}
        attachments = {
            entry.document_type: entry
            for entry in db.query(Attachment).filter_by(product_id=product_id)
        }
        assert attachments["registration document"].registration_certificate_id == certificate.id
        assert attachments["SmPC"].document_version == "2"
        assert attachments["PIL"].document_date.isoformat() == "2026-04-04"
        assert not attachments["PIL"].storage_path
        smpc_id = attachments["SmPC"].id
    assert client.get(f"/documents/{smpc_id}/download").content == b"approved SmPC"


def test_product_setup_creates_new_inn_and_saves_only_drafts(client):
    from lxml import html

    from app.database import SessionLocal
    from app.models import Attachment, Product, Substance
    from tests.test_concurrent_forms import Forms

    no_match = client.get("/products/new", params={"search": "Missing setup INN"})
    assert "Добавить МНН в справочник" in no_match.text
    new_inn = client.get("/products/new", params={"register_inn": 1, "search": "Missing setup INN"})
    inn_form = Forms(new_inn.text).forms["/substances"]
    new_inn_page = html.fromstring(new_inn.text)
    name, = new_inn_page.xpath('//input[@form="product-inn-create-form"][@name="substance_name"]/@value')
    inn_data = {**inn_form, "substance_name": name, "inn_name": "Draft INN", "product_setup_inline": "true",
                "international_registration_dates": "2026-03-10"}
    inn = client.post("/substances", data=inn_data)
    assert inn.status_code == 200 and inn.json()["dates"][0]["label"] == "10.03.2026"
    substance_id = inn.json()["id"]
    repeated = client.post("/substances", data=inn_data)
    assert repeated.json()["id"] == substance_id
    page = client.get("/products/new", params={"substance_id": substance_id, "registered": "no"})
    assert "Проекты документов" in page.text
    draft_form = html.fromstring(page.text)
    form, = draft_form.xpath('//form[@action="/products/new"]')
    assert draft_form.xpath('//*[@id="product-step-ru-tab"]/@hidden')
    assert draft_form.xpath('//input[@name="psur_file"]/ancestor::section[@data-product-document]/@hidden')
    saved = client.post(
        "/products/new",
        data={**dict(form.form_values()), "active_substance_id": substance_id, "product_name": "Draft setup",
              "registration_number": "IGNORED", "psur_version": "IGNORED",
              "pv_contract_not_applicable": "true", "contract_row_0": "IGNORED"},
        files={"rmp_file": ("draft.txt", b"RMP draft")},
    )
    assert "В процессе регистрации" in saved.text
    product_id = saved.url.path.rsplit("/", 1)[-1]
    assert "Добавить РУ" not in client.get(f"/products/{product_id}?edit=1").text
    with SessionLocal() as db:
        product = db.get(Product, product_id)
        assert product.substance_links[0].substance_id == substance_id
        assert not product.registration_certificates and not product.authorization_number
        assert product.pv_contract_not_applicable and not product.contract_links
        assert product.international_registration_date.isoformat() == "2026-03-10"
        draft, = db.query(Attachment).filter_by(product_id=product_id).all()
        assert (draft.document_type, draft.status) == ("risk management plan", "draft")
        assert db.query(Substance).filter_by(substance_name="Missing setup INN").count() == 1


def test_product_setup_rolls_back_when_a_document_fails(client, tmp_path):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import Product
    from tests.test_concurrent_forms import Forms

    with SessionLocal() as db:
        substance_id = crud.create_substance(db, schemas.SubstanceCreate(substance_name="Rollback INN")).id
    params = {"substance_id": substance_id, "registered": "yes"}
    form = Forms(client.get("/products/new", params=params).text).forms["/products/new"]
    form["registered"] = "yes"
    assert client.post("/products/new", data={**form, "csrf": ""}).status_code == 403
    invalid = client.post(
        "/products/new",
        data={**form, "active_substance_id": substance_id, "product_name": "Failed setup", "registration_number": "RU-ROLLBACK"},
        files={"ru_file": ("ru.txt", b"certificate"), "smpc_file": ("bad.exe", b"unsupported")},
    )
    assert invalid.status_code == 422 and 'value="Failed setup"' in invalid.text
    with SessionLocal() as db:
        assert db.query(Product).filter_by(product_name="Failed setup").count() == 0
    assert not list((tmp_path / "uploads" / "documents").glob("*"))


def test_product_card_groups_related_records_and_filters_agreements(client):
    from lxml import html

    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import Case, CaseProduct, ContractContact, PSURDocument, PSURPlan
    from app.rmp_model import RMP
    from tests.test_concurrent_forms import Forms

    with SessionLocal() as db:
        holder = crud.create_partner(db, schemas.PartnerCreate(partner_code="CARD-HOLDER", partner_name="Card holder"))
        other = crud.create_partner(db, schemas.PartnerCreate(partner_code="CARD-OTHER", partner_name="Unrelated holder"))
        holder_id = holder.id
        substance = crud.create_substance(db, schemas.SubstanceCreate(substance_name="Card INN"))
        product = crud.create_product(db, schemas.ProductCreate(
            product_name="Card overview", mah_partner_id=holder_id, strength="20 mg",
            active_substance_id=substance.id,
        ))
        product_id = product.id
        agreements = [
            crud.create_contract(db, schemas.ContractCreate(
                partner_id=partner.id, contract_number=number, contract_date="2026-01-01",
                valid_until="2030-01-01", contract_type="pharmacovigilance_agreement",
            )) for partner, number in [(holder, "CARD-SAME"), (other, "CARD-OTHER")]
        ]
        same_id, other_id = [row.id for row in agreements]
        other_version = agreements[1].version
        db.add(ContractContact(partner_id=holder_id, display_name="Card holder contact", is_primary=True))
        db.add(ContractContact(partner_id=other.id, display_name="Unrelated contact", is_primary=True))
        case = Case(case_number="CARD-CASE")
        db.add(case)
        db.flush()
        db.add(CaseProduct(case_id=case.id, product_id=product_id))
        plan = PSURPlan(active_substance_id=substance.id, product_id=product_id)
        db.add(plan)
        db.flush()
        db.add(PSURDocument(psur_plan_id=plan.id, file_name="Card PSUR working file"))
        db.add(RMP(inn="Card INN", holder_id=holder_id, holder_name=holder.partner_name, details={
            "versions": [{"id": "test-version", "number": "CARD-RMP", "scope": [{"id": product_id}]}],
        }))
        db.commit()
        crud.create_attachment(db, file_name="Card Product PIL", document_type="PIL", product_id=product_id)
        crud.create_attachment(db, file_name="Card Product PSUR", document_type="PSUR/PBRER", product_id=product_id)

    path = f"/products/{product_id}"
    edit = client.get(path, params={"edit": 1})
    select = html.fromstring(edit.text).xpath('//*[@id="product-contract-select"]')[0]
    assert same_id in select.xpath('option/@value') and other_id not in select.xpath('option/@value')
    form = Forms(edit.text).forms[f"{path}/contract-links"]
    rejected = client.post(f"{path}/contract-links", data={
        **form, "contract_id": other_id, "expected_contract_version": other_version,
    }, follow_redirects=False)
    assert "validation" in rejected.headers["location"]
    same_version = select.xpath(f'option[@value="{same_id}"]/@data-version')[0]
    linked = client.post(f"{path}/contract-links", data={
        **form, "contract_id": same_id, "expected_contract_version": same_version,
    }, follow_redirects=False)
    assert "message" in linked.headers["location"]

    card = html.fromstring(client.get(path).text)
    assert "CARD-SAME" in card.xpath('//*[@id="product-agreements"]')[0].text_content()
    assert "Card holder contact" in card.xpath('//*[@id="product-contacts"]')[0].text_content()
    assert "Unrelated contact" not in card.text_content()
    assert "Card Product PIL" in card.xpath('//*[@id="product-group-leaflet"]')[0].text_content()
    assert "Card Product PSUR" in card.xpath('//*[@id="product-group-psur"]')[0].text_content()
    assert "Card PSUR working file" in card.xpath('//*[@id="product-group-psur"]')[0].text_content()
    assert "CARD-CASE" in card.xpath('//*[@id="product-group-icsr"]')[0].text_content()
    assert "CARD-RMP" in card.xpath('//*[@id="product-group-rmp"]')[0].text_content()
    assert card.xpath(f'//a[@href="/psmf?tab=partner&partner_id={holder_id}&preview=true"]')
    assert card.xpath('//*[@id="product-technical"]//time/@datetime')
