from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager, suppress
from typing import AsyncContextManager, Callable
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user
from models.chat import ChatSession
from models.config import settings
from models.database import get_db
from models.schemas import APIResponse
from models.user import User
from services.chat import (
    ChatRequest, confirm_action, conversation_messages, message_data, owned_session, principal_scope, run_chat,
)

router = APIRouter()

ChatDatabase = Callable[[], AsyncContextManager[AsyncSession]]


def chat_database() -> ChatDatabase:
    # FastAPI 0.115 closes request dependencies before consuming an SSE body.
    return asynccontextmanager(get_db)


@router.get("/chat/sessions", response_model=APIResponse)
async def list_sessions(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    rows = await db.scalars(select(ChatSession).where(
        ChatSession.user_id == user.user_id, ChatSession.scope == principal_scope(user),
    ).order_by(ChatSession.updated_at.desc()).limit(50))
    return APIResponse(success=True, data=[
        {"id": session.id, "title": session.title, "updated_at": session.updated_at} for session in rows.all()
    ])


@router.get("/chat/sessions/{session_id}", response_model=APIResponse)
async def get_session(session_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    session = await owned_session(db, user, str(session_id))
    messages = await conversation_messages(db, session.id, limit=100)
    return APIResponse(success=True, data={"id": session.id, "title": session.title,
                                            "messages": [message_data(message) for message in messages]})


@router.post("/chat/actions/{action_id}/confirm", response_model=APIResponse)
async def confirm_chat_action(action_id: UUID, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    return APIResponse(success=True, data=await confirm_action(db, user, str(action_id)))


@router.post("/stream/chat")
async def stream_chat(request: ChatRequest, user: User = Depends(get_current_user),
                      database: ChatDatabase = Depends(chat_database)):
    if not request.stream:
        async with database() as db:
            return APIResponse(success=True, data=await run_chat(request, user, db, lambda *_: None))
    return StreamingResponse(_generate_stream(request, user, database), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


def _sse_event(event: str, data: dict) -> str:
    payload = json.dumps({"type": event, "data": data}, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


async def _generate_stream(request: ChatRequest, user: User, database: ChatDatabase):
    queue: asyncio.Queue = asyncio.Queue()

    def emit(event, data):
        queue.put_nowait((event, data))

    async def work():
        try:
            if not settings.ai_write_enabled:
                emit("notice", {"message": "当前 AI 助手仅提供查询和分析", "ai_write": "disabled"})
            async with database() as db:
                result = await run_chat(request, user, db, emit)
            for offset in range(0, len(result["response"]), 200):
                emit("content", {"chunk": result["response"][offset:offset + 200], "session_id": result["session_id"]})
            emit("suggestions", {"suggestions": result["suggestions"]})
            emit("done", {key: value for key, value in result.items() if key not in {"response", "suggestions"}})
        except HTTPException as exc:
            emit("error", {"message": exc.detail})
        except Exception:
            logger.exception("Assistant turn failed")
            emit("error", {"message": "对话处理失败，请稍后重试"})
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(work())
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15)
            except TimeoutError:
                yield ": heartbeat\n\n"
                continue
            if event is None:
                break
            yield _sse_event(*event)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
