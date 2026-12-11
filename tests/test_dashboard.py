from datetime import datetime, timedelta
from html import escape
from urllib.parse import parse_qs, quote, urlsplit

from lxml import html

from tests.test_access_control_matrix import set_permissions
from tests.test_concurrent_forms import Forms


def test_dashboard_shows_dated_tasks_and_separate_quick_actions(client):
    from app.case_numbering import business_timezone
    from app.database import SessionLocal
    from app.models import Task

    today = datetime.now(business_timezone()).date()
    with SessionLocal() as db:
        db.add_all([
            Task(title="Current task", due_date=today, status="new"),
            Task(title="Overdue task", due_date=today - timedelta(days=14), status="Open"),
            Task(title="Completed task", due_date=today - timedelta(days=14), status="Completed"),
            Task(title="Task without deadline", status="new"),
            Task(title="Deleted task", due_date=today, is_deleted=True),
        ])
        db.commit()

    response = client.get("/dashboard?plan_filter=week")
    assert response.status_code == 200
    html = response.text
    assert "Current task" in html and "Overdue task" in html
    for text in (
        "Completed task", "Task without deadline", "Deleted task",
        "Проверить просроченный ответ партнёра", "data-page-guide-open",
        "Сначала —", "Требует внимания", "Внепланово", ">Объект</th>",
        "Новые сообщения по безопасности", "new-safety-messages",
    ):
        assert text not in html
    assert html.index("Быстрые действия") < html.index('id="pv-plan-title"')
    assert html.index('id="pv-plan-title"') < html.index("Пропуски и ошибки в базе данных")
    for url, label in (
        ("/partner-onboarding/new", "Новый партнёр"),
        ("/products/new", "Новый ЛП"),
        ("/products/registrations/new", "Новое РУ"),
        ("/safety-reports/new", "Новое сообщение"),
        ("/tasks/audit-inspection/new?plan_filter=week", "Новый аудит или инспекция"),
    ):
        assert f'href="{url}">{label}</a>' in html
        assert client.get(url.split("#")[0]).status_code == 200
    assert 'href="/contracts/new" target="_blank" rel="noopener">Новый договор или ДС</a>' in html
    assert client.get("/contracts/new").status_code == 200
    assert "disabled>Пропуски и ошибки в базе данных</button>" in html
    overdue = client.get("/?plan_filter=overdue").text
    assert "Overdue task" in overdue and "Current task" not in overdue


def test_create_and_edit_plan_task_from_dashboard(client):
    from app.case_numbering import business_timezone
    from app.database import SessionLocal
    from app.models import AuditTrail, Task

    today = datetime.now(business_timezone()).date().isoformat()
    page = client.get("/?plan_filter=today")
    assert '/tasks/new?plan_filter=today' in page.text
    new_url = "/tasks/new"
    create_form = Forms(client.get(new_url + "?plan_filter=today").text).forms[new_url]
    create_form.update(title="Plan task", responsible_person="PV specialist")
    invalid = client.post(new_url, data=create_form, follow_redirects=False)
    assert "validation" in parse_qs(urlsplit(invalid.headers["location"]).query)
    create_form["due_date"] = today
    assert client.post(new_url, data={**create_form, "csrf": ""}).status_code == 403

    created = client.post(new_url, data=create_form)
    assert created.url.path == "/" and created.url.params["plan_filter"] == "today"
    assert "Plan task" in created.text and "PV specialist" in created.text
    with SessionLocal() as db:
        task = db.query(Task).filter_by(title="Plan task").one()
        task_id = task.id

    edit_url = f"/tasks/{task_id}/edit"
    assert f'{edit_url}?plan_filter=today' in created.text
    form = Forms(client.get(edit_url + "?plan_filter=today").text).forms[edit_url]
    form.update(title="Reviewed plan task", status_value="completed", priority="high")
    saved = client.post(edit_url, data=form)
    assert saved.url.path == "/" and saved.url.params["plan_filter"] == "today"
    assert "Reviewed plan task" in saved.text
    assert client.post(edit_url, data=form).status_code == 409
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert task.title == "Reviewed plan task" and task.completed_at is not None
        assert task.version > int(form["expected_version"])
        audit = db.query(AuditTrail).filter_by(entity_id=task_id, action="edit")
        assert {event.field_name for event in audit} == {"title", "status", "priority"}

    set_permissions(["view"])
    readonly = client.get("/")
    assert "/tasks/new?" not in readonly.text and edit_url not in readonly.text
    assert client.get(new_url).status_code == 403
    assert client.post(new_url, data=create_form).status_code == 403
    assert client.get(edit_url).status_code == 403
    assert client.post(edit_url, data=form).status_code == 403


def test_topbar_task_creation_returns_to_the_current_section(client):
    from app.case_numbering import business_timezone
    from app.database import SessionLocal
    from app.models import Task

    set_permissions(["view", "comment"])
    section = "/products?search=First&search=Target+product"
    new_url = "/tasks/new"
    origin = section + "&lang=ru"
    source = origin + "&validation=Previous+warning"
    page = client.get(source)
    link = new_url + "?return_to=" + quote(source)
    assert f'href="{link}" title="Поставить задачу"' in page.text
    assert page.text.index(link) < page.text.index('language-switch')

    form_page = client.get(link)
    assert f'href="{escape(origin)}">Отмена</a>' in form_page.text
    form = Forms(form_page.text).forms[new_url]
    assert form["return_to"] == origin

    form["title"] = "Task created from products"
    invalid = client.post(new_url, data=form)
    assert invalid.url.params["return_to"] == origin
    assert "Укажите срок задачи." in invalid.text
    assert f'href="{escape(origin)}">Отмена</a>' in invalid.text

    form["due_date"] = datetime.now(business_timezone()).date().isoformat()
    saved = client.post(new_url, data=form)
    assert saved.url.path == "/products"
    assert saved.url.params.get_list("search") == ["First", "Target product"]
    assert "Задача сохранена." in saved.text
    with SessionLocal() as db:
        assert db.query(Task).filter_by(title=form["title"]).count() == 1

    contracts = client.get("/contracts?lang=en")
    assert f'href="{new_url}?return_to=/contracts%3Flang%3Den" title="Add task"' in contracts.text
    set_permissions(["view"])
    assert f'href="{new_url}?return_to=' not in client.get(section).text


def test_task_form_ignores_external_return_url(client):
    new_url = "/tasks/new"
    page = client.get(new_url, params={"return_to": "//example.com/"})
    form = Forms(page.text).forms[new_url]
    assert "return_to" not in form
    assert 'href="/?plan_filter=week">Отмена</a>' in page.text

    response = client.post(
        new_url,
        data={**form, "title": "Test task", "due_date": "2026-12-01", "return_to": r"/\example.com/"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    location = urlsplit(response.headers["location"])
    assert location.path == "/" and not location.netloc and not location.scheme


def test_task_list_creates_a_task_from_the_topbar_modal(client):
    page = client.get("/tasks")
    assert 'data-bs-target="#task-create-modal"' in page.text
    assert 'id="task-create-modal"' in page.text
    assert 'class="table-responsive task-table-scroll"' in page.text
    form = Forms(page.text).forms["/tasks"]
    form["title"] = "Task without a deadline from the list"
    saved = client.post("/tasks", data=form)
    assert saved.url.path == "/tasks"
    assert form["title"] in saved.text

    set_permissions(["view"])
    readonly = client.get("/tasks")
    assert form["title"] in readonly.text
    assert 'task-create-modal' not in readonly.text


def test_task_link_is_suggested_and_can_be_replaced_or_removed(client):
    from app.database import SessionLocal
    from app.models import Partner, Task

    with SessionLocal() as db:
        first = Partner(partner_code="TASK-FIRST", partner_name="First task partner")
        second = Partner(partner_code="TASK-SECOND", partner_name="Second task partner")
        db.add_all([first, second])
        db.commit()
        first_id, second_id, second_version = first.id, second.id, second.version

    origin = f"/partners/{first_id}"
    page = client.get("/tasks/new", params={"return_to": origin})
    assert 'data-task-link-suggested' in page.text
    assert f'value="{first_id}" data-type="Partner" data-version="1" selected' in page.text
    form = Forms(page.text).forms["/tasks/new"]
    form.update(title="Linked test task", due_date="2027-01-01", related_entity_id=first_id)
    assert client.post("/tasks/new", data=form, follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        task = db.query(Task).filter_by(title=form["title"]).one()
        assert (task.related_entity_type, task.related_entity_id) == ("Partner", first_id)
        task_id = task.id

    edit_url = f"/tasks/{task_id}/edit"
    edit = Forms(client.get(edit_url).text).forms[edit_url]
    edit.update(status_value="new", priority="normal", related_entity_id=second_id,
                expected_related_version=str(second_version))
    stale = client.post(edit_url, data={**edit, "expected_related_version": second_version + 1})
    assert stale.status_code == 409
    assert client.post(edit_url, data=edit, follow_redirects=False).status_code == 303
    listed = client.get("/tasks", params={"search": "Second task partner"})
    assert f'href="/partners/{second_id}">Second task partner' in listed.text

    removal = Forms(client.get(edit_url).text).forms[edit_url]
    removal.update(status_value="new", priority="normal", related_entity_type="", related_entity_id="", expected_related_version="")
    assert client.post(edit_url, data=removal, follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        assert (task.related_entity_type, task.related_entity_id) == (None, None)


def test_inspection_period_can_be_saved_in_plan_and_replaced_with_exact_date(client):
    from app.case_numbering import business_timezone
    from app.database import SessionLocal
    from app.models import AuditTrail, Task

    today = datetime.now(business_timezone()).date()
    url = "/tasks/audit-inspection/new"
    data = Forms(client.get(url).text).forms[url]
    data.update(
        event_type="inspection", inspection_target="Synthetic site",
        responsible_person="Plan owner", audit_organizer="Wrong branch",
        due_precision="quarter", due_quarter="2", due_year=str(today.year + 1),
    )
    invalid = client.post(url, data=data)
    assert invalid.status_code == 422 and "Укажите организатора" in invalid.text
    assert "Synthetic site" in invalid.text
    data["inspection_authority"] = "Synthetic authority"
    assert client.post(url, data={**data, "csrf": ""}).status_code == 403
    saved = client.post(url, data=data)
    assert saved.url.path == "/" and saved.url.params["plan_filter"] == "quarter"
    assert f"2 квартал {today.year + 1}" in saved.text and "Ориентировочно" in saved.text
    assert "Инспекция — Synthetic site" in saved.text and "Аудиты и инспекции" in saved.text
    assert "Synthetic site" not in client.get("/?plan_filter=week").text
    event_id = saved.url.params["saved_event"]
    with SessionLocal() as db:
        event = db.get(Task, event_id)
        assert event.due_date.isoformat() == f"{today.year + 1}-06-30"
        assert event.plan_event_type == "inspection" and event.due_precision == "quarter"
        assert event.description == "Орган инспекции: Synthetic authority"
        assert db.query(AuditTrail).filter_by(entity_id=event_id, action="create").count() == 1

    edit_url = f"/tasks/{event_id}/edit"
    edit_page = client.get(edit_url + "?plan_filter=today")
    assert 'value="quarter" selected' in edit_page.text
    edit = Forms(edit_page.text).forms[edit_url]
    edit.update(due_precision="date", due_date=today.isoformat(), status_value="new", priority="normal")
    saved = client.post(edit_url, data=edit)
    assert saved.url.params["plan_filter"] == "today"
    assert f'datetime="{today.isoformat()}"' in saved.text
    assert "Инспекция — Synthetic site" in saved.text and "Ориентировочно" not in saved.text
    with SessionLocal() as db:
        assert db.get(Task, event_id).due_precision is None


def test_audit_uses_the_audit_branch_and_leap_month_end(client):
    from app.database import SessionLocal
    from app.models import Task

    url = "/tasks/audit-inspection/new"
    data = Forms(client.get(url).text).forms[url]
    data.update(
        event_type="audit", audit_organizer="Synthetic team", audit_target="Synthetic partner",
        responsible_person="Plan owner", due_precision="month", due_month="2028-02",
    )
    saved = client.post(url, data=data)
    assert saved.url.params["plan_filter"] == "month"
    assert "Аудит — Synthetic partner" in saved.text and "Февраль 2028" in saved.text
    with SessionLocal() as db:
        event = db.get(Task, saved.url.params["saved_event"])
        assert event.description == "Кто проводит аудит: Synthetic team"
        assert event.due_date.isoformat() == "2028-02-29"


def test_new_registration_opens_existing_or_new_product(client):
    from app import crud, schemas
    from app.database import SessionLocal

    with SessionLocal() as db:
        product_id = crud.create_product(db, schemas.ProductCreate(product_name="Synthetic product", strength="20 mg")).id

    url = "/products/registrations/new"
    card_url = f"/products/{product_id}"
    form_url = f"{card_url}/registrations"
    selection = client.get(url)
    assert "Synthetic product" in selection.text and 'href="/products/new"' in selection.text
    assert html.fromstring(selection.text).xpath(
        f'//*[@data-nav-panel="products"]/a[@href="{url}" and contains(@class, "active")]'
    )
    assert form_url not in Forms(selection.text).forms
    assert "ЛП не найден" in client.get(url, params={"product_id": "missing"}).text
    selected = client.get(url, params={"product_id": product_id})
    selected_url = f"{url}?product_id={product_id}"
    assert selected.status_code == 200 and selected.url.path == url
    page = html.fromstring(selected.text)
    assert page.xpath('//main//h1[text()="Новое РУ"]')
    assert page.xpath(f'//main//a[@href="{card_url}#product-group-ru"]')
    assert not page.xpath('//nav[@class="product-card-navigation"]')
    for location in (card_url, f"{card_url}?edit=1", f"/registration-certificates?product_id={product_id}"):
        document = client.get(location).text
        assert f'href="{selected_url}"' in document
        assert form_url not in Forms(document).forms
    for flags in ("add_registration=1", "edit=1&add_registration=1"):
        legacy = client.get(f"{card_url}?{flags}", follow_redirects=False)
        assert legacy.headers["location"] == selected_url
    form = Forms(selected.text).forms[form_url]
    assert form["strength"] == "20 mg"
    entered = {**form, "registration_number": "RU-SYNTHETIC", "holder": "Example holder"}
    invalid = client.post(form_url, data={**entered, "registration_date": "bad"})
    assert invalid.status_code == 422
    assert html.fromstring(invalid.text).xpath('//main//div[@role="alert"]')
    assert Forms(invalid.text).forms[form_url]["holder"] == "Example holder"
    saved = client.post(form_url, data=entered)
    assert saved.url.path == card_url
    assert "RU-SYNTHETIC" in html.fromstring(saved.text).xpath(f'//*[@id="{saved.url.fragment}"]')[0].text_content()
    assert form_url not in Forms(saved.text).forms
    retry = Forms(client.get(selected_url).text).forms[form_url]
    duplicate = client.post(form_url, data={**retry, "registration_number": "RU-SYNTHETIC"})
    assert duplicate.status_code == 422
    assert "У этого препарата уже есть РУ с таким номером." in duplicate.text

    assert client.get("/products?registration_next=1").url.path == "/products/new"
    assert client.get("/checklists/new-product").url.path == "/products/new"

    set_permissions(["view"])
    assert "/products/registrations/new" not in client.get("/").text
    assert client.get(url).status_code == 403
    assert client.post(form_url, data=entered).status_code == 403
    assert form_url not in Forms(client.get(f"{card_url}?add_registration=1").text).forms
    assert client.get("/tasks/audit-inspection/new").status_code == 403
