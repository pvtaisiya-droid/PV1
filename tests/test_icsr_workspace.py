import re
from datetime import date


def create_cases():
    from app.database import SessionLocal
    from app.models import Case, CaseProduct, FollowUp, Partner, Patient, Reaction, SafetyReport

    with SessionLocal() as db:
        lallemand = Partner(partner_code="Л201022", partner_name="Лаллеманд")
        other = Partner(partner_code="SYNTH-OTHER", partner_name="Другой партнёр")
        db.add_all((lallemand, other))
        db.flush()
        report = SafetyReport(safety_report_number="SYNTH-INTAKE", partner_id=lallemand.id,
                              minimum_criteria_patient=True, minimum_criteria_event=True)
        db.add(report)
        db.flush()
        first = Case(case_number="SYNTH-L", partner_id=lallemand.id, safety_report_id=report.id,
                     initial_received_date=date(2026, 12, 4), narrative="Исходный текст случая",
                     workflow_status="data_entry")
        second = Case(case_number="SYNTH-O", partner_id=other.id, numbering_partner_id=lallemand.id)
        db.add_all((first, second))
        db.flush()
        db.add_all((
            Patient(case_id=first.id, patient_initials="А.Б.", medical_history_text="Условный анамнез"),
            CaseProduct(case_id=first.id, reported_product_name="Препарат А", drug_role="suspect", dose_value="5"),
            CaseProduct(case_id=first.id, reported_product_name="Препарат Б", drug_role="suspect", dose_value="10"),
            Reaction(case_id=first.id, reported_term="Условная реакция"),
            FollowUp(case_id=second.id, follow_up_number=1, message_direction="partner_to_our_company"),
        ))
        db.commit()
        return first.id, second.id


def form_data(client, case_id):
    page = client.get(f"/cases/{case_id}")
    assert page.status_code == 200
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    version = client.get(f"/api/cases/{case_id}").json()["version"]
    return {"csrf": token, "expected_version": version}


def test_icrs_workspace_templates_scoped_to_case_and_forms_are_snapshots(client):
    from app.case_workspace_models import IcsrFormDraft
    from app.database import SessionLocal
    from app.models import Case, FollowUp

    first, second = create_cases()
    lallemand = f"/cases/{first}/forms"
    other = f"/cases/{second}/forms"
    page = client.get(f"/cases/{first}?tab=documents")
    assert "Оценка валидности при регистрации · 2/4" in page.text
    assert "REC-MAI-15-R1" in page.text and "Создать CIOMS" in page.text
    page = client.get(f"/cases/{second}?tab=documents")
    assert "Для этого партнёра шаблон не настроен." in page.text
    assert "REC-MAI-15-R1" not in page.text
    assert client.post(other, data={**form_data(client, second), "template_code": "REC-MAI-15-R1"}).status_code == 404
    assert client.post(other, data={"template_code": "cioms-i", "expected_version": 1}).status_code == 403
    with SessionLocal() as db:
        foreign_message = db.query(FollowUp).filter_by(case_id=second).one().id
    assert client.post(lallemand, data={**form_data(client, first), "template_code": "cioms-i",
                                       "followup_id": foreign_message}).status_code == 422

    created = client.post(lallemand, data={**form_data(client, first), "template_code": "REC-MAI-15-R1"},
                          follow_redirects=False)
    assert created.status_code == 303
    path = created.headers["location"]
    draft_id = path.rsplit("/", 1)[-1]
    with SessionLocal() as db:
        draft = db.get(IcsrFormDraft, draft_id)
        version = draft.version
        assert draft.values["dose"] == "Препарат А: 5\nПрепарат Б: 10"
        assert draft.values["narrative"] == "Исходный текст случая"
    assert client.get(f"{other}/{draft_id}").status_code == 404
    data = {**form_data(client, first), "expected_draft_version": version,
            "action": "prepare", "special_situation": "Уточнение формы"}
    prepared = client.post(path, data={**data, "section": 2}, follow_redirects=False)
    assert prepared.status_code == 303
    assert "section=2" in prepared.headers["location"]
    assert client.post(path, data=data, follow_redirects=False).status_code == 409
    with SessionLocal() as db:
        draft = db.get(IcsrFormDraft, draft_id)
        assert draft.status == "prepared"
        version = draft.version
        db.get(Case, first).narrative = "Обновлённый текст случая"
        db.commit()
    preview = client.get(path + "?preview=true")
    preview_article = re.search(r'data-icsr-preview-content[^>]*>(.*?)</article>', preview.text, re.S)[1]
    assert "Исходный текст случая" in preview_article and "Уточнение формы" in preview_article
    assert "Сведения случая изменились" in preview.text and "Обновлённый текст случая" not in preview_article
    assert client.post(path, data={**form_data(client, first), "expected_draft_version": version,
                                   "action": "refresh"}, follow_redirects=False).status_code == 303
    preview = client.get(path + "?preview=true")
    preview_article = re.search(r'data-icsr-preview-content[^>]*>(.*?)</article>', preview.text, re.S)[1]
    assert "Обновлённый текст случая" in preview_article and "Уточнение формы" in preview_article
    assert client.post(other, data={**form_data(client, second), "template_code": "cioms-i",
                                    "followup_id": foreign_message}, follow_redirects=False).status_code == 303


def test_received_reply_can_be_linked_to_two_requests_and_reviewed_separately(client):
    from app.case_workspace_models import CaseClarification
    from app.database import SessionLocal
    from app.models import Case, FollowUp

    case_id, _ = create_cases()
    path = f"/cases/{case_id}"
    for question in ("Уточнить исход", "Уточнить даты"):
        response = client.post(path + "/clarifications", data={
            **form_data(client, case_id), "question": question, "recipient": "Источник",
            "sent_on": "2026-12-05",
        }, follow_redirects=False)
        assert response.status_code == 303
    with SessionLocal() as db:
        ids = [row.id for row in db.query(CaseClarification).filter_by(case_id=case_id)]
    response = client.post(path + "/followups", data={
        **form_data(client, case_id), "description": "Получены сведения", "received_date": "2026-12-06",
        "message_direction": "partner_to_our_company", "clarification_ids": ids,
    }, follow_redirects=False)
    assert response.status_code == 303
    with SessionLocal() as db:
        message = db.query(FollowUp).filter_by(case_id=case_id).one()
        message_id, message_version = message.id, message.version
        entries = db.query(CaseClarification).filter_by(case_id=case_id).all()
        assert len(entries) == 2 and all(row.status == "waiting" and row.due_on is None for row in entries)
        assert all([link.followup_id for link in row.replies] == [message_id] for row in entries)
        assert message.processed_at is None
    response = client.post(path + f"/followups/{message_id}/review", data={
        **form_data(client, case_id), "expected_followup_version": message_version,
        "apply_outcome": "true", "outcome": "Разрешилось",
    }, follow_redirects=False)
    assert response.status_code == 303
    with SessionLocal() as db:
        assert db.get(Case, case_id).case_outcome == "Разрешилось"
        assert db.get(FollowUp, message_id).processed_at
        assert all(entry.status == "waiting" for entry in db.query(CaseClarification).filter_by(case_id=case_id))
