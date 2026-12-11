from sqlalchemy import Column, ForeignKey, JSON, String
from sqlalchemy.orm import relationship

from app.models import Base, CommonMixin


class RMP(CommonMixin, Base):
    __tablename__ = "tblRiskManagementPlans"

    inn = Column(String(255), nullable=False)
    holder_id = Column(ForeignKey("tblPartners.id"), nullable=False, index=True)
    holder_name = Column(String(255), nullable=False)
    # Versions, filing decisions, update tasks and measures belong to one card.
    # A single optimistic lock covers transitions that affect several of them.
    details = Column(JSON, nullable=False)
    holder = relationship("Partner")
