from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.auth import create_access_token
from main import app
from models.budget import BudgetItem, BudgetSubjectL1, BudgetSubjectL3
from models.config import settings
from models.database import Base, get_db
from models.user import User
from seed.seed_budget import L1_SUBJECTS
from tests.test_trial_workspace import TrialSession


async def test_trial_expense_full_lifecycle(monkeypatch):
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "trial")
    monkeypatch.setattr(settings, "TRIAL_CENTER_ID", "C001")
    monkeypatch.setattr(settings, "TRIAL_EXPENSE_APPROVERS", "bp,lead,legal")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        session.add(BudgetSubjectL1(**next(row for row in L1_SUBJECTS if row["l1_code"] == "B3")))
        session.add(BudgetSubjectL3(l3_code="B3-PILOT", l3_name="演练", l1_code="B3", control_tag="中心弱管控"))
        budget = BudgetItem(
            budget_id="PILOT-EXP", budget_name="演练", budget_category="A", l1_code="B3", l3_code="B3-PILOT",
            center_id="C001", department_id="D1", quadrant="稳定", status="已授予",
            annual_amount=1000, frozen_amount=1000, available_amount=1000, used_amount=0,
        )
        session.add(budget)
        for actor, role in (("employee","employee"), ("bp","finance_bp"), ("lead","center_manager"),
                            ("legal","finance_bp"), ("other","employee")):
            session.add(User(user_id=actor, username=actor, display_name=actor, role=role,
                             center_id="C001", department_id="D1", password_hash="unused"))
        session.commit()

        async def override():
            try:
                yield TrialSession(session)
                session.commit()
            except Exception:
                session.rollback()
                raise

        monkeypatch.setitem(app.dependency_overrides, get_db, override)

        def auth(actor):
            return {"Authorization": f"Bearer {create_access_token({'sub': actor})}"}

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            root = "/api/trial/expenses"
            async def submit(invoice):
                body = dict(request_id=str(uuid4()), budget_id=budget.budget_id, amount="100", description="差旅报销", invoice_number=invoice)
                res = await client.post(root, headers=auth("employee"), json=body)
                assert res.status_code == 200, res.text
                repeat = await client.post(root, headers=auth("employee"), json=body)
                assert repeat.json() == res.json()
                return root + "/" + res.json()["expense_id"]

            async def detail(path, actor):
                response = await client.get(path, headers=auth(actor))
                assert response.status_code == 200, response.text
                return response.json()

            async def decide(path, actor, approval_id, action="通过"):
                return await client.post(path + "/decision", headers=auth(actor), json={
                    "approval_id": approval_id, "action": action, "comment": "合成数据演练"
                })

            path = await submit("SYNTHETIC-1")
            assert budget.available_amount == 900 and budget.used_amount == 0
            assert (await client.get(path, headers=auth("other"))).status_code == 404
            chain = (await detail(path, "employee"))["steps"]
            assert (await decide(path, "lead", chain[1]["id"])).status_code == 409
            for actor, step in zip(("bp", "lead", "legal"), chain):
                response = await decide(path, actor, step["id"])
                assert response.status_code == 200, response.text
            final = await detail(path, "employee")
            assert final["status"] == "已核销" and final["occupation"] == "已核销"
            assert final["writeoff"] and {d["category"] for d in final["decisions"]} >= {"expense_submit", "approval_final", "budget_write_off"}
            assert (await decide(path, "legal", chain[-1]["id"])).status_code == 200
            assert budget.available_amount == 900 and budget.used_amount == 100

            path = await submit("SYNTHETIC-2")
            assert (await decide(path, "bp", (await detail(path, "bp"))["approval_id"], "驳回")).status_code == 200
            assert (await detail(path, "employee"))["occupation"] == "已释放"
            path = await submit("SYNTHETIC-3")
            for _ in range(2):
                res = await client.post(path + "/cancel", headers=auth("employee"))
                assert res.status_code == 200, res.text
            assert (await detail(path, "employee"))["status"] == "已取消"
            assert budget.available_amount == 900 and budget.used_amount == 100
