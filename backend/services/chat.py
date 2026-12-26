from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from agents.state import AgentState
from agents.supervisor import get_supervisor
from models.chat import ChatAction, ChatMessage, ChatSession
from models.config import settings
from services.audit_log import record_audit
from services.memory import MemoryManager


class ChatContext(BaseModel):
    page: str | None = Field(None, max_length=60)
    budget_id: str | None = Field(None, max_length=20)
    alert_id: str | None = Field(None, max_length=20)
    expense_id: str | None = Field(None, max_length=20)
    pipeline_id: str | None = Field(None, max_length=40)
    center_id: str | None = Field(None, max_length=10)
    period: str | None = Field(None, pattern=r"^\d{4}-(?:0[1-9]|1[0-2]|Q[1-4])$")


class ChatInputMessage(BaseModel):
    role: str
    content: str = Field(max_length=8000)


class ChatRequest(BaseModel):
    messages: list[ChatInputMessage] = Field(min_length=1, max_length=24)
    context: ChatContext = Field(default_factory=ChatContext)
    session_id: UUID | None = None
    stream: bool = True


_memory = MemoryManager()
_ACTION_DESTINATIONS = {
    "create_budget": ("查看预算编制", "/budget"),
    "grant_a_class": ("前往预算授予", "/budget"),
    "grant_b_class": ("前往预算授予", "/budget"),
    "b2a_convert": ("前往 B→A 转换", "/financial-workflows"),
    "submit_expense": ("前往费用报销", "/expense"),
    "write_off": ("打开报销单核对", "/expense"),
    "respond_alert": ("前往处理预警", "/alert"),
    "confirm_closure": ("前往双签确认", "/alert"),
    "escalate_alert": ("查看预警升级条件", "/alert"),
    "generate_report": ("打开报表中心", "/report"),
    "generate_monthly_flash": ("打开报表中心", "/report"),
    "generate_quarterly_report": ("打开报表中心", "/report"),
    "generate_annual_review": ("打开报表中心", "/report"),
}


def principal_scope(user, center_id=None) -> str:
    return sha256(f"{user.user_id}|{user.role}|{user.center_id}|{center_id or ''}".encode()).hexdigest()


async def owned_session(db, user, session_id: str, *, lock: bool = False):
    session = await db.get(ChatSession, session_id, with_for_update=lock)
    if not session or session.user_id != user.user_id or session.scope != principal_scope(user):
        raise HTTPException(404, "会话不存在或不可见")
    return session


def message_data(message: ChatMessage) -> dict:
    return {"id": str(message.id), "role": message.role, "content": message.content,
            "timestamp": message.created_at, **(message.meta or {})}


async def conversation_messages(db, session_id: str, *, limit: int = 24):
    result = await db.execute(select(ChatMessage).where(ChatMessage.session_id == session_id)
                              .order_by(ChatMessage.id.desc()).limit(limit))
    return list(reversed(result.scalars().all()))


def _nav_action(tool: str, args: dict) -> dict:
    label, target = _ACTION_DESTINATIONS[tool]
    fields = {"alert_id", "budget_id", "expense_id"}
    payload = {key: args[key] for key in fields & args.keys()
               if isinstance(args[key], str) and len(args[key]) <= 20}
    return {"label": label, "action_type": "navigate", "target": target, "payload": payload}


def _can_confirm_alert(user) -> bool:
    from api.permission_middleware import ontology_role, permission_engine

    return settings.ai_write_enabled and permission_engine.check_ai_action(
        "alert_monitoring", ontology_role(user), "execute_low_risk",
    ).allowed


async def _propose(db, session, user, context, tool: str, args: dict) -> dict:
    from api.alert import _alert_for_user

    action = _nav_action(tool, args)
    if tool == "escalate_alert" and _can_confirm_alert(user):
        alert_id = args.get("alert_id")
        if isinstance(alert_id, str) and len(alert_id) <= 20:
            try:
                _, budget = await _alert_for_user(alert_id, db, user)
            except HTTPException:
                return {"error": "预警不存在或不可见"}
            if context.get("center_id") and (budget is None or budget.center_id != context["center_id"]):
                return {"error": "预警不在当前会话选定的中心"}
            action_id = str(uuid4())
            db.add(ChatAction(id=action_id, session_id=session.id, tool=tool, arguments={"alert_id": alert_id},
                              created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
            action = {"label": f"确认升级预警 {alert_id}", "action_type": "execute_tool", "target": action_id}
    if tool == "confirm_closure" and user.role == "finance_bp" and _can_confirm_alert(user):
        from models.alert import AlertClosure

        closure_id, opinion = args.get("closure_id"), args.get("bp_confirmation")
        if not isinstance(closure_id, str) or not isinstance(opinion, str) or not 10 <= len(opinion.strip()) <= 1500:
            return {"error": "确认需填写闭环记录和明确的财务意见"}
        closure = await db.get(AlertClosure, closure_id)
        if closure is None or closure.closure_status != "待BP确认":
            return {"error": "闭环记录不存在或已处理"}
        _, budget = await _alert_for_user(closure.alert_id, db, user)
        if not budget or (context.get("center_id") and budget.center_id != context["center_id"]):
            return {"error": "预警不在当前会话选定的中心"}
        if closure.business_responder in (user.user_id, user.username, user.display_name):
            return {"error": "整改人与确认人必须是不同账号"}
        action_id = str(uuid4())
        db.add(ChatAction(id=action_id, session_id=session.id, tool=tool, arguments={
            "alert_id": closure.alert_id, "closure_id": closure_id, "bp_confirmation": opinion.strip(),
        }, created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        action = {"label": f"确认预警整改 {closure.alert_id}", "action_type": "execute_tool",
                  "target": action_id, "payload": {"opinion": opinion.strip()}}
    return action


async def confirm_action(db, user, action_id: str) -> dict:
    from api.alert import _alert_for_user, alert_engine

    if not _can_confirm_alert(user):
        raise HTTPException(403, "当前角色未获得 AI 预警处理权限")
    action = await db.get(ChatAction, action_id, with_for_update=True)
    if not action:
        raise HTTPException(404, "动作不存在")
    await owned_session(db, user, action.session_id)
    if action.executed_at:
        return action.result
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if now - action.created_at > timedelta(minutes=15):
        raise HTTPException(409, "动作已失效，请重新生成")
    alert_id = action.arguments["alert_id"]
    await _alert_for_user(alert_id, db, user, lock=True)
    if action.tool == "escalate_alert":
        try:
            escalation = await alert_engine.escalate_alert(alert_id, db, actor_id=user.user_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        action.result = {"alert_id": alert_id, "escalation_id": escalation.escalation_id}
    elif action.tool == "confirm_closure" and user.role == "finance_bp":
        from api.alert import confirm_closure
        from models.alert import AlertClosure

        closure = (await db.scalars(select(AlertClosure).where(
            AlertClosure.alert_id == alert_id, AlertClosure.closure_status == "待BP确认",
        ).order_by(AlertClosure.created_at.desc(), AlertClosure.closure_id.desc()).limit(1))).first()
        if not closure or closure.closure_id != action.arguments["closure_id"]:
            raise HTTPException(409, "整改记录已变更，请重新确认")
        result = await confirm_closure(alert_id, {"bp_confirmation": action.arguments["bp_confirmation"]}, db, user)
        action.result = {"alert_id": alert_id, "closure_id": result.data["closure_id"]}
    else:
        raise HTTPException(403, "该动作必须在业务工作台确认")
    action.executed_at = now
    await record_audit(db, actor=user.user_id, action="chat_action_confirmed",
                       resource=action.id, details={"tool": action.tool, **action.result})
    return action.result


async def run_chat(request: ChatRequest, user, db, emit) -> dict:
    from api.deps import resolve_effective_center_id

    last = request.messages[-1]
    if last.role != "user" or not last.content.strip():
        raise HTTPException(422, "请提交一条用户消息")
    text = last.content.strip()
    context = request.context.model_dump(exclude_none=True)
    center = resolve_effective_center_id(user, context.get("center_id"))
    scope = principal_scope(user, center)
    if request.session_id:
        session = await owned_session(db, user, str(request.session_id), lock=True)
    else:
        session = ChatSession(id=str(uuid4()), user_id=user.user_id, scope=principal_scope(user), title=text[:80])
        db.add(session)
        await db.flush()
    emit("thinking", {"session_id": session.id, "message": "正在检查数据范围并分析问题"})
    recent = await conversation_messages(db, session.id)
    messages = [{"role": item.role, "content": item.content[:6000]} for item in recent
                if (item.meta or {}).get("data_scope", scope) == scope]
    memory = await _memory.search(scope, text, memory_type="episodic", top_k=2, db=db)
    context.update(center_id=center, principal=user, cache_scope=f"{scope}:{context.get('period', '-')}",
                   db=db, emit=emit)
    if messages and memory:
        messages.insert(0, {"role": "system", "content": "同权限范围的历史线索：" +
                         "\n".join(item["content"][:300] for item in memory if item["relevance"] > .4)})
    messages.append({"role": "user", "content": text})

    actions = []

    async def propose(tool, args):
        action = await _propose(db, session, user, context, tool, args)
        if "error" not in action:
            actions.append(action)
            return {"status": "awaiting_human", "label": action["label"]}
        return action

    def prefill(payload):
        from api.permission_middleware import ontology_role, permission_engine

        if settings.ai_write_enabled and permission_engine.check_ai_action(
            "budget_adjustment", ontology_role(user), "suggest",
        ).allowed:
            actions.append({"label": "预填预算调拨申请", "action_type": "prefill_form", "target": "/budget",
                            "payload": {"prefill": "transfer", **payload}})

    context["propose"] = propose
    context["prefill"] = prefill
    state = await get_supervisor().run(AgentState(messages=messages, context=context))
    response = state["response"]
    if not state["safe"] or not state["hallucination_safe"]:
        actions = []
    else:
        actions = list({str(action): action for action in actions}.values())
    latest_input = next(item["content"] for item in reversed(state["messages"]) if item["role"] == "user")
    stored_input = latest_input if state["safe"] else "［已拦截的消息］"
    if not recent:
        session.title = stored_input[:80]
    session.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add_all([
        ChatMessage(session_id=session.id, role="user", content=stored_input, meta={"data_scope": scope}),
        ChatMessage(session_id=session.id, role="assistant", content=response,
                    meta={"data_scope": scope, "suggestions": actions}),
    ])
    if state["safe"] and state["hallucination_safe"]:
        await _memory.store(scope, "episodic", f"问题：{stored_input[:200]}\n结论：{response[:300]}", db=db)
    audit_id = await record_audit(db, actor=user.user_id, action="chat_turn", resource=session.id, details={
        "intent": state["intent"], "safe": state["safe"], "grounded": state["hallucination_safe"], "center_id": center,
        "cache_hit": state.get("cache_hit", False), "suggestion_count": len(actions),
    })
    await db.commit()
    return {"session_id": session.id, "response": response, "intent": state["intent"],
            "agent": state["agent_name"], "suggestions": actions, "trace_id": audit_id}
