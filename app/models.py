import uuid
import json
from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    Time,
    UniqueConstraint,
    and_,
    false,
    func,
    or_,
    text,
    true,
)
from sqlalchemy.ext.hybrid import hybrid_method
from sqlalchemy.orm import declared_attr, relationship

from app.database import Base
from app.e2b_r3_identity import transmission_facts, PROFILE as R3_IDENTITY_PROFILE


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


class CommonMixin:
    id = Column(String(36), primary_key=True, default=new_uuid)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )
    is_active = Column(Boolean, default=True, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    deleted_by = Column(String(36), nullable=True)
    delete_reason = Column(Text, nullable=True)
    version = Column(Integer, default=1, nullable=False)

    @declared_attr.directive
    def __mapper_args__(cls):
        # All ORM updates participate, including writes that do not manually
        # increment version. Bulk SQL writes must use an explicit predicate.
        return {"version_id_col": getattr(cls, "row_version", cls.version)}


class Permission(CommonMixin, Base):
    __tablename__ = "tblPermissions"

    permission_code = Column(String(100), unique=True, index=True, nullable=False)
    permission_name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)

    role_permissions = relationship(
        "RolePermission",
        back_populates="permission",
        cascade="all, delete-orphan",
    )


class Role(CommonMixin, Base):
    __tablename__ = "tblRoles"

    role_code = Column(String(100), unique=True, index=True, nullable=False)
    role_name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    is_system = Column(Boolean, default=True, nullable=False)

    user_roles = relationship(
        "UserRole",
        back_populates="role",
        cascade="all, delete-orphan",
    )
    role_permissions = relationship(
        "RolePermission",
        back_populates="role",
        cascade="all, delete-orphan",
    )


class User(CommonMixin, Base):
    __tablename__ = "tblUsers"

    email = Column(String(255), unique=True, index=True, nullable=False)
    # ``email`` is retained as a legacy storage field for existing databases.
    # Authentication and all new user-facing flows use ``login`` instead.
    login = Column(String(100), unique=True, index=True, nullable=True)
    password_hash = Column(String(255), nullable=True)
    full_name = Column(String(255), nullable=True)
    role = Column(String(50), default="viewer", nullable=False, index=True)

    assigned_cases = relationship(
        "Case",
        foreign_keys="Case.assigned_to_user_id",
        back_populates="assigned_to",
    )
    audit_entries = relationship("AuditTrail", back_populates="user")
    user_roles = relationship(
        "UserRole",
        foreign_keys="UserRole.user_id",
        back_populates="user",
        cascade="all, delete-orphan",
    )
    assigned_user_roles = relationship(
        "UserRole",
        foreign_keys="UserRole.assigned_by_user_id",
        back_populates="assigned_by",
    )
    responsible_psur_plans = relationship(
        "PSURPlan",
        foreign_keys="PSURPlan.responsible_user_id",
        back_populates="responsible_user",
    )
    reviewer_psur_plans = relationship(
        "PSURPlan",
        foreign_keys="PSURPlan.reviewer_user_id",
        back_populates="reviewer_user",
    )
    assigned_tasks = relationship(
        "Task",
        foreign_keys="Task.assigned_to_user_id",
        back_populates="assigned_to",
    )


class AuthSession(CommonMixin, Base):
    __tablename__ = "tblAuthSessions"
    __table_args__ = (
        Index("ix_auth_session_user", "user_id"),
        Index("ix_auth_session_expires", "expires_at"),
    )

    user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)
    token_hash = Column(String(64), unique=True, index=True, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)


class OutlookOAuthRequest(Base):
    __tablename__ = "outlook_oauth_requests"
    state_hash = Column(String(64), primary_key=True)
    session_id = Column(String(36), ForeignKey("tblAuthSessions.id"), nullable=False)
    user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)
    verifier = Column(String(128), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    reconciliation_id = Column(String(36), nullable=True)


class UserRole(CommonMixin, Base):
    __tablename__ = "tblUserRoles"
    __table_args__ = (
        UniqueConstraint("user_id", "role_id", name="uq_user_role"),
        Index("ix_user_role_user", "user_id"),
        Index("ix_user_role_role", "role_id"),
    )

    user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)
    role_id = Column(String(36), ForeignKey("tblRoles.id"), nullable=False)
    assigned_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    assigned_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    user = relationship("User", foreign_keys=[user_id], back_populates="user_roles")
    role = relationship("Role", back_populates="user_roles")
    assigned_by = relationship(
        "User",
        foreign_keys=[assigned_by_user_id],
        back_populates="assigned_user_roles",
    )


class RolePermission(CommonMixin, Base):
    __tablename__ = "tblRolePermissions"
    __table_args__ = (
        UniqueConstraint("role_id", "permission_id", name="uq_role_permission"),
        Index("ix_role_permission_role", "role_id"),
        Index("ix_role_permission_permission", "permission_id"),
    )

    role_id = Column(String(36), ForeignKey("tblRoles.id"), nullable=False)
    permission_id = Column(String(36), ForeignKey("tblPermissions.id"), nullable=False)

    role = relationship("Role", back_populates="role_permissions")
    permission = relationship("Permission", back_populates="role_permissions")


class Partner(CommonMixin, Base):
    __tablename__ = "tblPartners"

    partner_code = Column(String(50), unique=True, index=True, nullable=False)
    partner_name = Column(String(255), index=True, nullable=False)
    partner_type = Column(String(50), default="fn", index=True, nullable=False)
    reconciliation_frequency = Column(
        String(50),
        default="not_conducted",
        nullable=False,
    )
    address = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    safety_reports = relationship("SafetyReport", back_populates="partner")
    cases = relationship(
        "Case",
        foreign_keys="Case.partner_id",
        back_populates="partner",
    )
    numbered_cases = relationship(
        "Case",
        foreign_keys="Case.numbering_partner_id",
        back_populates="numbering_partner",
    )
    case_links = relationship("CasePartnerLink", back_populates="partner")
    case_identifiers = relationship("CaseIdentifier", back_populates="partner")
    products = relationship("Product", back_populates="mah_partner")
    contracts = relationship("Contract", back_populates="partner")
    contract_contacts = relationship("ContractContact", back_populates="partner")
    reconciliations = relationship("PartnerReconciliation", back_populates="partner")
    submissions = relationship("Submission", back_populates="recipient_partner")
    psur_partner_requests = relationship("PSURPartnerRequest", back_populates="partner")
    psmf_components = relationship("PSMFComponent", back_populates="partner")
    documents = relationship(
        "Attachment",
        foreign_keys="Attachment.partner_id",
        back_populates="partner",
    )
    incoming_requests = relationship("IncomingRequest", back_populates="partner")
    accounting_periods = relationship("AccountingDataPeriod", back_populates="partner")
    accounting_info = relationship(
        "PartnerAccountingInfo",
        back_populates="partner",
        uselist=False,
        cascade="all, delete-orphan",
    )
    onboarding_wizards = relationship(
        "PartnerOnboardingWizard",
        back_populates="partner",
        cascade="all, delete-orphan",
    )
    product_registration_links = relationship(
        "PartnerProductRegistrationLink",
        back_populates="partner",
        cascade="all, delete-orphan",
    )
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])


class Substance(CommonMixin, Base):
    __tablename__ = "tblSubstances"
    __table_args__ = (
        Index("ix_substance_normalized", "substance_name_normalized"),
        Index("ix_substance_inn", "inn_name"),
        Index("ix_substance_atc", "atc_code"),
        Index("ix_substance_cas", "cas_number"),
    )

    substance_name = Column(String(255), index=True, nullable=False)
    substance_name_normalized = Column(String(255), nullable=True)
    inn_name = Column(String(255), nullable=True)
    cas_number = Column(String(100), nullable=True)
    atc_code = Column(String(50), nullable=True)
    substance_type = Column(String(50), nullable=True)

    product_links = relationship("ProductSubstance", back_populates="substance")
    psur_plans = relationship("PSURPlan", back_populates="active_substance")
    registration_date_entries = relationship(
        "SubstanceRegistrationDate",
        cascade="all, delete-orphan",
        order_by="SubstanceRegistrationDate.registration_date",
    )

    @property
    def international_registration_dates(self) -> list["SubstanceRegistrationDate"]:
        return [row for row in self.registration_date_entries if row.is_shared]


class SubstanceRegistrationDate(Base):
    __tablename__ = "tblSubstanceRegistrationDates"
    __table_args__ = (
        UniqueConstraint("substance_id", "registration_date", name="uq_substance_registration_date"),
    )

    id = Column(String(36), primary_key=True, default=new_uuid)
    substance_id = Column(String(36), ForeignKey("tblSubstances.id"), nullable=False)
    registration_date = Column(Date, nullable=False)
    is_shared = Column(Boolean, nullable=False, default=True, server_default=true())



class DosageForm(Base):
    __tablename__ = "dosage_forms"

    id = Column(Integer, primary_key=True)
    name_ru = Column(Text, nullable=False)
    name_en = Column(Text, nullable=True)
    group_ru = Column(Text, nullable=True)
    group_en = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True, nullable=True)
    sort_order = Column(Integer, nullable=True)
    row_version = Column(Integer, default=1, nullable=False)

    __mapper_args__ = {"version_id_col": row_version}

    products = relationship("Product", back_populates="dosage_form_ref")


class Product(CommonMixin, Base):
    __tablename__ = "tblProducts"
    __table_args__ = (
        Index("ix_product_name_normalized", "product_name_normalized"),
        Index("ix_product_authorization", "authorization_number"),
        Index("ix_product_auth_country", "authorization_country_code"),
        Index("ix_product_company", "is_company_product"),
    )

    product_code = Column(String(50), unique=True, index=True, nullable=False)
    product_name = Column(String(255), index=True, nullable=False)
    product_name_normalized = Column(String(255), nullable=True)
    product_name_en = Column(String(255), nullable=True)
    foreign_trade_names = Column(JSON, nullable=False, default=list, server_default=text("'[]'"))
    dosage_form = Column(String(100), nullable=True)
    dosage_form_id = Column(Integer, ForeignKey("dosage_forms.id"), nullable=True)
    international_registration_date_id = Column(
        String(36),
        ForeignKey("tblSubstanceRegistrationDates.id", name="fk_product_registration_date"),
        index=True,
        nullable=True,
    )
    strength = Column(String(100), nullable=True)
    route = Column(String(100), nullable=True)
    mah_partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True)
    authorization_number = Column(String(100), nullable=True)
    authorization_country_code = Column(String(2), nullable=True)
    authorization_status = Column(String(50), nullable=True)
    rmp_not_previously_developed = Column(Boolean, nullable=False, default=False, server_default=false())
    psur_not_previously_developed = Column(Boolean, nullable=False, default=False, server_default=false())
    comment = Column(Text, nullable=True)
    is_company_product = Column(Boolean, default=True, nullable=False)
    pv_contract_not_applicable = Column(Boolean, nullable=False, default=False, server_default=false())
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    mah_partner = relationship("Partner", back_populates="products")
    contracts = relationship("Contract", back_populates="product")
    registration_certificates = relationship(
        "ProductRegistrationCertificate",
        back_populates="product",
        cascade="all, delete-orphan",
        order_by="ProductRegistrationCertificate.registration_date.desc(), ProductRegistrationCertificate.created_at.desc()",
    )
    partner_registration_links = relationship(
        "PartnerProductRegistrationLink",
        back_populates="product",
        cascade="all, delete-orphan",
    )
    contract_links = relationship(
        "ContractProduct",
        back_populates="product",
        cascade="all, delete-orphan",
    )
    substance_links = relationship(
        "ProductSubstance",
        back_populates="product",
        cascade="all, delete-orphan",
    )
    case_products = relationship("CaseProduct", back_populates="product")
    psur_plans = relationship("PSURPlan", back_populates="product")
    psur_products = relationship("PSURProduct", back_populates="product")
    documents = relationship(
        "Attachment",
        foreign_keys="Attachment.product_id",
        back_populates="product",
    )
    incoming_requests = relationship("IncomingRequest", back_populates="product")
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    dosage_form_ref = relationship("DosageForm", back_populates="products")
    registration_date_choice = relationship("SubstanceRegistrationDate")

    @property
    def international_registration_date(self) -> date | None:
        choice = self.registration_date_choice
        return choice.registration_date if choice else None


    def dosage_form_name(self, language: str = "ru") -> str:
        if self.dosage_form_ref:
            if language == "en":
                return self.dosage_form_ref.name_en or self.dosage_form_ref.name_ru or ""
            return self.dosage_form_ref.name_ru or self.dosage_form_ref.name_en or ""
        return self.dosage_form or ""

    @property
    def dosage_form_name_ru(self) -> str:
        return self.dosage_form_name("ru")

    @property
    def dosage_form_name_en(self) -> str:
        return self.dosage_form_name("en")


class ProductRegistrationCertificate(CommonMixin, Base):
    __tablename__ = "tblProductRegistrationCertificates"
    __table_args__ = (
        UniqueConstraint("product_id", "registration_number", name="uq_product_registration_number"),
        Index("ix_product_registration_product", "product_id"),
        Index("ix_product_registration_number", "registration_number"),
        Index("ix_product_registration_status", "status"),
    )

    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=False)
    registration_number = Column(String(100), nullable=False)
    replaces_registration_id = Column(
        String(36), ForeignKey("tblProductRegistrationCertificates.id", name="fk_registration_replaces"), index=True,
    )
    registration_date = Column(Date, nullable=True)
    valid_until = Column(Date, nullable=True)
    status = Column(String(50), default="active", nullable=False)
    holder = Column(String(255), nullable=True)
    country_code = Column(String(2), nullable=True)
    dosage_form = Column(String(100), nullable=True)
    strength = Column(String(100), nullable=True)
    comment = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    product = relationship("Product", back_populates="registration_certificates")
    replaces_registration = relationship("ProductRegistrationCertificate", remote_side="ProductRegistrationCertificate.id")
    partner_links = relationship(
        "PartnerProductRegistrationLink",
        back_populates="registration_certificate",
    )
    documents = relationship(
        "Attachment",
        foreign_keys="Attachment.registration_certificate_id",
        back_populates="registration_certificate",
    )
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])


class Contract(CommonMixin, Base):
    __tablename__ = "tblContracts"
    __table_args__ = (
        Index("ix_contract_partner_product", "partner_id", "product_id"),
        Index("ix_contract_parent_contract", "parent_contract_id"),
        Index("ix_contract_valid_until", "valid_until"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False, index=True)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=True, index=True)
    parent_contract_id = Column(String(36), ForeignKey("tblContracts.id"), nullable=True)
    contract_type = Column(String(100), nullable=False, index=True)
    contract_number = Column(String(100), nullable=False, index=True)
    content_kind = Column(String(40), nullable=True)
    additional_content_kinds = Column(JSON(none_as_null=True), nullable=True)
    subject = Column(Text, nullable=True)
    financial_terms = Column(Text, nullable=True)
    is_financial_revision = Column(Boolean, nullable=False, default=False, server_default=false())
    contract_date = Column(Date, nullable=False)
    valid_until = Column(Date, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    partner = relationship("Partner", back_populates="contracts")
    product = relationship("Product", back_populates="contracts")
    product_links = relationship(
        "ContractProduct",
        back_populates="contract",
        cascade="all, delete-orphan",
    )
    parent_contract = relationship(
        "Contract",
        remote_side="Contract.id",
        back_populates="additional_agreements",
        foreign_keys=[parent_contract_id],
    )
    additional_agreements = relationship(
        "Contract",
        back_populates="parent_contract",
        foreign_keys="Contract.parent_contract_id",
    )
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    accounting_periods = relationship("AccountingDataPeriod", back_populates="contract")
    accounting_tariffs = relationship(
        "ContractAccountingTariff",
        back_populates="contract",
        cascade="all, delete-orphan",
    )
    partner_product_registration_links = relationship(
        "PartnerProductRegistrationLink",
        back_populates="contract",
    )

    @property
    def is_current(self) -> bool:
        return self.is_active and self.covers_date(date.today())

    @hybrid_method
    def covers_date(self, day: date) -> bool:
        return self.contract_date <= day and (self.valid_until is None or day <= self.valid_until)

    @covers_date.expression
    def covers_date(cls, day: date):
        return and_(cls.contract_date <= day, or_(cls.valid_until.is_(None), cls.valid_until >= day))

    @property
    def content_kinds(self) -> list[str]:
        primary = [self.content_kind] if self.content_kind else []
        return primary + (self.additional_content_kinds or [])

    @property
    def linked_products(self) -> list["Product"]:
        products = [
            link.product
            for link in self.product_links
            if not link.is_deleted and link.product
        ]
        if not products and self.product:
            return [self.product]
        return products

    @property
    def product_ids(self) -> list[str]:
        product_ids = [self.product_id] if self.product_id else []
        for link in self.product_links:
            if not link.is_deleted and link.product_id and link.product_id not in product_ids:
                product_ids.append(link.product_id)
        return product_ids


class ContractProduct(CommonMixin, Base):
    __tablename__ = "tblContractProducts"
    __table_args__ = (
        UniqueConstraint("contract_id", "product_id", name="uq_contract_product"),
        Index("ix_contract_product_contract", "contract_id"),
        Index("ix_contract_product_product", "product_id"),
    )

    contract_id = Column(String(36), ForeignKey("tblContracts.id"), nullable=False)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=False)

    contract = relationship("Contract", back_populates="product_links")
    product = relationship("Product", back_populates="contract_links")


class PartnerProductRegistrationLink(CommonMixin, Base):
    __tablename__ = "tblPartnerProductRegistrationLinks"
    __table_args__ = (
        UniqueConstraint(
            "partner_id",
            "product_id",
            "registration_certificate_id",
            "contract_id",
            "partner_role",
            name="uq_partner_product_registration_role",
        ),
        Index("ix_partner_product_registration_partner", "partner_id"),
        Index("ix_partner_product_registration_product", "product_id"),
        Index("ix_partner_product_registration_certificate", "registration_certificate_id"),
        Index("ix_partner_product_registration_contract", "contract_id"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=False)
    registration_certificate_id = Column(
        String(36),
        ForeignKey("tblProductRegistrationCertificates.id"),
        nullable=True,
    )
    contract_id = Column(String(36), ForeignKey("tblContracts.id"), nullable=True)
    partner_role = Column(String(100), default="mah", nullable=False)
    comment = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    partner = relationship("Partner", back_populates="product_registration_links")
    product = relationship("Product", back_populates="partner_registration_links")
    registration_certificate = relationship(
        "ProductRegistrationCertificate",
        back_populates="partner_links",
    )
    contract = relationship(
        "Contract",
        back_populates="partner_product_registration_links",
    )
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])


class PartnerOnboardingWizard(CommonMixin, Base):
    __tablename__ = "tblPartnerOnboardingWizards"
    __table_args__ = (
        Index("ix_partner_onboarding_partner", "partner_id"),
        Index("ix_partner_onboarding_status", "status"),
        Index("ix_partner_onboarding_user", "user_id"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True)
    current_step = Column(Integer, default=1, nullable=False)
    completed_steps = Column(Text, default="", nullable=False)
    status = Column(String(50), default="draft", nullable=False)
    user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    partner = relationship("Partner", back_populates="onboarding_wizards")
    user = relationship("User")


class ContractContact(CommonMixin, Base):
    __tablename__ = "tblContractContacts"
    __table_args__ = (
        UniqueConstraint("partner_id", "email", name="uq_contract_contact_partner_email"),
        Index("ix_contract_contact_partner", "partner_id"),
        Index("ix_contract_contact_current", "is_current"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True, index=True)
    display_name = Column(String(255), nullable=True)
    country = Column(String(100), nullable=True)
    last_name = Column(String(100), nullable=True, index=True)
    first_name = Column(String(100), nullable=True)
    patronymic = Column(String(100), nullable=True)
    email = Column(String(255), nullable=True)
    position = Column(String(255), nullable=True)
    mobile_phone = Column(String(100), nullable=True)
    work_phone = Column(String(100), nullable=True)
    extension_phone = Column(String(50), nullable=True)
    company_website = Column(String(255), nullable=True)
    address = Column(Text, nullable=True)
    is_current = Column(Boolean, default=True, nullable=False)
    is_pv_contact = Column(Boolean, default=True, nullable=False)
    is_reconciliation_recipient = Column(Boolean, default=True, nullable=False)
    cc_reconciliation = Column(Boolean, default=False, nullable=False)
    is_primary = Column(Boolean, default=False, nullable=False)
    is_billing_contact = Column(Boolean, default=False, nullable=False)
    contact_type = Column(String(100), default="pv", nullable=True)
    comments = Column(Text, nullable=True)

    partner = relationship("Partner", back_populates="contract_contacts")
    psur_partner_requests = relationship("PSURPartnerRequest", back_populates="contact_person")

    @property
    def known_name(self) -> str | None:
        return self.display_name or " ".join(
            value for value in (self.last_name, self.first_name, self.patronymic) if value
        ) or None

    @property
    def full_name(self) -> str:
        return self.known_name or self.email or self.mobile_phone or self.work_phone or "Контакт"


class AccountingService(Base):
    __tablename__ = "tblAccountingServices"

    id = Column(String(36), primary_key=True, default=new_uuid)
    name = Column(String(500), nullable=False, unique=True, index=True)
    default_unit = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    sort_order = Column(Integer, default=0, nullable=False)

    lines = relationship("AccountingDataLine", back_populates="service")
    tariffs = relationship("ContractAccountingTariff", back_populates="service")


class AccountingDataPeriod(CommonMixin, Base):
    __tablename__ = "tblAccountingDataPeriods"
    __table_args__ = (
        UniqueConstraint("partner_id", "contract_id", "year", "quarter", name="uq_accounting_period_contract_quarter"),
        Index("ix_accounting_period_partner", "partner_id"),
        Index("ix_accounting_period_contract", "contract_id"),
        Index("ix_accounting_period_status", "status"),
        Index("ix_accounting_period_year_quarter", "year", "quarter"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False)
    contract_id = Column(String(36), ForeignKey("tblContracts.id"), nullable=False)
    year = Column(Integer, nullable=False)
    quarter = Column(Integer, nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    status = Column(String(50), default="draft", nullable=False, index=True)
    responsible_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    prepared_at = Column(DateTime(timezone=True), nullable=True)
    sent_to_accounting_at = Column(DateTime(timezone=True), nullable=True)
    total_contract_amount = Column(Float, default=0, nullable=False)
    comment = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    partner = relationship("Partner", back_populates="accounting_periods")
    contract = relationship("Contract", back_populates="accounting_periods")
    responsible_user = relationship("User", foreign_keys=[responsible_user_id])
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    lines = relationship(
        "AccountingDataLine",
        back_populates="accounting_period",
        cascade="all, delete-orphan",
    )


class AccountingDataLine(CommonMixin, Base):
    __tablename__ = "tblAccountingDataLines"
    __table_args__ = (
        Index("ix_accounting_line_period", "accounting_period_id"),
        Index("ix_accounting_line_service", "service_id"),
        Index("ix_accounting_line_object", "object_type", "object_id"),
    )

    accounting_period_id = Column(String(36), ForeignKey("tblAccountingDataPeriods.id"), nullable=False)
    service_id = Column(String(36), ForeignKey("tblAccountingServices.id"), nullable=False)
    object_type = Column(String(100), nullable=True)
    object_id = Column(String(36), nullable=True)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=True)
    active_substance_id = Column(String(36), ForeignKey("tblSubstances.id"), nullable=True)
    product_or_inn = Column(String(500), nullable=True)
    quantity = Column(Float, nullable=False)
    unit = Column(String(100), nullable=False)
    contract_price = Column(Float, nullable=False)
    contract_amount = Column(Float, nullable=False)
    source = Column(Text, nullable=True)
    comment = Column(Text, nullable=True)

    accounting_period = relationship("AccountingDataPeriod", back_populates="lines")
    service = relationship("AccountingService", back_populates="lines")
    product = relationship("Product")
    active_substance = relationship("Substance")


class ContractAccountingTariff(CommonMixin, Base):
    __tablename__ = "tblContractAccountingTariffs"
    __table_args__ = (
        UniqueConstraint("contract_id", "service_id", name="uq_contract_accounting_tariff_service"),
        Index("ix_accounting_tariff_partner", "partner_id"),
        Index("ix_accounting_tariff_contract", "contract_id"),
        Index("ix_accounting_tariff_service", "service_id"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False)
    contract_id = Column(String(36), ForeignKey("tblContracts.id"), nullable=False)
    service_id = Column(String(36), ForeignKey("tblAccountingServices.id"), nullable=False)
    unit = Column(String(100), nullable=False)
    price = Column(Float, nullable=False)
    comment = Column(Text, nullable=True)

    partner = relationship("Partner")
    contract = relationship("Contract", back_populates="accounting_tariffs")
    service = relationship("AccountingService", back_populates="tariffs")


class PartnerAccountingInfo(CommonMixin, Base):
    __tablename__ = "tblPartnerAccountingInfo"
    __table_args__ = (
        UniqueConstraint("partner_id", name="uq_partner_accounting_info_partner"),
        Index("ix_partner_accounting_info_partner", "partner_id"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False)
    legal_entity_name = Column(String(500), nullable=True)
    inn = Column(String(20), nullable=True)
    kpp = Column(String(20), nullable=True)
    billing_contact_name = Column(String(255), nullable=True)
    billing_email = Column(String(255), nullable=True)
    comment = Column(Text, nullable=True)

    partner = relationship("Partner", back_populates="accounting_info")


class PartnerReconciliation(CommonMixin, Base):
    __tablename__ = "tblPartnerReconciliations"
    __table_args__ = (
        Index("ix_partner_reconciliation_period", "partner_id", "period_start", "period_end"),
        Index("ix_partner_reconciliation_status", "reconciliation_status"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False, index=True)
    contact_id = Column(String(36), ForeignKey("tblContractContacts.id"), nullable=True)
    reconciliation_date = Column(Date, default=date.today, nullable=False)
    period_start = Column(Date, nullable=False)
    period_end = Column(Date, nullable=False)
    reconciliation_type = Column(String(100), default="periodic", nullable=False)
    language = Column(String(2), default="ru", nullable=False)
    reconciliation_status = Column(String(50), default="draft", index=True, nullable=False)
    prepared_by = Column(String(255), nullable=True)
    contact_name = Column(String(255), nullable=True)
    contact_email = Column(String(255), nullable=True)
    products = Column(Text, nullable=True)
    document_path = Column(String(500), nullable=True)
    document_filename = Column(String(255), nullable=True)
    document_format = Column(String(20), default="xlsx", nullable=True)
    email_subject = Column(String(500), nullable=True)
    email_body = Column(Text, nullable=True)
    email_to = Column(Text, nullable=True)
    email_cc = Column(Text, nullable=True)
    outlook_message_id = Column(String(255), nullable=True)
    outlook_draft_web_link = Column(String(1000), nullable=True)
    outlook_status = Column(String(50), default="not_created", nullable=False)
    outlook_error = Column(Text, nullable=True)
    sent_date = Column(Date, nullable=True)
    response_date = Column(Date, nullable=True)
    discrepancy_description = Column(Text, nullable=True)
    document_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=True)
    generated_at = Column(DateTime(timezone=True), nullable=True)
    draft_created_at = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    our_case_count = Column(Integer, default=0, nullable=False)
    partner_case_count = Column(Integer, default=0, nullable=False)
    matched_count = Column(Integer, default=0, nullable=False)
    discrepancy_count = Column(Integer, default=0, nullable=False)
    confirmed_by_user = Column(String(255), nullable=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    comments = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    partner = relationship("Partner", back_populates="reconciliations")
    contact = relationship("ContractContact")
    response_document = relationship("Attachment", foreign_keys=[document_id])
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    items = relationship(
        "PartnerReconciliationItem",
        back_populates="reconciliation",
        cascade="all, delete-orphan",
    )


class PartnerReconciliationItem(CommonMixin, Base):
    __tablename__ = "tblPartnerReconciliationItems"
    __table_args__ = (
        Index("ix_reconciliation_item_reconciliation", "reconciliation_id"),
        Index("ix_reconciliation_item_status", "reconciliation_status"),
        Index("ix_reconciliation_item_source", "source_side"),
    )

    reconciliation_id = Column(
        String(36),
        ForeignKey("tblPartnerReconciliations.id"),
        nullable=False,
        index=True,
    )
    internal_case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True)
    partner_case_id = Column(String(100), nullable=True, index=True)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=True)
    source_side = Column(String(50), nullable=False, index=True)
    case_type = Column(String(50), default="initial", nullable=False)
    receipt_date_our_company = Column(Date, nullable=True)
    receipt_date_partner = Column(Date, nullable=True)
    transfer_date_our_company = Column(Date, nullable=True)
    transfer_date_partner = Column(Date, nullable=True)
    adverse_event = Column(Text, nullable=True)
    seriousness = Column(String(50), nullable=True)
    reconciliation_status = Column(String(100), default="requires_review", nullable=False)
    match_confidence = Column(Float, nullable=True)
    match_method = Column(String(100), nullable=True)
    reviewer_comment = Column(Text, nullable=True)
    confirmed_by_user = Column(String(255), nullable=True)
    discrepancy_flag = Column(Boolean, default=False, nullable=False)
    discrepancy_comment = Column(Text, nullable=True)
    internal_case_number = Column(String(100), nullable=True)
    partner_case_number = Column(String(100), nullable=True)
    partner_name = Column(String(255), nullable=True)
    product_name = Column(String(255), nullable=True)
    active_substance = Column(String(255), nullable=True)
    patient = Column(String(255), nullable=True)
    country = Column(String(2), nullable=True)
    source_type = Column(String(100), nullable=True)
    short_description = Column(Text, nullable=True)
    linked_item_id = Column(String(36), nullable=True)

    reconciliation = relationship("PartnerReconciliation", back_populates="items")
    internal_case = relationship("Case")
    product = relationship("Product")


class ProductSubstance(CommonMixin, Base):
    __tablename__ = "tblProductSubstances"
    __table_args__ = (
        UniqueConstraint("product_id", "substance_id", name="uq_product_substance"),
    )

    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=False)
    substance_id = Column(String(36), ForeignKey("tblSubstances.id"), nullable=False)
    substance_role = Column(String(50), default="active", nullable=False)
    strength_value = Column(String(50), nullable=True)
    strength_unit = Column(String(50), nullable=True)
    is_primary = Column(Boolean, default=True, nullable=False)

    product = relationship("Product", back_populates="substance_links")
    substance = relationship("Substance", back_populates="product_links")


class SafetyReport(CommonMixin, Base):
    __tablename__ = "tblSafetyReports"
    __table_args__ = (
        Index("ix_safety_report_triage_date", "triage_status", "received_date"),
    )

    safety_report_number = Column(String(50), unique=True, index=True, nullable=False)
    received_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    received_date = Column(Date, index=True, nullable=True)
    received_time = Column(Time, nullable=True)
    source_type = Column(String(50), index=True, nullable=True)
    message_direction = Column(
        String(50),
        default="needs_review",
        nullable=False,
        index=True,
    )
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), index=True, nullable=True)
    sender_contact_id = Column(String(36), ForeignKey("tblContractContacts.id"), nullable=True, index=True)
    sender_name = Column(String(255), nullable=True)
    sender_email = Column(String(255), nullable=True)
    sender_phone = Column(String(100), nullable=True)
    reporter_contact_id = Column(String(36), ForeignKey("tblContractContacts.id"), nullable=True, index=True)
    reporter_same_as_sender = Column(Boolean, default=False, nullable=False)
    reporter_unknown = Column(Boolean, default=False, nullable=False)
    reporter_name = Column(String(255), nullable=True)
    reporter_email = Column(String(255), nullable=True)
    reporter_phone = Column(String(100), nullable=True)
    reporter_country_code = Column(String(2), nullable=True)
    raw_subject = Column(String(500), nullable=True)
    raw_text = Column(Text, nullable=True)
    original_text = Column(Text, nullable=True)
    triage_status = Column(String(50), default="new", index=True, nullable=False)
    triage_comment = Column(Text, nullable=True)
    triaged_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    triaged_at = Column(DateTime(timezone=True), nullable=True)
    case_id = Column(String(36), index=True, nullable=True)
    is_valid_icsr = Column(Boolean, default=False, nullable=False)
    minimum_criteria_patient = Column(Boolean, default=False, nullable=False)
    minimum_criteria_reporter = Column(Boolean, default=False, nullable=False)
    minimum_criteria_product = Column(Boolean, default=False, nullable=False)
    minimum_criteria_event = Column(Boolean, default=False, nullable=False)
    import_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True, index=True)
    import_item_id = Column(String(36), ForeignKey("tblE2BImportItems.id"), nullable=True, index=True)
    e2b_message_identifier = Column(String(255), nullable=True, index=True)
    e2b_message_version = Column(String(50), nullable=True)
    e2b_followup_type = Column(String(100), nullable=True)
    source_checksum_sha256 = Column(String(64), nullable=True, index=True)
    creation_token = Column(String(36), unique=True, nullable=True)
    content_fingerprint = Column(String(64), nullable=True, index=True)
    intake_enabled = Column(Boolean, default=False, nullable=False)

    partner = relationship("Partner", back_populates="safety_reports")
    triaged_by = relationship("User", foreign_keys=[triaged_by_user_id])
    sender_contact = relationship("ContractContact", foreign_keys=[sender_contact_id])
    reporter_contact = relationship("ContractContact", foreign_keys=[reporter_contact_id])
    processing_routes = relationship("SafetyReportRoute", back_populates="report", cascade="all, delete-orphan")
    case = relationship(
        "Case",
        back_populates="safety_report",
        foreign_keys="Case.safety_report_id",
        uselist=False,
    )
    attachments = relationship("Attachment", back_populates="safety_report")
    product_links = relationship(
        "SafetyReportProduct",
        back_populates="safety_report",
        cascade="all, delete-orphan",
        order_by="SafetyReportProduct.created_at, SafetyReportProduct.id",
    )
    e2b_import_batch = relationship(
        "E2BImportBatch",
        foreign_keys=[import_batch_id],
        back_populates="safety_reports",
    )
    e2b_import_item = relationship("E2BImportItem", foreign_keys=[import_item_id])
    e2b_transmissions = relationship("E2BTransmission", back_populates="safety_report")

    @property
    def e2b_source_facts(self):
        return transmission_facts(self.e2b_transmissions)

    @property
    def product_ids(self) -> list[str]:
        product_ids: list[str] = []
        for link in self.product_links:
            if not link.is_deleted and link.product_id and link.product_id not in product_ids:
                product_ids.append(link.product_id)
        return product_ids

    @property
    def linked_products(self) -> list["Product"]:
        return [
            link.product
            for link in self.product_links
            if not link.is_deleted and link.product
        ]

    @property
    def product_names(self) -> list[str]:
        names: list[str] = []
        for link in self.product_links:
            if link.is_deleted:
                continue
            name = link.reported_product_name or (
                link.product.product_name if link.product else None
            )
            if name and name not in names:
                names.append(name)
        return names


class SafetyReportRoute(CommonMixin, Base):
    __tablename__ = "tblSafetyReportRoutes"
    __table_args__ = (
        UniqueConstraint("safety_report_id", "route_kind", name="uq_safety_report_route_kind"),
        CheckConstraint("route_kind IN ('quality', 'other', 'medical', 'pv')", name="ck_safety_report_route_kind"),
    )
    safety_report_id = Column(String(36), ForeignKey("tblSafetyReports.id"), nullable=False, index=True)
    route_kind = Column(String(20), nullable=False)
    route_number = Column(String(100), nullable=False, unique=True)
    details = Column(JSON, nullable=False, default=dict)
    report = relationship("SafetyReport", back_populates="processing_routes")
    document_links = relationship("SafetyReportRouteDocument", back_populates="route", cascade="all, delete-orphan")


class SafetyReportRouteDocument(CommonMixin, Base):
    __tablename__ = "tblSafetyReportRouteDocuments"
    __table_args__ = (UniqueConstraint("route_id", "attachment_id", name="uq_safety_report_route_document"),)
    route_id = Column(String(36), ForeignKey("tblSafetyReportRoutes.id"), nullable=False, index=True)
    attachment_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=False, index=True)
    route = relationship("SafetyReportRoute", back_populates="document_links")
    attachment = relationship("Attachment")


class SafetyReportProduct(CommonMixin, Base):
    __tablename__ = "tblSafetyReportProducts"
    __table_args__ = (
        CheckConstraint(
            "product_id IS NOT NULL OR reported_product_name IS NOT NULL",
            name="ck_safety_report_product_reference",
        ),
        UniqueConstraint(
            "safety_report_id",
            "product_id",
            name="uq_safety_report_product",
        ),
        Index("ix_safety_report_product_report", "safety_report_id"),
        Index("ix_safety_report_product_product", "product_id"),
    )

    safety_report_id = Column(
        String(36),
        ForeignKey("tblSafetyReports.id"),
        nullable=False,
    )
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=True)
    reported_product_name = Column(String(255), nullable=True)
    drug_role = Column(String(50), default="suspect", nullable=False)

    safety_report = relationship("SafetyReport", back_populates="product_links")
    product = relationship("Product")


class CaseNumberCounter(CommonMixin, Base):
    __tablename__ = "tblCaseNumberCounters"
    __table_args__ = (
        UniqueConstraint(
            "scope_key",
            "numbering_year",
            name="uq_case_number_counter_scope_year",
        ),
    )

    scope_key = Column(String(64), nullable=False, index=True)
    numbering_year = Column(Integer, nullable=False, index=True)
    last_value = Column(Integer, nullable=False, default=0)


class Case(CommonMixin, Base):
    __tablename__ = "tblCases"
    __table_args__ = (
        UniqueConstraint(
            "numbering_scope",
            "numbering_year",
            "numbering_sequence",
            name="uq_case_number_scope_year_sequence",
        ),
        Index("ix_case_status_due", "workflow_status", "due_date"),
        Index("ix_case_seriousness_received", "seriousness", "initial_received_date"),
        Index("uq_case_e2b_sender_local", "e2b_sender_scope", "local_sender_case_id", unique=True),
    )

    case_number = Column(String(50), index=True, nullable=False)
    worldwide_case_id = Column(String(100), unique=True, index=True, nullable=True)
    safety_report_id = Column(
        String(36),
        ForeignKey("tblSafetyReports.id"),
        unique=True,
        nullable=True,
    )
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), index=True, nullable=True)
    numbering_partner_id = Column(
        String(36),
        ForeignKey("tblPartners.id"),
        index=True,
        nullable=True,
    )
    numbering_scope = Column(String(64), index=True, nullable=True)
    numbering_year = Column(Integer, index=True, nullable=True)
    numbering_sequence = Column(Integer, nullable=True)
    number_is_provisional = Column(Boolean, default=False, nullable=False, index=True)
    case_version = Column(Integer, default=1, nullable=False)
    case_type = Column(String(50), nullable=True)
    report_type = Column(String(50), nullable=True)
    initial_received_date = Column(Date, index=True, nullable=True)
    latest_received_date = Column(Date, index=True, nullable=True)
    country_of_occurrence = Column(String(2), index=True, nullable=True)
    seriousness = Column(String(50), index=True, nullable=True)
    seriousness_criteria = Column(JSON, nullable=True)
    listedness = Column(String(50), nullable=True)
    expectedness = Column(String(50), nullable=True)
    case_outcome = Column(String(100), nullable=True)
    narrative = Column(Text, nullable=True)
    company_comment = Column(Text, nullable=True)
    medical_review_comment = Column(Text, nullable=True)
    local_sender_case_id = Column(String(255), nullable=True, index=True)
    # NULL means unverified interpretation, not an invalid historical record.
    e2b_identity_profile = Column(String(64), nullable=True)
    e2b_sender_scope = Column(Text, nullable=True)
    source_country_code = Column(String(2), nullable=True)
    data_review_status = Column(String(100), nullable=True)
    e2b_import_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True, index=True)
    workflow_status = Column(String(50), default="new", index=True, nullable=False)
    assigned_to_user_id = Column(String(36), ForeignKey("tblUsers.id"), index=True, nullable=True)
    due_date = Column(Date, nullable=True)
    is_locked = Column(Boolean, default=False, nullable=False)
    locked_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    locked_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    safety_report = relationship(
        "SafetyReport",
        back_populates="case",
        foreign_keys=[safety_report_id],
    )
    partner = relationship("Partner", foreign_keys=[partner_id], back_populates="cases")
    numbering_partner = relationship(
        "Partner",
        foreign_keys=[numbering_partner_id],
        back_populates="numbered_cases",
    )
    assigned_to = relationship(
        "User",
        foreign_keys=[assigned_to_user_id],
        back_populates="assigned_cases",
    )
    locked_by = relationship("User", foreign_keys=[locked_by_user_id])
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    patients = relationship("Patient", back_populates="case", cascade="all, delete-orphan")
    case_products = relationship(
        "CaseProduct",
        back_populates="case",
        cascade="all, delete-orphan",
    )
    reactions = relationship("Reaction", back_populates="case", cascade="all, delete-orphan")
    followups = relationship("FollowUp", back_populates="case", cascade="all, delete-orphan")
    attachments = relationship("Attachment", back_populates="case")
    submissions = relationship("Submission", back_populates="case")
    audit_entries = relationship("AuditTrail", back_populates="case")
    psur_cases = relationship("PSURCase", back_populates="case")
    incoming_requests = relationship("IncomingRequest", back_populates="case")
    incoming_request_links = relationship(
        "IncomingRequestCaseLink",
        back_populates="case",
    )
    e2b_import_batch = relationship(
        "E2BImportBatch",
        foreign_keys=[e2b_import_batch_id],
        back_populates="cases",
    )
    e2b_transmissions = relationship("E2BTransmission", back_populates="case")
    literature_references = relationship(
        "CaseLiteratureReference",
        back_populates="case",
        cascade="all, delete-orphan",
    )
    narratives = relationship(
        "CaseNarrative",
        back_populates="case",
        cascade="all, delete-orphan",
    )
    partner_links = relationship(
        "CasePartnerLink",
        back_populates="case",
        cascade="all, delete-orphan",
    )
    identifiers = relationship(
        "CaseIdentifier",
        back_populates="case",
        cascade="all, delete-orphan",
        order_by="CaseIdentifier.received_date, CaseIdentifier.created_at",
    )

    @property
    def numbering_partner_code(self) -> str:
        if self.number_is_provisional or not self.numbering_partner_id:
            return "UNASSIGNED"
        code = (self.numbering_partner.partner_code if self.numbering_partner else "") or ""
        return code.strip() or f"PARTNER{self.numbering_partner_id}"

    @property
    def e2b_source_facts(self):
        return transmission_facts(self.e2b_transmissions)

    @property
    def full_case_code(self) -> str:
        number = (self.case_number or "").strip()
        if self.number_is_provisional or not self.numbering_partner_id:
            return number if number.startswith("UNASSIGNED-") else f"UNASSIGNED-{number}"
        return f"{self.numbering_partner_code}-{number}"

    @property
    def numbering_warning(self) -> str | None:
        if self.number_is_provisional or not self.numbering_partner_id:
            return "Партнёр не выбран"
        if not self.numbering_partner or not (self.numbering_partner.partner_code or "").strip():
            return "Код партнёра не заполнен"
        return None

    @property
    def primary_external_identifier(self) -> str | None:
        primary = next(
            (
                row.identifier_value
                for row in self.identifiers
                if not row.is_deleted
                and row.is_primary
                and row.identifier_type != "previous_internal_number"
            ),
            None,
        )
        if primary:
            return primary
        return next(
            (
                row.identifier_value
                for row in self.identifiers
                if not row.is_deleted and row.identifier_type != "previous_internal_number"
            ),
            None,
        )

    @property
    def additional_case_numbers(self) -> str:
        return "; ".join(
            row.identifier_value
            for row in self.identifiers
            if not row.is_deleted and row.identifier_type != "previous_internal_number"
        )

    @property
    def version_label(self) -> str:
        return "Initial" if self.case_version <= 1 else f"F{self.case_version - 1:02d}"


class CasePartnerLink(CommonMixin, Base):
    __tablename__ = "tblCasePartnerLinks"
    __table_args__ = (
        UniqueConstraint("case_id", "partner_id", name="uq_case_partner_link"),
        Index("ix_case_partner_link_case", "case_id"),
        Index("ix_case_partner_link_partner", "partner_id"),
    )

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False)
    relationship_type = Column(String(50), default="related", nullable=False)

    case = relationship("Case", back_populates="partner_links")
    partner = relationship("Partner", back_populates="case_links")


class CaseIdentifier(CommonMixin, Base):
    __tablename__ = "tblCaseIdentifiers"
    __table_args__ = (
        Index("ix_case_identifier_case", "case_id"),
        Index(
            "ix_case_identifier_partner_value",
            "partner_id",
            "identifier_value",
        ),
    )

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False)
    identifier_value = Column(String(255), nullable=False, index=True)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True)
    organization_name = Column(String(255), nullable=True)
    identifier_type = Column(String(100), default="partner_case_number", nullable=False)
    received_date = Column(Date, nullable=True)
    is_primary = Column(Boolean, default=False, nullable=False)

    case = relationship("Case", back_populates="identifiers")
    partner = relationship("Partner", back_populates="case_identifiers")


class PSURPlan(CommonMixin, Base):
    __tablename__ = "tblPSURPlans"
    __table_args__ = (
        Index("ix_psur_plan_substance_status", "active_substance_id", "status"),
        Index("ix_psur_plan_product_period", "product_id", "reporting_period_start", "reporting_period_end"),
        Index("ix_psur_plan_due", "due_date_submission"),
    )

    id = Column("psur_plan_id", String(36), primary_key=True, default=new_uuid)
    active_substance_id = Column(
        String(36),
        ForeignKey("tblSubstances.id"),
        nullable=False,
        index=True,
    )
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=True, index=True)
    psur_type = Column(String(50), default="PSUR", nullable=False, index=True)
    reporting_period_start = Column(Date, nullable=True, index=True)
    reporting_period_end = Column(Date, nullable=True, index=True)
    data_lock_point = Column(Date, nullable=True, index=True)
    due_date_internal = Column(Date, nullable=True, index=True)
    due_date_submission = Column(Date, nullable=True, index=True)
    frequency = Column(String(50), nullable=True)
    status = Column(String(50), default="Planned", nullable=False, index=True)
    responsible_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True, index=True)
    reviewer_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True, index=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    active_substance = relationship("Substance", back_populates="psur_plans")
    product = relationship("Product", back_populates="psur_plans")
    responsible_user = relationship(
        "User",
        foreign_keys=[responsible_user_id],
        back_populates="responsible_psur_plans",
    )
    reviewer_user = relationship(
        "User",
        foreign_keys=[reviewer_user_id],
        back_populates="reviewer_psur_plans",
    )
    creator = relationship("User", foreign_keys=[created_by])
    psur_products = relationship(
        "PSURProduct",
        back_populates="psur_plan",
        cascade="all, delete-orphan",
    )
    psur_cases = relationship(
        "PSURCase",
        back_populates="psur_plan",
        cascade="all, delete-orphan",
    )
    partner_requests = relationship(
        "PSURPartnerRequest",
        back_populates="psur_plan",
        cascade="all, delete-orphan",
    )
    sections = relationship(
        "PSURSection",
        back_populates="psur_plan",
        cascade="all, delete-orphan",
        order_by=lambda: (func.length(PSURSection.section_code), PSURSection.section_code),
    )
    documents = relationship(
        "PSURDocument",
        back_populates="psur_plan",
        cascade="all, delete-orphan",
    )
    tasks = relationship(
        "Task",
        primaryjoin="and_(Task.related_entity_type=='PSUR', foreign(Task.related_entity_id)==PSURPlan.id)",
        viewonly=True,
    )
    workspace_report = relationship("PSURReport", back_populates="plan", uselist=False)

    @property
    def international_registration_date(self) -> date | None:
        report = self.workspace_report
        if report and (report.international_birth_date is not None or report.scope_provenance is not None):
            return report.international_birth_date
        choice = self.product.registration_date_choice if self.product else None
        return choice.registration_date if choice and choice.substance_id == self.active_substance_id else None


class PSURProduct(CommonMixin, Base):
    __tablename__ = "tblPSURProducts"
    __table_args__ = (
        UniqueConstraint("psur_plan_id", "product_id", "country", name="uq_psur_product_scope"),
        Index("ix_psur_product_plan", "psur_plan_id"),
    )

    id = Column("psur_product_id", String(36), primary_key=True, default=new_uuid)
    psur_plan_id = Column(
        String(36),
        ForeignKey("tblPSURPlans.psur_plan_id"),
        nullable=False,
        index=True,
    )
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=False, index=True)
    country = Column(String(100), nullable=True)
    marketing_authorisation_number = Column(String(100), nullable=True)
    included_in_report = Column(Boolean, default=True, nullable=False)
    comment = Column(Text, nullable=True)

    psur_plan = relationship("PSURPlan", back_populates="psur_products")
    product = relationship("Product", back_populates="psur_products")


class PSURCase(CommonMixin, Base):
    __tablename__ = "tblPSURCases"
    __table_args__ = (
        UniqueConstraint("psur_plan_id", "case_id", name="uq_psur_case"),
        Index("ix_psur_case_plan", "psur_plan_id"),
        Index("ix_psur_case_included", "case_included"),
    )

    id = Column("psur_case_id", String(36), primary_key=True, default=new_uuid)
    psur_plan_id = Column(
        String(36),
        ForeignKey("tblPSURPlans.psur_plan_id"),
        nullable=False,
        index=True,
    )
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    case_included = Column(Boolean, default=True, nullable=False)
    reason_excluded = Column(Text, nullable=True)
    seriousness = Column(String(50), nullable=True)
    listedness = Column(String(50), nullable=True)
    case_origin = Column(String(100), nullable=True)
    assessment_comment = Column(Text, nullable=True)

    psur_plan = relationship("PSURPlan", back_populates="psur_cases")
    case = relationship("Case", back_populates="psur_cases")


class PSURPartnerRequest(CommonMixin, Base):
    __tablename__ = "tblPSURPartnerRequests"
    __table_args__ = (
        Index("ix_psur_partner_request_plan", "psur_plan_id"),
        Index("ix_psur_partner_request_status", "status"),
        Index("ix_psur_partner_request_due", "due_date"),
    )

    id = Column("psur_partner_request_id", String(36), primary_key=True, default=new_uuid)
    psur_plan_id = Column(
        String(36),
        ForeignKey("tblPSURPlans.psur_plan_id"),
        nullable=False,
        index=True,
    )
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False, index=True)
    contact_person_id = Column(
        String(36),
        ForeignKey("tblContractContacts.id"),
        nullable=True,
        index=True,
    )
    request_type = Column(String(100), default="Cases", nullable=False, index=True)
    request_date = Column(Date, nullable=True)
    due_date = Column(Date, nullable=True, index=True)
    response_date = Column(Date, nullable=True)
    status = Column(String(50), default="Not Sent", nullable=False, index=True)
    response_summary = Column(Text, nullable=True)
    document_id = Column(
        String(36),
        ForeignKey("tblPSURDocuments.psur_document_id"),
        nullable=True,
    )
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    psur_plan = relationship("PSURPlan", back_populates="partner_requests")
    partner = relationship("Partner", back_populates="psur_partner_requests")
    contact_person = relationship("ContractContact", back_populates="psur_partner_requests")
    document = relationship(
        "PSURDocument",
        foreign_keys=[document_id],
        back_populates="partner_requests",
    )
    creator = relationship("User", foreign_keys=[created_by])


class PSURSection(CommonMixin, Base):
    __tablename__ = "tblPSURSections"
    __table_args__ = (
        UniqueConstraint("psur_plan_id", "section_code", name="uq_psur_section"),
        Index("ix_psur_section_plan_status", "psur_plan_id", "section_status"),
    )

    id = Column("psur_section_id", String(36), primary_key=True, default=new_uuid)
    psur_plan_id = Column(
        String(36),
        ForeignKey("tblPSURPlans.psur_plan_id"),
        nullable=False,
        index=True,
    )
    section_code = Column(String(50), nullable=False)
    section_title = Column(String(255), nullable=False)
    section_status = Column(String(50), default="Not Started", nullable=False, index=True)
    assigned_to = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    reviewed_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    section_text = Column(Text, nullable=True)
    comment = Column(Text, nullable=True)
    gpt_generated = Column(Boolean, default=False, nullable=False)
    gpt_prompt = Column(Text, nullable=True)
    gpt_output_json = Column(Text, nullable=True)
    human_confirmed = Column(Boolean, default=False, nullable=False)
    confirmed_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    last_updated_at = Column(DateTime(timezone=True), nullable=True)

    psur_plan = relationship("PSURPlan", back_populates="sections")
    assignee = relationship("User", foreign_keys=[assigned_to])
    reviewer = relationship("User", foreign_keys=[reviewed_by])
    confirmer = relationship("User", foreign_keys=[confirmed_by])


class PSURDocument(CommonMixin, Base):
    __tablename__ = "tblPSURDocuments"
    __table_args__ = (
        Index("ix_psur_document_plan", "psur_plan_id"),
        Index("ix_psur_document_type", "document_type"),
    )

    id = Column("psur_document_id", String(36), primary_key=True, default=new_uuid)
    psur_plan_id = Column(
        String(36),
        ForeignKey("tblPSURPlans.psur_plan_id"),
        nullable=False,
        index=True,
    )
    document_type = Column(String(100), default="Draft", nullable=False, index=True)
    file_name = Column(String(255), nullable=False)
    file_path = Column(String(500), nullable=True)
    version_number = Column(String(50), nullable=True)
    uploaded_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    uploaded_at = Column(DateTime(timezone=True), nullable=True)
    is_final = Column(Boolean, default=False, nullable=False)
    comment = Column(Text, nullable=True)

    psur_plan = relationship("PSURPlan", back_populates="documents")
    uploader = relationship("User", foreign_keys=[uploaded_by])
    partner_requests = relationship(
        "PSURPartnerRequest",
        foreign_keys="PSURPartnerRequest.document_id",
        back_populates="document",
    )


class PSURReport(Base):
    __tablename__ = "tblPSURReportRecords"
    __table_args__ = {"sqlite_autoincrement": True}

    number = Column(Integer, primary_key=True, autoincrement=True)
    plan_id = Column(String(36), ForeignKey("tblPSURPlans.psur_plan_id"), nullable=False, unique=True)
    holder_id = Column(String(36), ForeignKey("tblPartners.id"))
    scope = Column(JSON(none_as_null=True))
    scope_key = Column(String(64), unique=True)
    international_birth_date = Column(Date)
    plan_note = Column(Text)
    historical_facts = Column(JSON(none_as_null=True))
    scope_provenance = Column(String(20))
    schedule_document_id = Column(String(36))

    plan = relationship(PSURPlan, back_populates="workspace_report")
    holder = relationship(Partner)
    versions = relationship("PSURReportVersion", order_by="PSURReportVersion.number")
    events = relationship("PSURReportEvent", order_by="PSURReportEvent.id")
    filing_records = relationship("PSURFiling", back_populates="report")

    @property
    def official_number(self):
        return (self.historical_facts or {}).get("report_number")

    @property
    def recorded_versions(self):
        return (self.historical_facts or {}).get("version_numbers", [])

    @property
    def version_numbers(self):
        return sorted(set(self.recorded_versions).union(version.number for version in self.versions))

    @property
    def history_reference(self):
        return (self.historical_facts or {}).get("history_reference")

    @property
    def duplicate_of(self):
        return (self.historical_facts or {}).get("duplicate_of")

    @property
    def latest(self):
        return self.versions[-1] if self.versions else None

    @property
    def status(self):
        from app.psur_workspace import canonical_status

        original = canonical_status(self.latest.status if self.latest else self.plan.status)
        if original in {"accepted", "rejected", "archived"}:
            return original
        if any(filing.submission.submission_status.casefold() in {"submitted", "acknowledged"}
               and (not self.latest or filing.version_id == self.latest.id)
               for filing in self.filings):
            return "submitted"
        return original

    @property
    def filings(self):
        return sorted(
            (filing for filing in self.filing_records
             if not filing.submission.is_deleted and filing.filing_date),
            key=lambda filing: (filing.filing_date, filing.submission.created_at, filing.submission_id),
        )

    @property
    def first_confirmed_filing(self):
        return next((filing for filing in self.filings if filing.confirmed), None)

    @property
    def editable(self):
        return not self.duplicate_of and self.status in {
            "planned", "drafting",
        } and not self.filings and (not self.latest or not self.latest.active_packages)


class PSURReportVersion(Base):
    __tablename__ = "tblPSURReportVersions"
    __table_args__ = (
        UniqueConstraint("report_number", "number", name="uq_psur_report_version"),
        CheckConstraint(
            "(receipt_id IS NULL AND filing_date IS NULL) OR (receipt_id IS NOT NULL AND filing_date IS NOT NULL)",
            name="ck_psur_version_filing",
        ),
    )

    id = Column(String(36), primary_key=True, default=new_uuid)
    report_number = Column(Integer, ForeignKey("tblPSURReportRecords.number"), nullable=False)
    number = Column(Integer, nullable=False)
    status = Column(String(20), nullable=False)
    document_id = Column(String(36), ForeignKey("tblPSURDocuments.psur_document_id"))
    receipt_id = Column(String(36), ForeignKey("tblPSURDocuments.psur_document_id"))
    filing_date = Column(Date)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)

    document = relationship(PSURDocument, foreign_keys=[document_id])
    receipt = relationship(PSURDocument, foreign_keys=[receipt_id])
    regulatory_result = Column(JSON(none_as_null=True))
    packages = relationship("PSURVersionPackage", order_by="PSURVersionPackage.revision")

    @property
    def active_packages(self):
        return [package for package in self.packages if package.removal is None]

    @property
    def package(self):
        """Only the latest revision can serve as the current package."""
        latest = self.packages[-1] if self.packages else None
        return latest if latest and latest.removal is None else None



class PSURReportEvent(Base):
    __tablename__ = "tblPSURReportEvents"
    __table_args__ = (Index("ix_psur_report_events_report_number", "report_number"),)

    id = Column(Integer, primary_key=True)
    report_number = Column(Integer, ForeignKey("tblPSURReportRecords.number"), nullable=False)
    version_id = Column(String(36), ForeignKey("tblPSURReportVersions.id"))
    actor_id = Column(String(36), ForeignKey("tblUsers.id"))
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    event_date = Column(Date, nullable=False)
    status_before = Column(String(50))
    status_after = Column(String(50), nullable=False)
    file_name = Column(String(255))
    filing_date = Column(Date)
    receipt_name = Column(String(255))
    note = Column(Text)

    version = relationship(PSURReportVersion)


class Task(CommonMixin, Base):
    __tablename__ = "tblTasks"
    __table_args__ = (
        Index("ix_task_related_entity", "related_entity_type", "related_entity_id"),
        Index("ix_task_status_due", "status", "due_date"),
        Index("ix_task_assignee", "assigned_to_user_id"),
    )

    id = Column("task_id", String(36), primary_key=True, default=new_uuid)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    status = Column(String(50), default="Open", nullable=False, index=True)
    priority = Column(String(50), default="Normal", nullable=False)
    due_date = Column(Date, nullable=True, index=True)
    plan_event_type = Column(String(20), nullable=True)
    due_precision = Column(String(10), nullable=True)
    assigned_to_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    responsible_person = Column(String(255), nullable=True)
    related_entity_type = Column(String(100), nullable=True, index=True)
    related_entity_id = Column(String(36), nullable=True, index=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    comment = Column(Text, nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    assigned_to = relationship(
        "User",
        foreign_keys=[assigned_to_user_id],
        back_populates="assigned_tasks",
    )
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])


class Patient(CommonMixin, Base):
    __tablename__ = "tblPatients"

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    patient_role = Column(String(50), default="patient", nullable=False)
    patient_initials = Column(String(50), nullable=True)
    full_name = Column(String(255), nullable=True)
    phone = Column(String(100), nullable=True)
    email = Column(String(255), nullable=True)
    age_text = Column(String(100), nullable=True)
    patient_identifier = Column(String(100), nullable=True)
    sex = Column(String(50), nullable=True)
    date_of_birth = Column(Date, nullable=True)
    birth_date_raw = Column(String(100), nullable=True)
    age_value = Column(Float, nullable=True)
    age_unit = Column(String(50), nullable=True)
    weight_kg = Column(Float, nullable=True)
    height_cm = Column(Float, nullable=True)
    country_code = Column(String(2), nullable=True)
    age_group = Column(String(100), nullable=True)
    date_of_birth_precision = Column(String(20), nullable=True)
    death_date = Column(Date, nullable=True)
    death_date_raw = Column(String(100), nullable=True)
    death_date_precision = Column(String(20), nullable=True)
    death_cause = Column(Text, nullable=True)
    import_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True, index=True)
    pregnancy_status = Column(String(50), nullable=True)
    medical_history_text = Column(Text, nullable=True)

    case = relationship("Case", back_populates="patients")
    import_batch = relationship("E2BImportBatch")


class DrugSourceMixin:
    interpretation_profile = Column(String(64), nullable=True)
    source_facts_json = Column(Text, nullable=True)
    reviewed_fields_json = Column(Text, nullable=True)
    current_sources_json = Column(Text, nullable=True)

    @property
    def drug_provenance(self):
        from app.drug_data import provenance
        return provenance(self)


class CaseProduct(DrugSourceMixin, CommonMixin, Base):
    __tablename__ = "tblCaseProducts"

    coded_identifiers_json = Column(Text, nullable=True)

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=True)
    reported_product_name = Column(String(255), nullable=True)
    normalized_product_name = Column(String(255), nullable=True)
    active_substance_text = Column(String(255), nullable=True)
    drug_role = Column(String(50), default="unknown", nullable=False)
    product_match_status = Column(String(50), nullable=True)
    substance_match_status = Column(String(50), nullable=True)
    indication_text = Column(Text, nullable=True)
    indication_meddra_pt_code = Column(String(50), nullable=True)
    dose_value = Column(String(50), nullable=True)
    dose_unit = Column(String(50), nullable=True)
    route = Column(String(100), nullable=True)
    frequency = Column(String(100), nullable=True)
    dosage_form = Column(String(100), nullable=True)
    therapy_start_date = Column(Date, nullable=True)
    therapy_start_date_raw = Column(String(100), nullable=True)
    therapy_start_date_precision = Column(String(20), nullable=True)
    therapy_end_date = Column(Date, nullable=True)
    therapy_end_date_raw = Column(String(100), nullable=True)
    therapy_end_date_precision = Column(String(20), nullable=True)
    duration_text = Column(String(255), nullable=True)
    expiry_date = Column(Date, nullable=True)
    expiry_date_raw = Column(String(100), nullable=True)
    authorization_number = Column(String(100), nullable=True)
    authorization_country_code = Column(String(2), nullable=True)
    authorization_holder = Column(String(255), nullable=True)
    action_taken = Column(String(100), nullable=True)
    dechallenge_result = Column(String(100), nullable=True)
    rechallenge_result = Column(String(100), nullable=True)
    causality_text = Column(Text, nullable=True)
    null_flavor = Column(String(50), nullable=True)
    batch_lot_number = Column(String(100), nullable=True)
    import_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True, index=True)

    @property
    def coded_identifiers(self):
        return json.loads(self.coded_identifiers_json or "[]")

    dosages = relationship("CaseDrugDosage", back_populates="case_product", order_by="CaseDrugDosage.created_at")
    indications = relationship("CaseDrugIndication", back_populates="case_product", order_by="CaseDrugIndication.created_at")
    rechallenges = relationship("CaseDrugRechallenge", back_populates="case_product", order_by="CaseDrugRechallenge.created_at")

    case = relationship("Case", back_populates="case_products")
    product = relationship("Product", back_populates="case_products")
    import_batch = relationship("E2BImportBatch")
    drug_substances = relationship(
        "CaseDrugSubstance",
        back_populates="case_product",
        cascade="all, delete-orphan",
    )
    assessments = relationship(
        "CaseProductReactionAssessment",
        back_populates="case_product",
        cascade="all, delete-orphan",
    )


class CaseDrugSubstance(DrugSourceMixin, CommonMixin, Base):
    __tablename__ = "tblCaseDrugSubstances"
    __table_args__ = (
        Index("ix_case_drug_substance_case_product", "case_product_id"),
        Index("ix_case_drug_substance_substance", "substance_id"),
    )

    identifier_code = Column(Text, nullable=True)
    identifier_system = Column(Text, nullable=True)
    identifier_version = Column(Text, nullable=True)
    denominator_value = Column(Text, nullable=True)
    denominator_unit = Column(Text, nullable=True)
    quantity_null_flavor = Column(Text, nullable=True)

    case_product_id = Column(String(36), ForeignKey("tblCaseProducts.id"), nullable=False)
    substance_id = Column(String(36), ForeignKey("tblSubstances.id"), nullable=True)
    reported_substance_name = Column(String(255), nullable=True)
    normalized_substance_name = Column(String(255), nullable=True)
    substance_role = Column(String(50), default="active", nullable=False)
    match_status = Column(String(50), nullable=True)
    strength_value = Column(String(100), nullable=True)
    strength_unit = Column(String(100), nullable=True)
    import_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True, index=True)

    case_product = relationship("CaseProduct", back_populates="drug_substances")
    substance = relationship("Substance")
    import_batch = relationship("E2BImportBatch")


class CaseDrugDosage(DrugSourceMixin, CommonMixin, Base):
    __tablename__ = "tblCaseDrugDosages"
    case_product_id = Column(String(36), ForeignKey("tblCaseProducts.id"), nullable=False, index=True)
    dose_value = Column(Text, nullable=True)
    dose_unit = Column(Text, nullable=True)
    dose_numerator_value = Column(Text, nullable=True)
    dose_numerator_unit = Column(Text, nullable=True)
    dose_denominator_value = Column(Text, nullable=True)
    dose_denominator_unit = Column(Text, nullable=True)
    interval_value = Column(Text, nullable=True)
    interval_unit = Column(Text, nullable=True)
    frequency_text = Column(Text, nullable=True)
    route_text = Column(Text, nullable=True)
    route_code = Column(Text, nullable=True)
    route_system = Column(Text, nullable=True)
    route_version = Column(Text, nullable=True)
    route_null_flavor = Column(Text, nullable=True)
    start_raw = Column(Text, nullable=True)
    start_null_flavor = Column(Text, nullable=True)
    end_raw = Column(Text, nullable=True)
    end_null_flavor = Column(Text, nullable=True)
    duration_value = Column(Text, nullable=True)
    duration_unit = Column(Text, nullable=True)
    dosage_text = Column(Text, nullable=True)
    dosage_form_text = Column(Text, nullable=True)
    dosage_form_code = Column(Text, nullable=True)
    dosage_form_system = Column(Text, nullable=True)
    dosage_form_version = Column(Text, nullable=True)
    batch_lot_number = Column(Text, nullable=True)
    parent_route_text = Column(Text, nullable=True)
    parent_route_code = Column(Text, nullable=True)
    parent_route_system = Column(Text, nullable=True)
    parent_route_version = Column(Text, nullable=True)
    case_product = relationship("CaseProduct", back_populates="dosages")


class CaseDrugIndication(DrugSourceMixin, CommonMixin, Base):
    __tablename__ = "tblCaseDrugIndications"
    case_product_id = Column(String(36), ForeignKey("tblCaseProducts.id"), nullable=False, index=True)
    reported_text = Column(Text, nullable=True)
    meddra_llt_code = Column(Text, nullable=True)
    meddra_version = Column(Text, nullable=True)
    legacy_meddra_pt_code = Column(Text, nullable=True)
    null_flavor = Column(Text, nullable=True)
    case_product = relationship("CaseProduct", back_populates="indications")


class CaseDrugRechallenge(DrugSourceMixin, CommonMixin, Base):
    __tablename__ = "tblCaseDrugRechallenges"
    case_product_id = Column(String(36), ForeignKey("tblCaseProducts.id"), nullable=False, index=True)
    reaction_id = Column(String(36), ForeignKey("tblReactions.id"), nullable=False, index=True)
    rechallenge_code = Column(Text, nullable=True)
    code_system = Column(Text, nullable=True)
    code_version = Column(Text, nullable=True)
    null_flavor = Column(Text, nullable=True)
    reported_text = Column(Text, nullable=True)
    case_product = relationship("CaseProduct", back_populates="rechallenges")
    reaction = relationship("Reaction")


class Reaction(CommonMixin, Base):
    __tablename__ = "tblReactions"
    __table_args__ = (
        Index("ix_reaction_meddra_serious", "meddra_pt_code", "is_serious"),
        Index("ix_reaction_case_meddra", "case_id", "meddra_pt_code"),
    )

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    reported_term = Column(String(255), index=True, nullable=True)
    verbatim_term = Column(String(255), nullable=True)
    meddra_llt_code = Column(String(50), nullable=True)
    meddra_llt_name = Column(String(255), nullable=True)
    meddra_pt_code = Column(String(50), index=True, nullable=True)
    meddra_pt_name = Column(String(255), nullable=True)
    meddra_soc_code = Column(String(50), index=True, nullable=True)
    meddra_soc_name = Column(String(255), nullable=True)
    meddra_version = Column(String(50), nullable=True)
    term_language = Column(String(20), nullable=True)
    term_country_code = Column(String(2), nullable=True)
    onset_date = Column(Date, nullable=True)
    onset_date_raw = Column(String(100), nullable=True)
    onset_date_precision = Column(String(20), nullable=True)
    end_date = Column(Date, nullable=True)
    end_date_raw = Column(String(100), nullable=True)
    end_date_precision = Column(String(20), nullable=True)
    duration_text = Column(String(255), nullable=True)
    outcome = Column(String(100), nullable=True)
    is_serious = Column(Boolean, index=True, nullable=True)
    seriousness_death = Column(Boolean, nullable=True)
    seriousness_life_threatening = Column(Boolean, nullable=True)
    seriousness_hospitalization = Column(Boolean, nullable=True)
    seriousness_disability = Column(Boolean, nullable=True)
    seriousness_congenital_anomaly = Column(Boolean, nullable=True)
    seriousness_other_medically_important = Column(Boolean, nullable=True)
    reported_seriousness = Column(Boolean, nullable=True)
    interpretation_profile = Column(String(64), nullable=True)
    source_facts_json = Column(Text, nullable=True)
    reviewed_fields_json = Column(Text, nullable=True)
    current_sources_json = Column(Text, nullable=True)

    @property
    def reaction_provenance(self):
        from app.reaction_semantics import provenance
        return provenance(self)

    medically_confirmed = Column(Boolean, nullable=True)
    reporter_comment = Column(Text, nullable=True)
    null_flavor = Column(String(50), nullable=True)
    import_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True, index=True)

    case = relationship("Case", back_populates="reactions")
    import_batch = relationship("E2BImportBatch")
    assessments = relationship(
        "CaseProductReactionAssessment",
        back_populates="reaction",
        cascade="all, delete-orphan",
    )


class CaseProductReactionAssessment(DrugSourceMixin, CommonMixin, Base):
    __tablename__ = "tblCaseProductReactionAssessments"
    __table_args__ = (
        Index("ix_case_assessment_method_result", "causality_method", "relatedness"),
        Index("ix_case_assessment_role_date", "assessor_role", "assessment_date"),
    )

    case_product_id = Column(String(36), ForeignKey("tblCaseProducts.id"), nullable=False)
    reaction_id = Column(String(36), ForeignKey("tblReactions.id"), nullable=False)
    assessment_source = Column(Text, nullable=True)
    assessment_method_text = Column(Text, nullable=True)

    causality_reporter = Column(String(100), nullable=True)
    causality_company = Column(String(100), nullable=True)
    causality_method = Column(String(100), nullable=True)
    relatedness = Column(String(100), nullable=True)
    expectedness = Column(String(100), nullable=True)
    listedness = Column(String(100), nullable=True)
    assessment_comment = Column(Text, nullable=True)
    naranjo_score = Column(Integer, nullable=True)
    naranjo_answers_json = Column(Text, nullable=True)
    assessor_role = Column(String(50), nullable=True)
    assessor_name = Column(String(255), nullable=True)
    assessor_organization = Column(String(255), nullable=True)
    assessment_date = Column(Date, nullable=True)
    created_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    case_product = relationship("CaseProduct", back_populates="assessments")
    reaction = relationship("Reaction", back_populates="assessments")
    creator = relationship("User", foreign_keys=[created_by_user_id])


class FollowUp(CommonMixin, Base):
    __tablename__ = "tblFollowUps"

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    follow_up_number = Column(Integer, nullable=False)
    received_date = Column(Date, nullable=True)
    source_type = Column(String(50), nullable=True)
    message_direction = Column(
        String(50),
        default="needs_review",
        nullable=False,
        index=True,
    )
    description = Column(Text, nullable=True)
    significant_new_information = Column(Boolean, default=False, nullable=False)
    processed_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    processed_at = Column(DateTime(timezone=True), nullable=True)
    case_version_after_follow_up = Column(Integer, nullable=True)

    case = relationship("Case", back_populates="followups")
    processed_by = relationship("User")


class Attachment(CommonMixin, Base):
    __tablename__ = "tblAttachments"

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True, index=True)
    safety_report_id = Column(
        String(36),
        ForeignKey("tblSafetyReports.id"),
        nullable=True,
        index=True,
    )
    attachment_type = Column(String(100), nullable=True)
    file_name = Column(String(255), nullable=False)
    document_title = Column(String(255), nullable=True)
    document_type = Column(String(100), nullable=True)
    related_object_type = Column(String(100), nullable=True)
    related_object_id = Column(String(36), nullable=True)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True, index=True)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=True, index=True)
    registration_certificate_id = Column(
        String(36),
        ForeignKey("tblProductRegistrationCertificates.id"),
        nullable=True,
        index=True,
    )
    mime_type = Column(String(100), nullable=True)
    file_size_bytes = Column(Integer, nullable=True)
    storage_path = Column(String(500), nullable=True)
    file_url = Column(String(500), nullable=True)
    document_version = Column(String(50), nullable=True)
    document_date = Column(Date, nullable=True)
    valid_until = Column(Date, nullable=True, index=True)
    status = Column(String(50), default="draft", nullable=True)
    is_signed = Column(Boolean, default=False, nullable=False)
    page_count = Column(Integer, nullable=True)
    scope = Column(String(50), default="GLOBAL", nullable=False, index=True)
    psmf_annex_code = Column(String(50), nullable=True, index=True)
    include_in_psmf = Column(Boolean, default=False, nullable=False, index=True)
    inclusion_order = Column(Integer, default=0, nullable=False)
    comment = Column(Text, nullable=True)
    checksum_sha256 = Column(String(64), nullable=True)
    import_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True, index=True)
    e2b_source = Column(String(50), nullable=True)
    duplicate_of_attachment_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=True)
    uploaded_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    uploaded_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    case = relationship("Case", back_populates="attachments")
    safety_report = relationship("SafetyReport", back_populates="attachments")
    partner = relationship("Partner", foreign_keys=[partner_id], back_populates="documents")
    product = relationship("Product", foreign_keys=[product_id], back_populates="documents")
    registration_certificate = relationship(
        "ProductRegistrationCertificate",
        foreign_keys=[registration_certificate_id],
        back_populates="documents",
    )
    uploaded_by = relationship("User", foreign_keys=[uploaded_by_user_id])
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    versions = relationship(
        "DocumentVersion",
        back_populates="attachment",
        cascade="all, delete-orphan",
        order_by="DocumentVersion.created_at.desc()",
    )
    psmf_links = relationship(
        "PSMFDocumentLink",
        back_populates="attachment",
        cascade="all, delete-orphan",
        order_by="PSMFDocumentLink.inclusion_order.asc()",
    )
    build_inclusions = relationship(
        "PSMFBuildDocument",
        back_populates="attachment",
        order_by="PSMFBuildDocument.created_at.desc()",
    )
    import_batch = relationship("E2BImportBatch", back_populates="attachments")
    duplicate_of_attachment = relationship("Attachment", remote_side="Attachment.id")


class DocumentVersion(CommonMixin, Base):
    __tablename__ = "tblDocumentVersions"
    __table_args__ = (
        UniqueConstraint("attachment_id", "version_label", name="uq_document_version_label"),
        Index("ix_document_version_attachment", "attachment_id"),
    )

    attachment_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=False, index=True)
    version_label = Column(String(50), nullable=False)
    file_name = Column(String(255), nullable=False)
    document_title = Column(String(255), nullable=True)
    document_type = Column(String(100), nullable=True)
    status = Column(String(50), nullable=True)
    storage_path = Column(String(500), nullable=True)
    file_url = Column(String(500), nullable=True)
    checksum_sha256 = Column(String(64), nullable=True)
    file_size_bytes = Column(Integer, nullable=True)
    document_date = Column(Date, nullable=True)
    valid_until = Column(Date, nullable=True)
    is_signed = Column(Boolean, default=False, nullable=False)
    page_count = Column(Integer, nullable=True)
    change_reason = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    attachment = relationship("Attachment", back_populates="versions")
    creator = relationship("User", foreign_keys=[created_by])
    psmf_links = relationship("PSMFDocumentLink", back_populates="document_version")
    build_inclusions = relationship("PSMFBuildDocument", back_populates="document_version")


class PSMFDocumentLink(CommonMixin, Base):
    """One registry record linked to one PSMF annex and a selected immutable version."""

    __tablename__ = "psmf_document_links"
    __table_args__ = (
        UniqueConstraint("attachment_id", "annex_code", "partner_id", name="uq_psmf_document_link"),
        Index("ix_psmf_document_link_attachment", "attachment_id"),
        Index("ix_psmf_document_link_version", "document_version_id"),
        Index("ix_psmf_document_link_annex", "annex_code"),
        Index("ix_psmf_document_link_partner", "partner_id"),
    )

    attachment_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=False)
    document_version_id = Column(String(36), ForeignKey("tblDocumentVersions.id"), nullable=True)
    annex_code = Column(String(50), nullable=False)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True)
    scope = Column(String(50), default="GLOBAL", nullable=False)
    is_included = Column(Boolean, default=True, nullable=False)
    inclusion_order = Column(Integer, default=0, nullable=False)

    attachment = relationship("Attachment", back_populates="psmf_links")
    document_version = relationship("DocumentVersion", back_populates="psmf_links")
    partner = relationship("Partner")


class SOP(CommonMixin, Base):
    row_version = Column(Integer, default=1, nullable=False)
    __tablename__ = "tblSOPs"
    __table_args__ = (
        UniqueConstraint("sop_code", name="uq_sop_code"),
        Index("ix_sop_status", "status"),
        Index("ix_sop_document_type", "document_type"),
        Index("ix_sop_process_area", "process_area"),
        Index("ix_sop_next_review", "next_review_date"),
    )

    sop_code = Column(String(100), nullable=False, index=True)
    title = Column(String(255), nullable=False, index=True)
    document_type = Column(String(100), default="SOP", nullable=False, index=True)
    version = Column(String(50), default="1.0", nullable=False)
    status = Column(String(50), default="Draft", nullable=False, index=True)
    process_area = Column(String(100), default="Other", nullable=False, index=True)
    owner = Column(String(255), nullable=False, index=True)
    reviewer = Column(String(255), nullable=True)
    approver = Column(String(255), nullable=True)
    approval_date = Column(Date, nullable=True)
    effective_date = Column(Date, nullable=False)
    next_review_date = Column(Date, nullable=False, index=True)
    revision_reason = Column(Text, nullable=True)
    file_path = Column(String(500), nullable=True)
    file_url = Column(String(500), nullable=True)
    description = Column(Text, nullable=True)
    training_required = Column(Boolean, default=False, nullable=False)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    versions = relationship(
        "SOPVersion",
        back_populates="sop",
        cascade="all, delete-orphan",
        order_by="SOPVersion.created_at.desc()",
    )


class SOPVersion(CommonMixin, Base):
    __tablename__ = "tblSOPVersions"
    __table_args__ = (
        UniqueConstraint("sop_id", "version_label", name="uq_sop_version_label"),
        Index("ix_sop_version_sop", "sop_id"),
    )

    sop_id = Column(String(36), ForeignKey("tblSOPs.id"), nullable=False, index=True)
    version_label = Column(String(50), nullable=False)
    status = Column(String(50), nullable=False)
    effective_date = Column(Date, nullable=True)
    next_review_date = Column(Date, nullable=True)
    file_path = Column(String(500), nullable=True)
    file_url = Column(String(500), nullable=True)
    revision_reason = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    sop = relationship("SOP", back_populates="versions")
    creator = relationship("User", foreign_keys=[created_by])


class IncomingRequest(CommonMixin, Base):
    __tablename__ = "tblIncomingRequests"

    @property
    def e2b_source_message(self):
        try:
            parsed = json.loads(self.gpt_json_output or "{}")
        except (ValueError, TypeError):
            return {}
        if not isinstance(parsed, dict):
            return {}
        messages = [parsed.get("message", {})] + [
            f.get("normalized", {}).get("message", {}) for f in parsed.get("files", [])]
        return next((m for m in messages if m.get("identity_profile") == R3_IDENTITY_PROFILE), {})

    @property
    def received_date_basis(self):
        return "pv1_registration" if self.e2b_source_message else "legacy_or_manual"

    def source_received_date(self, key):
        value = self.e2b_source_message.get(key, {}).get("value")
        return date.fromisoformat(value) if value else None
    __table_args__ = (
        Index("ix_incoming_request_status", "status"),
        Index("ix_incoming_request_partner", "partner_id"),
        Index("ix_incoming_request_product", "product_id"),
        Index("ix_incoming_request_message_number", "message_number"),
        Index("ix_incoming_request_triage", "triage_status", "validity_status"),
    )

    message_number = Column(String(50), unique=True, index=True, nullable=True)
    # Original registration number, retained by an explicitly reviewed repair.
    legacy_message_number = Column(String(50), nullable=True)
    received_date = Column(Date, nullable=True, index=True)
    received_time = Column(String(20), nullable=True)
    source_text = Column(Text, nullable=False)
    source_type = Column(String(100), nullable=True)
    source_name = Column(String(255), nullable=True)
    channel = Column(String(100), nullable=True)
    request_type = Column(String(100), nullable=True)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True, index=True)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=True, index=True)
    active_substance_id = Column(String(36), ForeignKey("tblSubstances.id"), nullable=True, index=True)
    active_substance = Column(String(255), nullable=True)
    reporter_name = Column(String(255), nullable=True)
    reporter_contact = Column(String(255), nullable=True)
    message_category = Column(String(100), nullable=True)
    possible_icsr = Column(String(10), default="no", nullable=False)
    patient_information = Column(Text, nullable=True)
    adverse_event = Column(Text, nullable=True)
    seriousness = Column(String(100), nullable=True)
    seriousness_criteria = Column(Text, nullable=True)
    missing_information = Column(Text, nullable=True)
    recommended_next_action = Column(Text, nullable=True)
    validity_assessment = Column(Text, nullable=True)
    gpt_json_output = Column(Text, nullable=True)
    human_confirmed = Column(Boolean, default=False, nullable=False)
    status = Column(String(50), default="new", nullable=False, index=True)
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True, index=True)
    triage_status = Column(String(50), default="not_started", nullable=False, index=True)
    safety_relevance = Column(String(50), nullable=True, index=True)
    potential_icsr = Column(String(50), nullable=True, index=True)
    validity_status = Column(String(50), nullable=True, index=True)
    has_identifiable_patient = Column(Boolean, default=False, nullable=False)
    has_identifiable_reporter = Column(Boolean, default=False, nullable=False)
    has_suspect_product = Column(Boolean, default=False, nullable=False)
    has_adverse_event = Column(Boolean, default=False, nullable=False)
    missing_criteria = Column(Text, nullable=True)
    triage_result = Column(String(100), nullable=True, index=True)
    triage_comment = Column(Text, nullable=True)
    triaged_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    triaged_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    partner = relationship("Partner", back_populates="incoming_requests")
    product = relationship("Product", back_populates="incoming_requests")
    active_substance_ref = relationship("Substance", foreign_keys=[active_substance_id])
    case = relationship("Case", back_populates="incoming_requests")
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    triage_user = relationship("User", foreign_keys=[triaged_by])
    case_links = relationship(
        "IncomingRequestCaseLink",
        back_populates="incoming_request",
    )
    product_links = relationship(
        "IncomingRequestProduct",
        back_populates="incoming_request",
        cascade="all, delete-orphan",
        order_by="IncomingRequestProduct.created_at, IncomingRequestProduct.id",
    )

    @property
    def product_ids(self) -> list[str]:
        product_ids = [self.product_id] if self.product_id else []
        for link in self.product_links:
            if not link.is_deleted and link.product_id and link.product_id not in product_ids:
                product_ids.append(link.product_id)
        return product_ids

    @property
    def linked_products(self) -> list["Product"]:
        products: list["Product"] = []
        if self.product:
            products.append(self.product)
        for link in self.product_links:
            if not link.is_deleted and link.product and link.product not in products:
                products.append(link.product)
        return products

    @property
    def product_names(self) -> list[str]:
        names: list[str] = []
        for link in self.product_links:
            if link.is_deleted:
                continue
            name = link.reported_product_name or (
                link.product.product_name if link.product else None
            )
            if name and name not in names:
                names.append(name)
        if self.product:
            if self.product.product_name in names:
                names.remove(self.product.product_name)
            names.insert(0, self.product.product_name)
        return names


class IncomingRequestProduct(CommonMixin, Base):
    __tablename__ = "tblIncomingRequestProducts"
    __table_args__ = (
        CheckConstraint(
            "product_id IS NOT NULL OR reported_product_name IS NOT NULL",
            name="ck_incoming_request_product_reference",
        ),
        UniqueConstraint(
            "incoming_request_id",
            "product_id",
            name="uq_incoming_request_product",
        ),
        Index("ix_incoming_request_product_request", "incoming_request_id"),
        Index("ix_incoming_request_product_product", "product_id"),
    )

    incoming_request_id = Column(
        String(36),
        ForeignKey("tblIncomingRequests.id"),
        nullable=False,
    )
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=True)
    reported_product_name = Column(String(255), nullable=True)
    drug_role = Column(String(50), default="suspect", nullable=False)

    incoming_request = relationship("IncomingRequest", back_populates="product_links")
    product = relationship("Product")


class IncomingRequestCaseLink(CommonMixin, Base):
    __tablename__ = "tblIncomingRequestCaseLinks"
    __table_args__ = (
        UniqueConstraint(
            "incoming_request_id",
            "case_id",
            "link_type",
            name="uq_incoming_request_case_link_type",
        ),
        Index("ix_incoming_request_case_link_request", "incoming_request_id"),
        Index("ix_incoming_request_case_link_case", "case_id"),
        Index("ix_incoming_request_case_link_type", "link_type"),
    )

    incoming_request_id = Column(
        String(36),
        ForeignKey("tblIncomingRequests.id"),
        nullable=False,
        index=True,
    )
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    link_type = Column(String(50), default="created_from_message", nullable=False)
    comment = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    incoming_request = relationship("IncomingRequest", back_populates="case_links")
    case = relationship("Case", back_populates="incoming_request_links")
    creator = relationship("User", foreign_keys=[created_by])


class E2BImportBatch(CommonMixin, Base):
    __tablename__ = "tblE2BImportBatches"
    __table_args__ = (
        Index("ix_e2b_batch_status_uploaded", "status", "uploaded_at"),
        Index("ix_e2b_batch_checksum", "zip_checksum_sha256"),
    )

    source_filename = Column(String(255), nullable=False)
    source_size_bytes = Column(Integer, nullable=False, default=0)
    zip_checksum_sha256 = Column(String(64), nullable=False, index=True)
    uploaded_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    uploaded_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True, index=True)
    status = Column(String(50), default="uploaded", nullable=False, index=True)
    importer_version = Column(String(50), default="e2b-importer-1", nullable=False)
    storage_dir = Column(String(500), nullable=True)
    source_zip_path = Column(String(500), nullable=True)
    file_manifest_json = Column(Text, nullable=True)
    normalized_json = Column(Text, nullable=True)
    detected_xml_count = Column(Integer, default=0, nullable=False)
    detected_pdf_count = Column(Integer, default=0, nullable=False)
    detected_other_count = Column(Integer, default=0, nullable=False)
    detected_case_count = Column(Integer, default=0, nullable=False)
    detected_message_count = Column(Integer, default=0, nullable=False)
    error_count = Column(Integer, default=0, nullable=False)
    warning_count = Column(Integer, default=0, nullable=False)
    duplicate_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True)
    confirmed_at = Column(DateTime(timezone=True), nullable=True)
    confirmed_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    imported_at = Column(DateTime(timezone=True), nullable=True)
    import_summary_json = Column(Text, nullable=True)
    created_safety_report_id = Column(String(36), ForeignKey("tblSafetyReports.id"), nullable=True)
    created_incoming_request_id = Column(String(36), ForeignKey("tblIncomingRequests.id"), nullable=True)
    created_case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True)

    uploaded_by = relationship("User", foreign_keys=[uploaded_by_user_id])
    confirmed_by = relationship("User", foreign_keys=[confirmed_by_user_id])
    duplicate_batch = relationship("E2BImportBatch", remote_side="E2BImportBatch.id")
    items = relationship(
        "E2BImportItem",
        back_populates="batch",
        cascade="all, delete-orphan",
        order_by="E2BImportItem.created_at.asc()",
    )
    issues = relationship(
        "E2BImportIssue",
        back_populates="batch",
        cascade="all, delete-orphan",
    )
    transmissions = relationship(
        "E2BTransmission",
        back_populates="batch",
        cascade="all, delete-orphan",
    )
    safety_reports = relationship(
        "SafetyReport",
        foreign_keys="SafetyReport.import_batch_id",
        back_populates="e2b_import_batch",
    )
    cases = relationship(
        "Case",
        foreign_keys="Case.e2b_import_batch_id",
        back_populates="e2b_import_batch",
    )
    attachments = relationship("Attachment", back_populates="import_batch")
    created_safety_report = relationship("SafetyReport", foreign_keys=[created_safety_report_id])
    created_incoming_request = relationship("IncomingRequest", foreign_keys=[created_incoming_request_id])
    created_case = relationship("Case", foreign_keys=[created_case_id])


class E2BImportItem(CommonMixin, Base):
    __tablename__ = "tblE2BImportItems"
    __table_args__ = (
        Index("ix_e2b_item_batch_role", "batch_id", "file_role"),
        Index("ix_e2b_item_checksum", "checksum_sha256"),
    )

    batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=False, index=True)
    original_path = Column(String(1000), nullable=False)
    stored_path = Column(String(1000), nullable=True)
    file_name = Column(String(255), nullable=False)
    file_role = Column(String(50), nullable=False)
    mime_type = Column(String(100), nullable=True)
    size_bytes = Column(Integer, default=0, nullable=False)
    checksum_sha256 = Column(String(64), nullable=True)
    status = Column(String(50), default="detected", nullable=False)
    e2b_version = Column(String(50), nullable=True)
    message_identifier = Column(String(255), nullable=True, index=True)
    case_identifier = Column(String(255), nullable=True, index=True)
    recipient = Column(String(255), nullable=True)
    validation_json = Column(Text, nullable=True)
    normalized_json = Column(Text, nullable=True)
    duplicate_of_item_id = Column(String(36), ForeignKey("tblE2BImportItems.id"), nullable=True)

    batch = relationship("E2BImportBatch", back_populates="items")
    duplicate_of_item = relationship("E2BImportItem", remote_side="E2BImportItem.id")
    issues = relationship(
        "E2BImportIssue",
        back_populates="item",
        cascade="all, delete-orphan",
    )
    transmissions = relationship("E2BTransmission", back_populates="item")


class E2BImportIssue(CommonMixin, Base):
    __tablename__ = "tblE2BImportIssues"
    __table_args__ = (
        Index("ix_e2b_issue_batch_severity", "batch_id", "severity"),
        Index("ix_e2b_issue_item", "item_id"),
    )

    batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=False, index=True)
    item_id = Column(String(36), ForeignKey("tblE2BImportItems.id"), nullable=True, index=True)
    severity = Column(String(20), default="warning", nullable=False)
    issue_type = Column(String(100), nullable=False)
    message = Column(Text, nullable=False)
    technical_path = Column(String(1000), nullable=True)
    is_blocking = Column(Boolean, default=False, nullable=False)

    batch = relationship("E2BImportBatch", back_populates="issues")
    item = relationship("E2BImportItem", back_populates="issues")


class E2BTransmission(CommonMixin, Base):
    __tablename__ = "tblE2BTransmissions"
    __table_args__ = (
        Index("ix_e2b_transmission_case", "case_id"),
        Index("ix_e2b_transmission_message", "message_identifier", "message_version"),
        UniqueConstraint("import_message_id", name="uq_e2b_transmission_import_message"),
        Index("uq_e2b_transmission_legacy_item", "import_item_id", unique=True,
              sqlite_where=text("import_message_id IS NULL"), postgresql_where=text("import_message_id IS NULL")),
    )

    batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=False, index=True)
    import_item_id = Column(String(36), ForeignKey("tblE2BImportItems.id"), nullable=False, index=True)
    import_message_id = Column(String(36), ForeignKey("tblIcsrMessages.id"), nullable=True)
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True, index=True)
    safety_report_id = Column(String(36), ForeignKey("tblSafetyReports.id"), nullable=True, index=True)
    incoming_request_id = Column(String(36), ForeignKey("tblIncomingRequests.id"), nullable=True, index=True)
    message_identifier = Column(String(255), nullable=True, index=True)
    message_version = Column(String(50), nullable=True)
    worldwide_case_id = Column(String(255), nullable=True, index=True)
    local_sender_case_id = Column(String(255), nullable=True, index=True)
    receiver = Column(String(255), nullable=True)
    sender = Column(String(255), nullable=True)
    message_type = Column(String(100), nullable=True)
    followup_type = Column(String(100), nullable=True)
    xml_checksum_sha256 = Column(String(64), nullable=True, index=True)
    normalized_json = Column(Text, nullable=True)

    batch = relationship("E2BImportBatch", back_populates="transmissions")
    item = relationship("E2BImportItem", back_populates="transmissions")
    case = relationship("Case", back_populates="e2b_transmissions")
    safety_report = relationship("SafetyReport", back_populates="e2b_transmissions")
    incoming_request = relationship("IncomingRequest")


class CaseClinicalRecord(CommonMixin, Base):
    """Typed clinical repeats; fields are restricted by clinical_contract v1.

    parent_id links patient/parent, histories and study registrations. Existing
    drug/reaction rows remain authoritative; these records hold their extensions.
    """
    __tablename__ = "tblCaseClinicalRecords"
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    kind = Column(String(50), nullable=False, index=True)
    parent_id = Column(String(36), ForeignKey("tblCaseClinicalRecords.id"), nullable=True, index=True)
    patient_id = Column(String(36), ForeignKey("tblPatients.id"), nullable=True, index=True)
    case_product_id = Column(String(36), ForeignKey("tblCaseProducts.id"), nullable=True, index=True)
    reaction_id = Column(String(36), ForeignKey("tblReactions.id"), nullable=True, index=True)
    literature_id = Column(String(36), ForeignKey("tblCaseLiteratureReferences.id"), nullable=True)
    narrative_id = Column(String(36), ForeignKey("tblCaseNarratives.id"), nullable=True)
    attachment_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=True)
    fields_json = Column(Text, nullable=False, default="{}")
    source_facts_json = Column(Text, nullable=True)
    interpretation_profile = Column(String(64), nullable=False, default="clinical-v1")
    reviewed_fields_json = Column(Text, nullable=True)


class IcsrMessage(CommonMixin, Base):
    """One independent incoming ICSR; never an outgoing transport attempt."""
    __tablename__ = "tblIcsrMessages"
    __table_args__ = (UniqueConstraint("item_id", "ordinal", name="uq_icsr_message_item_ordinal"),)
    batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=False, index=True)
    item_id = Column(String(36), ForeignKey("tblE2BImportItems.id"), nullable=False, index=True)
    ordinal = Column(Integer, nullable=False)
    source_checksum = Column(String(64), nullable=False)
    fragment_checksum = Column(String(64), nullable=False)
    source_xml = Column(Text, nullable=False)
    normalized_json = Column(Text, nullable=True)
    issues_json = Column(Text, nullable=False, default="[]")
    status = Column(String(30), nullable=False, default="review")
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True, index=True)
    applied_at = Column(DateTime(timezone=True), nullable=True)
    applied_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    decision_json = Column(Text, nullable=True)


class OpsSubmission(Base):
    __tablename__ = 'tblOpsSubmissions'
    __table_args__ = (UniqueConstraint('artifact_id','contour','recipient',name='uq_ops_artifact_recipient'),)
    id = Column(String(36),primary_key=True,default=new_uuid)
    case_id = Column(String(36),ForeignKey('tblCases.id'),nullable=False)
    artifact_id = Column(String(36),ForeignKey('tblIcsrExportArtifacts.id'),nullable=False)
    dispatch_id = Column(String(36),ForeignKey('tblAS2Dispatches.id'),nullable=True)
    contour = Column(String(30),nullable=False)
    recipient = Column(String(100),nullable=False)
    config_version = Column(String(50),nullable=False)
    config_hash = Column(String(64),nullable=False)
    manual_hold = Column(Boolean,nullable=False,default=False)
    owner_id = Column(String(36),ForeignKey('tblUsers.id'),nullable=False)
    deadline_raw = Column(String(50),nullable=True)
    deadline_utc = Column(DateTime(timezone=True),nullable=True)
    deadline_precision = Column(String(10),nullable=True)
    deadline_basis = Column(Text,nullable=True)
    version = Column(Integer,nullable=False,default=1)
    author_id = Column(String(36),ForeignKey('tblUsers.id'),nullable=False)
    created_at = Column(DateTime(timezone=True),nullable=False,default=utcnow)


class OpsPolicy(Base):
    __tablename__ = 'tblOpsPolicies'
    __table_args__ = (UniqueConstraint('config_version','number',name='uq_ops_policy_version'),)
    id = Column(String(36),primary_key=True,default=new_uuid)
    config_version = Column(String(50),nullable=False)
    config_hash = Column(String(64),nullable=False)
    number = Column(Integer,nullable=False)
    autopublish = Column(String(15),nullable=False)
    mdn_seconds = Column(Integer,nullable=False)
    ack_seconds = Column(Integer,nullable=False)
    publication_seconds = Column(Integer,nullable=False)
    approaching_seconds = Column(Integer,nullable=False)
    certificate_days = Column(Integer,nullable=False)
    health_seconds = Column(Integer,nullable=False)
    reminder_seconds = Column(Integer,nullable=False)
    reminder_limit = Column(Integer,nullable=False)
    owner_id = Column(String(36),ForeignKey('tblUsers.id'),nullable=False)
    author_id = Column(String(36),ForeignKey('tblUsers.id'),nullable=False)
    reason = Column(Text,nullable=False)
    created_at = Column(DateTime(timezone=True),nullable=False,default=utcnow)


class OpsIncident(Base):
    __tablename__ = 'tblOpsIncidents'
    __table_args__ = (UniqueConstraint('scope','rule','cycle',name='uq_ops_incident_cycle'),)
    id = Column(String(36),primary_key=True,default=new_uuid)
    scope = Column(String(100),nullable=False)
    submission_id = Column(String(36),ForeignKey('tblOpsSubmissions.id'),nullable=True)
    policy_id = Column(String(36),ForeignKey('tblOpsPolicies.id'),nullable=True)
    rule = Column(String(60),nullable=False)
    cycle = Column(Integer,nullable=False)
    status = Column(String(20),nullable=False,default='open')
    active_condition = Column(Boolean,nullable=False,default=True)
    severity = Column(String(15),nullable=False)
    owner_id = Column(String(36),ForeignKey('tblUsers.id'),nullable=False)
    summary = Column(Text,nullable=False)
    basis = Column(Text,nullable=False)
    required_action = Column(Text,nullable=False)
    since = Column(DateTime(timezone=True),nullable=False)
    last_seen = Column(DateTime(timezone=True),nullable=False)
    last_reminder = Column(DateTime(timezone=True),nullable=False)
    reminder_count = Column(Integer,nullable=False,default=0)
    version = Column(Integer,nullable=False,default=1)


class OpsAction(Base):
    __tablename__ = 'tblOpsActions'
    id = Column(String(36),primary_key=True,default=new_uuid)
    submission_id = Column(String(36),ForeignKey('tblOpsSubmissions.id'),nullable=True,index=True)
    incident_id = Column(String(36),ForeignKey('tblOpsIncidents.id'),nullable=True)
    kind = Column(String(40),nullable=False)
    actor_id = Column(String(36),ForeignKey('tblUsers.id'),nullable=True)
    occurred_at = Column(DateTime(timezone=True),nullable=False,default=utcnow)
    facts_json = Column(Text,nullable=False)
    reason = Column(Text,nullable=False)


class OpsPublication(Base):
    __tablename__ = 'tblOpsPublications'
    id = Column(String(36),primary_key=True,default=new_uuid)
    submission_id = Column(String(36),ForeignKey('tblOpsSubmissions.id'),nullable=False,index=True)
    source_key = Column(String(90),nullable=False)
    previous_id = Column(String(36),ForeignKey('tblOpsPublications.id'),nullable=True)
    status = Column(String(25),nullable=False)
    actor_id = Column(String(36),ForeignKey('tblUsers.id'),nullable=False)
    checked_at = Column(DateTime(timezone=True),nullable=False,default=utcnow)
    published_at = Column(DateTime(timezone=True),nullable=True)
    published_raw = Column(String(50),nullable=True)
    source = Column(Text,nullable=False)
    registration_number = Column(String(255),nullable=True)
    attachment_id = Column(String(36),ForeignKey('tblAttachments.id'),nullable=True)
    evidence_reference = Column(Text,nullable=True)
    reason = Column(Text,nullable=False)


class OpsSignal(Base):
    __tablename__ = 'tblOpsSignals'
    key = Column(String(100),primary_key=True)
    observed_at = Column(DateTime(timezone=True),nullable=False)
    facts_json = Column(Text,nullable=False)


class AS2Dispatch(Base):
    __tablename__ = 'tblAS2Dispatches'
    __table_args__ = (UniqueConstraint('artifact_id','contour','recipient',name='uq_as2_intent_recipient'),)
    id = Column(String(36),primary_key=True,default=new_uuid)
    case_id = Column(String(36),ForeignKey('tblCases.id'),nullable=False,index=True)
    artifact_id = Column(String(36),ForeignKey('tblIcsrExportArtifacts.id'),nullable=False)
    command_key = Column(String(36),nullable=False,unique=True)
    command_hash = Column(String(64),nullable=False)
    contour = Column(String(30),nullable=False)
    recipient = Column(String(100),nullable=False)
    config_version = Column(String(50),nullable=False)
    config_hash = Column(String(64),nullable=False)
    config_json = Column(Text,nullable=False)
    state = Column(String(40),nullable=False,default='queued')
    transport_state = Column(String(40),nullable=False,default='not_started')
    ack_state = Column(String(40),nullable=False,default='not_received')
    lease_owner = Column(String(36),nullable=True)
    send_hold = Column(Boolean,nullable=False,default=False)
    hold_state = Column(String(30),nullable=False,default='none')
    lease_until = Column(Float,nullable=True)
    next_at = Column(Float,nullable=False,default=0)
    version = Column(Integer,nullable=False,default=1)
    last_error = Column(Text,nullable=True)
    author_id = Column(String(36),ForeignKey('tblUsers.id'),nullable=False)
    reason = Column(Text,nullable=False)
    created_at = Column(DateTime(timezone=True),nullable=False,default=utcnow)
    updated_at = Column(DateTime(timezone=True),nullable=False,default=utcnow)


class AS2Attempt(Base):
    __tablename__ = 'tblAS2Attempts'
    __table_args__ = (UniqueConstraint('dispatch_id','number',name='uq_as2_attempt_number'),)
    id = Column(String(36),primary_key=True,default=new_uuid)
    dispatch_id = Column(String(36),ForeignKey('tblAS2Dispatches.id'),nullable=False,index=True)
    number = Column(Integer,nullable=False)
    state = Column(String(40),nullable=False,default='prepared')
    engine_id = Column(String(36),nullable=True)
    message_id = Column(String(255),nullable=True,index=True)
    send_count = Column(Integer,nullable=False,default=0)
    mic = Column(Text,nullable=True)
    mic_algorithm = Column(String(30),nullable=True)
    error = Column(Text,nullable=True)
    created_at = Column(DateTime(timezone=True),nullable=False,default=utcnow)
    updated_at = Column(DateTime(timezone=True),nullable=False,default=utcnow)


class AS2Event(Base):
    __tablename__ = 'tblAS2Events'
    __table_args__ = (UniqueConstraint('engine_id','sequence',name='uq_as2_engine_event'),)
    id = Column(String(36),primary_key=True,default=new_uuid)
    engine_id = Column(String(36),nullable=False)
    sequence = Column(Integer,nullable=False)
    event_key = Column(String(150),nullable=False)
    kind = Column(String(30),nullable=False)
    dispatch_id = Column(String(36),ForeignKey('tblAS2Dispatches.id'),nullable=True,index=True)
    attempt_id = Column(String(36),ForeignKey('tblAS2Attempts.id'),nullable=True)
    metadata_json = Column(Text,nullable=False)
    raw_path = Column(Text,nullable=True)
    raw_sha256 = Column(String(64),nullable=True)
    payload_path = Column(Text,nullable=True)
    payload_sha256 = Column(String(64),nullable=True)
    processing_state = Column(String(30),nullable=False,default='unmatched')
    review_reason = Column(Text,nullable=True)
    created_at = Column(DateTime(timezone=True),nullable=False,default=utcnow)


class AS2AckResult(Base):
    __tablename__ = 'tblAS2AckResults'
    __table_args__ = (UniqueConstraint('event_id','ordinal',name='uq_as2_ack_ordinal'),)
    id = Column(String(36),primary_key=True,default=new_uuid)
    event_id = Column(String(36),ForeignKey('tblAS2Events.id'),nullable=False,index=True)
    ordinal = Column(Integer,nullable=False)
    message_id = Column(String(255),nullable=False)
    code = Column(String(50),nullable=False)
    interpretation = Column(String(30),nullable=False)
    detail = Column(Text,nullable=False)


class IcsrExportArtifact(Base):
    """Immutable local XML artifact; never an AS2 delivery or submission."""
    __tablename__ = "tblIcsrExportArtifacts"
    id = Column(String(36), primary_key=True, default=new_uuid)
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    revision_id = Column(String(36), ForeignKey("tblIcsrRevisions.id"), nullable=False, index=True)
    previous_artifact_id = Column(String(36), ForeignKey("tblIcsrExportArtifacts.id"), nullable=True)
    idempotency_key = Column(String(36), nullable=False, unique=True)
    request_checksum = Column(String(64), nullable=False)
    revision_checksum = Column(String(64), nullable=False)
    snapshot_schema = Column(String(30), nullable=False)
    profile_id = Column(String(80), nullable=False)
    profile_manifest_sha256 = Column(String(64), nullable=False)
    profile_json = Column(Text, nullable=False)
    exporter_version = Column(String(50), nullable=False)
    rules_version = Column(String(50), nullable=False)
    envelope_json = Column(Text, nullable=False)
    validation_json = Column(Text, nullable=False)
    xml_sha256 = Column(String(64), nullable=False)
    storage_path = Column(Text, nullable=False)
    byte_length = Column(Integer, nullable=False)
    locally_valid = Column(Boolean, nullable=False)
    xsd_valid = Column(Boolean, nullable=False)
    author_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    reason = Column(Text, nullable=False)


class IcsrRevision(Base):
    """Append-only clinical snapshot, independent of subsequent ORM mutations."""
    __tablename__ = "tblIcsrRevisions"
    __table_args__ = (
        UniqueConstraint("case_id", "revision_number", name="uq_icsr_case_revision"),
        UniqueConstraint("source_message_id", name="uq_icsr_revision_message"),
    )
    id = Column(String(36), primary_key=True, default=new_uuid)
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    revision_number = Column(Integer, nullable=False)
    schema_version = Column(String(30), nullable=False)
    snapshot_json = Column(Text, nullable=False)
    checksum_sha256 = Column(String(64), nullable=False)
    validation_json = Column(Text, nullable=False)
    source_message_id = Column(String(36), ForeignKey("tblIcsrMessages.id"), nullable=True)
    author_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)
    reason = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class IcsrReviewPlan(CommonMixin, Base):
    __tablename__ = "tblIcsrReviewPlans"
    source_message_id = Column(String(36), ForeignKey("tblIcsrMessages.id"), nullable=False, index=True)
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True, index=True)
    source_version = Column(Integer, nullable=False)
    case_token = Column(String(80), nullable=False)
    current_checksum = Column(String(64), nullable=False)
    incoming_checksum = Column(String(64), nullable=False)
    preview_json = Column(Text, nullable=False)
    decision_json = Column(Text, nullable=True)
    applied_at = Column(DateTime(timezone=True), nullable=True)
    author_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)


class CaseIdentityDecision(Base):
    """Append-only interpretation of a legacy identity, not an import override."""
    __tablename__ = "tblCaseIdentityDecisions"
    __table_args__ = (
        UniqueConstraint("case_id", "case_version_before", name="uq_identity_decision_version"),
        UniqueConstraint("supersedes_id", name="uq_identity_decision_supersedes"),
    )
    id = Column(String(36), primary_key=True, default=new_uuid)
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    case_version_before = Column(Integer, nullable=False)
    batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=False)
    evidence_transmission_id = Column(String(36), ForeignKey("tblE2BTransmissions.id"), nullable=False)
    evidence_checksum = Column(String(64), nullable=False)
    before_json = Column(Text, nullable=False)
    confirmed_json = Column(Text, nullable=False)
    evidence_json = Column(Text, nullable=False)
    reason = Column(Text, nullable=False)
    author_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)
    decided_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    supersedes_id = Column(String(36), ForeignKey("tblCaseIdentityDecisions.id"), nullable=True)


class CaseLiteratureReference(CommonMixin, Base):
    __tablename__ = "tblCaseLiteratureReferences"
    __table_args__ = (
        Index("ix_case_literature_case", "case_id"),
        Index("ix_case_literature_pmid", "pmid"),
        Index("ix_case_literature_doi", "doi"),
    )

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    title = Column(String(500), nullable=True)
    authors = Column(Text, nullable=True)
    journal = Column(String(255), nullable=True)
    publication_year = Column(Integer, nullable=True)
    volume = Column(String(100), nullable=True)
    issue = Column(String(100), nullable=True)
    pages = Column(String(100), nullable=True)
    doi = Column(String(255), nullable=True, index=True)
    pmid = Column(String(100), nullable=True, index=True)
    citation = Column(Text, nullable=True)
    linked_attachment_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=True)
    additional_source_text = Column(Text, nullable=True)
    import_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True, index=True)

    case = relationship("Case", back_populates="literature_references")
    linked_attachment = relationship("Attachment")
    import_batch = relationship("E2BImportBatch")


class CaseNarrative(CommonMixin, Base):
    __tablename__ = "tblCaseNarratives"
    __table_args__ = (
        Index("ix_case_narrative_case", "case_id"),
        Index("ix_case_narrative_type", "narrative_type"),
    )

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    narrative_type = Column(String(100), default="medical_narrative", nullable=False)
    narrative_text = Column(Text, nullable=True)
    language = Column(String(20), nullable=True)
    source = Column(String(100), nullable=True)
    import_batch_id = Column(String(36), ForeignKey("tblE2BImportBatches.id"), nullable=True, index=True)

    case = relationship("Case", back_populates="narratives")
    import_batch = relationship("E2BImportBatch")


class Submission(CommonMixin, Base):
    __tablename__ = "tblSubmissions"

    submission_number = Column(String(50), unique=True, index=True, nullable=False)
    submission_object_type = Column(String(50), default="case", nullable=False)
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True, index=True)
    pbrer_id = Column(String(36), nullable=True)
    rmp_id = Column(String(36), nullable=True)
    recipient_partner_id = Column(
        String(36),
        ForeignKey("tblPartners.id"),
        nullable=True,
        index=True,
    )
    recipient_type = Column(String(50), default="partner", nullable=False)
    recipient_country_code = Column(String(2), nullable=True)
    submission_type = Column(String(100), nullable=True)
    submission_format = Column(String(100), nullable=True)
    submission_status = Column(String(50), default="planned", index=True, nullable=False)
    due_date = Column(Date, index=True, nullable=True)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    acknowledged_at = Column(DateTime(timezone=True), nullable=True)
    acknowledgement_code = Column(String(100), nullable=True)
    error_message = Column(Text, nullable=True)
    submitted_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    case = relationship("Case", back_populates="submissions")
    recipient_partner = relationship("Partner", back_populates="submissions")
    submitted_by = relationship("User")
    psur_filing = relationship("PSURFiling", back_populates="submission", uselist=False)

    @property
    def psur_report_number(self):
        return self.psur_filing.report_number if self.psur_filing else None

    @property
    def psur_version_number(self):
        return self.psur_filing.version.number if self.psur_filing and self.psur_filing.version else None

    @property
    def psur_ais_number(self):
        return self.psur_filing.ais_number if self.psur_filing else None


class PSURFiling(Base):
    __tablename__ = "tblPSURFilings"

    submission_id = Column(String(36), ForeignKey("tblSubmissions.id"), primary_key=True)
    report_number = Column(Integer, ForeignKey("tblPSURReportRecords.number"), nullable=False, index=True)
    version_id = Column(String(36), ForeignKey("tblPSURReportVersions.id"))
    receipt_id = Column(String(36), ForeignKey("tblPSURDocuments.psur_document_id"))
    report_document_id = Column(String(36), ForeignKey("tblPSURDocuments.psur_document_id"))
    ais_number = Column(String(50))
    request_key = Column(String(64), unique=True)
    request_digest = Column(String(64))

    submission = relationship(Submission, back_populates="psur_filing")
    report = relationship(PSURReport, back_populates="filing_records")
    version = relationship(PSURReportVersion)
    receipt = relationship(PSURDocument, foreign_keys=[receipt_id])
    report_document = relationship(PSURDocument, foreign_keys=[report_document_id])
    additional_report_files = relationship("PSURFilingReportFile", order_by="PSURFilingReportFile.position",
                                           cascade="all, delete-orphan")
    changes = relationship("PSURFilingChange", order_by="PSURFilingChange.id")

    @property
    def report_documents(self):
        return ([self.report_document] if self.report_document else []) + [
            item.document for item in self.additional_report_files
        ]

    @property
    def filing_date(self):
        return self.submission.submitted_at.date() if self.submission.submitted_at else None

    @property
    def confirmed(self):
        from app.routers.placeholders import resolve_document_path

        receipt = self.receipt
        if not receipt or receipt.is_deleted or receipt.psur_plan_id != self.report.plan_id:
            return False
        path = resolve_document_path(receipt.file_path)
        return self.submission.submission_status.casefold() != "failed" and bool(path and path.is_file())


class PSURFilingReportFile(Base):
    __tablename__ = "tblPSURFilingReportFiles"

    submission_id = Column(String(36), ForeignKey("tblPSURFilings.submission_id"), primary_key=True)
    document_id = Column(String(36), ForeignKey("tblPSURDocuments.psur_document_id"), primary_key=True)
    position = Column(Integer, nullable=False)

    document = relationship(PSURDocument)


class PSURFilingChange(Base):
    __tablename__ = "tblPSURFilingChanges"

    id = Column(Integer, primary_key=True)
    submission_id = Column(String(36), ForeignKey("tblPSURFilings.submission_id"), nullable=False, index=True)
    actor_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    reason = Column(Text, nullable=False)
    before = Column(JSON, nullable=False)
    after = Column(JSON, nullable=False)

    actor = relationship(User)


class PSURVersionPackage(Base):
    __tablename__ = "tblPSURPackageRevisions"

    version_id = Column(String(36), ForeignKey("tblPSURReportVersions.id"), primary_key=True)
    revision = Column(Integer, primary_key=True)
    author_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    manifest = Column(JSON, nullable=False)
    checksum_sha256 = Column(String(64), nullable=False)

    author = relationship(User)
    decision = relationship("PSURPackageDecision", uselist=False)
    removal = relationship("PSURPackageRemoval", uselist=False, lazy="joined")


class PSURPackageDecision(Base):
    __tablename__ = "tblPSURPackageRevisionDecisions"
    __table_args__ = (ForeignKeyConstraint(
        ["version_id", "revision"], ["tblPSURPackageRevisions.version_id", "tblPSURPackageRevisions.revision"],
    ),)

    version_id = Column(String(36), primary_key=True)
    revision = Column(Integer, primary_key=True)
    author_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    result = Column(String(20), nullable=False)
    remarks = Column(Text)

    author = relationship(User)


class PSURPackageRemoval(Base):
    __tablename__ = "tblPSURPackageRevisionRemovals"
    __table_args__ = (ForeignKeyConstraint(
        ["version_id", "revision"], ["tblPSURPackageRevisions.version_id", "tblPSURPackageRevisions.revision"],
    ),)

    version_id = Column(String(36), primary_key=True)
    revision = Column(Integer, primary_key=True)
    actor_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)


class LiteratureSource(CommonMixin, Base):
    __tablename__ = "tblLiteratureSources"

    name = Column(String(255), nullable=False)
    source_key = Column(String(64), nullable=False, unique=True)
    category = Column(String(20), nullable=False)
    url = Column(String(1000), nullable=True)
    sections = Column(JSON, nullable=False, default=list)


class LiteratureWeeklySource(Base):
    __tablename__ = "tblLiteratureWeeklySources"
    __table_args__ = (
        UniqueConstraint("week_start", "source_key", name="uq_literature_weekly_source"),
    )

    id = Column(String(36), primary_key=True, default=new_uuid)
    week_start = Column(Date, nullable=False)
    source_key = Column(String(64), nullable=False)
    name = Column(Text, nullable=False)
    composition = Column(JSON, nullable=False)
    outcomes = Column(JSON, nullable=False)
    last_action = Column(JSON, nullable=True)
    version = Column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": version}


class LiteratureMonitoringPlan(CommonMixin, Base):
    __tablename__ = "tblLiteratureMonitoringPlans"
    __table_args__ = (
        Index("ix_literature_plan_partner_status", "partner_id", "status"),
        Index("ix_literature_plan_substance", "active_substance_id"),
        Index("ix_literature_plan_responsible", "responsible_user_id"),
        Index("ix_literature_plan_dates", "start_date", "end_date"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False, index=True)
    active_substance_id = Column(String(36), ForeignKey("tblSubstances.id"), nullable=True, index=True)
    monitoring_sources = Column(Text, nullable=False)
    separate_forms = Column(Boolean, nullable=False, default=False, server_default=false())
    frequency = Column(String(50), default="weekly", nullable=False, index=True)
    search_strategy = Column(Text, nullable=True)
    keywords = Column(Text, nullable=True)
    territory = Column(String(255), nullable=True)
    responsible_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True, index=True)
    start_date = Column(Date, nullable=False, index=True)
    end_date = Column(Date, nullable=True, index=True)
    status = Column(String(50), default="active", nullable=False, index=True)
    comment = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    partner = relationship("Partner")
    active_substance = relationship("Substance")
    responsible_user = relationship("User", foreign_keys=[responsible_user_id])
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    products = relationship(
        "LiteratureMonitoringPlanProduct",
        back_populates="plan",
        cascade="all, delete-orphan",
    )
    search_logs = relationship(
        "LiteratureSearchLog",
        back_populates="plan",
        cascade="all, delete-orphan",
    )
    results = relationship("LiteratureResult", back_populates="plan")


class LiteratureMonitoringPlanProduct(CommonMixin, Base):
    __tablename__ = "tblLiteratureMonitoringPlanProducts"
    __table_args__ = (
        UniqueConstraint("plan_id", "product_id", name="uq_literature_plan_product"),
        Index("ix_literature_plan_product_plan", "plan_id"),
        Index("ix_literature_plan_product_product", "product_id"),
    )

    plan_id = Column(String(36), ForeignKey("tblLiteratureMonitoringPlans.id"), nullable=False)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=False)

    plan = relationship("LiteratureMonitoringPlan", back_populates="products")
    product = relationship("Product")


class LiteratureSearchLog(CommonMixin, Base):
    __tablename__ = "tblLiteratureSearchLogs"
    __table_args__ = (
        Index("ix_literature_log_plan", "plan_id"),
        Index("ix_literature_log_partner_result", "partner_id", "result"),
        Index("ix_literature_log_search_date", "search_date"),
        Index("ix_literature_log_status", "status"),
    )

    plan_id = Column(String(36), ForeignKey("tblLiteratureMonitoringPlans.id"), nullable=False, index=True)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True, index=True)
    active_substance_id = Column(String(36), ForeignKey("tblSubstances.id"), nullable=True, index=True)
    search_date = Column(Date, nullable=False, index=True)
    searched_by_user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True, index=True)
    period_start = Column(Date, nullable=False, index=True)
    period_end = Column(Date, nullable=False, index=True)
    search_source = Column(String(255), nullable=False, index=True)
    search_strategy = Column(Text, nullable=True)
    publications_found = Column(Integer, default=0, nullable=False)
    relevant_publications = Column(Integer, default=0, nullable=False)
    result = Column(String(50), default="nothing_found", nullable=False, index=True)
    status = Column(String(50), default="completed", nullable=False, index=True)
    summary = Column(Text, nullable=True)
    comment = Column(Text, nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    plan = relationship("LiteratureMonitoringPlan", back_populates="search_logs")
    partner = relationship("Partner")
    active_substance = relationship("Substance")
    searched_by = relationship("User", foreign_keys=[searched_by_user_id])
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    products = relationship(
        "LiteratureSearchLogProduct",
        back_populates="search_log",
        cascade="all, delete-orphan",
    )
    results = relationship(
        "LiteratureResult",
        back_populates="search_log",
        cascade="all, delete-orphan",
    )


class LiteratureSearchLogProduct(CommonMixin, Base):
    __tablename__ = "tblLiteratureSearchLogProducts"
    __table_args__ = (
        UniqueConstraint("search_log_id", "product_id", name="uq_literature_log_product"),
        Index("ix_literature_log_product_log", "search_log_id"),
        Index("ix_literature_log_product_product", "product_id"),
    )

    search_log_id = Column(String(36), ForeignKey("tblLiteratureSearchLogs.id"), nullable=False)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=False)

    search_log = relationship("LiteratureSearchLog", back_populates="products")
    product = relationship("Product")


class LiteratureResult(CommonMixin, Base):
    __tablename__ = "tblLiteratureResults"
    __table_args__ = (
        Index("ix_literature_result_plan_status", "plan_id", "processing_status"),
        Index("ix_literature_result_partner", "partner_id"),
        Index("ix_literature_result_type_decision", "result_type", "pv_decision"),
        Index("ix_literature_result_publication_date", "publication_date"),
    )

    search_log_id = Column(String(36), ForeignKey("tblLiteratureSearchLogs.id"), nullable=True, index=True)
    plan_id = Column(String(36), ForeignKey("tblLiteratureMonitoringPlans.id"), nullable=False, index=True)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True, index=True)
    active_substance_id = Column(String(36), ForeignKey("tblSubstances.id"), nullable=True, index=True)
    publication_title = Column(String(500), nullable=False, index=True)
    authors = Column(Text, nullable=True)
    journal_source = Column(String(255), nullable=True, index=True)
    publication_year = Column(Integer, nullable=True, index=True)
    publication_date = Column(Date, nullable=True, index=True)
    doi = Column(String(255), nullable=True, index=True)
    url = Column(String(1000), nullable=True)
    abstract = Column(Text, nullable=True)
    relevance = Column(String(50), default="needs_assessment", nullable=False, index=True)
    result_type = Column(String(50), default="other", nullable=False, index=True)
    pv_decision = Column(String(50), default="no_action", nullable=False, index=True)
    processing_status = Column(String(50), default="new", nullable=False, index=True)
    specialist_comment = Column(Text, nullable=True)
    article_pdf_document_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=True)
    screenshot_document_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=True)
    linked_case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True, index=True)
    linked_psur_plan_id = Column(String(36), ForeignKey("tblPSURPlans.psur_plan_id"), nullable=True, index=True)
    linked_psmf_component_id = Column(String(36), ForeignKey("psmf_components.id"), nullable=True, index=True)
    rmp_reference = Column(String(255), nullable=True)
    created_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)
    updated_by = Column(String(36), ForeignKey("tblUsers.id"), nullable=True)

    search_log = relationship("LiteratureSearchLog", back_populates="results")
    plan = relationship("LiteratureMonitoringPlan", back_populates="results")
    partner = relationship("Partner")
    active_substance = relationship("Substance")
    article_pdf_document = relationship("Attachment", foreign_keys=[article_pdf_document_id])
    screenshot_document = relationship("Attachment", foreign_keys=[screenshot_document_id])
    linked_case = relationship("Case")
    linked_psur_plan = relationship("PSURPlan")
    linked_psmf_component = relationship("PSMFComponent")
    creator = relationship("User", foreign_keys=[created_by])
    updater = relationship("User", foreign_keys=[updated_by])
    products = relationship(
        "LiteratureResultProduct",
        back_populates="result",
        cascade="all, delete-orphan",
    )


class LiteratureResultProduct(CommonMixin, Base):
    __tablename__ = "tblLiteratureResultProducts"
    __table_args__ = (
        UniqueConstraint("result_id", "product_id", name="uq_literature_result_product"),
        Index("ix_literature_result_product_result", "result_id"),
        Index("ix_literature_result_product_product", "product_id"),
    )

    result_id = Column(String(36), ForeignKey("tblLiteratureResults.id"), nullable=False)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=False)

    result = relationship("LiteratureResult", back_populates="products")
    product = relationship("Product")


class PSMFComponent(CommonMixin, Base):
    __tablename__ = "psmf_components"
    __table_args__ = (
        UniqueConstraint("code", name="uq_psmf_component_code"),
        Index("ix_psmf_component_type_scope", "component_type", "scope"),
        Index("ix_psmf_component_status", "status"),
        Index("ix_psmf_component_partner", "partner_id"),
        Index("ix_psmf_component_parent", "parent_component_id"),
    )

    original_code = Column(String(100), nullable=True)
    original_title = Column(String(255), nullable=True)
    code = Column(String(100), nullable=False)
    title = Column(String(255), nullable=False)
    title_ru = Column(String(255), nullable=True)
    title_en = Column(String(255), nullable=True)
    component_type = Column(String(50), default="MAIN_SECTION", nullable=False)
    parent_component_id = Column(String(36), ForeignKey("psmf_components.id"), nullable=True)
    component_order = Column(Integer, default=0, nullable=False)
    scope = Column(String(50), default="GLOBAL", nullable=False)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True)
    description = Column(Text, nullable=True)
    is_required = Column(Boolean, default=True, nullable=False)
    is_optional = Column(Boolean, default=False, nullable=False)
    include_if_has_content = Column(Boolean, default=False, nullable=False)
    status = Column(String(50), default="draft", nullable=False, index=True)
    current_version = Column(String(50), default="0.1", nullable=False)
    current_version_id = Column(String(36), nullable=True)

    partner = relationship("Partner", back_populates="psmf_components")
    parent = relationship(
        "PSMFComponent",
        remote_side="PSMFComponent.id",
        back_populates="children",
    )
    children = relationship("PSMFComponent", back_populates="parent")
    blocks = relationship(
        "PSMFBlock",
        back_populates="component",
        cascade="all, delete-orphan",
        order_by="PSMFBlock.block_order.asc()",
    )
    versions = relationship(
        "PSMFComponentVersion",
        back_populates="component",
        cascade="all, delete-orphan",
        order_by="PSMFComponentVersion.created_at.desc()",
    )


class PSMFComponentVersion(Base):
    __tablename__ = "psmf_component_versions"
    __table_args__ = (
        UniqueConstraint("component_id", "version", name="uq_psmf_component_version"),
        Index("ix_psmf_version_component", "component_id"),
        Index("ix_psmf_version_status", "status"),
    )

    id = Column(String(36), primary_key=True, default=new_uuid)
    component_id = Column(
        String(36),
        ForeignKey("psmf_components.id"),
        nullable=False,
        index=True,
    )
    version = Column(String(50), nullable=False)
    row_version = Column(Integer, default=1, nullable=False)
    __mapper_args__ = {"version_id_col": row_version}
    content = Column(Text, nullable=False)
    status = Column(String(50), default="draft", nullable=False)
    change_summary = Column(Text, nullable=True)
    change_reason = Column(Text, nullable=True)
    created_by = Column(String(255), nullable=True)
    created_by_text = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        nullable=False,
    )
    approved_by = Column(String(255), nullable=True)
    approved_by_text = Column(String(255), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    approval_comment = Column(Text, nullable=True)
    is_locked = Column(Boolean, default=False, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    is_deleted = Column(Boolean, default=False, nullable=False)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    deleted_by = Column(String(36), nullable=True)
    delete_reason = Column(Text, nullable=True)

    component = relationship("PSMFComponent", back_populates="versions")


class PSMFBlock(CommonMixin, Base):
    __tablename__ = "psmf_blocks"
    __table_args__ = (
        UniqueConstraint("component_id", "code", "block_type", name="uq_psmf_block_code_type"),
        Index("ix_psmf_block_component", "component_id"),
        Index("ix_psmf_block_type", "block_type"),
        Index("ix_psmf_block_status", "status"),
        Index("ix_psmf_block_partner", "partner_id"),
        Index("ix_psmf_block_source", "source_module"),
    )

    component_id = Column(String(36), ForeignKey("psmf_components.id"), nullable=False)
    original_code = Column(String(100), nullable=True)
    original_title = Column(String(255), nullable=True)
    code = Column(String(100), nullable=False)
    title_ru = Column(String(255), nullable=False)
    title_en = Column(String(255), nullable=True)
    block_type = Column(String(50), nullable=False)
    block_order = Column(Integer, default=0, nullable=False)
    scope = Column(String(50), default="GLOBAL", nullable=False)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True)
    source_module = Column(String(100), nullable=True)
    source_filter_json = Column(Text, nullable=True)
    is_required = Column(Boolean, default=True, nullable=False)
    include_if_has_content = Column(Boolean, default=False, nullable=False)
    status = Column(String(50), default="draft", nullable=False, index=True)
    current_version_id = Column(String(36), nullable=True)

    component = relationship("PSMFComponent", back_populates="blocks")
    partner = relationship("Partner")
    versions = relationship(
        "PSMFBlockVersion",
        back_populates="block",
        cascade="all, delete-orphan",
        order_by="PSMFBlockVersion.created_at.desc()",
    )


class PSMFBlockVersion(CommonMixin, Base):
    row_version = Column(Integer, default=1, nullable=False)
    __tablename__ = "psmf_block_versions"
    __table_args__ = (
        UniqueConstraint("block_id", "version", name="uq_psmf_block_version"),
        Index("ix_psmf_block_version_block", "block_id"),
        Index("ix_psmf_block_version_status", "status"),
        Index("ix_psmf_block_partner_review", "partner_review_status"),
    )

    block_id = Column(String(36), ForeignKey("psmf_blocks.id"), nullable=False)
    version = Column(String(50), nullable=False)
    content = Column(Text, nullable=False)
    status = Column(String(50), default="draft", nullable=False)
    source_data_snapshot_json = Column(Text, nullable=True)
    change_summary = Column(Text, nullable=True)
    change_reason = Column(Text, nullable=True)
    created_by_text = Column(String(255), nullable=True)
    approved_by_text = Column(String(255), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    approval_comment = Column(Text, nullable=True)
    partner_review_status = Column(String(50), nullable=True)
    partner_reviewed_by_text = Column(String(255), nullable=True)
    partner_reviewed_at = Column(DateTime(timezone=True), nullable=True)
    partner_review_comment = Column(Text, nullable=True)
    is_locked = Column(Boolean, default=False, nullable=False)

    block = relationship("PSMFBlock", back_populates="versions")


class PSMFComment(CommonMixin, Base):
    __tablename__ = "psmf_comments"
    __table_args__ = (
        Index("ix_psmf_comment_object", "object_type", "object_id"),
        Index("ix_psmf_comment_status", "comment_status"),
    )

    object_type = Column(String(50), nullable=False)
    object_id = Column(String(36), nullable=False)
    comment_text = Column(Text, nullable=False)
    comment_status = Column(String(50), default="open", nullable=False)
    created_by_text = Column(String(255), nullable=True)
    resolved_by_text = Column(String(255), nullable=True)
    resolved_at = Column(DateTime(timezone=True), nullable=True)


class PSMFPartnerBuild(CommonMixin, Base):
    row_version = Column(Integer, default=1, nullable=False)
    __tablename__ = "psmf_partner_builds"
    __table_args__ = (
        Index("ix_psmf_build_partner", "partner_id"),
        Index("ix_psmf_build_type_status", "build_type", "build_status"),
    )

    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=False)
    build_type = Column(String(50), default="DRAFT", nullable=False)
    build_status = Column(String(50), default="generated", nullable=False)
    version = Column(String(50), default="1.0", nullable=False)
    generated_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    generated_by_text = Column(String(255), nullable=True)
    approved_by_text = Column(String(255), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    approval_comment = Column(Text, nullable=True)
    partner_review_status = Column(String(50), nullable=True)
    partner_reviewed_by_text = Column(String(255), nullable=True)
    partner_reviewed_at = Column(DateTime(timezone=True), nullable=True)
    partner_review_comment = Column(Text, nullable=True)
    warnings_json = Column(Text, nullable=True)
    docx_file_path = Column(String(500), nullable=True)
    pdf_file_path = Column(String(500), nullable=True)
    package_file_path = Column(String(500), nullable=True)

    partner = relationship("Partner")
    items = relationship(
        "PSMFPartnerBuildItem",
        back_populates="build",
        cascade="all, delete-orphan",
        order_by="PSMFPartnerBuildItem.created_at.asc()",
    )
    documents = relationship(
        "PSMFBuildDocument",
        back_populates="build",
        cascade="all, delete-orphan",
        order_by="PSMFBuildDocument.annex_code.asc(), PSMFBuildDocument.inclusion_order.asc()",
    )


class PSMFPartnerBuildItem(CommonMixin, Base):
    __tablename__ = "psmf_partner_build_items"
    __table_args__ = (
        Index("ix_psmf_build_item_build", "build_id"),
        Index("ix_psmf_build_item_component", "component_id"),
        Index("ix_psmf_build_item_block", "block_id"),
    )

    build_id = Column(String(36), ForeignKey("psmf_partner_builds.id"), nullable=False)
    component_id = Column(String(36), ForeignKey("psmf_components.id"), nullable=False)
    component_version_id = Column(String(36), ForeignKey("psmf_component_versions.id"), nullable=True)
    block_id = Column(String(36), ForeignKey("psmf_blocks.id"), nullable=True)
    block_version_id = Column(String(36), ForeignKey("psmf_block_versions.id"), nullable=True)
    code = Column(String(100), nullable=False)
    title_ru = Column(String(255), nullable=False)
    block_type = Column(String(50), nullable=True)
    status = Column(String(50), nullable=True)
    included_content_snapshot = Column(Text, nullable=True)
    source_data_snapshot_json = Column(Text, nullable=True)

    build = relationship("PSMFPartnerBuild", back_populates="items")
    component = relationship("PSMFComponent")
    component_version = relationship("PSMFComponentVersion")
    block = relationship("PSMFBlock")
    block_version = relationship("PSMFBlockVersion")


class PSMFBuildDocument(CommonMixin, Base):
    """Immutable document-version snapshot included in a concrete PSMF build."""

    __tablename__ = "psmf_build_documents"
    __table_args__ = (
        UniqueConstraint("build_id", "attachment_id", "document_version_id", "annex_code", name="uq_psmf_build_document"),
        Index("ix_psmf_build_document_build", "build_id"),
        Index("ix_psmf_build_document_attachment", "attachment_id"),
        Index("ix_psmf_build_document_version", "document_version_id"),
        Index("ix_psmf_build_document_annex", "annex_code"),
    )

    build_id = Column(String(36), ForeignKey("psmf_partner_builds.id"), nullable=False)
    attachment_id = Column(String(36), ForeignKey("tblAttachments.id"), nullable=False)
    document_version_id = Column(String(36), ForeignKey("tblDocumentVersions.id"), nullable=False)
    annex_code = Column(String(50), nullable=False)
    inclusion_order = Column(Integer, default=0, nullable=False)
    document_title_snapshot = Column(String(255), nullable=False)
    version_label_snapshot = Column(String(50), nullable=False)
    file_name_snapshot = Column(String(255), nullable=False)
    checksum_sha256_snapshot = Column(String(64), nullable=True)
    page_count_snapshot = Column(Integer, nullable=True)

    build = relationship("PSMFPartnerBuild", back_populates="documents")
    attachment = relationship("Attachment", back_populates="build_inclusions")
    document_version = relationship("DocumentVersion", back_populates="build_inclusions")


class PSMFSettings(CommonMixin, Base):
    __tablename__ = "psmf_settings"

    company_name = Column(String(255), default="ООО «АРС»", nullable=False)
    default_language = Column(String(10), default="ru", nullable=False)
    psmf_template_version = Column(String(50), default="RU-PSMF-2026.1", nullable=False)
    title_en_enabled = Column(Boolean, default=False, nullable=False)
    enable_docx_export = Column(Boolean, default=True, nullable=False)
    enable_pdf_export = Column(Boolean, default=True, nullable=False)
    default_empty_state_text = Column(
        Text,
        default="На дату формирования МФСФ сведения отсутствуют / не применимо.",
        nullable=False,
    )
    include_optional_annex_k_if_has_content = Column(Boolean, default=True, nullable=False)
    skip_empty_partner_specific_blocks = Column(Boolean, default=False, nullable=False)
    final_build_requires_all_required_components_approved = Column(Boolean, default=True, nullable=False)
    allow_final_build_with_warnings_after_confirmation = Column(Boolean, default=True, nullable=False)


class AuditTrail(CommonMixin, Base):
    __tablename__ = "tblAuditTrail"
    __table_args__ = (
        Index("ix_audit_entity", "entity_type", "entity_id"),
        Index("ix_audit_case_time", "case_id", "timestamp"),
        Index("ix_audit_module_time", "source_module", "changed_at"),
    )

    entity_type = Column(String(100), nullable=False)
    entity_id = Column(String(36), nullable=False)
    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=True, index=True)
    action = Column(String(50), index=True, nullable=False)
    field_name = Column(String(100), nullable=True)
    old_value = Column(Text, nullable=True)
    new_value = Column(Text, nullable=True)
    change_reason = Column(Text, nullable=True)
    user_id = Column(String(36), ForeignKey("tblUsers.id"), nullable=True, index=True)
    timestamp = Column(DateTime(timezone=True), default=utcnow, index=True, nullable=False)
    changed_by = Column(String(36), nullable=True, index=True)
    changed_at = Column(DateTime(timezone=True), nullable=True, index=True)
    source_module = Column(String(100), nullable=True, index=True)
    comment = Column(Text, nullable=True)
    ip_address = Column(String(100), nullable=True)
    correlation_id = Column(String(100), nullable=True)

    case = relationship("Case", back_populates="audit_entries")
    user = relationship("User", back_populates="audit_entries")


class SafetyReferenceDocument(Base):
    __tablename__ = "tblSafetyReferenceDocuments"
    __table_args__ = (
        UniqueConstraint("product_id", "kind", "title_key", "country_code", "registration_key",
                         name="uq_safety_reference_scope"),
    )

    id = Column(String(36), primary_key=True, default=new_uuid)
    product_id = Column(String(36), ForeignKey("tblProducts.id"), nullable=False)
    kind = Column(String(12), nullable=False)
    title = Column(String(255), nullable=False)
    title_key = Column(String(512), nullable=False)
    country_code = Column(String(2), nullable=False, default="")
    registration_id = Column(String(36), ForeignKey("tblProductRegistrationCertificates.id"))
    registration_key = Column(String(36), nullable=False, default="")
    version = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version}

    product = relationship(Product)
    registration = relationship(ProductRegistrationCertificate)
    revisions = relationship("SafetyReferenceRevision", order_by="SafetyReferenceRevision.number.desc()")

    @property
    def active_revision(self):
        return next((row for row in self.revisions if row.status == "active"), None)


class SafetyReferenceRevision(Base):
    __tablename__ = "tblSafetyReferenceRevisions"
    __table_args__ = (
        UniqueConstraint("document_id", "number", name="uq_safety_reference_number"),
        UniqueConstraint("document_id", "label", name="uq_safety_reference_label"),
        CheckConstraint("status IN ('active', 'draft', 'archived')", name="ck_safety_reference_status"),
    )

    id = Column(String(36), primary_key=True, default=new_uuid)
    document_id = Column(String(36), ForeignKey("tblSafetyReferenceDocuments.id"), nullable=False)
    number = Column(Integer, nullable=False)
    label = Column(String(50), nullable=False)
    status = Column(String(12), nullable=False)
    effective_from = Column(Date)
    effective_until = Column(Date)
    source = Column(String(255))
    change_summary = Column(Text)
    created_at = Column(DateTime(timezone=True), nullable=False, default=utcnow)
    created_by = Column(String(36), ForeignKey("tblUsers.id"))

    document = relationship(SafetyReferenceDocument, back_populates="revisions")
    files = relationship("SafetyReferenceFile", order_by="SafetyReferenceFile.position")


Index(
    "uq_safety_reference_active", SafetyReferenceRevision.document_id, unique=True,
    sqlite_where=SafetyReferenceRevision.status == "active",
    postgresql_where=SafetyReferenceRevision.status == "active",
)


class SafetyReferenceFile(Base):
    __tablename__ = "tblSafetyReferenceFiles"
    __table_args__ = (UniqueConstraint("revision_id", "position", name="uq_safety_reference_file_position"),)

    document_version_id = Column(String(36), ForeignKey("tblDocumentVersions.id"), primary_key=True)
    revision_id = Column(String(36), ForeignKey("tblSafetyReferenceRevisions.id"), nullable=False)
    position = Column(Integer, nullable=False)

    document_version = relationship(DocumentVersion)
    revision = relationship(SafetyReferenceRevision, back_populates="files")


class PSURSafetyReference(Base):
    __tablename__ = "tblPSURSafetyReferences"

    plan_id = Column(String(36), ForeignKey("tblPSURPlans.psur_plan_id"), primary_key=True)
    revision_id = Column(String(36), ForeignKey("tblSafetyReferenceRevisions.id"), primary_key=True)


from app import workflow_models  # noqa: E402, F401
from app import rmp_model  # noqa: E402, F401
from app import case_workspace_models  # noqa: E402, F401
