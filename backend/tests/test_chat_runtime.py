import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from agents import finance_agent
from agents import supervisor as supervisor_module
from api.auth import create_access_token
from api.stream import chat_database
from main import app
from models.alert import AlertRecord
from models.budget import BudgetItem
from models.chat import AuditEntry, ChatAction, ChatMessage, ChatSession
from models.config import settings
from models.database import Base, get_db
from models.memory import MemoryEntry
from models.user import User
from tests.test_budget_alert_review import TestSessionAdapter


class ChatDB(TestSessionAdapter):
    async def scalars(self, *args, **kwargs):
        return self.session.scalars(*args, **kwargs)

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()

    def add_all(self, rows):
        self.session.add_all(rows)


class ModelDouble:
    def __init__(self):
        self.requests = []
        self.queries = []

    def bind_tools(self, tools):
        names = {tool["function"]["name"] for tool in tools}
        assert "get_budget_status" in names and "get_alert_status" in names
        assert "create_budget" not in names and "write_off" not in names
        return self

    async def invoke(self, messages, **_):
        self.requests.append([dict(message) for message in messages])
        tools = [message for message in messages if message["role"] == "tool"]
        if len(tools) < 2:
            name = ["get_budget_status", "get_alert_status"][len(tools)]
            return SimpleNamespace(content="", tool_calls=[{
                "id": str(uuid4()), "type": "function", "function": {"name": name, "arguments": "{}"},
            }])
        self.queries.append([json.loads(message["content"]) for message in tools])
        return SimpleNamespace(content="该中心已有预算与预警记录，可继续查询明细。", tool_calls=None)


async def test_chat_auth_center_history_tools_and_audit(monkeypatch):
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "demo")
    monkeypatch.setattr(settings, "ENABLE_AI_WRITE", False)
    monkeypatch.setattr(settings, "SECRET_KEY", "isolated-chat-runtime-test-secret")
    supervisor = supervisor_module.Supervisor()

    async def classify(_):
        return "budget_query", 1.0

    monkeypatch.setattr(supervisor._classifier, "classify", classify)
    monkeypatch.setattr(supervisor_module, "_default_supervisor", supervisor)
    model = ModelDouble()
    monkeypatch.setattr(finance_agent, "get_llm_client", lambda: model)
    engine = create_engine("sqlite://")
    models = (User, BudgetItem, AlertRecord, ChatSession, ChatMessage, ChatAction, AuditEntry, MemoryEntry)
    Base.metadata.create_all(engine, tables=[model.__table__ for model in models])

    with Session(engine, expire_on_commit=False) as session:
        for center, user_id in [("C001", "bp-a"), ("C002", "bp-b")]:
            session.add(User(user_id=user_id, username=user_id, display_name=user_id, role="finance_bp",
                             center_id=center, password_hash="unused", is_active=True))
            session.add(BudgetItem(budget_id=f"BG-{center}", budget_name=f"{center}预算", budget_category="A",
                                   center_id=center, l1_code="B1", quadrant="稳定", annual_amount=1000))
            session.add(AlertRecord(alert_id=f"AL-{center}", budget_id=f"BG-{center}", l1_code="B1",
                                    alert_level="红色", alert_type="实时核销预警", alert_status="开放"))
        session.commit()

        async def db_override():
            yield ChatDB(session)

        monkeypatch.setitem(app.dependency_overrides, get_db, db_override)
        monkeypatch.setitem(app.dependency_overrides, chat_database, lambda: asynccontextmanager(db_override))

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            auth = {actor: {"Authorization": f"Bearer {create_access_token({'sub': actor})}"} for actor in ("bp-a", "bp-b")}
            input_turn = {"messages": [{"role": "user", "content": "请查询预算和预警是否有关联。"}]}
            assert (await client.get("/api/analysis/execution-rates")).status_code == 401
            assert (await client.post("/api/stream/chat", json=input_turn)).status_code == 401
            assert (await client.get("/api/ontology/traces", headers=auth["bp-a"])).status_code == 403
            assert (await client.get("/api/budget/items/BG-C002", headers=auth["bp-a"])).status_code == 403
            assert (await client.post("/api/stream/chat", headers=auth["bp-a"], json={
                **input_turn, "stream": False, "context": {"center_id": "C002"},
            })).status_code == 403
            streamed = await client.post("/api/stream/chat", headers=auth["bp-a"], json=input_turn)
            assert streamed.status_code == 200
            events = [json.loads(line.removeprefix("data: ")) for line in streamed.text.splitlines() if line.startswith("data: ")]
            event_types = [event["type"] for event in events]
            assert event_types.count("tool_start") == 2
            assert event_types.count("tool_result") == 2
            assert event_types.index("reflection") < event_types.index("content")
            session_id = events[-1]["data"]["session_id"]
            assert events[-1]["type"] == "done"
            assert [row["budget_id"] for row in model.queries[0][0]["data"]] == ["BG-C001"]
            assert [row["alert_id"] for row in model.queries[0][1]["data"]] == ["AL-C001"]
            assert (await client.get(f"/api/chat/sessions/{session_id}", headers=auth["bp-b"])).status_code == 404

            followup = await client.post("/api/agents/finance/execute", headers=auth["bp-a"], json={
                "session_id": session_id, "messages": [{"role": "user", "content": "请继续说明。"}],
            })
            assert followup.status_code == 200, followup.text
            assert followup.json()["data"]["session_id"] == session_id
            assert any(message["content"] == input_turn["messages"][0]["content"] for message in model.requests[3])
            history = (await client.get(f"/api/chat/sessions/{session_id}", headers=auth["bp-a"])).json()["data"]
            assert [message["role"] for message in history["messages"]] == ["user", "assistant", "user", "assistant"]
            assert supervisor.get_metrics()["tool_call_count"] == 4
            audits = session.scalars(select(AuditEntry).where(AuditEntry.resource == session_id)).all()
            assert len(audits) == 2 and all(len(row.signature) == 64 for row in audits)


def test_semantic_cache_scope_separates_users_and_roles():
    from services.semantic_cache import SemanticCache

    cache = SemanticCache()
    cache.set("解释一下双签", "业务规则解释", scope="bp-a:C001")
    assert cache.get("解释一下双签", scope="bp-a:C001").hit
    assert not cache.get("解释一下双签", scope="bp-b:C002").hit
    assert not cache.get("解释一下双签", scope="dept-a:C001").hit


async def test_redis_lease_allows_one_scheduler_to_run(monkeypatch):
    import asyncio

    from services.scheduler import TaskScheduler

    class LeaseStore:
        def __init__(self):
            self.keys = {}

        async def set(self, key, value, nx=False, ex=None):
            if nx and key in self.keys:
                return False
            self.keys[key] = value
            return True

        async def mget(self, keys):
            return [self.keys.get(key) for key in keys]

    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "prod")
    redis = LeaseStore()
    primary, secondary = TaskScheduler(redis=redis), TaskScheduler(redis=redis)
    called = []

    async def run():
        called.append("run")

    for scheduler in (primary, secondary):
        scheduler.schedule("scan", "every_minute", run)
        await scheduler.start()
    await asyncio.sleep(0)
    assert called == ["run"]
    assert (await secondary.shared_job_status())["scan"]["result"] == "ok"
    await primary.stop()
    await secondary.stop()


async def test_human_confirmation_rechecks_scope_role_and_separation_of_duties(monkeypatch):
    from datetime import datetime, timezone

    from models.alert import AlertClosure, BudgetAlertReview
    from models.decision import DecisionRecordRow
    from services.chat import principal_scope

    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "demo")
    monkeypatch.setattr(settings, "ENABLE_AI_WRITE", True)
    monkeypatch.setattr(settings, "SECRET_KEY", "isolated-approval-runtime-secret")

    engine = create_engine("sqlite://")
    models = (User, BudgetItem, AlertRecord, AlertClosure, BudgetAlertReview, ChatSession, ChatAction,
              AuditEntry, DecisionRecordRow)
    Base.metadata.create_all(engine, tables=[model.__table__ for model in models])
    with Session(engine, expire_on_commit=False) as session:
        bp = User(user_id="bp", username="bp", display_name="财务 BP", role="finance_bp",
                  center_id="C001", password_hash="unused", is_active=True)
        other = User(user_id="bp-other", username="bp-other", display_name="另一财务 BP", role="finance_bp",
                     center_id="C001", password_hash="unused", is_active=True)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        chat_id, action_id = str(uuid4()), str(uuid4())
        session.add_all([
            bp, other,
            BudgetItem(budget_id="BG-TEST", budget_name="核对预算", center_id="C001", budget_category="A",
                       l1_code="B1", quadrant="稳定", annual_amount=1000),
            AlertRecord(alert_id="AL-TEST", budget_id="BG-TEST", alert_level="红色", l1_code="B1",
                        alert_type="实时核销预警", alert_status="待闭环确认", trigger_value=1200, threshold_value=1000),
            AlertClosure(closure_id="CL-TEST", alert_id="AL-TEST", business_responder="bp",
                         business_response="核对超支明细并安排财务复核。", closure_status="待BP确认"),
            ChatSession(id=chat_id, user_id=bp.user_id, scope=principal_scope(bp), title="预警确认"),
            ChatAction(id=action_id, session_id=chat_id, tool="confirm_closure", created_at=now,
                       arguments={"alert_id": "AL-TEST", "closure_id": "CL-TEST",
                                  "bp_confirmation": "已核对整改措施，同意进入复核。"}),
        ])
        session.commit()

        async def db_override():
            try:
                yield ChatDB(session)
                session.commit()
            except Exception:
                session.rollback()
                raise

        monkeypatch.setitem(app.dependency_overrides, get_db, db_override)
        auth = lambda actor: {"Authorization": f"Bearer {create_access_token({'sub': actor})}"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            path = f"/api/chat/actions/{action_id}/confirm"
            assert (await client.post(path, headers=auth("bp-other"))).status_code == 404
            denied = await client.post(path, headers=auth("bp"))
            assert denied.status_code == 400
            assert session.get(ChatAction, action_id).executed_at is None
            session.get(AlertClosure, "CL-TEST").business_responder = "business-owner"
            session.commit()
            allowed = await client.post(path, headers=auth("bp"))
            assert allowed.status_code == 200, allowed.text
            assert allowed.json()["data"]["closure_id"] == "CL-TEST"
            assert (await client.post(path, headers=auth("bp"))).json() == allowed.json()
            assert session.get(AlertClosure, "CL-TEST").bp_confirmer == "bp"
            assert len(session.scalars(select(AuditEntry).where(AuditEntry.resource == action_id)).all()) == 1
