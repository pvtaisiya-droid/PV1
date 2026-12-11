from lxml import html


def test_partner_archive_opt_in_and_historical_selection(client):
    from app.database import SessionLocal
    from app.models import Partner

    with SessionLocal() as db:
        active = Partner(partner_code="PICK-ACTIVE", partner_name="Active test partner", reconciliation_frequency="monthly")
        archived = Partner(partner_code="PICK-ARCHIVE", partner_name="Archived test partner", partner_type="archive",
                           reconciliation_frequency="monthly")
        db.add_all([active, archived])
        db.commit()
        active_id, archived_id = active.id, archived.id

    def page(url, **params):
        response = client.get(url, params=params)
        assert response.status_code == 200
        return html.fromstring(response.content, parser=html.HTMLParser(encoding="utf-8"))

    for path, select_id in (
        ("/contracts", "contract-search-partner"),
        ("/contract-contacts", "contacts-filter-partner"),
        ("/partner-reconciliation", "reconciliation-partner"),
        ("/signals", "filter-partner_id"),
        ("/rmp/new", "rmp-new-holder"),
    ):
        for enabled in (False, True):
            root = page(path, include_archived=str(enabled).lower())
            picker = root.get_element_by_id(select_id)
            choices = {option.get("value"): option for option in picker.xpath("./option")}
            assert active_id in choices
            assert (archived_id in choices) == enabled
            if enabled:
                assert "data-dra-archived" in choices[archived_id].attrib
            else:
                assert picker.xpath("following-sibling::template/option[@value=$id]", id=archived_id)
            toggle, = root.xpath("//input[@aria-controls=$id and @data-dra-archive-toggle]", id=select_id)
            assert ("checked" in toggle.attrib) == enabled

    contacts = page("/contract-contacts", partner_id=archived_id)
    selected, = contacts.get_element_by_id("contacts-filter-partner").xpath("./option[@selected]")
    assert selected.get("value") == archived_id
    assert int(selected.get("data-version")) > 0
    assert contacts.xpath("//input[@aria-controls='contacts-filter-partner' and @checked]")

    objects = page("/documents", include_archived_related="true")
    related, = objects.get_element_by_id("documents-filter-object").xpath("./option[@value=$id]", id=archived_id)
    assert related.get("data-type") == "Partner" and int(related.get("data-version")) > 0
    assert not objects.get_element_by_id("documents-upload-object").xpath("./option[@value=$id]", id=archived_id)

    task = page("/tasks/new")
    assert not task.get_element_by_id("task-link-record").xpath("./option[@value=$id]", id=archived_id)
    assert task.xpath("//template[@data-task-link-archived]/option[@value=$id]", id=archived_id)
    historical = page("/tasks/new", return_to=f"/partners/{archived_id}")
    assert historical.get_element_by_id("task-link-record").xpath("./option[@selected and @value=$id]", id=archived_id)
    assert historical.xpath("//*[@data-task-link-archive]//input[@checked]")
