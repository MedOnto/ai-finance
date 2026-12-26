from datetime import datetime

from sqlalchemy import JSON, Column, DateTime, Integer, String, Text

from models.database import Base


class FinancialWorkflow(Base):
    __tablename__ = "financial_workflow"

    id = Column(String(36), primary_key=True)
    kind = Column(String(24), nullable=False, index=True)
    subject_key = Column(String(180), unique=True)
    center_id = Column(String(20), index=True)
    state = Column(String(24), nullable=False)
    author_id = Column(String(20), nullable=False)
    reviewer_id = Column(String(20))
    signer_id = Column(String(20))
    request = Column(JSON, nullable=False)
    source = Column(JSON, nullable=False)
    result = Column(JSON)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class FinancialWorkflowEvent(Base):
    __tablename__ = "financial_workflow_event"

    id = Column(Integer, primary_key=True, autoincrement=True)
    workflow_id = Column(String(36), nullable=False, index=True)
    actor_id = Column(String(20), nullable=False)
    action = Column(String(24), nullable=False)
    state = Column(String(24), nullable=False)
    note = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.now, nullable=False)


class WorkflowBudget(Base):
    __tablename__ = "financial_workflow_budget"

    budget_id = Column(String(20), primary_key=True)
    workflow_id = Column(String(36), nullable=False, index=True)
