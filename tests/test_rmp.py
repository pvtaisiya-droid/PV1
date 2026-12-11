import re
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import select


@pytest.fixture
def catalog(client):
    from app.database import SessionLocal
    from app.models import Partner, Product, User

    with SessionLocal() as db:
        holder = Partner(partner_code="TEST-RMP", partner_name="Synthetic RMP holder")
        other = Partner(partner_code="OTHER-RMP", partner_name="Other synthetic holder")
        db.add_all([holder, other])
        db.flush()
        product = Product(product_code="TEST-RMP", product_name="Synthetic tablets", mah_partner_id=holder.id)
        outside = Product(product_code="OTHER-RMP", product_name="Other tablets", mah_partner_id=other.id)
        db.add_all([product, outside])
        db.commit()
        owner = db.scalar(select(User).where(User.login == "test-admin"))
        return holder.id, product.id, outside.id, owner.id


def hidden(page, name):
    match = re.search(fr'name="{name}" value="([^"]+)"', page)
    assert match, name
    return match[1]


def form_fields(catalog, number="1.0"):
    holder, product, _, owner = catalog
    return {"holder": holder, "products": product, "owner": owner, "inn": "Synthetic INN",
            "number": number, "markets": ["RU", "BY"], "reason": "Synthetic basis"}


def create(client, catalog, **overrides):
    url = f"/rmp/new?holder={catalog[0]}"
    page = client.get(url)
    assert page.status_code == 200
    assert "Synthetic tablets" in page.text
    assert "Other tablets" not in page.text
    return client.post("/rmp/new", data={"csrf": hidden(page.text, "csrf"), **form_fields(catalog), **overrides},
                       follow_redirects=False)


def created(client, catalog):
    response = create(client, catalog)
    assert response.status_code == 303, response.text
    url = urlsplit(response.headers["location"])
    return url.path, parse_qs(url.query)["version"][0]


def submit(client, path, version, action, data=None, files=None, expected_status=303):
    from app.routers.rmp import ACTION_TABS

    tab, prep = ACTION_TABS.get(action, ("plan", ""))
    if action == "version":
        tab = "new_version"
    page = client.get(path, params={"version": version, "tab": tab, "prep": prep})
    assert page.status_code == 200
    fields = {"csrf": hidden(page.text, "csrf"), "expected_version": hidden(page.text, "expected_version"),
              "version_id": version, **(data or {})}
    response = client.post(f"{path}/{action}", data=fields, files=files, follow_redirects=False)
    assert response.status_code == expected_status, response.text
    return response


def card_data(path):
    from app.database import SessionLocal
    from app.rmp_model import RMP

    with SessionLocal() as db:
        row = db.get(RMP, path.rsplit("/", 1)[-1])
        return row.details, row.version


def pack(client, path, version, owner, content):
    from app.rmp import PARTS

    submit(client, path, version, "parts", {f"part_{p}": "checked" for p in PARTS})
    submit(client, path, version, "files", files={"pur": ("plan.pdf", content), "summary": ("summary.pdf", b"summary")})
    submit(client, path, version, "review", {"reviewer": owner, "checks": ["0", "1", "2"]})
    submit(client, path, version, "approve")


def filing(client, path, version, country, reference, result="accepted", decision_date="2025-11-02"):
    submit(client, path, version, "filing",
           {"country": country, "date": "2025-11-01", "reference": reference, "channel": "portal"})
    details, _ = card_data(path)
    current = next(item for item in details["versions"] if item["id"] == version)
    item = current["filings"][-1]
    submit(client, path, version, "decision", {"item": item["id"], "date": decision_date,
                                             "reference": f"Decision {reference}", "result": result,
                                             "note": "Recorded decision"})


def test_rmp_country_acceptance_keeps_previous_market_and_activities(client, catalog):
    path, first = created(client, catalog)
    pack(client, path, first, catalog[3], b"first revision")
    filing(client, path, first, "RU", "R-1")
    filing(client, path, first, "BY", "B-1")
    submit(client, path, first, "activity", {"title": "Synthetic measure", "kind": "evaluation", "owner": catalog[3]})
    submit(client, path, first, "plan", {"reason": "New data", "source": "Review", "due": "2027-01-01",
                                        "owner": catalog[3]})
    details, _ = card_data(path)
    task = details["plans"][0]
    assert task["version_id"] is None and len(details["versions"]) == 1
    response = submit(client, path, first, "version", {**form_fields(catalog, "2.0"), "task": task["id"]})
    second = parse_qs(urlsplit(response.headers["location"]).query)["version"][0]
    pack(client, path, second, catalog[3], b"second revision")
    filing(client, path, second, "RU", "R-2", decision_date="2025-11-03")
    registry = client.get("/rmp").text
    assert "Частично принята" in registry
    assert re.search(fr"РФ · <a[^>]+{second}[^>]*>2.0</a>", registry)
    assert re.search(fr"РБ · <a[^>]+{first}[^>]*>1.0</a>", registry)
    assert "Synthetic measure" in client.get(f"{path}?version={second}&tab=activities").text
    assert "New data" in client.get("/rmp?section=plan").text
    details, _ = card_data(path)
    assert details["plans"][0]["version_id"] == second and not details["plans"][0]["done"]
    submit(client, path, first, "complete", {"item": details["activities"][0]["id"],
                                           "date": "2025-11-04", "note": "Confirmed"})
    assert "Выполнено" in client.get("/rmp?section=activities").text


def test_rmp_validation_rollback_and_archived_files(client, catalog, tmp_path):
    assert create(client, catalog, products=catalog[2]).status_code == 422
    path, version = created(client, catalog)
    submit(client, path, version, "review", {"reviewer": catalog[3], "checks": ["0", "1", "2"]}, expected_status=422)
    submit(client, path, version, "files", files={"pur": ("plan.pdf", b"must roll back"),
                                                 "summary": ("invalid.exe", b"invalid")}, expected_status=422)
    assert not any(file.is_file() for file in (tmp_path / "uploads").rglob("*"))
    assert not card_data(path)[0]["versions"][0]["files"]
    pack(client, path, version, catalog[3], b"archived bytes")
    details, revision_token = card_data(path)
    before = details["versions"][0]
    pinned = before["packs"][0]["files"]["pur"]["id"]
    submit(client, path, version, "revise", {"note": "Update package"})
    submit(client, path, version, "files", files={"pur": ("plan.pdf", b"new bytes")})
    assert client.get(f"{path}/files/{pinned}").content == b"archived bytes"
    assert pinned in client.get(f"{path}?tab=pack").text
    after = card_data(path)[0]["versions"][0]
    assert after["revision"] == 2 and after["number"] == before["number"] and after["phase"] == "draft"
    assert client.get(f"{path}?tab=history").status_code == 200
    submit(client, path, version, "files", {"expected_version": revision_token}, expected_status=409)
    assert client.post(f"{path}/parts", data={"expected_version": 1, "version_id": version}).status_code == 403
