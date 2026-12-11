import json

from tests.test_e2b_import import Forms


def test_meddra_search_and_save_in_reaction_forms(client, tmp_path):
    from app.config import get_settings
    from app.database import SessionLocal
    from app.models import AuditTrail, Case, Reaction

    catalog = get_settings().storage_root / "meddra"
    assert catalog.is_relative_to(tmp_path)
    catalog.mkdir(parents=True)
    (catalog / "meddra_release.asc").write_text("29.0$Russian$$$$\n", encoding="utf-8")
    (catalog / "soc.asc").write_text("99990001$Тестовая группа$Test$$$$$$$$\n", encoding="utf-8")
    (catalog / "pt.asc").write_text("99991000$Тестовый PT$$99990001$$$$$$$$\n", encoding="utf-8")
    (catalog / "llt.asc").write_text(
        "99991001$Тестовый отёк$99991000$$$$$$$Y$$\n"
        "99991002$Устаревший отёк$99991000$$$$$$$N$$\n"
        "99991003$Второй тестовый LLT$99991000$$$$$$$Y$$\n",
        encoding="utf-8",
    )

    with SessionLocal() as db:
        case = Case(case_number="SYNTH-MEDDRA")
        imported = Reaction(case=case, reported_term="Реакция в XML", verbatim_term="Со слов репортёра",
                            meddra_llt_code="99991002", meddra_version="28.1",
                            source_facts_json=json.dumps({"profile": "synthetic-xml"}))
        db.add(case)
        db.commit()
        case_url = f"/cases/{case.id}"
        add_url = f"{case_url}/reactions"
        edit_url = f"{add_url}/{imported.id}/edit"
        imported_id = imported.id

    page = client.get(case_url)
    assert page.status_code == 200
    assert 'data-meddra-picker' in page.text
    add_form = Forms(page.text).forms[add_url]
    edit_form = Forms(client.get(edit_url).text).forms[edit_url]
    csrf = edit_form["csrf"]
    search_url = "/api/meddra/search"
    assert client.post(search_url, data={"q": "ОТЕК"}).status_code == 403
    result = client.post(search_url, data={"q": "ОТЕК", "csrf": csrf})
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    coding = {
        "meddra_llt_code": "99991001",
        "meddra_llt_name": "Тестовый отёк",
        "meddra_pt_code": "99991000",
        "meddra_pt_name": "Тестовый PT",
        "meddra_soc_code": "99990001",
        "meddra_soc_name": "Тестовая группа",
        "meddra_version": "29.0",
    }
    assert result.json() == {"version": "29.0", "results": [coding], "more": False}
    assert client.post(search_url, data={"q": "99991000", "csrf": csrf}).json()["results"][0] == coding
    assert client.post(search_url, data={"q": "99991002", "csrf": csrf}).json()["results"] == []

    add_form.update(reported_term="Новая реакция", verbatim_term="Исходный текст")
    for selection in ["malformed", "28.1:99991001", "29.0:99991002"]:
        response = client.post(add_url, data={**add_form, "meddra_selection": selection}, follow_redirects=False)
        assert "validation=" in response.headers["location"]

    response = client.post(add_url, data={
        **add_form, "meddra_selection": "29.0:99991001", "meddra_pt_name": "Подменённое название",
    }, follow_redirects=False)
    assert "message=" in response.headers["location"]
    with SessionLocal() as db:
        added = db.query(Reaction).filter_by(reported_term="Новая реакция").one()
        assert added.verbatim_term == "Исходный текст"
        assert {field: getattr(added, field) for field in coding} == coding
        assert added.reaction_provenance["dictionary_validation"] == "verified"

    edit_form = Forms(client.get(edit_url).text).forms[edit_url]
    edit_form.update(meddra_selection="29.0:99991001", change_reason="Ручной выбор из справочника")
    response = client.post(edit_url, data=edit_form, follow_redirects=False)
    assert "message=" in response.headers["location"]
    with SessionLocal() as db:
        reaction = db.get(Reaction, imported_id)
        assert reaction.verbatim_term == "Со слов репортёра"
        assert json.loads(reaction.source_facts_json) == {"profile": "synthetic-xml"}
        assert {field: getattr(reaction, field) for field in coding} == coding
        audit = db.query(AuditTrail).filter_by(entity_type="Reaction", entity_id=imported_id, action="update").one()
        assert audit.change_reason == "Ручной выбор из справочника"
    assert "Выбрано из справочника" in client.get(case_url + "?tab=reactions").text

    edit_form = Forms(client.get(edit_url).text).forms[edit_url]
    edit_form.update(outcome="Выздоровление", change_reason="Уточнение исхода реакции")
    response = client.post(edit_url, data=edit_form, follow_redirects=False)
    assert "message=" in response.headers["location"]
    with SessionLocal() as db:
        reaction = db.get(Reaction, imported_id)
        assert reaction.reaction_provenance["dictionary_validation"] == "verified"
        assert reaction.outcome == "Выздоровление"

    api_edit = f"/api{add_url}/{imported_id}"
    versions = Forms(client.get(edit_url).text).forms[edit_url]
    response = client.patch(
        api_edit,
        params={field: versions[field] for field in ("expected_version", "expected_reaction_version")},
        json={"meddra_llt_code": "99991003", "change_reason": "Ручное уточнение кода LLT"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["reaction_provenance"]["dictionary_validation"] == "not_performed"
    assert response.json()["meddra_soc_code"] is None
