"""Real database/storage integration on the isolated client fixture only."""
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from test_message_intake import create, form_values


def request_card(client, **changes):
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    report_id, _ = create(client, routes=["medical"], medical_question="Where can I obtain the instructions?", **changes)
    with SessionLocal() as db:
        identifier = db.query(SafetyReportRoute).filter_by(safety_report_id=report_id, route_kind="medical").one().id
    return identifier, report_id


def state(identifier):
    from app.database import SessionLocal
    from app.medical_requests import state_for
    from app.models import SafetyReportRoute
    with SessionLocal() as db:
        return state_for(db.get(SafetyReportRoute, identifier))


def values(client, identifier):
    response = client.get(f"/medical-requests/{identifier}")
    assert response.status_code == 200, response.text[:1500]
    card = response.context["state"]
    fields = {key: card[key] for key in ("question", "draft", "references", "owner_id", "due_date", "person_source",
        "contact_id", "name", "email", "phone", "reviewer_id", "review_notes", "recipient", "channel", "destination", "sent_date", "send_note")}
    fields = {key: value or "" for key, value in fields.items()}
    fields.update(product_ids=card["product_ids"], expected_version=response.context["route"].version,
        expected_report_version=response.context["report"].version, form_phase=card["phase"],
        return_step={"draft":"preparation", "review":"review", "approved":"response", "closed":"response"}[card["phase"]],
        csrf=re.search(r'name="csrf" value="([^"]+)"', response.text).group(1))
    for group in ("question", "answer", "proof"):
        fields[group + "_files_present"] = "true"
        fields[group + "_attachment_ids"] = card["files"][group]
    return fields, response


def act(client, identifier, action, *, files=None, **changes):
    fields, _ = values(client, identifier)
    fields.update(changes)
    return client.post(f"/medical-requests/{identifier}/{action}", data=fields, files=files, follow_redirects=False)


def assert_ok(response):
    assert response.status_code == 303, response.text[:1800]


def approved(client, identifier):
    assert_ok(act(client, identifier, "submit", draft="Verified informational answer."))
    assert_ok(act(client, identifier, "approve"))


def today():
    return datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()


def test_opening_steps_does_not_write_and_uses_existing_dictionaries(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    with SessionLocal() as db:
        product = crud.create_product(db, schemas.ProductCreate(product_name="Registered test medicine"))
        product_id = product.id
    identifier, _ = request_card(client, product_ids=[product_id], sender_name="Original caller", sender_email="caller@example.com")
    with SessionLocal() as db:
        before = db.get(SafetyReportRoute, identifier).version
    for step in ("preparation", "review", "response"):
        response = client.get(f"/medical-requests/{identifier}?step={step}")
        assert response.status_code == 200
        assert "Медицинский запрос" in response.text
        assert "Registered test medicine" in response.text
        assert response.context["state"]["email"] == "caller@example.com"
        assert response.context["state"]["due_date"] == ""
    with SessionLocal() as db:
        route = db.get(SafetyReportRoute, identifier)
        assert route.version == before
        assert "medical_workflow" not in route.details
    assert "Medical request" in client.get(f"/medical-requests/{identifier}?lang=en").text


def test_full_workflow_snapshots_contacts_and_updates_journals(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import AuditTrail, ContractContact, SafetyReport, SafetyReportRoute, User
    identifier, report_id = request_card(client, sender_name="Source person", sender_email="source@example.com")
    with SessionLocal() as db:
        contact = crud.create_contract_contact(db, schemas.ContractContactCreate(display_name="Directory person", email="directory@example.com"))
        contact_id = contact.id
        actor_id = db.query(User).filter_by(login="test-admin").one().id
    assert_ok(act(client, identifier, "save", person_source="manual", contact_id=contact_id,
        name="Person for this request", email="reply@example.com", owner_id=actor_id,
        due_date=today(), draft="Prepared medical information answer."))
    with SessionLocal() as db:
        assert db.get(ContractContact, contact_id).email == "directory@example.com"
        assert db.get(SafetyReport, report_id).sender_email == "source@example.com"
    assert_ok(act(client, identifier, "submit"))
    assert state(identifier)["phase"] == "review"
    assert_ok(act(client, identifier, "approve"))
    assert state(identifier)["phase"] == "approved"
    assert state(identifier)["approved_by"] == actor_id
    assert state(identifier)["completed_at"] == ""
    assert_ok(act(client, identifier, "complete", recipient="Response recipient", destination="reply@example.com", sent_date=today()))
    card = state(identifier)
    assert card["phase"] == "closed"
    assert card["response"]["revision"] == 1
    assert card["versions"][0]["text"] == "Prepared medical information answer."
    assert card["versions"][0]["contact"]["email"] == "reply@example.com"
    assert [e["action"] for e in card["history"]] == ["save", "submit", "approve", "complete"]
    assert act(client, identifier, "save", draft="Tampered").status_code == 409
    listing = client.get("/medical-requests")
    assert f'/medical-requests/{identifier}' in listing.text
    assert "completed" not in listing.text or "Заверш" in listing.text
    journal = client.get("/message-journal?preset=medical")
    assert f'/medical-requests/{identifier}' in journal.text
    source_page = client.get(f"/safety-reports/{report_id}/intake?step=medical")
    assert 'data-medical-route-status' in source_page.text
    assert 'завершено' in source_page.text
    assert client.get("/message-journal/export.xlsx?route_kind=medical").status_code == 200
    with SessionLocal() as db:
        route = db.get(SafetyReportRoute, identifier)
        assert route.details["status"] == "completed"
        assert db.get(SafetyReport, report_id).triage_status == "new"
        assert db.query(AuditTrail).filter_by(entity_id=identifier, action="medical_complete").count() == 1


def test_revisions_and_file_bytes_are_frozen_without_prototype_limits(client):
    from app import crud
    from app.database import SessionLocal
    from app.models import Attachment, DocumentVersion
    identifier, _ = request_card(client)
    assert_ok(act(client, identifier, "submit", draft="Initial answer", files={"answer_files":("answer.txt",b"ORIGINAL ANSWER", "text/plain")}))
    original = state(identifier)["versions"][0]["files"]["answer"][0]
    for number in range(1, 5):
        assert state(identifier)["revision"] == number
        assert_ok(act(client, identifier, "return", review_notes="Revise the supporting explanation"))
        assert_ok(act(client, identifier, "submit", draft=f"Answer revision {number+1}"))
    assert len(state(identifier)["versions"]) == 5
    assert_ok(act(client, identifier, "approve"))
    assert_ok(act(client, identifier, "revise"))
    assert state(identifier)["phase"] == "draft"
    assert not state(identifier)["approved_at"]
    assert act(client, identifier, "complete", sent_date=today()).status_code == 409
    assert state(identifier)["versions"][-1]["approval"]["name"]
    download = client.get(f'/medical-requests/{identifier}/files/{original["version_id"]}')
    assert download.content == b"ORIGINAL ANSWER"
    with SessionLocal() as db:
        document = db.get(Attachment, original["id"])
        from hashlib import sha256
        replacement = Path(document.storage_path).parent / "new-answer-head.txt"
        replacement.write_bytes(b"NEW DOCUMENT HEAD")
        crud.create_new_document_version(db, document, file_name="new-head.txt", mime_type="text/plain",
            file_size_bytes=replacement.stat().st_size, storage_path=replacement.as_posix(),
            checksum_sha256=sha256(replacement.read_bytes()).hexdigest(), version_label="new-head",
            document_date=None, valid_until=None, status="active", is_signed=False, page_count=None,
            change_reason="New registry version", actor_id=None)
    assert client.get(f'/medical-requests/{identifier}/files/{original["version_id"]}').content == b"ORIGINAL ANSWER"
    with SessionLocal() as db:
        document = db.get(Attachment, original["id"])
        with pytest.raises(Exception) as blocked:
            crud.delete_attachment(db, document)
        assert getattr(blocked.value, "status_code", None) == 409
        db.rollback()
        version = db.get(DocumentVersion, original["version_id"])
        current_path = Path(version.storage_path)
        current_path.write_bytes(b"CHANGED OUTSIDE APPLICATION")
    assert client.get(f'/medical-requests/{identifier}/files/{original["version_id"]}').status_code == 409


def test_stale_window_and_source_changes_cannot_overwrite_saved_answer(client):
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    identifier, report_id = request_card(client)
    stale, _ = values(client, identifier)
    assert_ok(act(client, identifier, "save", draft="First saved answer"))
    stale["draft"] = "Stale overwrite"
    assert client.post(f"/medical-requests/{identifier}/save", data=stale).status_code == 409
    assert state(identifier)["draft"] == "First saved answer"
    source, _ = form_values(client, report_id)
    source.update(medical_question="Overwrite from old form", medical_due_date="2027-01-01")
    assert client.post(f"/safety-reports/{report_id}/intake", data=source, follow_redirects=False).status_code == 303
    assert state(identifier)["question"] == "Where can I obtain the instructions?"
    assert state(identifier)["due_date"] == ""
    source, _ = form_values(client, report_id)
    source["routes"] = []
    assert client.post(f"/safety-reports/{report_id}/intake", data=source).status_code == 422
    with SessionLocal() as db:
        assert db.get(SafetyReportRoute, identifier).is_active


def test_validation_rolls_back_new_contact_and_uploaded_bytes(client):
    from app.config import get_settings
    from app.database import SessionLocal
    from app.models import Attachment, ContractContact
    identifier, _ = request_card(client)
    storage = get_settings().storage_root
    response = act(client, identifier, "submit", question="", draft="Draft", person_source="manual",
        contact_id="", name="New requester", email="new@example.com", save_contact="true",
        files={"answer_files":("answer.txt",b"SHOULD ROLL BACK", "text/plain")})
    assert response.status_code == 422
    assert 'name="save_contact" value="true" checked' in response.text
    with SessionLocal() as db:
        assert db.query(Attachment).count() == 0
        assert db.query(ContractContact).count() == 0
    assert not list(storage.rglob("*.txt"))
    assert state(identifier)["phase"] == "draft"
    assert_ok(act(client, identifier, "save", person_source="manual", contact_id="", name="Saved requester",
                  email="saved@example.com", save_contact="true"))
    with SessionLocal() as db:
        assert db.query(ContractContact).count() == 1


def test_completion_checks_contact_date_and_phone_record(client):
    identifier, _ = request_card(client)
    approved(client, identifier)
    assert act(client, identifier, "complete", recipient="Caller", destination="x", sent_date="1900-01-01").status_code == 422
    assert act(client, identifier, "complete", recipient="Caller", destination="x", sent_date="2099-01-01").status_code == 422
    assert act(client, identifier, "complete", recipient="Caller", destination="invalid", sent_date=today()).status_code == 422
    assert act(client, identifier, "complete", recipient="Caller", channel="phone", destination="+7 999 0000000", sent_date=today()).status_code == 422
    assert_ok(act(client, identifier, "complete", recipient="Caller", channel="phone", destination="+7 999 0000000", sent_date=today(), send_note="Provided the requested information by phone."))


def test_permissions_csrf_and_non_medical_routes(client):
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    from test_access_control_matrix import set_permissions
    identifier, _ = request_card(client)
    fields, _ = values(client, identifier)
    fields["csrf"] = "wrong"
    assert client.post(f"/medical-requests/{identifier}/save", data=fields).status_code == 403
    approved(client, identifier)
    set_permissions(["view"])
    assert client.get(f"/medical-requests/{identifier}").status_code == 200
    for action in ("save", "submit", "return", "revise", "approve", "complete"):
        assert client.post(f"/medical-requests/{identifier}/{action}", data=fields).status_code == 403
    set_permissions(["view", "edit"])
    assert client.post(f"/medical-requests/{identifier}/approve", data=fields).status_code == 403
    with SessionLocal() as db:
        route = db.get(SafetyReportRoute, identifier)
        route.details = {**route.details, "request_type":"regulatory"}
        db.commit()
    assert client.get(f"/medical-requests/{identifier}").status_code == 404


def test_cannot_attach_a_different_messages_file(client):
    identifier, _ = request_card(client)
    second, _ = request_card(client, raw_text="Different independent medical incoming message")
    assert_ok(act(client, second, "save", files={"answer_files":("private.txt",b"SECOND MESSAGE FILE", "text/plain")}))
    foreign = state(second)["files"]["answer"][0]
    response = act(client, identifier, "save", answer_attachment_ids=[foreign])
    assert response.status_code == 422
    assert not state(identifier)["files"]["answer"]


def test_medical_products_remain_independent_when_saving_the_original(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import SafetyReport
    identifier, report_id = request_card(client)
    with SessionLocal() as db:
        product = crud.create_product(db, schemas.ProductCreate(product_name="Medical question only product"))
        product_id = product.id
    assert_ok(act(client, identifier, "save", product_ids=[product_id]))
    fields, _ = form_values(client, report_id)
    assert client.post(f"/safety-reports/{report_id}/intake", data=fields, follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        assert db.get(SafetyReport, report_id).product_ids == []
    assert state(identifier)["product_ids"] == [product_id]


def test_medical_list_and_export_share_scope_without_reclassifying_legacy_requests(client):
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    normal, normal_report = request_card(client, raw_text="Independent medical question")
    followup, followup_report = request_card(client, raw_text="Independent legacy follow-up")
    regulatory, regulatory_report = request_card(client, raw_text="Independent legacy regulator request")
    with SessionLocal() as db:
        numbers = {}
        for identifier, kind in ((normal,"medical_question"),(followup,"followup"),(regulatory,"regulatory")):
            route = db.get(SafetyReportRoute, identifier)
            route.details = {**route.details,"request_type":kind}
            numbers[identifier] = route.report.safety_report_number
        db.commit()
    general = client.get('/message-journal')
    assert len(general.context['entries']) == 3
    normal_journal = client.get('/message-journal?preset=medical')
    assert [entry.number for entry in normal_journal.context['entries']] == [numbers[normal]]
    assert client.get('/medical-requests').context['pagination'].total == 1
    csv = client.get('/message-journal/export.csv?route_kind=medical').text
    assert numbers[normal] in csv and numbers[followup] not in csv and numbers[regulatory] not in csv
    historical = client.get('/message-journal?preset=medical&request_type=followup')
    assert [entry.number for entry in historical.context['entries']] == [numbers[followup]]
