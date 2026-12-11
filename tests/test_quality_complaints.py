"""Real HTTP, database and file checks using only the isolated client fixture."""
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from test_message_intake import create, form_values


def today():
    return datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()


def complaint(client, **changes):
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    fields = dict(routes=["quality"], quality_complaints=["Повреждение упаковки"], quality_batch="LOT-123",
                  sender_name="Source requester", sender_email="caller@example.com")
    fields.update(changes)
    report_id, _ = create(client, **fields)
    with SessionLocal() as db:
        identifier = db.query(SafetyReportRoute).filter_by(safety_report_id=report_id, route_kind="quality").one().id
    return identifier, report_id


def state(identifier):
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    from app.quality_complaints import state_for
    with SessionLocal() as db:
        return state_for(db.get(SafetyReportRoute, identifier))


def values(client, identifier):
    from app import quality_complaints as quality
    page = client.get(f"/quality-complaints/{identifier}")
    assert page.status_code == 200, page.text[:1000]
    card = page.context["state"]
    fields = {key: card.get(key) or "" for key in (*quality.TEXT_FIELDS, *quality.DATE_FIELDS,
        *quality.IDENTIFIER_FIELDS, *quality.CHOICE_FIELDS, "name", "email", "phone")}
    fields.update({key: "true" for key in quality.BOOL_FIELDS if card[key]})
    fields.update(product_ids=card["product_ids"], products_present="true", complaints=card["complaints"], complaints_present="true",
        expected_version=page.context["route"].version, expected_report_version=page.context["report"].version,
        form_phase=card["phase"], return_step=page.context["step"],
        csrf=re.search(r'name="csrf" value="([^"]+)"', page.text).group(1))
    for group in quality.GROUPS:
        fields[group + "_files_present"] = "true"
        fields[group + "_attachment_ids"] = card["files"][group]
    return fields, page


def act(client, identifier, action, *, files=None, **changes):
    fields, _ = values(client, identifier)
    fields.update(changes)
    return client.post(f"/quality-complaints/{identifier}/{action}", data=fields, files=files, follow_redirects=False)


def ok(response):
    assert response.status_code == 303, response.text[:2000]


def start(client, identifier, **changes):
    from app.database import SessionLocal
    from app.models import User
    with SessionLocal() as db:
        owner_id = db.query(User).filter_by(login="test-admin").one().id
    fields = dict(owner_id=owner_id, partner_name="Manufacturer for this complaint", transfer_date=today())
    fields.update(changes)
    ok(act(client, identifier, "start", **fields))


def result(client, identifier, **changes):
    fields = dict(result="confirmed", conclusion_author="Quality department", conclusion_date=today(), conclusion="Packaging defect confirmed.")
    fields.update(changes)
    return act(client, identifier, "result", **fields)


def test_steps_are_read_only_and_real_links_and_dictionaries_are_used(client):
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    identifier, report_id = complaint(client)
    with SessionLocal() as db:
        before = db.get(SafetyReportRoute, identifier).version
    for step in ("complaint", "review", "result"):
        response = client.get(f"/quality-complaints/{identifier}?step={step}")
        assert response.status_code == 200
        assert 'data-quality-card' in response.text
        assert response.context["state"]["email"] == "caller@example.com"
        assert response.context["state"]["complaints"] == ["Повреждение упаковки"]
        assert f'/safety-reports/{report_id}/intake?step=registration' in response.text
        assert response.context["state"]["due_date"] == ""
    with SessionLocal() as db:
        route = db.get(SafetyReportRoute, identifier)
        assert route.version == before and "quality_workflow" not in route.details
    english = client.get(f"/quality-complaints/{identifier}?lang=en")
    assert "Quality complaint" in english.text
    assert "Complaint and materials" in english.text


def test_external_review_result_and_response_update_journals_and_audit(client):
    from app.database import SessionLocal
    from app.models import AuditTrail, SafetyReport, SafetyReportRoute
    identifier, report_id = complaint(client)
    start(client, identifier, due_date=today())
    assert state(identifier)["phase"] == "external"
    ok(result(client, identifier))
    assert state(identifier)["phase"] == "ready"
    assert not state(identifier)["completed_at"]
    ok(act(client, identifier, "complete", recipient="Caller", destination="caller@example.com", answer_date=today(), answer_text="Explained the review outcome."))
    card = state(identifier)
    assert card["phase"] == "closed"
    assert card["response"]["result_version"] == 1
    assert [event["action"] for event in card["history"]] == ["start", "result", "complete"]
    assert act(client, identifier, "save", description="Cannot edit").status_code == 409
    listing = client.get("/quality-complaints")
    assert f'/quality-complaints/{identifier}' in listing.text
    assert 'quality-card-number' in listing.text
    assert f'/quality-complaints/{identifier}' in client.get('/message-journal?preset=quality').text
    source = client.get(f'/safety-reports/{report_id}/intake?step=quality')
    assert 'data-quality-route-status' in source.text
    from io import BytesIO
    from zipfile import ZipFile
    from xml.etree import ElementTree
    exported = client.get('/message-journal/export.xlsx?route_kind=quality')
    assert exported.status_code == 200
    with ZipFile(BytesIO(exported.content)) as archive:
        content = " ".join("".join(ElementTree.fromstring(archive.read(name)).itertext())
            for name in archive.namelist() if name.startswith('xl/worksheets/sheet') and name.endswith('.xml'))
    assert "LOT-123" in content and "Претензия подтверждена" in content
    with SessionLocal() as db:
        assert db.get(SafetyReportRoute, identifier).details["status"] == "completed"
        assert db.get(SafetyReport, report_id).triage_status == "new"
        assert db.query(AuditTrail).filter_by(entity_id=identifier, action="quality_complete").count() == 1


def test_internal_route_changes_and_result_revisions_keep_history(client):
    identifier, _ = complaint(client)
    start(client, identifier, review_route="internal", assignee="Internal quality team", start_date=today(), task="Inspect packaging")
    assert state(identifier)["phase"] == "internal"
    ok(act(client, identifier, "save", review_route="external", assignee="Tampered locked executor", external_number="Later ref", internal_due=today()))
    assert state(identifier)["review_route"] == "internal"
    assert state(identifier)["assignee"] == "Internal quality team"
    ok(result(client, identifier))
    ok(act(client, identifier, "save", conclusion="Tampered recorded result"))
    assert state(identifier)["conclusion"] == "Packaging defect confirmed."
    ok(act(client, identifier, "revise-result"))
    ok(result(client, identifier, result="insufficient", conclusion="Further evidence is needed."))
    assert len(state(identifier)["result_versions"]) == 2
    ok(act(client, identifier, "change-route", description="Additional complaint information"))
    assert state(identifier)["description"] == "Additional complaint information"
    assert "Internal quality team" in state(identifier)["history"][-1]["note"]
    start(client, identifier, review_route="external", partner_name="External laboratory")
    assert len(state(identifier)["route_versions"]) == 2
    assert state(identifier)["route_versions"][0]["assignee"] == "Internal quality team"
    assert state(identifier)["result_versions"][0]["result"] == "confirmed"
    assert state(identifier)["phase"] == "external"


def test_complete_without_response_requires_reason_and_date_and_records_result_atomically(client):
    identifier, _ = complaint(client)
    start(client, identifier)
    fields = dict(result="not_confirmed", conclusion_author="Quality department", conclusion_date=today(),
                  conclusion="Defect not confirmed.", response_mode="no_answer", close_date=today())
    assert act(client, identifier, "complete", **fields).status_code == 422
    assert state(identifier)["phase"] == "external" and not state(identifier)["result_versions"]
    fields["no_answer_reason"] = "The requester provided no reachable contact."
    fields["close_date"] = ""
    assert act(client, identifier, "complete", **fields).status_code == 422
    fields["close_date"] = today()
    ok(act(client, identifier, "complete", **fields))
    assert state(identifier)["phase"] == "closed"
    assert state(identifier)["response"]["no_answer_reason"] == fields["no_answer_reason"]
    assert len(state(identifier)["result_versions"]) == 1
    assert "без ответа" in client.get(f'/quality-complaints/{identifier}').text


def test_files_pin_exact_bytes_and_prevent_deletion_and_foreign_access(client):
    from app import crud
    from app.database import SessionLocal
    from app.models import Attachment, DocumentVersion
    identifier, _ = complaint(client)
    start(client, identifier)
    ok(result(client, identifier, conclusion="", files={"result_files": ("conclusion.txt", b"ORIGINAL CONCLUSION", "text/plain")}))
    original = state(identifier)["result_versions"][0]["files"][0]
    url = f'/quality-complaints/{identifier}/files/{original["version_id"]}'
    assert client.get(url).content == b"ORIGINAL CONCLUSION"
    second, _ = complaint(client, raw_text="Separate incoming quality complaint")
    assert client.get(f'/quality-complaints/{second}/files/{original["version_id"]}').status_code == 404
    assert act(client, second, "save", materials_attachment_ids=[original["id"]]).status_code == 422
    with SessionLocal() as db:
        document = db.get(Attachment, original["id"])
        replacement = Path(document.storage_path).parent / "new-conclusion.txt"
        replacement.write_bytes(b"NEW HEAD")
        from hashlib import sha256
        crud.create_new_document_version(db, document, file_name="new-conclusion.txt", mime_type="text/plain",
            file_size_bytes=replacement.stat().st_size, storage_path=replacement.as_posix(),
            checksum_sha256=sha256(replacement.read_bytes()).hexdigest(), version_label="new-head",
            document_date=None, valid_until=None, status="active", is_signed=False, page_count=None,
            change_reason="New registry version", actor_id=None)
    assert client.get(url).content == b"ORIGINAL CONCLUSION"
    with SessionLocal() as db:
        with pytest.raises(Exception) as blocked:
            crud.delete_attachment(db, db.get(Attachment, original["id"]))
        assert getattr(blocked.value, "status_code", None) == 409
        db.rollback()
        version = db.get(DocumentVersion, original["version_id"])
        Path(version.storage_path).write_bytes(b"EXTERNAL TAMPERING")
    assert client.get(url).status_code == 409


def test_stale_route_and_source_cannot_overwrite_saved_card_or_deactivate_it(client):
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    identifier, report_id = complaint(client)
    stale, _ = values(client, identifier)
    ok(act(client, identifier, "save", description="Saved description"))
    stale["description"] = "Stale overwrite"
    assert client.post(f'/quality-complaints/{identifier}/save', data=stale).status_code == 409
    source, _ = form_values(client, report_id)
    old_source_version, _ = values(client, identifier)
    source.update(quality_batch="Overwritten lot", quality_other_text="From original form")
    ok(client.post(f'/safety-reports/{report_id}/intake', data=source, follow_redirects=False))
    assert state(identifier)["description"] == "Saved description" and state(identifier)["batch"] == "LOT-123"
    assert client.post(f'/quality-complaints/{identifier}/save', data=old_source_version).status_code == 409
    source, _ = form_values(client, report_id)
    source["routes"] = []
    assert client.post(f'/safety-reports/{report_id}/intake', data=source).status_code == 422
    with SessionLocal() as db:
        assert db.get(SafetyReportRoute, identifier).is_active


def test_validation_rolls_back_uploaded_bytes_and_contact_creation(client):
    from app.config import get_settings
    from app.database import SessionLocal
    from app.models import Attachment, ContractContact
    identifier, _ = complaint(client)
    response = act(client, identifier, "start", description="", person_source="manual", contact_id="", name="New requester",
        email="new@example.com", save_contact="true", files={"materials_files": ("photo.txt", b"ROLL BACK", "text/plain")})
    assert response.status_code == 422
    assert 'name="save_contact" value="true" checked' in response.text
    assert state(identifier)["phase"] == "registered"
    with SessionLocal() as db:
        assert db.query(Attachment).count() == db.query(ContractContact).count() == 0
    assert not list(get_settings().storage_root.rglob('*.txt'))
    ok(act(client, identifier, "save", person_source="manual", contact_id="", name="Saved requester", email="saved@example.com", save_contact="true"))
    with SessionLocal() as db:
        assert db.query(ContractContact).count() == 1


def test_response_validation_and_direct_completion(client):
    identifier, _ = complaint(client)
    start(client, identifier)
    ok(result(client, identifier))
    response = dict(recipient="Caller", destination="bad-email", answer_date=today(), answer_text="Outcome provided")
    assert act(client, identifier, "complete", **response).status_code == 422
    response.update(destination="caller@example.com", answer_date="2099-01-01")
    assert act(client, identifier, "complete", **response).status_code == 422
    response.update(channel="phone", destination="+7 999 0000000", answer_date=today(), answer_text="")
    assert act(client, identifier, "complete", **response).status_code == 422
    response["answer_text"] = "Explained the result by phone."
    ok(act(client, identifier, "complete", **response))


def test_permissions_csrf_and_route_type_are_checked(client):
    from app.database import SessionLocal
    from app.models import SafetyReportRoute
    from test_access_control_matrix import set_permissions
    identifier, _ = complaint(client)
    fields, _ = values(client, identifier)
    fields["csrf"] = "wrong"
    assert client.post(f'/quality-complaints/{identifier}/save', data=fields).status_code == 403
    set_permissions(["view"])
    assert client.get(f'/quality-complaints/{identifier}').status_code == 200
    for action in ("save", "start", "change-route", "result", "revise-result", "update", "complete"):
        assert client.post(f'/quality-complaints/{identifier}/{action}', data=fields).status_code == 403
    set_permissions(["view", "edit"])
    assert act(client, identifier, "save", files={"materials_files": ("no-permission.txt", b"DENIED", "text/plain")}).status_code == 403
    assert act(client, identifier, "save", person_source="manual", contact_id="", save_contact="true").status_code == 403
    with SessionLocal() as db:
        route = db.get(SafetyReportRoute, identifier)
        route.is_active = False
        db.commit()
    assert client.get(f'/quality-complaints/{identifier}').status_code == 404


def test_quality_products_and_contact_edits_do_not_change_original_or_other_routes(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import ContractContact, SafetyReport, SafetyReportRoute
    identifier, report_id = complaint(client, routes=["quality", "medical"])
    with SessionLocal() as db:
        product = crud.create_product(db, schemas.ProductCreate(product_name="Quality route product"))
        product_id = product.id
        contact = crud.create_contract_contact(db, schemas.ContractContactCreate(display_name="Directory requester", email="directory@example.com"))
        contact_id = contact.id
        medical_before = db.query(SafetyReportRoute).filter_by(safety_report_id=report_id, route_kind="medical").one().details
    ok(act(client, identifier, "save", product_ids=[product_id], person_source="manual", contact_id=contact_id, email="snapshot@example.com", name="Snapshot person"))
    fields, _ = form_values(client, report_id)
    ok(client.post(f'/safety-reports/{report_id}/intake', data=fields, follow_redirects=False))
    with SessionLocal() as db:
        report = db.get(SafetyReport, report_id)
        assert report.product_ids == [] and report.sender_email == "caller@example.com"
        assert db.get(ContractContact, contact_id).email == "directory@example.com"
        assert db.query(SafetyReportRoute).filter_by(safety_report_id=report_id, route_kind="medical").one().details == medical_before
    assert state(identifier)["product_ids"] == [product_id]
    assert state(identifier)["email"] == "snapshot@example.com"
    with SessionLocal() as db:
        contact = db.get(ContractContact, contact_id)
        contact.is_deleted = True
        db.commit()
    ok(act(client, identifier, "save", sample="Sample retained by requester"))
    assert state(identifier)["contact_id"] == contact_id
    assert state(identifier)["email"] == "snapshot@example.com"


def test_health_information_links_only_to_an_actual_case_of_the_same_source(client):
    from app import crud
    from app.database import SessionLocal
    from app.models import SafetyReport, SafetyReportRoute
    identifier, report_id = complaint(client)
    other, other_report = complaint(client, raw_text="Separate report for unrelated case")
    with SessionLocal() as db:
        own_case = crud.create_case_from_report(db, db.get(SafetyReport, report_id), as_draft=True)
        own_id, number = own_case.id, own_case.case_number
        other_case = crud.create_case_from_report(db, db.get(SafetyReport, other_report), as_draft=True)
        foreign_id = other_case.id
    assert act(client, identifier, "save", linked_case_id=foreign_id, health="yes").status_code == 422
    ok(act(client, identifier, "save", linked_case_id=own_id, health="yes", health_note="Reported special situation, see linked ICSR."))
    card = state(identifier)
    assert card["linked_case_id"] == own_id
    assert f'/cases/{own_id}' in client.get(f'/quality-complaints/{identifier}').text
    with SessionLocal() as db:
        assert db.get(SafetyReportRoute, identifier).details["related_card_numbers"] == [number]
    ok(act(client, identifier, "update", update_note="Requested additional sample information."))
    assert state(identifier)["history"][-1]["note"] == "Requested additional sample information."
