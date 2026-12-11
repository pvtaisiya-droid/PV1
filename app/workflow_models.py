"""Persistent records for the PV1 quality, monitoring and training workspaces."""

from sqlalchemy import CheckConstraint, Column, Date, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from app.models import Base, CommonMixin


class SOPScope(CommonMixin, Base):
    __tablename__ = "tblSOPScopes"
    sop_id = Column(ForeignKey("tblSOPs.id"), nullable=False, unique=True)
    ownership = Column(String(20), nullable=False)
    partner_id = Column(ForeignKey("tblPartners.id"))
    partner = relationship("Partner")


class SOPApproval(CommonMixin, Base):
    __tablename__ = "tblSOPApprovals"
    sop_version_id = Column(ForeignKey("tblSOPVersions.id"), nullable=False, unique=True)
    approval_date = Column(Date)
    snapshot = Column(JSON, nullable=False, default=dict)
    document_id = Column(ForeignKey("tblAttachments.id"))
    approval_file_id = Column(ForeignKey("tblAttachments.id"))


class SOPForm(CommonMixin, Base):
    __tablename__ = "tblSOPForms"
    __table_args__ = (UniqueConstraint("sop_version_id", "code", "label", name="uq_sop_form_label"),)
    sop_version_id = Column(ForeignKey("tblSOPVersions.id"), nullable=False, index=True)
    code = Column(String(100), nullable=False)
    label = Column(String(50), nullable=False)
    title = Column(String(255), nullable=False)
    effective_date = Column(Date)
    state = Column(String(20), nullable=False)
    document_id = Column(ForeignKey("tblAttachments.id"))
    sop_version = relationship("SOPVersion")


class MonitoringStrategyRevision(CommonMixin, Base):
    __tablename__ = "tblMonitoringStrategyRevisions"
    __table_args__ = (UniqueConstraint("plan_id", "label", name="uq_monitoring_strategy_label"),)
    plan_id = Column(ForeignKey("tblLiteratureMonitoringPlans.id"), nullable=False, index=True)
    label = Column(String(50), nullable=False)
    title = Column(String(255), nullable=False)
    effective_date = Column(Date, nullable=False)
    snapshot = Column(JSON, nullable=False)
    document_id = Column(ForeignKey("tblAttachments.id"))
    plan = relationship("LiteratureMonitoringPlan")


class MonitoringLogContext(CommonMixin, Base):
    __tablename__ = "tblMonitoringLogContexts"
    search_log_id = Column(ForeignKey("tblLiteratureSearchLogs.id"), nullable=False, unique=True)
    strategy_id = Column(ForeignKey("tblMonitoringStrategyRevisions.id"))
    document_id = Column(ForeignKey("tblAttachments.id"))
    strategy = relationship("MonitoringStrategyRevision")


class RegulatoryLetter(CommonMixin, Base):
    __tablename__ = "tblRegulatoryLetters"
    title = Column(String(255), nullable=False)
    regulator = Column(String(255), nullable=False)
    reference = Column(String(100))
    country = Column(String(100))
    letter_date = Column(Date)
    received_date = Column(Date, nullable=False)
    partner_id = Column(ForeignKey("tblPartners.id"), index=True)
    product_id = Column(ForeignKey("tblProducts.id"))
    search_log_id = Column(ForeignKey("tblLiteratureSearchLogs.id"))
    responsible_id = Column(ForeignKey("tblUsers.id"))
    due_date = Column(Date)
    state = Column(String(20), nullable=False)
    action = Column(Text)
    conclusion = Column(Text)
    document_id = Column(ForeignKey("tblAttachments.id"))
    confirmation_id = Column(ForeignKey("tblAttachments.id"))


class Signal(CommonMixin, Base):
    __tablename__ = "tblSignals"
    __table_args__ = (CheckConstraint("stage BETWEEN 0 AND 5", name="ck_signal_stage"),)
    title = Column(String(255), nullable=False)
    detected_on = Column(Date, nullable=False)
    partner_id = Column(ForeignKey("tblPartners.id"), index=True)
    product_id = Column(ForeignKey("tblProducts.id"), index=True)
    responsible_id = Column(ForeignKey("tblUsers.id"))
    stage = Column(Integer, nullable=False, default=0)
    details = Column(JSON, nullable=False, default=dict)


class SignalStepResult(CommonMixin, Base):
    __tablename__ = "tblSignalStepResults"
    __table_args__ = (UniqueConstraint("signal_id", "stage", name="uq_signal_completed_stage"),)
    signal_id = Column(ForeignKey("tblSignals.id"), nullable=False, index=True)
    stage = Column(Integer, nullable=False)
    outcome = Column(Text, nullable=False)
    decided_on = Column(Date, nullable=False)
    actor_id = Column(ForeignKey("tblUsers.id"), nullable=False)
    snapshot = Column(JSON, nullable=False)
    actor = relationship("User")


class SignalEvidence(CommonMixin, Base):
    __tablename__ = "tblSignalEvidence"
    signal_id = Column(ForeignKey("tblSignals.id"), nullable=False, index=True)
    title = Column(String(255), nullable=False)
    case_id = Column(ForeignKey("tblCases.id"))
    result_id = Column(ForeignKey("tblLiteratureResults.id"))
    source_url = Column(String(1000))
    note = Column(Text)
    document_id = Column(ForeignKey("tblAttachments.id"))


class SignalMeasure(CommonMixin, Base):
    __tablename__ = "tblSignalMeasures"
    signal_id = Column(ForeignKey("tblSignals.id"), nullable=False, index=True)
    title = Column(String(255), nullable=False)
    responsible_id = Column(ForeignKey("tblUsers.id"))
    due_date = Column(Date)
    completed_on = Column(Date)
    state = Column(String(20), nullable=False)
    document_id = Column(ForeignKey("tblAttachments.id"))


class TrainingMaterial(CommonMixin, Base):
    __tablename__ = "tblTrainingMaterials"
    title = Column(String(255), nullable=False)


class TrainingMaterialRevision(CommonMixin, Base):
    __tablename__ = "tblTrainingMaterialRevisions"
    __table_args__ = (UniqueConstraint("material_id", "label", name="uq_training_material_label"),)
    material_id = Column(ForeignKey("tblTrainingMaterials.id"), nullable=False, index=True)
    label = Column(String(50), nullable=False)
    revision_date = Column(Date, nullable=False)
    review_date = Column(Date)
    audience = Column(String(20), nullable=False)
    partner_id = Column(ForeignKey("tblPartners.id"))
    sop_version_id = Column(ForeignKey("tblSOPVersions.id"), index=True)
    description = Column(Text)
    external_url = Column(String(1000))
    state = Column(String(20), nullable=False)
    document_id = Column(ForeignKey("tblAttachments.id"))
    material = relationship("TrainingMaterial")
    sop_version = relationship("SOPVersion")


class TrainingQuestion(CommonMixin, Base):
    __tablename__ = "tblTrainingQuestions"
    title = Column(Text, nullable=False)
    topic = Column(String(255))
    kind = Column(String(20), nullable=False)
    options = Column(Text)
    answer_key = Column(Text)
    material_revision_id = Column(ForeignKey("tblTrainingMaterialRevisions.id"))
    sop_version_id = Column(ForeignKey("tblSOPVersions.id"))
    audience = Column(String(20), nullable=False)
    partner_id = Column(ForeignKey("tblPartners.id"))
    state = Column(String(20), nullable=False)
    external_id = Column(String(255))


class TrainingAssignment(CommonMixin, Base):
    __tablename__ = "tblTrainingAssignments"
    title = Column(String(255), nullable=False)
    material_revision_id = Column(ForeignKey("tblTrainingMaterialRevisions.id"))
    sop_version_id = Column(ForeignKey("tblSOPVersions.id"), index=True)
    audience = Column(String(20), nullable=False)
    partner_id = Column(ForeignKey("tblPartners.id"))
    responsible_id = Column(ForeignKey("tblUsers.id"))
    due_date = Column(Date)
    state = Column(String(20), nullable=False)
    external_url = Column(String(1000))
    note = Column(Text)


class TrainingParticipant(CommonMixin, Base):
    __tablename__ = "tblTrainingParticipants"
    __table_args__ = (UniqueConstraint("assignment_id", "participant_key", name="uq_training_participant"),)
    assignment_id = Column(ForeignKey("tblTrainingAssignments.id"), nullable=False, index=True)
    employee_id = Column(ForeignKey("tblUsers.id"))
    partner_id = Column(ForeignKey("tblPartners.id"))
    title = Column(String(255), nullable=False)
    participant_key = Column(String(380), nullable=False)
    due_date = Column(Date)
    assignment = relationship("TrainingAssignment")


class TrainingCompletion(CommonMixin, Base):
    __tablename__ = "tblTrainingCompletions"
    participant_id = Column(ForeignKey("tblTrainingParticipants.id"), nullable=False, index=True)
    material_revision_id = Column(ForeignKey("tblTrainingMaterialRevisions.id"))
    sop_version_id = Column(ForeignKey("tblSOPVersions.id"))
    completed_on = Column(Date, nullable=False)
    result = Column(String(30), nullable=False)
    score = Column(String(100))
    external_id = Column(String(255))
    repeat_on = Column(Date)
    note = Column(Text)
    document_id = Column(ForeignKey("tblAttachments.id"))
    participant = relationship("TrainingParticipant")


WORKSPACE_DOCUMENT_TYPES = {
    "SOPApproval", "SOPForm", "MonitoringStrategyRevision", "MonitoringLogContext", "RegulatoryLetter",
    "SignalEvidence", "SignalMeasure", "TrainingMaterialRevision", "TrainingCompletion", "RMP",
}
