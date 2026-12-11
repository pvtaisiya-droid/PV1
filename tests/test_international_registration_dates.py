def test_product_setup_saves_a_missing_date_with_the_confirmed_scope(client):
    from lxml import html

    substance = client.post("/api/substances", json={"substance_name": "INN for date scope"}).json()
    substance_id = substance["id"]
    other = client.post("/api/substances", json={"substance_name": "Another INN for date scope"}).json()
    unfilled = client.post("/api/products", json={
        "product_name": "Unfilled sibling", "active_substance_id": substance_id,
    }).json()
    unrelated = client.post("/api/products", json={
        "product_name": "Unrelated unfilled", "active_substance_id": other["id"],
    }).json()
    catalogue_url = f"/api/substances/{substance_id}"
    page = html.fromstring(client.get("/products/new", params={"substance_id": substance_id, "registered": "yes"}).text)
    form, = page.xpath('//form[@action="/products/new"]')
    base = {**dict(form.form_values()), "active_substance_id": substance_id}

    def submit(name, **fields):
        return client.post("/products/new", data={**base, "product_name": name, **fields}, follow_redirects=False)

    def product_data(product_id):
        return next(row for row in client.get("/api/products").json() if row["id"] == product_id)

    date_fields = {"entered_registration_date": "2021-02-03"}
    assert submit("Unconfirmed scope", **date_fields).status_code == 422
    result = submit("Product-only date", **date_fields, registration_date_scope="product")
    assert result.status_code == 303
    private_path = result.headers["location"].split("?")[0]
    product = product_data(private_path.rsplit("/", 1)[-1])
    assert product["international_registration_date"] == "2021-02-03"
    assert client.get(catalogue_url).json()["international_registration_dates"] == []
    assert product_data(unfilled["id"])["international_registration_date"] is None
    blocked = client.post("/api/products", json={
        "product_name": "Another product cannot select the product-only entry",
        "active_substance_id": substance_id,
        "international_registration_date_id": product["international_registration_date_id"],
    })
    assert blocked.status_code == 404
    edit_page = client.get(private_path, params={"edit": 1})
    assert "03.02.2021" in edit_page.text
    edited = client.post(private_path + "/edit", data={
        "product_name": "Product-only date", "expected_version": product["version"],
        "active_substance_id": substance_id,
        "international_registration_date_id": product["international_registration_date_id"],
    }, follow_redirects=False)
    assert "message=" in edited.headers["location"]

    # A failed product save must roll back both the catalogue update and the sibling update.
    rolled_back = client.post("/products/new", data={
        **base, "product_name": "Rollback date scope", "entered_registration_date": "2022-03-04",
        "registration_date_scope": "substance",
    }, files={"smpc_file": ("unsupported.exe", b"test")})
    assert rolled_back.status_code == 422
    assert client.get(catalogue_url).json()["international_registration_dates"] == []
    assert product_data(unfilled["id"])["international_registration_date"] is None

    shared = submit("Shared date", entered_registration_date="2022-03-04", registration_date_scope="substance")
    assert shared.status_code == 303
    entry, = client.get(catalogue_url).json()["international_registration_dates"]
    assert entry["registration_date"] == "2022-03-04"
    assert product_data(unfilled["id"])["international_registration_date_id"] == entry["id"]
    assert product_data(unrelated["id"])["international_registration_date"] is None
    assert product_data(product["id"])["international_registration_date"] == "2021-02-03"
    future = submit("Future product")
    assert future.status_code == 303
    future_id = future.headers["location"].split("?")[0].rsplit("/", 1)[-1]
    assert product_data(future_id)["international_registration_date_id"] == entry["id"]


def test_product_registration_date_populates_existing_psur_plan(client):
    response = client.post(
        "/substances",
        data={
            "substance_name": "Registration date substance",
            "international_registration_dates": ["2001-02-03", "1990-04-05", "2001-02-03", ""],
        },
        follow_redirects=False,
    )
    assert "message=" in response.headers["location"]
    substance = next(
        row for row in client.get("/api/substances").json()
        if row["substance_name"] == "Registration date substance"
    )
    dates = substance["international_registration_dates"]
    assert [row["registration_date"] for row in dates] == ["1990-04-05", "2001-02-03"]
    assert "03.02.2001" in client.get("/substances").text

    response = client.post(
        "/products",
        data={
            "product_name": "Medicine with MDR",
            "active_substance_id": substance["id"],
            "international_registration_date_id": dates[1]["id"],
            "authorization_number": "SYNTHETIC-RU",
        },
        follow_redirects=False,
    )
    assert "message=" in response.headers["location"]
    product = next(row for row in client.get("/api/products").json() if row["product_name"] == "Medicine with MDR")
    assert product["international_registration_date"] == "2001-02-03"
    assert "03.02.2001" in client.get(f'/products/{product["id"]}').text

    response = client.post(
        "/psur",
        data={
            "active_substance_id": substance["id"],
            "product_id": product["id"],
            "reporting_period_start": "2025-01-01",
            "reporting_period_end": "2025-12-31",
            "data_lock_point": "2025-12-31",
        },
        follow_redirects=False,
    )
    assert "message=" in response.headers["location"]
    plan_url = response.headers["location"].split("?")[0]
    plan_api = f"/api{plan_url}"
    assert client.get(plan_api).json()["international_registration_date"] == "2001-02-03"
    assert client.get(plan_api).json()["data_lock_point"] == "2025-12-31"
    assert "03.02.2001" in client.get(plan_url).text
    assert "International registration date: 2001-02-03" in client.get(f"{plan_api}/summary.rtf").text

    edit_url = f'/products/{product["id"]}/edit'
    edit = {"product_name": product["product_name"], "active_substance_id": substance["id"]}
    for selection, expected in [(dates[0]["id"], "1990-04-05"), ("none", None)]:
        response = client.post(
            edit_url,
            data={**edit, "expected_version": product["version"], "international_registration_date_id": selection},
            follow_redirects=False,
        )
        assert "message=" in response.headers["location"]
        assert client.get(plan_api).json()["international_registration_date"] == expected
        product = next(row for row in client.get("/api/products").json() if row["id"] == product["id"])


def test_dates_are_restricted_to_the_selected_substance_and_protected_while_used(client):
    first = client.post("/api/substances", json={
        "substance_name": "First substance",
        "international_registration_dates": ["2002-01-01", "2003-01-01"],
    }).json()
    second = client.post("/api/substances", json={"substance_name": "Second substance"}).json()
    selection = first["international_registration_dates"][0]
    data = {"product_name": "Medicine", "international_registration_date_id": selection["id"]}
    invalid = client.post("/api/products", json={**data, "active_substance_id": second["id"]})
    assert invalid.status_code == 404
    assert not any(row["product_name"] == "Medicine" for row in client.get("/api/products").json())
    product = client.post("/api/products", json={**data, "active_substance_id": first["id"]}).json()
    assert product["international_registration_date_id"] == selection["id"]

    substance_url = f'/api/substances/{first["id"]}'
    edit = {"substance_name": first["substance_name"]}
    blocked = client.put(substance_url, params={"expected_version": first["version"]}, json={
        **edit, "international_registration_dates": [],
    })
    assert blocked.status_code == 409
    updated = client.put(substance_url, params={"expected_version": first["version"]}, json={
        **edit, "international_registration_dates": [selection["registration_date"]],
    }).json()
    assert updated["international_registration_dates"] == [selection]

    mismatched_plan = client.post("/api/psur", json={
        "active_substance_id": second["id"], "product_id": product["id"],
        "reporting_period_start": "2025-01-01", "reporting_period_end": "2025-12-31",
        "data_lock_point": "2025-12-31",
    })
    assert mismatched_plan.status_code == 201
    assert mismatched_plan.json()["international_registration_date"] is None

    response = client.post(
        f'/products/{product["id"]}/edit',
        data={
            "product_name": product["product_name"], "expected_version": product["version"],
            "active_substance_id": second["id"],
        },
        follow_redirects=False,
    )
    assert "message=" in response.headers["location"]
    current = next(row for row in client.get("/api/products").json() if row["id"] == product["id"])
    assert current["international_registration_date_id"] is None


def test_onboarding_saves_the_date_for_a_new_product(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import PartnerOnboardingWizard
    from form_helpers import post_current

    with SessionLocal() as db:
        partner = crud.create_partner(db, schemas.PartnerCreate(
            partner_code="MDR-WIZARD", partner_name="Synthetic partner", partner_type="fn",
        ))
        wizard = PartnerOnboardingWizard(partner_id=partner.id, current_step=4)
        db.add(wizard)
        db.commit()
        url = f"/partner-onboarding/{wizard.id}/step/4"

    substance = client.post("/api/substances", json={
        "substance_name": "Onboarding substance",
        "international_registration_dates": ["1998-07-03"],
    }).json()
    choice = substance["international_registration_dates"][0]
    assert choice["id"] in client.get(url).text
    response = post_current(client, url, data={
        "product_mode": "new",
        "product_name": "Onboarding medication with MDR",
        "active_substance_id": substance["id"],
        "international_registration_date_id": choice["id"],
        "submit_action": "save_continue",
    }, follow_redirects=False)
    assert response.status_code == 303
    product = next(
        row for row in client.get("/api/products").json()
        if row["product_name"] == "Onboarding medication with MDR"
    )
    assert product["international_registration_date_id"] == choice["id"]


def test_workspace_plan_prefills_and_preserves_the_saved_registration_date(client):
    from datetime import date

    from app.database import SessionLocal
    from app.models import Product, PSURReport, SubstanceRegistrationDate
    from tests.test_psur_plan_workspace import catalog, create_plan

    holder, _, substance_id, scope = catalog()
    original = date(2001, 2, 3)
    updated = date(2004, 5, 6)
    with SessionLocal() as db:
        product = db.query(Product).filter_by(mah_partner_id=holder).one()
        product.registration_date_choice = SubstanceRegistrationDate(
            substance_id=substance_id, registration_date=original,
        )
        db.commit()

    response = create_plan(client, holder, substance_id, scope, 2025, "together")
    assert "message=" in response.headers["location"]
    with SessionLocal() as db:
        report = db.query(PSURReport).one()
        plan_id = report.plan_id
        assert report.international_birth_date == original
        product = db.query(Product).filter_by(mah_partner_id=holder).one()
        product.registration_date_choice = SubstanceRegistrationDate(
            substance_id=substance_id, registration_date=updated,
        )
        db.commit()

    assert client.get(f"/api/psur/{plan_id}").json()["international_registration_date"] == original.isoformat()
