"""Conservative duplicate candidates; identifying data are never logged here."""
import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from app.models import Attachment, ContractContact, E2BTransmission, IncomingRequest, SafetyReport


MESSAGE_REASON_LABELS = {
    "content": "совпадает текст сообщения",
    "file": "совпадает содержимое файла",
    "date": "совпадает дата получения",
    "sender": "совпадают контактные данные передавшего",
}


@dataclass
class MessageCandidate:
    id: str
    number: str
    url: str
    received_date: date | None
    reasons: list[str]


def normalized_text(value):
    if value is not None and not isinstance(value, str):
        return ""
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def normalized_email(value):
    return normalized_text(value)


def normalized_phone(value):
    if value is not None and not isinstance(value, str):
        return ""
    main = re.split(r"(?:доб\.?|ext\.?|#)", (value or "").casefold(), maxsplit=1)[0]
    digits = "".join(char for char in main if char.isdecimal())
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return digits if len(digits) >= 7 else ""


def message_fingerprint(text):
    value = normalized_text(text)
    return hashlib.sha256(value.encode()).hexdigest() if value else None


def contact_candidates(db, *, name=None, email=None, phones=(), partner_id=None, exclude_id=None):
    email_key = normalized_email(email)
    phone_keys = {normalized_phone(value) for value in phones} - {""}
    name_key = normalized_text(name).replace("ё", "е")
    if not (email_key or phone_keys or name_key):
        return []
    candidates = []
    for contact in db.query(ContractContact).filter(ContractContact.is_deleted.is_(False)).all():
        if contact.id == exclude_id:
            continue
        reasons = []
        old_email = normalized_email(contact.email)
        old_phones = {normalized_phone(contact.mobile_phone), normalized_phone(contact.work_phone)} - {""}
        if email_key and old_email == email_key:
            reasons.append("email")
        if phone_keys & old_phones:
            reasons.append("phone")
        conflicting = (email_key and old_email and email_key != old_email) or (phone_keys and old_phones and not phone_keys & old_phones)
        if name_key and not conflicting and contact.partner_id == partner_id and normalized_text(contact.full_name).replace("ё", "е") == name_key:
            reasons.append("name_partner")
        if reasons:
            candidates.append({"contact": contact, "reasons": reasons})
    return candidates


def blocked_contact_candidates(candidates, *, allowed=False, partner_id=None, email=None):
    if not allowed:
        return candidates
    # Existing installations enforce one email per partner. A review override
    # can distinguish people sharing a phone, but cannot violate that key.
    key = normalized_email(email)
    return [item for item in candidates if partner_id and key and item["contact"].partner_id == partner_id
            and normalized_email(item["contact"].email) == key]


def message_candidates(db, *, text=None, received_date=None, sender_email=None, sender_phone=None,
                       checksums=(), exclude_id=None):
    fingerprint = message_fingerprint(text)
    matched: dict[str, MessageCandidate] = {}
    reports = db.query(SafetyReport).filter(SafetyReport.is_deleted.is_(False))
    if exclude_id:
        reports = reports.filter(SafetyReport.id != exclude_id)
    email = normalized_email(sender_email)
    phone = normalized_phone(sender_phone)

    def add_report(report, reason):
        if report.id not in matched:
            matched[report.id] = MessageCandidate(report.id, report.safety_report_number,
                f"/safety-reports/{report.id}/intake", report.received_date, [])
        reasons = matched[report.id].reasons
        if reason not in reasons:
            reasons.append(reason)
        if ((email and email == normalized_email(report.sender_email)) or
                (phone and phone == normalized_phone(report.sender_phone))) and "sender" not in reasons:
            reasons.append("sender")

    if fingerprint:
        for report in reports.filter(SafetyReport.content_fingerprint == fingerprint):
            add_report(report, "content")
        # Some historical rows were loaded outside the ORM and lack a fingerprint.
        for report in reports.filter(SafetyReport.content_fingerprint.is_(None)).yield_per(200):
            if message_fingerprint(report.original_text or report.raw_text) == fingerprint:
                add_report(report, "content")

        # A transmission can store the same receipt in both journals.
        mirrors = db.query(E2BTransmission.incoming_request_id).join(
            SafetyReport, SafetyReport.id == E2BTransmission.safety_report_id
        ).filter(E2BTransmission.is_deleted.is_(False), SafetyReport.is_deleted.is_(False),
                 E2BTransmission.incoming_request_id.is_not(None))
        requests = db.query(IncomingRequest.id, IncomingRequest.message_number, IncomingRequest.received_date,
                            IncomingRequest.source_text).filter(IncomingRequest.is_deleted.is_(False),
                                                               IncomingRequest.id.not_in(mirrors))
        for row in requests.yield_per(200):
            if message_fingerprint(row.source_text) != fingerprint:
                continue
            query = "?" + urlencode({"search": row.message_number}) if row.message_number else ""
            matched[row.id] = MessageCandidate(row.id, row.message_number or row.id[:8],
                f"/incoming-requests{query}#incoming-message-{row.id}", row.received_date, ["content"])
    hashes = {value for value in checksums if value}
    if hashes:
        attachment_reports = db.query(Attachment.safety_report_id).filter(Attachment.is_deleted.is_(False),
                                                                         Attachment.checksum_sha256.in_(hashes))
        for report in reports.filter(SafetyReport.source_checksum_sha256.in_(hashes) | SafetyReport.id.in_(attachment_reports)):
            add_report(report, "file")
    for candidate in matched.values():
        if received_date and received_date == candidate.received_date:
            candidate.reasons.append("date")
    return sorted(matched.values(), key=lambda item: (item.received_date or date.min, item.number, item.id), reverse=True)


class DuplicateContactError(ValueError):
    def __init__(self, candidates):
        self.candidates = candidates
        super().__init__("Найден похожий контакт. Выберите существующую запись; повторное сохранение в справочник не требуется.")


class DuplicateMessageError(ValueError):
    def __init__(self, candidates):
        self.candidates = candidates
        super().__init__("Найдены возможные дубли сообщения. Проверьте их и подтвердите создание отдельного входящего сообщения.")
