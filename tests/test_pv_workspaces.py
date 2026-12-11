import re

from sqlalchemy import select


DAY = "2026-11-30"
NEXT = "2027-11-30"


def token(client, page):
    response = client.get(page)
    assert response.status_code == 200, response.text
    return re.search(r'name="csrf" value="([^"]+)"', response.text)[1]


def submit(client, route, data, page=None, files=None):
    response = client.post(route, data={"csrf": token(client, page or route), **data}, files=files,
                           follow_redirects=False)
    assert response.status_code == 303, response.text
    assert "validation=" not in response.headers["location"], response.headers["location"]
    assert "error=" not in response.headers["location"], response.headers["location"]
    return response.headers["location"].split("?")[0]


def current_version(client, page):
    return re.search(r'name="expected_version" value="(\d+)"', client.get(page).text)[1]


def test_approved_sop_versions_and_forms(client):
    assert "СОП и формы" in client.get("/sops").text
    fields = {"sop_code": "SYN-QA-01", "title": "Synthetic SOP", "owner": "Test owner",
              "ownership": "internal", "label": "1.0", "approval_date": DAY, "effective_date": DAY,
              "next_review_date": NEXT, "status": "Effective"}
    file = {"document_id": ("sop.pdf", b"%PDF-test-version-1", "application/pdf")}
    first = submit(client, "/sops/approved/new", fields, files=file)
    sop_url = first.split("/versions")[0]
    first_id = first.rsplit("/", 1)[1]
    form = submit(client, f"{sop_url}/forms/new", {
        "sop_version_id": first_id, "code": "FM-1", "label": "1", "title": "Test form", "state": "active",
    }, files={"document_id": ("form.pdf", b"%PDF-test-form", "application/pdf")})
    assert "Test form" in client.get(form).text
    path = f"{sop_url}/approved/new"
    second = submit(client, path, {**fields, "label": "2.0", "expected_version": current_version(client, path)},
                    files={"document_id": ("sop.pdf", b"%PDF-test-version-2", "application/pdf")})
    assert first != second
    history = client.get(f"{sop_url}/versions").text
    assert "1.0" in history and "2.0" in history
    assert client.get(f"{first}/file").content == b"%PDF-test-version-1"
    assert client.get(f"{second}/file").content == b"%PDF-test-version-2"
    assert "Test form" in client.get(f"{sop_url}/forms?sop_version_id={first_id}").text


def test_signal_view_draft_progress_history_and_conflict(client):
    from app.database import SessionLocal
    from app.workflow_models import Signal, SignalStepResult

    assert client.get("/signals/screening").status_code == 200
    assert "Журнал сигналов" in client.get("/journals/signals").text
    identity = {"title": "Synthetic signal", "detected_on": DAY}
    path = submit(client, "/signals/new", identity)
    first_version = current_version(client, path)
    assert client.get(f"{path}?step=3").status_code == 200
    assert current_version(client, path) == first_version
    submit(client, path, {**identity, "stage": "0", "expected_version": first_version, "description": "Draft"})
    stale = client.post(path, data={"csrf": token(client, path), "stage": "0", "expected_version": first_version})
    assert stale.status_code == 409
    for stage in range(5):
        with SessionLocal() as db:
            signal = db.get(Signal, path.rsplit("/", 1)[1])
            assert signal.stage == stage
        values = {"stage": str(stage), "expected_version": current_version(client, path), "complete": "1",
                  "outcome": f"Decision-{stage}", "decided_on": DAY, "closing_basis": "Decision recorded"}
        if stage == 0:
            values.update(identity)
        submit(client, path, values)
    assert "Decision-4" in client.get(f"{path}?step=history").text
    with SessionLocal() as db:
        assert db.get(Signal, path.rsplit("/", 1)[1]).stage == 5
        assert len(db.scalars(select(SignalStepResult)).all()) == 5


def test_training_keeps_selected_version_and_records_external_result(client):
    from app.database import SessionLocal
    from app.models import User
    from app.workflow_models import TrainingCompletion, TrainingMaterialRevision

    original = {"title": "Synthetic training", "label": "1", "revision_date": DAY, "state": "active", "audience": "employees"}
    material = submit(client, "/training/materials/new", original)
    with SessionLocal() as db:
        revision = db.scalar(select(TrainingMaterialRevision)).id
        employee = db.scalar(select(User).where(User.login == "test-admin")).id
    question = submit(client, "/training/questions/new", {"title": "Synthetic question", "kind": "free",
                      "answer_key": "Test key", "material_revision_id": revision, "audience": "employees", "state": "active"})
    assert "Test key" in client.get(question).text
    assignment = submit(client, "/training/assignments/new", {
        "title": "Synthetic assignment", "material_revision_id": revision, "audience": "employees", "state": "planned"})
    participants = f"{assignment}/participants/new"
    submit(client, participants, {"employee_id": employee, "expected_version": current_version(client, participants)})
    submit(client, material, {**original, "label": "2"}, page=f"{material}?add_version=1")
    from app.workflow_models import TrainingParticipant
    with SessionLocal() as db:
        participant = db.scalar(select(TrainingParticipant)).id
    completion = submit(client, "/training/journal/new", {
        "participant_id": participant, "completed_on": DAY, "result": "passed"},
        files={"document_id": ("confirmation.pdf", b"%PDF-test-training", "application/pdf")})
    assert "confirmation.pdf" in client.get(completion).text
    assert "Synthetic training" in client.get("/training?tab=journal").text
    assert client.get("/training/documents").status_code == 200
    with SessionLocal() as db:
        assert db.scalar(select(TrainingCompletion)).material_revision_id == revision


def test_monitoring_strategy_revision_journal_and_letter(client):
    from app import crud, schemas
    from app.database import SessionLocal
    from app.models import Partner
    from app.workflow_models import MonitoringLogContext, MonitoringStrategyRevision

    assert "Журнал поисков" in client.get("/literature-monitoring").text
    with SessionLocal() as db:
        partner = Partner(partner_code="SYN-MON", partner_name="Synthetic monitoring partner")
        db.add(partner)
        db.commit()
        plan = crud.create_literature_plan(db, schemas.LiteratureMonitoringPlanCreate(
            partner_id=partner.id, monitoring_sources="Synthetic source", start_date=DAY))
        plan_id = plan.id
    path = f"/literature-monitoring/strategies/{plan_id}"
    version = current_version(client, f"{path}?add_version=1")
    submit(client, path, {"expected_version": version, "title": "Synthetic strategy", "label": "1",
                          "effective_date": DAY, "overview": "Test overview"}, page=f"{path}?add_version=1")
    with SessionLocal() as db:
        plan_version = crud.get_literature_plan(db, plan_id).version
        strategy_id = db.scalar(select(MonitoringStrategyRevision)).id
    log = client.post("/literature-monitoring/logs", data={"expected_plan_version": plan_version,
                      "plan_id": plan_id, "search_date": DAY, "period_start": DAY, "period_end": DAY,
                      "search_source": "Synthetic source"}, follow_redirects=False)
    assert log.status_code == 303 and "error=" not in log.headers["location"]
    with SessionLocal() as db:
        context = db.scalar(select(MonitoringLogContext))
        assert context.strategy_id == strategy_id
        log_id = context.search_log_id
    assert "Версия стратегии" in client.get(f"/literature-monitoring/journal/{log_id}").text
    letter = submit(client, "/literature-monitoring/regulator-letters/new", {
        "title": "Synthetic letter", "regulator": "Synthetic authority", "received_date": DAY, "state": "new",
        "search_log_id": log_id})
    assert "Synthetic letter" in client.get(letter).text
