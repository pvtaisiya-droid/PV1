from sqlalchemy import CheckConstraint, Column, Date, ForeignKey, JSON, String, Text
from sqlalchemy.orm import relationship

from app.models import Base, CommonMixin


class IcsrFormDraft(CommonMixin, Base):
    __tablename__ = "tblIcsrFormDrafts"
    __table_args__ = (
        CheckConstraint("status IN ('draft', 'prepared')", name="ck_icsr_form_status"),
    )

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    followup_id = Column(String(36), ForeignKey("tblFollowUps.id"), nullable=True)
    template_code = Column(String(40), nullable=False)
    partner_id = Column(String(36), ForeignKey("tblPartners.id"), nullable=True)
    status = Column(String(20), nullable=False, default="draft")
    values = Column(JSON, nullable=False)
    source_values = Column(JSON, nullable=False)


class CaseClarification(CommonMixin, Base):
    __tablename__ = "tblCaseClarifications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('waiting', 'partial', 'answered', 'closed_without_reply')",
            name="ck_case_clarification_status",
        ),
    )

    case_id = Column(String(36), ForeignKey("tblCases.id"), nullable=False, index=True)
    recipient = Column(String(255), nullable=False)
    question = Column(Text, nullable=False)
    sent_on = Column(Date, nullable=False)
    due_on = Column(Date, nullable=True)
    status = Column(String(24), nullable=False, default="waiting")
    resolution = Column(Text, nullable=True)
    attempts = Column(JSON, nullable=False, default=list)
    replies = relationship("CaseClarificationReply", back_populates="clarification", cascade="all, delete-orphan")


class CaseClarificationReply(Base):
    __tablename__ = "tblCaseClarificationReplies"

    clarification_id = Column(String(36), ForeignKey("tblCaseClarifications.id"), primary_key=True)
    followup_id = Column(String(36), ForeignKey("tblFollowUps.id"), primary_key=True, index=True)
    clarification = relationship(CaseClarification, back_populates="replies")
    followup = relationship("FollowUp")
