"""Transactional PSUR entries in the common submission journal."""
from datetime import datetime, time, timezone
from hashlib import sha256
import json

from sqlalchemy import select

from app.audit import log_audit
from app.concurrency import lock_snapshot_inputs, require_version
from app.models import PSURFiling, PSURFilingChange, PSURFilingReportFile, Submission, new_uuid
from app.psur_workspace import PLAN_STATUS, add_event


DELIVERY_STATES = {"submitted": "Отправлена", "acknowledged": "Доставка подтверждена", "failed": "Ошибка доставки"}
FILING_INPUTS = ("PSURPlan", "PSURReportVersion", "PSURFiling", "Submission")


def primary_filing(report, version):
    return next((row for row in report.filings if row.version_id == version.id), None)


def filing_values(row):
    submission = row.submission
    return dict(date=row.filing_date.isoformat() if row.filing_date else None,
                ais_number=row.ais_number, acknowledgement_code=submission.acknowledgement_code,
                delivered=submission.submission_status, receipt_id=row.receipt_id, version_id=row.version_id,
                report_document_id=row.report_document_id,
                report_document_ids=[document.id for document in row.report_documents])


def snapshot_filing_file_ids(values):
    return values.get("report_document_ids", [values["report_document_id"]] if values.get("report_document_id") else [])


def filing_result(row):
    result = row.version.regulatory_result if row.version else None
    return result if result and result.get("submission_id") == row.submission_id else None


def uploaded_digest(file):
    if not file:
        return None
    digest = sha256()
    while chunk := file.file.read(1024 * 1024):
        digest.update(chunk)
    file.file.seek(0)
    return [file.filename, digest.hexdigest()]


def request_digest(report, version, filing_date, delivery, ais_number, acknowledgement_code, receipt, actor_id,
                   *, final_reports=(), selected_ids=(), requested_version=None):
    version_identity = requested_version if final_reports or selected_ids else version.id
    values = [report.number, version_identity, filing_date.isoformat(), delivery, ais_number,
              acknowledgement_code, uploaded_digest(receipt), actor_id]
    uploads = [uploaded_digest(file) for file in final_reports]
    if len(uploads) == 1 and not selected_ids:
        values.append(uploads[0])
    elif uploads or selected_ids:
        values.append({"uploads": uploads, "selected": selected_ids})
    return sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def filing_replay(db, request_key, digest):
    if not request_key:
        return None
    row = db.scalar(select(PSURFiling).where(PSURFiling.request_key == request_key))
    if row and row.request_digest != digest:
        raise ValueError("Ключ сохранения уже использован для другой подачи.")
    return row


def save_filing(db, report, version, *, actor_id, filing_date, delivery, create_receipt=None, filed_documents=None,
                row=None, reason="", ais_number=None, acknowledgement_code=None,
                request_key=None, digest=None, expected_submission_version=None):
    """Write the journal row, file reference and history within the caller's transaction."""
    if report.duplicate_of or delivery not in DELIVERY_STATES or not filing_date:
        raise ValueError("Укажите действительную дату и состояние подачи.")
    if version and version.report_number != report.number:
        raise ValueError("Версия принадлежит другому отчёту.")
    if row is None:
        if not version or not version.document:
            raise ValueError("Выберите версию с файлом отчёта.")
        if delivery == "acknowledged" and not create_receipt:
            raise ValueError("Приложите подтверждение подачи.")
        submission = Submission(
            submission_number=f"PSUR-{new_uuid()}",
            submission_object_type="pbrer", pbrer_id=report.plan_id, recipient_type="regulator",
            submission_type="psur", submitted_by_user_id=actor_id, due_date=report.plan.due_date_submission,
            submission_status=delivery,
        )
        row = PSURFiling(report=report, submission=submission, request_key=request_key, request_digest=digest)
        db.add(row)
        before = None
    else:
        submission = row.submission
        if row.report_number != report.number or submission.is_deleted:
            raise ValueError("Подача не найдена.")
        before = filing_values(row)
        same = (row.filing_date == filing_date and row.version == version
                and submission.submission_status == delivery
                and ais_number == row.ais_number
                and acknowledgement_code == submission.acknowledgement_code and not create_receipt
                and (filed_documents is None or [document.id for document in filed_documents] == before["report_document_ids"]))
        if expected_submission_version is not None:
            require_version(submission, expected_submission_version)
        if same:
            return row, False
        if not reason.strip():
            raise ValueError("Укажите причину исправления подачи.")
        result = filing_result(row)
        if result and (delivery == "failed" or filing_date.isoformat() > result["date"]):
            raise ValueError("Исправление противоречит дате или состоянию связанного решения РО.")
        submission.version += 1
    row.ais_number = ais_number
    if create_receipt:
        row.receipt = create_receipt()
    if filed_documents is not None:
        row.report_document = filed_documents[0]
        existing = {link.document_id: link for link in row.additional_report_files}
        additional = []
        for position, document in enumerate(filed_documents[1:], start=1):
            link = existing.get(document.id) or PSURFilingReportFile(document=document)
            link.position = position
            additional.append(link)
        row.additional_report_files = additional
    row.version = version
    submission.submitted_at = datetime.combine(filing_date, time.min, tzinfo=timezone.utc)
    submission.submission_status = delivery
    submission.acknowledgement_code = acknowledgement_code
    report.plan.version += 1
    db.flush()
    if version and delivery in {"submitted", "acknowledged"} and version.status in {"planned", "drafting"}:
        previous = version.status
        version.status = "submitted"
        if version is report.latest:
            report.plan.status = PLAN_STATUS["submitted"]
        add_event(db, report, version, actor_id, filing_date, previous, "Подача в Росздравнадзор")
    after = filing_values(row)
    if before is not None:
        db.add(PSURFilingChange(submission_id=submission.id, actor_id=actor_id, reason=reason.strip(), before=before, after=after))
    log_audit(db, entity_type="Submission", entity_id=submission.id,
              action="psur_filing_corrected" if before else "psur_filing_registered",
              field_name="psur_filing", old_value=before, new_value=after,
              user_id=actor_id, comment=reason or None, source_module="PSUR / PBRER")
    return row, True


def begin_filing_write(db):
    lock_snapshot_inputs(db, FILING_INPUTS)
