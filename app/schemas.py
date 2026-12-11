from datetime import date, datetime, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.message_directions import MessageDirection, ResolvedMessageDirection


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PermissionRead(ORMModel):
    id: str
    permission_code: str
    permission_name: str
    description: str | None = None


class RoleRead(ORMModel):
    version: int
    id: str
    role_code: str
    role_name: str
    description: str | None = None
    is_system: bool


class UserCreate(BaseModel):
    login: str
    password: str
    full_name: str | None = None
    role_ids: list[str] = Field(default_factory=list)


class UserRead(ORMModel):
    version: int
    id: str
    login: str
    full_name: str | None = None
    role: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class UserRoleAssign(BaseModel):
    role_id: str


class RolePermissionsUpdate(BaseModel):
    permission_ids: list[str] = Field(default_factory=list)


PARTNER_STATUS_OPTIONS = ("fn", "archive")


class PartnerBase(BaseModel):
    partner_code: str
    partner_name: str
    partner_type: Literal["fn", "archive"] = "fn"
    reconciliation_frequency: Literal["monthly", "quarterly", "not_conducted"] = (
        "not_conducted"
    )
    address: str | None = None

    @field_validator("partner_type", mode="before")
    @classmethod
    def normalize_legacy_partner_status(cls, value):
        return "fn" if value == "registration_in_progress" else value


class PartnerCreate(PartnerBase):
    pass


class PartnerRead(PartnerBase, ORMModel):
    version: int
    id: str
    created_at: datetime
    updated_at: datetime


class SubstanceBase(BaseModel):
    substance_name: str
    substance_name_normalized: str | None = None
    inn_name: str | None = None
    cas_number: str | None = None
    atc_code: str | None = None
    substance_type: str | None = None
    is_active: bool = True


class SubstanceCreate(SubstanceBase):
    international_registration_dates: list[date] | None = None


class SubstanceRegistrationDateRead(ORMModel):
    id: str
    registration_date: date



class SubstanceRead(SubstanceBase, ORMModel):
    version: int
    id: str
    created_at: datetime
    updated_at: datetime
    international_registration_dates: list[SubstanceRegistrationDateRead] = Field(default_factory=list)


class DosageFormBase(BaseModel):
    name_ru: str
    name_en: str | None = None
    group_ru: str | None = None
    group_en: str | None = None
    is_active: bool = True
    sort_order: int | None = None


class DosageFormCreate(DosageFormBase):
    pass


class DosageFormRead(DosageFormBase, ORMModel):
    id: int
    row_version: int


class ForeignTradeName(BaseModel):
    country: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)


class ProductBase(BaseModel):
    product_code: str | None = None
    product_name: str
    product_name_normalized: str | None = None
    product_name_en: str | None = Field(default=None, max_length=255)
    foreign_trade_names: list[ForeignTradeName] = Field(default_factory=list)
    dosage_form: str | None = None
    dosage_form_id: int | None = None
    strength: str | None = None
    route: str | None = None
    mah_partner_id: str | None = None
    authorization_number: str | None = None
    authorization_country_code: str | None = None
    authorization_status: str | None = None
    comment: str | None = None
    is_company_product: bool = True
    is_active: bool = True
    international_registration_date_id: str | None = None


class ProductCreate(ProductBase):
    active_substance: str | None = None
    active_substance_id: str | None = None
    rmp_not_previously_developed: bool = False
    psur_not_previously_developed: bool = False


class ProductRead(ProductBase, ORMModel):
    version: int
    id: str
    dosage_form_ref: DosageFormRead | None = None
    dosage_form_name_ru: str | None = None
    dosage_form_name_en: str | None = None
    international_registration_date: date | None = None
    rmp_not_previously_developed: bool
    psur_not_previously_developed: bool
    created_at: datetime
    updated_at: datetime


class ProductRegistrationCertificateBase(BaseModel):
    product_id: str
    registration_number: str
    replaces_registration_id: str | None = None
    registration_date: date | None = None
    valid_until: date | None = None
    status: str = "active"
    holder: str | None = None
    country_code: str | None = None
    dosage_form: str | None = None
    strength: str | None = None
    comment: str | None = None


class ProductRegistrationCertificateCreate(ProductRegistrationCertificateBase):
    pass


class ProductRegistrationCertificateRead(ProductRegistrationCertificateBase, ORMModel):
    version: int
    id: str
    created_at: datetime
    updated_at: datetime


class PartnerProductRegistrationLinkCreate(BaseModel):
    partner_id: str
    product_id: str
    registration_certificate_id: str | None = None
    contract_id: str | None = None
    partner_role: str = "mah"
    comment: str | None = None


class PartnerProductRegistrationLinkRead(
    PartnerProductRegistrationLinkCreate,
    ORMModel,
):
    id: str
    created_at: datetime
    updated_at: datetime


class PartnerOnboardingWizardCreate(BaseModel):
    partner_id: str | None = None
    current_step: int = 1
    completed_steps: str = ""
    status: str = "draft"
    user_id: str | None = None


class PartnerOnboardingWizardRead(PartnerOnboardingWizardCreate, ORMModel):
    id: str
    created_at: datetime
    updated_at: datetime


class ContractBase(BaseModel):
    partner_id: str
    product_id: str | None = None
    product_ids: list[str] = Field(default_factory=list)
    parent_contract_id: str | None = None
    contract_type: Literal[
        "pharmacovigilance_agreement",
        "additional_agreement",
    ] = "pharmacovigilance_agreement"
    contract_number: str
    contract_date: date
    valid_until: date | None

    @model_validator(mode="after")
    def normalize_product_ids(self):
        product_ids: list[str] = []
        for product_id in self.product_ids or []:
            if product_id and product_id not in product_ids:
                product_ids.append(product_id)
        if self.product_id and self.product_id not in product_ids:
            product_ids.insert(0, self.product_id)
        if product_ids:
            self.product_id = product_ids[0]
        self.product_ids = product_ids
        return self


class ContractCreate(ContractBase):
    content_kind: str | None = None
    subject: str | None = None
    financial_terms: str | None = None


class ContractUpdate(ContractBase):
    pass


class ContractRead(ContractBase, ORMModel):
    content_kind: str | None = None
    content_kinds: list[str] = Field(default_factory=list)
    subject: str | None = None
    financial_terms: str | None = None
    version: int
    id: str
    is_current: bool
    created_at: datetime
    updated_at: datetime


class ContractContactBase(BaseModel):
    country: str | None = Field(default=None, max_length=100)
    partner_id: str | None = None
    display_name: str | None = None
    last_name: str | None = None
    first_name: str | None = None
    patronymic: str | None = None
    email: str | None = None
    position: str | None = None
    mobile_phone: str | None = None
    work_phone: str | None = None
    extension_phone: str | None = None
    company_website: str | None = None
    address: str | None = None
    is_current: bool = True
    is_pv_contact: bool = True
    is_reconciliation_recipient: bool = True
    cc_reconciliation: bool = False
    is_primary: bool = False
    is_billing_contact: bool = False
    contact_type: str | None = "pv"
    comments: str | None = None


class ContractContactCreate(ContractContactBase):
    allow_duplicate_contact: bool = False
    @model_validator(mode="after")
    def known_contact(self):
        if not any((value or "").strip() for value in [self.display_name, self.last_name,
                   self.first_name, self.email, self.mobile_phone, self.work_phone]):
            raise ValueError("Укажите известное имя, email или телефон контакта.")
        return self


class ContractContactRead(ContractContactBase, ORMModel):
    id: str
    version: int
    created_at: datetime
    updated_at: datetime


class PartnerReconciliationBase(BaseModel):
    partner_id: str
    contact_id: str | None = None
    reconciliation_date: date | None = None
    period_start: date
    period_end: date
    reconciliation_type: str = "periodic"
    language: Literal["ru", "en"] = "ru"
    reconciliation_status: str = "draft"
    prepared_by: str | None = None
    products: str | None = None
    document_path: str | None = None
    document_filename: str | None = None
    document_format: str | None = "xlsx"
    email_subject: str | None = None
    email_body: str | None = None
    email_to: str | None = None
    email_cc: str | None = None
    outlook_message_id: str | None = None
    outlook_draft_web_link: str | None = None
    outlook_status: str = "not_created"
    outlook_error: str | None = None
    sent_date: date | None = None
    response_date: date | None = None
    discrepancy_description: str | None = None
    document_id: str | None = None
    generated_at: datetime | None = None
    draft_created_at: datetime | None = None
    sent_at: datetime | None = None
    comments: str | None = None


class PartnerReconciliationCreate(PartnerReconciliationBase):
    pass


class PartnerReconciliationRead(PartnerReconciliationBase, ORMModel):
    id: str
    contact_name: str | None = None
    contact_email: str | None = None
    our_case_count: int
    partner_case_count: int
    matched_count: int
    discrepancy_count: int
    confirmed_by_user: str | None = None
    confirmed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PartnerReconciliationItemBase(BaseModel):
    internal_case_id: str | None = None
    partner_case_id: str | None = None
    product_id: str | None = None
    source_side: str
    case_type: str = "initial"
    receipt_date_our_company: date | None = None
    receipt_date_partner: date | None = None
    transfer_date_our_company: date | None = None
    transfer_date_partner: date | None = None
    adverse_event: str | None = None
    seriousness: str | None = None
    reconciliation_status: str = "requires_review"
    match_confidence: float | None = None
    match_method: str | None = None
    reviewer_comment: str | None = None
    confirmed_by_user: str | None = None
    discrepancy_flag: bool = False
    discrepancy_comment: str | None = None
    internal_case_number: str | None = None
    partner_case_number: str | None = None
    partner_name: str | None = None
    product_name: str | None = None
    active_substance: str | None = None
    patient: str | None = None
    country: str | None = None
    source_type: str | None = None
    short_description: str | None = None
    linked_item_id: str | None = None


class PartnerReconciliationItemCreate(PartnerReconciliationItemBase):
    pass


class PartnerReconciliationItemRead(PartnerReconciliationItemBase, ORMModel):
    id: str
    reconciliation_id: str
    created_at: datetime
    updated_at: datetime


class PartnerReconciliationItemUpdate(BaseModel):
    internal_case_id: str | None = None
    reconciliation_status: str
    reviewer_comment: str | None = None
    confirmed_by_user: str | None = None


class ProductSubstanceCreate(BaseModel):
    product_id: str
    substance_id: str
    substance_role: str = "active"
    strength_value: str | None = None
    strength_unit: str | None = None
    is_primary: bool = True


class ProductSubstanceRead(ProductSubstanceCreate, ORMModel):
    id: str
    created_at: datetime
    updated_at: datetime


class SafetyReportBase(BaseModel):
    safety_report_number: str | None = None
    received_at: datetime | None = None
    received_date: date | None = None
    received_time: time | None = None
    source_type: str | None = "email"
    message_direction: MessageDirection
    partner_id: str | None = None
    product_ids: list[str] = Field(default_factory=list)
    sender_contact_id: str | None = Field(None, max_length=36)
    sender_name: str | None = Field(None, max_length=255)
    sender_email: str | None = Field(None, max_length=255)
    sender_phone: str | None = Field(None, max_length=100)
    reporter_contact_id: str | None = Field(None, max_length=36)
    reporter_same_as_sender: bool = False
    reporter_unknown: bool = False
    reporter_name: str | None = Field(None, max_length=255)
    reporter_email: str | None = Field(None, max_length=255)
    reporter_phone: str | None = Field(None, max_length=100)
    reporter_country_code: str | None = None
    raw_subject: str | None = None
    raw_text: str | None = None
    original_text: str | None = None
    triage_status: str = "new"
    triage_comment: str | None = None
    is_valid_icsr: bool = False
    minimum_criteria_patient: bool = False
    minimum_criteria_reporter: bool = False
    minimum_criteria_product: bool = False
    minimum_criteria_event: bool = False


class SafetyReportCreate(SafetyReportBase):
    save_sender_contact: bool = False
    allow_duplicate_contact: bool = False
    allow_duplicate_message: bool = False
    creation_token: str | None = Field(None, max_length=36)
    intake_enabled: bool = False


class SafetyReportIntakeUpdate(SafetyReportCreate):
    expected_version: int = Field(..., gt=0)


class SafetyReportRead(SafetyReportBase, ORMModel):
    e2b_source_facts: list[dict] = Field(default_factory=list)
    input_snapshot: str | None = None
    id: str
    version: int
    triaged_by_user_id: str | None = None
    triaged_at: datetime | None = None
    case_id: str | None = None
    created_at: datetime
    updated_at: datetime


class TriageUpdate(BaseModel):
    triage_status: str
    triage_comment: str | None = None
    is_valid_icsr: bool = False
    minimum_criteria_patient: bool = False
    minimum_criteria_reporter: bool = False
    minimum_criteria_product: bool = False
    minimum_criteria_event: bool = False
    change_reason: str | None = None


class MessageDirectionUpdate(BaseModel):
    message_direction: ResolvedMessageDirection


class SafetyReportTriageUpdate(TriageUpdate):
    expected_version: int = Field(..., gt=0)


class SafetyReportProductSelectionUpdate(BaseModel):
    product_ids: list[str] = Field(default_factory=list)
    expected_version: int = Field(..., gt=0)


class CaseBase(BaseModel):
    case_number: str | None = None
    worldwide_case_id: str | None = None
    local_sender_case_id: str | None = None
    safety_report_id: str | None = None
    partner_id: str | None = None
    case_version: int = 1
    case_type: str | None = "spontaneous"
    report_type: str | None = None
    initial_received_date: date | None = None
    latest_received_date: date | None = None
    country_of_occurrence: str | None = None
    seriousness: str | None = "non-serious"
    listedness: str | None = None
    expectedness: str | None = None
    case_outcome: str | None = None
    narrative: str | None = None
    company_comment: str | None = None
    medical_review_comment: str | None = None
    source_country_code: str | None = None
    data_review_status: str | None = None
    workflow_status: str = "new"
    assigned_to_user_id: str | None = None
    due_date: date | None = None


class CaseCreate(CaseBase):
    pass


class CaseRead(CaseBase, ORMModel):
    e2b_identity_profile: str | None = None
    e2b_sender_scope: str | None = None
    e2b_source_facts: list[dict] = Field(default_factory=list)
    id: str
    version: int
    full_case_code: str
    numbering_partner_id: str | None = None
    numbering_partner_code: str
    numbering_year: int | None = None
    numbering_sequence: int | None = None
    number_is_provisional: bool
    primary_external_identifier: str | None = None
    version_label: str
    is_locked: bool
    locked_by_user_id: str | None = None
    locked_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class CaseStatusUpdate(BaseModel):
    expected_version: int = Field(gt=0)
    workflow_status: str
    change_reason: str | None = None


class CaseNumberingPartnerUpdate(BaseModel):
    partner_id: str
    reason: str | None = None


class CasePartnerLinkCreate(BaseModel):
    partner_id: str
    relationship_type: str = "related"


class CasePartnerLinkRead(CasePartnerLinkCreate, ORMModel):
    id: str
    case_id: str


class CaseIdentifierCreate(BaseModel):
    identifier_value: str
    partner_id: str | None = None
    organization_name: str | None = None
    identifier_type: str = "partner_case_number"
    received_date: date | None = None
    is_primary: bool = False


class CaseIdentifierRead(CaseIdentifierCreate, ORMModel):
    id: str
    case_id: str
    created_at: datetime


class PatientCreate(BaseModel):
    full_name: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=100)
    email: str | None = Field(default=None, max_length=255)
    age_text: str | None = Field(default=None, max_length=100)
    patient_role: str = "patient"
    patient_initials: str | None = None
    patient_identifier: str | None = None
    sex: str | None = None
    date_of_birth: date | None = None
    birth_date_raw: str | None = None
    age_value: float | None = None
    age_unit: str | None = "years"
    weight_kg: float | None = None
    height_cm: float | None = None
    pregnancy_status: str | None = None
    medical_history_text: str | None = None


class PatientRead(PatientCreate, ORMModel):
    id: str
    case_id: str
    created_at: datetime
    updated_at: datetime


class CaseProductCreate(BaseModel):
    product_id: str | None = None
    reported_product_name: str | None = None
    active_substance_text: str | None = None
    drug_role: str = "unknown"
    indication_text: str | None = None
    indication_meddra_pt_code: str | None = None
    dose_value: str | None = None
    dose_unit: str | None = None
    route: str | None = None
    frequency: str | None = None
    therapy_start_date: date | None = None
    therapy_start_date_raw: str | None = None
    therapy_end_date: date | None = None
    therapy_end_date_raw: str | None = None
    action_taken: str | None = None
    dechallenge_result: str | None = None
    rechallenge_result: str | None = None
    batch_lot_number: str | None = None


class DrugDosageRead(ORMModel):
    id: str
    case_product_id: str
    version: int
    is_deleted: bool
    drug_provenance: dict = Field(default_factory=dict)
    dose_value: str | None = None
    dose_unit: str | None = None
    dose_numerator_value: str | None = None
    dose_numerator_unit: str | None = None
    dose_denominator_value: str | None = None
    dose_denominator_unit: str | None = None
    interval_value: str | None = None
    interval_unit: str | None = None
    frequency_text: str | None = None
    route_text: str | None = None
    route_code: str | None = None
    route_system: str | None = None
    route_version: str | None = None
    route_null_flavor: str | None = None
    start_raw: str | None = None
    start_null_flavor: str | None = None
    end_raw: str | None = None
    end_null_flavor: str | None = None
    duration_value: str | None = None
    duration_unit: str | None = None
    dosage_text: str | None = None
    dosage_form_text: str | None = None
    dosage_form_code: str | None = None
    dosage_form_system: str | None = None
    dosage_form_version: str | None = None
    batch_lot_number: str | None = None
    parent_route_text: str | None = None
    parent_route_code: str | None = None
    parent_route_system: str | None = None
    parent_route_version: str | None = None


class DrugIndicationRead(ORMModel):
    id: str
    case_product_id: str
    version: int
    is_deleted: bool
    drug_provenance: dict = Field(default_factory=dict)
    reported_text: str | None = None
    meddra_llt_code: str | None = None
    meddra_version: str | None = None
    legacy_meddra_pt_code: str | None = None
    null_flavor: str | None = None


class DrugSubstanceRead(ORMModel):
    id: str
    case_product_id: str
    version: int
    is_deleted: bool
    drug_provenance: dict = Field(default_factory=dict)
    substance_id: str | None = None
    reported_substance_name: str | None = None
    strength_value: str | None = None
    strength_unit: str | None = None
    identifier_code: str | None = None
    identifier_system: str | None = None
    identifier_version: str | None = None
    denominator_value: str | None = None
    denominator_unit: str | None = None
    quantity_null_flavor: str | None = None


class DrugAssessmentRead(ORMModel):
    id: str
    case_product_id: str
    version: int
    is_deleted: bool
    drug_provenance: dict = Field(default_factory=dict)
    reaction_id: str | None = None
    assessment_source: str | None = None
    assessment_method_text: str | None = None
    relatedness: str | None = None
    assessment_comment: str | None = None


class DrugRechallengeRead(ORMModel):
    id: str
    case_product_id: str
    version: int
    is_deleted: bool
    drug_provenance: dict = Field(default_factory=dict)
    reaction_id: str | None = None
    rechallenge_code: str | None = None
    code_system: str | None = None
    code_version: str | None = None
    null_flavor: str | None = None
    reported_text: str | None = None


class CaseProductRead(CaseProductCreate, ORMModel):
    version: int
    drug_provenance: dict = Field(default_factory=dict)
    coded_identifiers: list[dict] = Field(default_factory=list)
    dosages: list[DrugDosageRead] = Field(default_factory=list)
    indications: list[DrugIndicationRead] = Field(default_factory=list)
    drug_substances: list[DrugSubstanceRead] = Field(default_factory=list)
    assessments: list[DrugAssessmentRead] = Field(default_factory=list)
    rechallenges: list[DrugRechallengeRead] = Field(default_factory=list)

    id: str
    case_id: str
    created_at: datetime
    updated_at: datetime


class ReactionCreate(BaseModel):
    reported_term: str
    verbatim_term: str | None = None
    meddra_llt_code: str | None = None
    meddra_llt_name: str | None = None
    meddra_pt_code: str | None = None
    meddra_pt_name: str | None = None
    meddra_version: str | None = None
    meddra_soc_code: str | None = None
    meddra_soc_name: str | None = None
    onset_date: date | None = None
    onset_date_raw: str | None = None
    end_date: date | None = None
    end_date_raw: str | None = None
    outcome: str | None = None
    is_serious: bool | None = None
    seriousness_death: bool | None = None
    seriousness_life_threatening: bool | None = None
    seriousness_hospitalization: bool | None = None
    seriousness_disability: bool | None = None
    seriousness_congenital_anomaly: bool | None = None
    seriousness_other_medically_important: bool | None = None


class ReactionRead(ReactionCreate, ORMModel):
    reported_term: str | None = None
    id: str
    case_id: str
    version: int
    reported_seriousness: bool | None = None
    reaction_provenance: dict = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class ReactionUpdate(ReactionCreate):
    reported_term: str | None = None
    change_reason: str = Field(min_length=10, max_length=2000)

    @model_validator(mode="after")
    def require_term_when_supplied(self):
        if "reported_term" in self.model_fields_set and not (self.reported_term or "").strip():
            raise ValueError("Reported term cannot be empty")
        if len(self.change_reason.strip()) < 10:
            raise ValueError("A meaningful change reason is required")
        return self


class CausalityAssessmentCreate(BaseModel):
    case_product_id: str
    reaction_id: str
    causality_method: str
    relatedness: str
    naranjo_score: int | None = None
    naranjo_answers: dict[str, str] = Field(default_factory=dict)
    assessor_role: str
    assessor_name: str
    assessor_organization: str | None = None
    assessment_date: date
    assessment_comment: str | None = None


class FollowUpCreate(BaseModel):
    follow_up_number: int | None = None
    received_date: date | None = None
    source_type: str | None = None
    message_direction: MessageDirection
    description: str | None = None
    significant_new_information: bool = False
    processed_by_user_id: str | None = None
    processed_at: datetime | None = None
    case_version_after_follow_up: int | None = None


class FollowUpRead(FollowUpCreate, ORMModel):
    id: str
    case_id: str
    created_at: datetime
    updated_at: datetime


class SubmissionCreate(BaseModel):
    submission_number: str | None = None
    submission_object_type: str = "case"
    case_id: str | None = None
    pbrer_id: str | None = None
    rmp_id: str | None = None
    recipient_partner_id: str | None = None
    recipient_type: str = "partner"
    recipient_country_code: str | None = None
    submission_type: str | None = "icsr"
    submission_format: str | None = "email"
    submission_status: str = "planned"
    due_date: date | None = None
    submitted_at: datetime | None = None
    acknowledged_at: datetime | None = None
    acknowledgement_code: str | None = None
    error_message: str | None = None
    submitted_by_user_id: str | None = None


class SubmissionCreateRequest(SubmissionCreate):
    expected_object_version: int = Field(..., gt=0)


class SubmissionRead(SubmissionCreate, ORMModel):
    id: str
    version: int
    created_at: datetime
    updated_at: datetime
    psur_report_number: int | None = None
    psur_version_number: int | None = None
    psur_ais_number: str | None = None


class SubmissionStatusUpdate(BaseModel):
    expected_version: int = Field(..., gt=0)
    submission_status: str
    error_message: str | None = None
    submission_number: str | None = None
    submitted_at: datetime | None = None
    acknowledged_at: datetime | None = None
    acknowledgement_code: str | None = None


class PSURPlanBase(BaseModel):
    active_substance_id: str
    product_id: str | None = None
    psur_type: Literal["PSUR", "PBRER", "Local Safety Report"] = "PSUR"
    reporting_period_start: date
    reporting_period_end: date
    data_lock_point: date
    due_date_internal: date | None = None
    due_date_submission: date | None = None
    frequency: str | None = None
    status: str = "Planned"
    responsible_user_id: str | None = None
    reviewer_user_id: str | None = None


class PSURPlanCreate(PSURPlanBase):
    pass


class PSURArchivedPlanCreate(PSURPlanBase):
    reporting_period_start: date | None = None
    reporting_period_end: date | None = None
    data_lock_point: date | None = None
    status: Literal["archived"] = "archived"


class PSURPlanRead(PSURPlanBase, ORMModel):
    id: str
    reporting_period_start: date | None
    reporting_period_end: date | None
    data_lock_point: date | None
    international_registration_date: date | None = None
    version: int
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime
    is_deleted: bool


class PSURPlanUpdate(BaseModel):
    product_id: str | None = None
    psur_type: str
    reporting_period_start: date
    reporting_period_end: date
    data_lock_point: date
    due_date_internal: date | None = None
    due_date_submission: date | None = None
    frequency: str | None = None
    responsible_user_id: str | None = None
    reviewer_user_id: str | None = None


class PSURStatusUpdate(BaseModel):
    status: str
    change_reason: str | None = None


class PSURProductCreate(BaseModel):
    product_id: str
    country: str | None = None
    marketing_authorisation_number: str | None = None
    included_in_report: bool = True
    comment: str | None = None


class PSURProductRead(PSURProductCreate, ORMModel):
    id: str
    psur_plan_id: str
    created_at: datetime
    updated_at: datetime


class PSURCaseUpdate(BaseModel):
    case_included: bool = True
    reason_excluded: str | None = None
    seriousness: str | None = None
    listedness: str | None = None
    case_origin: str | None = None
    assessment_comment: str | None = None


class PSURCaseRead(PSURCaseUpdate, ORMModel):
    id: str
    psur_plan_id: str
    case_id: str
    created_at: datetime
    updated_at: datetime


class PSURPartnerRequestCreate(BaseModel):
    partner_id: str
    contact_person_id: str | None = None
    request_type: str = "Cases"
    request_date: date | None = None
    due_date: date | None = None
    status: str = "Not Sent"
    response_summary: str | None = None
    document_id: str | None = None


class PSURPartnerRequestRead(PSURPartnerRequestCreate, ORMModel):
    id: str
    psur_plan_id: str
    created_by: str | None = None
    response_date: date | None = None
    created_at: datetime
    updated_at: datetime


class PSURSectionUpdate(BaseModel):
    section_status: str
    assigned_to: str | None = None
    reviewed_by: str | None = None
    section_text: str | None = None
    comment: str | None = None
    human_confirmed: bool = False


class PSURSectionRead(PSURSectionUpdate, ORMModel):
    id: str
    psur_plan_id: str
    section_code: str
    section_title: str
    gpt_generated: bool
    gpt_prompt: str | None = None
    gpt_output_json: str | None = None
    confirmed_by: str | None = None
    confirmed_at: datetime | None = None
    last_updated_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PSURDocumentCreate(BaseModel):
    document_type: str = "Draft"
    file_name: str
    file_path: str | None = None
    version_number: str | None = None
    is_final: bool = False
    comment: str | None = None


class PSURDocumentRead(PSURDocumentCreate, ORMModel):
    id: str
    psur_plan_id: str
    uploaded_by: str | None = None
    uploaded_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TaskCreate(BaseModel):
    title: str
    description: str | None = None
    status: str = "new"
    priority: str = "normal"
    due_date: date | None = None
    plan_event_type: Literal["audit", "inspection"] | None = None
    due_precision: Literal["month", "quarter"] | None = None
    assigned_to_user_id: str | None = None
    responsible_person: str | None = None
    related_entity_type: str | None = None
    related_entity_id: str | None = None
    comment: str | None = None


class TaskRead(TaskCreate, ORMModel):
    id: str
    created_by: str | None = None
    updated_by: str | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class IncomingRequestCreate(BaseModel):
    source_text: str
    message_number: str | None = None
    received_date: date | None = None
    received_time: str | None = None
    source_type: str | None = None
    source_name: str | None = None
    channel: str | None = None
    request_type: str | None = None
    partner_id: str | None = None
    product_id: str | None = None
    product_ids: list[str] = Field(default_factory=list)
    active_substance_id: str | None = None
    active_substance: str | None = None
    reporter_name: str | None = None
    reporter_contact: str | None = None
    message_category: str | None = None
    possible_icsr: str = "no"
    patient_information: str | None = None
    adverse_event: str | None = None
    seriousness: str | None = None
    seriousness_criteria: str | None = None
    missing_information: str | None = None
    recommended_next_action: str | None = None
    validity_assessment: str | None = None
    gpt_json_output: str | None = None
    case_id: str | None = None
    status: str = "confirmed"
    triage_status: str = "not_started"
    safety_relevance: str | None = None
    potential_icsr: str | None = None
    validity_status: str | None = None
    has_identifiable_patient: bool = False
    has_identifiable_reporter: bool = False
    has_suspect_product: bool = False
    has_adverse_event: bool = False
    missing_criteria: str | None = None
    triage_result: str | None = None
    triage_comment: str | None = None

    @model_validator(mode="after")
    def normalize_product_ids(self):
        product_ids: list[str] = []
        for product_id in self.product_ids or []:
            if product_id and product_id not in product_ids:
                product_ids.append(product_id)
        if self.product_id and self.product_id not in product_ids:
            product_ids.insert(0, self.product_id)
        self.product_id = product_ids[0] if product_ids else None
        self.product_ids = product_ids
        return self


class IncomingRequestRead(IncomingRequestCreate, ORMModel):
    legacy_message_number: str | None = None
    received_date_basis: str = "legacy_or_manual"
    input_snapshot: str | None = None
    version: int
    id: str
    human_confirmed: bool
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime
    updated_at: datetime


class IncomingRequestTriageUpdate(BaseModel):
    triage_status: str = "in_progress"
    safety_relevance: str | None = None
    potential_icsr: str | None = None
    validity_status: str | None = None
    has_identifiable_patient: bool = False
    has_identifiable_reporter: bool = False
    has_suspect_product: bool = False
    has_adverse_event: bool = False
    missing_criteria: str | None = None
    triage_result: str | None = None
    triage_comment: str | None = None
    manual_override: bool = False


class MessageProductSelectionUpdate(BaseModel):
    product_ids: list[str] = Field(default_factory=list)


class IncomingRequestCaseLinkCreate(BaseModel):
    case_id: str
    link_type: str = "manual_link"
    comment: str | None = None


class IncomingRequestCaseLinkRead(ORMModel):
    id: str
    incoming_request_id: str
    case_id: str
    link_type: str
    comment: str | None = None
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime


class SOPCreate(BaseModel):
    sop_code: str
    title: str
    document_type: str = "SOP"
    version: str = "1.0"
    status: str = "Draft"
    process_area: str = "Other"
    owner: str
    reviewer: str | None = None
    approver: str | None = None
    approval_date: date | None = None
    effective_date: date
    next_review_date: date
    revision_reason: str | None = None
    file_path: str | None = None
    file_url: str | None = None
    description: str | None = None
    training_required: bool = False


class SOPRead(SOPCreate, ORMModel):
    id: str
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime
    updated_at: datetime


class LiteratureMonitoringPlanCreate(BaseModel):
    partner_id: str
    product_ids: list[str] = Field(default_factory=list)
    active_substance_id: str | None = None
    monitoring_sources: str
    separate_forms: bool = False
    frequency: Literal["weekly", "monthly", "quarterly", "on_demand"] = "weekly"
    search_strategy: str | None = None
    keywords: str | None = None
    territory: str | None = None
    responsible_user_id: str | None = None
    start_date: date
    end_date: date | None = None
    status: Literal["active", "paused", "archived"] = "active"
    comment: str | None = None


class LiteratureMonitoringPlanRead(LiteratureMonitoringPlanCreate, ORMModel):
    version: int
    id: str
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime
    updated_at: datetime


class LiteratureSearchLogCreate(BaseModel):
    plan_id: str
    product_ids: list[str] = Field(default_factory=list)
    partner_id: str | None = None
    active_substance_id: str | None = None
    search_date: date
    searched_by_user_id: str | None = None
    period_start: date
    period_end: date
    search_source: str
    search_strategy: str | None = None
    publications_found: int = 0
    relevant_publications: int = 0
    result: Literal[
        "nothing_found",
        "potential_icsr",
        "signal",
        "medical_information",
    ] = "nothing_found"
    status: Literal["draft", "completed", "reviewed", "closed"] = "completed"
    summary: str | None = None
    comment: str | None = None


class LiteratureSearchLogRead(LiteratureSearchLogCreate, ORMModel):
    version: int
    id: str
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime
    updated_at: datetime


class LiteratureResultCreate(BaseModel):
    search_log_id: str | None = None
    plan_id: str
    product_ids: list[str] = Field(default_factory=list)
    partner_id: str | None = None
    active_substance_id: str | None = None
    publication_title: str
    authors: str | None = None
    journal_source: str | None = None
    publication_year: int | None = None
    publication_date: date | None = None
    doi: str | None = None
    url: str | None = None
    abstract: str | None = None
    relevance: Literal["not_relevant", "relevant", "needs_assessment"] = "needs_assessment"
    result_type: Literal[
        "potential_icsr",
        "signal",
        "medical_information",
        "safety_information",
        "other",
    ] = "other"
    pv_decision: Literal[
        "no_action",
        "create_icsr",
        "add_to_rmp",
        "add_to_psur",
        "add_to_psmf",
        "discuss_required",
    ] = "no_action"
    processing_status: Literal["new", "under_review", "processed", "closed"] = "new"
    specialist_comment: str | None = None
    article_pdf_document_id: str | None = None
    screenshot_document_id: str | None = None
    linked_case_id: str | None = None
    linked_psur_plan_id: str | None = None
    linked_psmf_component_id: str | None = None
    rmp_reference: str | None = None


class LiteratureResultRead(LiteratureResultCreate, ORMModel):
    version: int
    id: str
    created_by: str | None = None
    updated_by: str | None = None
    created_at: datetime
    updated_at: datetime


class PSMFComponentCreate(BaseModel):
    code: str
    title: str
    component_type: Literal["MAIN_SECTION", "ANNEX"] = "MAIN_SECTION"
    scope: Literal["GLOBAL", "PARTNER_SPECIFIC"] = "GLOBAL"
    partner_id: str | None = None
    description: str | None = None
    status: Literal["draft", "under_review", "approved"] = "draft"
    current_version: str = "0.1"


class PSMFComponentRead(PSMFComponentCreate, ORMModel):
    id: str
    created_at: datetime
    updated_at: datetime


class PSMFComponentVersionCreate(BaseModel):
    component_id: str
    version: str
    content: str
    status: Literal["draft", "under_review", "approved"] = "draft"
    change_summary: str | None = None
    created_by: str | None = None


class PSMFComponentVersionRead(PSMFComponentVersionCreate, ORMModel):
    id: str
    row_version: int
    approved_by: str | None = None
    approved_at: datetime | None = None
    is_locked: bool
    created_at: datetime
    updated_at: datetime


class PSMFContentUpdate(BaseModel):
    content: str
    change_summary: str | None = None


class DashboardStats(BaseModel):
    total_safety_reports: int
    reports_awaiting_triage: int
    total_cases: int
    open_cases: int
    serious_cases: int
    submissions_due: int
    overdue_submissions: int
    total_partners: int
    total_products: int
    active_pv_agreements: int
    open_tasks: int
    overdue_tasks: int
    reconciliations_in_progress: int
    incoming_requests_needing_review: int
    effective_sops: int
    sops_requiring_review: int
    sops_under_approval: int
    sops_review_due_60_days: int


class CaseOverview(BaseModel):
    case: CaseRead
    patients: list[PatientRead] = Field(default_factory=list)
    products: list[CaseProductRead] = Field(default_factory=list)
    reactions: list[ReactionRead] = Field(default_factory=list)
    followups: list[FollowUpRead] = Field(default_factory=list)
    submissions: list[SubmissionRead] = Field(default_factory=list)


class IncomingRequestVersion(BaseModel):
    expected_version: int = Field(gt=0)


class IncomingRequestCaseVersion(IncomingRequestVersion):
    expected_inputs: str = Field(min_length=64, max_length=64)


class IncomingRequestProductsUpdate(MessageProductSelectionUpdate, IncomingRequestVersion):
    pass


class VersionedIncomingRequestTriageUpdate(IncomingRequestTriageUpdate, IncomingRequestVersion):
    pass


class VersionedIncomingRequestCaseLinkCreate(IncomingRequestCaseLinkCreate, IncomingRequestVersion):
    expected_case_version: int = Field(gt=0)
