from datetime import date

from lxml import html

from tests.test_access_control_matrix import set_permissions
from tests.test_psur_plan_workspace import catalog


REGISTER = "/registration-certificates"


def test_registration_register_navigation_and_filters(client):
    from app.database import SessionLocal
    from app.models import ProductRegistrationCertificate

    partner_id, another_partner_id, _, (first, second) = catalog()
    with SessionLocal() as db:
        registration = db.get(ProductRegistrationCertificate, first)
        registration.holder = "Тестовый владелец РУ"
        registration.country_code = "RU"
        registration.registration_date = date(2025, 7, 15)
        product_id = registration.product_id
        db.get(ProductRegistrationCertificate, second).status = "inactive"
        db.commit()

    documents = html.fromstring(client.get("/documents").text)
    assert documents.xpath('//main//a/@href') == ["/safety-reference", REGISTER]
    assert documents.xpath('//main//a/span/text()') == ["ОХЛП, ЛВ, ИМП (SmPC, PIL, PI), CCDS/CCSI", "РУ"]
    assert not documents.xpath('//main//*[self::form or self::table or self::button]')
    assert not documents.xpath('//*[@data-page-guide-open]')
    assert not documents.xpath('//*[@data-nav-panel="products"]//a[@href="/safety-reference"]')

    page = client.get(REGISTER, params={"search": "RU-1", "product_id": product_id, "partner_id": partner_id})
    tree = html.fromstring(page.text)
    assert tree.xpath('//*[@data-current-group="document_registry"]')
    row = tree.get_element_by_id(f"registration-{first}")
    assert "open" not in row.attrib
    assert "15.07.2025" in row.text_content()
    assert "Тестовый владелец РУ" in row.text_content()
    edit_url = row.xpath('.//a[normalize-space(.)="Редактировать РУ"]/@href')[0]
    edit_page = html.fromstring(client.get(edit_url).text)
    assert "show" in edit_page.get_element_by_id(f"registration-edit-{first}").classes
    assert "show" not in edit_page.get_element_by_id(f"registration-edit-{second}").classes
    assert not tree.xpath(f'//*[@id="registration-{second}"]')
    assert f'registration-{second}' in client.get(REGISTER, params={"status_filter": "inactive"}).text
    assert f'registration-{first}' not in client.get(REGISTER, params={"partner_id": another_partner_id}).text

    english_documents = html.fromstring(client.get("/documents?lang=en").text)
    assert english_documents.xpath('//main//a/@href') == ["/safety-reference", REGISTER]
    assert english_documents.xpath('//main//a/span/text()') == ["SmPC, PIL, PI, CCDS/CCSI", "Registration Certificates"]


def test_upload_keeps_file_linked_to_the_selected_certificate(client):
    from app.database import SessionLocal
    from app.models import Attachment, ProductRegistrationCertificate

    _, _, _, (first, second) = catalog()
    page = client.get(REGISTER, params={"search": "RU-1"})
    row = html.fromstring(page.text).get_element_by_id(f"registration-{first}")
    fields = {field.name: field.value for field in row.xpath('.//form/input[@type="hidden"]')}
    files = {"document_file": ("certificate.pdf", b"%PDF-1.4 synthetic certificate", "application/pdf")}

    assert client.post("/documents", data={**fields, "csrf": ""}, files=files).status_code == 403
    response = client.post("/documents", data=fields, files=files)
    assert response.status_code == 200
    assert response.url.params["search"] == "RU-1"
    tree = html.fromstring(response.text)
    assert tree.xpath(f'//details[@id="registration-{first}" and @open]')
    assert client.post("/documents", data=fields, files=files).status_code == 409

    with SessionLocal() as db:
        document = db.query(Attachment).filter_by(registration_certificate_id=first).one()
        assert document.product_id == db.get(ProductRegistrationCertificate, first).product_id
        assert len(document.versions) == 1
        download = f"/documents/{document.id}/download"
    assert tree.xpath(f'//*[@id="registration-{first}"]//a[@href="{download}"]')
    assert client.get(download).content == files["document_file"][1]
    assert "certificate.pdf" in client.get("/documents", params={"registration_id": first}).text
    assert "certificate.pdf" not in client.get("/documents", params={"registration_id": second}).text

    set_permissions(["view"])
    assert f'"{download}"' in client.get(REGISTER).text
    assert "Загрузить файл РУ" not in client.get(REGISTER).text
    assert client.post("/documents", data=fields, files=files).status_code == 403
