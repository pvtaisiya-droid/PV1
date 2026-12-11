from dataclasses import dataclass
from datetime import date

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app import ae_card, crud
from app.audit import log_audit
from app.case_workspace_models import CaseClarification, CaseClarificationReply, IcsrFormDraft
from app.concurrency import require_version
from app.message_directions import OUR_COMPANY_TO_PARTNER, PARTNER_TO_OUR_COMPANY
from app.models import AuditTrail
from app.statuses import status_codes
from app.workflow import ICSR_ALLOWED_TRANSITIONS


LALLEMAND_CODE = "Л201022"
CLARIFICATION_STATUSES = {
    "waiting": "Ожидаем ответ",
    "partial": "Частичный ответ",
    "answered": "Ответ получен",
    "closed_without_reply": "Завершён без ответа",
}
STAGES = (
    ("Регистрация", "source", {"new", "triage"}),
    ("Данные случая", "medical", {"data_entry", "reopened"}),
    ("Медицинская оценка", "assessment", {"medical_review"}),
    ("Проверка качества", "assessment", {"qc"}),
    ("Формы и передача", "documents", {"ready_for_submission", "submitted"}),
    ("Завершение", "history", {"closed"}),
)
VALIDITY_FIELDS = (
    ("Пациент", "minimum_criteria_patient"),
    ("Репортёр", "minimum_criteria_reporter"),
    ("Препарат", "minimum_criteria_product"),
    ("НЯ / особая ситуация", "minimum_criteria_event"),
)

FIELD_LABELS = {
    "patient": "Инициалы / обозначение пациента", "age": "Возраст", "sex": "Пол",
    "country": "Страна", "birth_date": "Дата рождения", "weight": "Масса тела, кг",
    "height": "Рост, см", "pregnancy": "Сведения о беременности",
    "reaction": "Нежелательная реакция", "onset": "Дата начала реакции",
    "first_dose_onset": "Время от первого приёма до начала реакции",
    "last_dose_onset": "Время от последнего приёма до начала реакции",
    "reaction_end": "Дата окончания реакции", "duration": "Длительность реакции",
    "seriousness": "Серьёзность и критерии", "narrative": "Описание реакции",
    "special_situation": "Особая ситуация", "outcome": "Исход",
    "product": "Подозреваемый препарат", "dose": "Доза и режим", "route": "Путь введения",
    "indication": "Показание", "therapy_start": "Начало применения",
    "therapy_end": "Окончание применения", "batch": "Серия", "expiry": "Срок годности",
    "circumstances": "Обстоятельства применения", "action": "Меры по препарату",
    "corrective_treatment": "Лечение реакции", "immediate_effects": "Эффект принятых мер",
    "dechallenge": "Эффект отмены", "rechallenge": "Повторное назначение и реакция",
    "prior_use": "Предыдущее применение препарата", "history": "Медицинский анамнез",
    "exams": "Обследования и лабораторные показатели", "concomitant": "Сопутствующее лечение и даты",
    "reporter": "Первичный репортёр", "reporter_role": "Профессия репортёра",
    "reporter_contact": "Контактные сведения", "reporter_assessment": "Оценка связи репортёром",
    "agency": "Сообщение в уполномоченный орган",
    "agency_details": "Орган, дата передачи и номер случая",
    "company_comment": "Комментарий компании",
}


@dataclass(frozen=True)
class FormTemplate:
    code: str
    title: str
    groups: tuple
    partner_code: str | None = None

    @property
    def fields(self):
        return tuple(field for _, fields in self.groups for field in fields)


CIOMS = FormTemplate("cioms-i", "CIOMS I", (
    ("Пациент и реакция", ("patient", "age", "sex", "country", "reaction", "onset", "seriousness", "narrative", "outcome")),
    ("Подозреваемый препарат", ("product", "dose", "route", "indication", "therapy_start", "therapy_end", "action", "dechallenge", "rechallenge")),
    ("Сопутствующее лечение и анамнез", ("concomitant", "history", "exams")),
    ("Источник и дополнительные сведения", ("reporter", "reporter_role", "reporter_contact", "company_comment")),
))
LALLEMAND = FormTemplate("REC-MAI-15-R1", "Форма Лаллеманд", (
    ("Пациент", ("patient", "country", "birth_date", "age", "sex", "weight", "height", "pregnancy")),
    ("Медицинский анамнез", ("history",)),
    ("Нежелательная реакция", ("reaction", "onset", "first_dose_onset", "last_dose_onset", "reaction_end", "duration", "narrative", "seriousness", "special_situation")),
    ("Обследования", ("exams",)),
    ("Препарат", ("product", "batch", "expiry", "indication", "dose", "therapy_start", "route", "therapy_end", "circumstances")),
    ("Сопутствующее лечение", ("concomitant",)),
    ("Принятые меры", ("action", "corrective_treatment", "immediate_effects", "dechallenge", "rechallenge", "prior_use")),
    ("Исход", ("outcome",)),
    ("Оценка репортёра", ("reporter_assessment",)),
    ("Сообщение в уполномоченный орган", ("agency", "agency_details")),
    ("Репортёр", ("reporter", "reporter_role", "reporter_contact")),
), partner_code=LALLEMAND_CODE)


def available_templates(case):
    partner = case.partner
    if partner and not partner.is_deleted and partner.partner_code == LALLEMAND_CODE:
        return CIOMS, LALLEMAND
    return (CIOMS,)


def template_for(case, code):
    return next((template for template in available_templates(case) if template.code == code), None)


def is_incoming(row):
    return row.message_direction == PARTNER_TO_OUR_COMPANY or (
        row.message_direction != OUR_COMPANY_TO_PARTNER and row.source_type == "safety_message"
    )


def received_followups(case):
    return sorted(
        (row for row in case.followups if not row.is_deleted and is_incoming(row)),
        key=lambda row: (row.follow_up_number, row.id),
    )


def clarifications(db, case_id):
    return db.scalars(
        select(CaseClarification)
        .where(CaseClarification.case_id == case_id, CaseClarification.is_deleted.is_(False))
        .options(selectinload(CaseClarification.replies).joinedload(CaseClarificationReply.followup))
        .order_by(CaseClarification.sent_on.desc(), CaseClarification.created_at.desc())
    ).all()


def draft_query(case):
    allowed = [IcsrFormDraft.template_code == CIOMS.code]
    if template_for(case, LALLEMAND.code):
        allowed.append((IcsrFormDraft.template_code == LALLEMAND.code) & (IcsrFormDraft.partner_id == case.partner_id))
    return select(IcsrFormDraft).where(
        IcsrFormDraft.case_id == case.id, IcsrFormDraft.is_deleted.is_(False), or_(*allowed),
    )


def draft_for(db, case, draft_id):
    draft = db.scalar(draft_query(case).where(IcsrFormDraft.id == draft_id))
    if draft is None:
        raise HTTPException(404, "Форма случая не найдена.")
    return draft


def workspace_context(db, case):
    report = case.safety_report
    validity = [(label, getattr(report, field)) for label, field in VALIDITY_FIELDS] if report else []
    messages = received_followups(case)
    requests = clarifications(db, case.id)
    drafts = db.scalars(draft_query(case).order_by(IcsrFormDraft.created_at.desc())).all()
    past_statuses = set(db.scalars(select(AuditTrail.old_value).where(
        AuditTrail.case_id == case.id, AuditTrail.entity_type == "Case",
        AuditTrail.action == "status_change", AuditTrail.field_name == "workflow_status",
    )))
    status = crud.normalized_status(case.workflow_status) or "new"
    transitions = ICSR_ALLOWED_TRANSITIONS.get(status, set()) | {status}
    return {
        "icsr_templates": available_templates(case), "icsr_drafts": drafts,
        "icsr_followups": messages, "icsr_requests": requests,
        "icsr_open_requests": sum(row.status in {"waiting", "partial"} for row in requests),
        "icsr_pending_followups": sum(row.processed_at is None for row in messages),
        "icsr_request_statuses": CLARIFICATION_STATUSES,
        "icsr_stages": STAGES,
        "icsr_status_options": [code for code in status_codes("case") if code in transitions],
        "icsr_past_statuses": past_statuses,
        "icsr_stage": next((index for index, (_, _, codes) in enumerate(STAGES) if case.workflow_status in codes), None),
        "icsr_validity": validity, "icsr_validity_count": sum(verified for _, verified in validity),
        "icsr_message_labels": {row.id: f"Повторное №{row.follow_up_number}" for row in messages},
        "icsr_template_titles": {template.code: template.title for template in available_templates(case)},
    }


def as_text(value):
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    return "" if value is None else str(value)


def join_values(*values, separator=" "):
    return separator.join(as_text(value) for value in values if value is not None and value != "")


def collect(rows, label, value):
    entries = [(label(row), as_text(value(row))) for row in rows]
    return "\n".join(
        f"{name}: {text}" if name and len(rows) > 1 else text
        for name, text in entries if text
    )


def snapshot(case, template):
    patients = [row for row in case.patients if not row.is_deleted and row.patient_role == "patient"]
    patient_fields = {
        "patient": lambda row: row.patient_initials or row.patient_identifier,
        "age": lambda row: row.age_text or join_values(row.age_value, row.age_unit),
        "sex": lambda row: row.sex, "birth_date": lambda row: row.birth_date_raw or row.date_of_birth,
        "height": lambda row: row.height_cm, "weight": lambda row: row.weight_kg,
        "pregnancy": lambda row: row.pregnancy_status, "history": lambda row: row.medical_history_text,
    }
    patient_name = patient_fields["patient"]
    values = {key: collect(patients, patient_name, accessor) for key, accessor in patient_fields.items()}
    products = [row for row in case.case_products if not row.is_deleted]
    suspects = [row for row in products if row.drug_role in {"suspect", "interacting", "unknown"}]
    def product_name(row):
        return row.reported_product_name or row.normalized_product_name or (row.product.product_name if row.product else "")
    def dose(row):
        details = [entry for entry in row.dosages if not entry.is_deleted]
        if details:
            return join_values(*(join_values(entry.dose_value, entry.dose_unit, entry.dosage_text) for entry in details), separator="; ")
        return join_values(row.dose_value, row.dose_unit, row.frequency)
    product_fields = {
        "batch": lambda row: row.batch_lot_number, "expiry": lambda row: row.expiry_date_raw or row.expiry_date,
        "therapy_start": lambda row: row.therapy_start_date_raw or row.therapy_start_date,
        "therapy_end": lambda row: row.therapy_end_date_raw or row.therapy_end_date,
        "route": lambda row: row.route, "dose": dose, "indication": lambda row: row.indication_text,
        "action": lambda row: row.action_taken, "dechallenge": lambda row: row.dechallenge_result,
        "rechallenge": lambda row: row.rechallenge_result,
    }
    values.update({key: collect(suspects, product_name, accessor) for key, accessor in product_fields.items()})
    values["product"] = collect(suspects, lambda _: "", product_name)
    values["concomitant"] = "\n".join(join_values(
        product_name(row), dose(row),
        join_values(product_fields["therapy_start"](row), product_fields["therapy_end"](row), separator=" — "),
        separator=" · ",
    ) for row in products if row.drug_role == "concomitant")
    reactions = [row for row in case.reactions if not row.is_deleted]
    def reaction_name(row):
        return row.reported_term or row.verbatim_term or row.meddra_pt_name
    values["reaction"] = collect(reactions, lambda _: "", reaction_name)
    values["onset"] = collect(reactions, reaction_name, lambda row: row.onset_date_raw or row.onset_date)
    values["reaction_end"] = collect(reactions, reaction_name, lambda row: row.end_date_raw or row.end_date)
    values["duration"] = collect(reactions, reaction_name, lambda row: row.duration_text)
    values["outcome"] = case.case_outcome or collect(reactions, reaction_name, lambda row: row.outcome)
    values["seriousness"] = join_values(case.seriousness, *(case.seriousness_criteria or []), separator=" · ")
    values["narrative"] = case.narrative or ""
    values["country"] = case.country_of_occurrence or collect(patients, patient_name, lambda row: row.country_code)
    values["company_comment"] = case.company_comment or ""
    report = case.safety_report
    if report:
        values["reporter"] = "" if report.reporter_unknown else (
            (report.sender_name or report.reporter_name) if report.reporter_same_as_sender else report.reporter_name
        )
        if not report.reporter_unknown:
            email = report.sender_email if report.reporter_same_as_sender else report.reporter_email
            phone = report.sender_phone if report.reporter_same_as_sender else report.reporter_phone
            values["reporter_contact"] = join_values(email, phone, separator="\n")
        pv = ae_card.route_for(report)
        if pv:
            values["special_situation"] = join_values(
                *(pv.details.get("special_types") or []), pv.details.get("special_other"), separator="\n",
            )
    return {key: as_text(values.get(key)) for key in template.fields}


def audit_event(db, case, record, action, field, before=None, after=None):
    log_audit(
        db, entity_type=type(record).__name__, entity_id=record.id, case_id=case.id,
        action=action, field_name=field, old_value=before, new_value=after,
        user_id=crud.audit_user_id(db), source_module="ICSRs",
    )


def form_text(form, key, *, max_length=10000, required=False):
    value = str(form.get(key) or "").strip()
    if (required and not value) or len(value) > max_length:
        raise HTTPException(422, "Проверьте заполнение и длину полей.")
    return value


def input_date(form, key, *, required=False):
    value = form_text(form, key, required=required, max_length=10)
    try:
        return date.fromisoformat(value) if value else None
    except ValueError as exc:
        raise HTTPException(422, "Проверьте дату.") from exc


def change_draft(db, case, draft, template, action, form, expected_draft_version):
    require_version(draft, expected_draft_version)
    old_status = draft.status
    old_values = draft.values
    if action == "refresh":
        source = snapshot(case, template)
        draft.values = {**old_values, **{
            key: value for key, value in source.items() if value or draft.source_values.get(key)
        }}
        draft.source_values = source
    else:
        updates = {key: form_text(form, key) for key in template.fields if key in form}
        draft.values = {**old_values, **updates}
    draft.status = "prepared" if action == "prepare" else "draft"
    changed = [FIELD_LABELS[key] for key in template.fields if old_values.get(key) != draft.values.get(key)]
    audit_event(db, case, draft, action, template.code, old_status, draft.status)
    if changed:
        audit_event(db, case, draft, "update", "Поля формы", None, ", ".join(changed))


def update_request(db, case, entry, action, form, expected_request_version):
    require_version(entry, expected_request_version)
    if action == "attempt":
        sent_on = input_date(form, "attempt_on", required=True)
        note = form_text(form, "attempt_note", required=True)
        entry.attempts = [*entry.attempts, {"date": sent_on.isoformat(), "note": note}]
        audit_event(db, case, entry, "update", "Повторное обращение", None, sent_on.isoformat())
        return
    status = form_text(form, "status", max_length=24)
    if status not in CLARIFICATION_STATUSES:
        raise HTTPException(422, "Выберите результат запроса.")
    resolution = form_text(form, "resolution", required=status == "closed_without_reply")
    old_status = entry.status
    entry.status = status
    entry.resolution = resolution or None
    audit_event(db, case, entry, "status_change", "Результат запроса", old_status, status)
