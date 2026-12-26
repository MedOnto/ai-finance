from sqlalchemy import Column, String, Text, Integer, Date, DateTime, JSON, UniqueConstraint
from models.database import Base
from datetime import datetime


class PendingItem(Base):
    __tablename__ = "pending_item"

    id = Column(String(64), primary_key=True)
    source_type = Column(String(32), nullable=False)
    source_id = Column(String(64), default="")
    source_year = Column(Integer, nullable=False)
    title = Column(String(256), nullable=False)
    description = Column(Text, default="")
    priority = Column(String(16), default="medium")
    assigned_to = Column(String(64), default="")
    due_date = Column(Date, nullable=True)
    status = Column(String(32), default="待解决")
    resolution = Column(Text, default="")
    target_year = Column(Integer, nullable=False)
    tags = Column(JSON, default=list)
    created_at = Column(DateTime, default=datetime.now)
    resolved_at = Column(DateTime, nullable=True)


class DueReminder(Base):
    """每个待办的每个截止日期只提醒一次。任务重跑命中同一键时不再插入。"""

    __tablename__ = "due_reminder"
    __table_args__ = (UniqueConstraint("pending_id", "due_date", name="uq_due_reminder_once"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    pending_id = Column(String(64), nullable=False)
    due_date = Column(Date, nullable=False)
    assignee_id = Column(String(64), nullable=False)
    source_type = Column(String(32), nullable=False)
    source_id = Column(String(64), nullable=False)
    reminded_at = Column(DateTime, default=datetime.now, nullable=False)
