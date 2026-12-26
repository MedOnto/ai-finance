from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, Text, func

from models.database import Base


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id = Column(String(36), primary_key=True)
    user_id = Column(String(20), index=True, nullable=False)
    scope = Column(String(64), index=True, nullable=False)
    title = Column(String(120), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), nullable=False)


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(36), ForeignKey("chat_sessions.id"), index=True, nullable=False)
    role = Column(String(10), nullable=False)
    content = Column(Text, nullable=False)
    meta = Column(JSON, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)


class ChatAction(Base):
    __tablename__ = "chat_actions"

    id = Column(String(36), primary_key=True)
    session_id = Column(String(36), ForeignKey("chat_sessions.id"), index=True, nullable=False)
    tool = Column(String(40), nullable=False)
    arguments = Column(JSON, nullable=False)
    executed_at = Column(DateTime, nullable=True)
    result = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False)


class AuditEntry(Base):
    __tablename__ = "ai_audit_entries"

    id = Column(String(36), primary_key=True)
    actor = Column(String(20), index=True, nullable=False)
    action = Column(String(40), index=True, nullable=False)
    resource = Column(String(64), index=True, nullable=False)
    payload = Column(JSON, nullable=False)
    signature = Column(String(64), nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
