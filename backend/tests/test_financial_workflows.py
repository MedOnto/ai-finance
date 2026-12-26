from decimal import Decimal
from uuid import uuid4

import pytest

from main import app
from models.budget import BudgetItem, BudgetSubjectL3
from models.config import settings
from models.database import get_db
from models.scenario import BudgetReserve
from models.strategic import StrategicInitiative
from models.user import User
from tests.test_remaining_trial_flows import IsolatedSession, auth, client, isolated_db

ROOT = "/api/financial-workflows"


class WorkflowSession(IsolatedSession):
    def add_all(self, rows):
        self.session.add_all(rows)

    async def delete(self, row):
        self.session.delete(row)


@pytest.fixture
def workflows_db(isolated_db, monkeypatch):
    monkeypatch.setattr(settings, "COMMITTEE_APPROVER_IDS", "committee")
    isolated_db.add(User(
        user_id="committee", username="committee", display_name="committee", password_hash="unused", role="admin",
    ))
    isolated_db.add(BudgetSubjectL3(l3_code="B3-TEST", l3_name="测试科目", l1_code="B3", control_tag="中心弱管控"))
    isolated_db.commit()

    async def override():
        try:
            yield WorkflowSession(isolated_db)
            isolated_db.commit()
        except Exception:
            isolated_db.rollback()
            raise

    monkeypatch.setitem(app.dependency_overrides, get_db, override)
    return isolated_db


async def post(api, path, actor, body, expected=200):
    response = await api.post(path, headers=auth(actor), json=body)
    assert response.status_code == expected, response.text
    return response.json()


async def decide(api, row, actor, action, expected=200):
    return await post(api, f"{ROOT}/{row['id']}/decisions", actor, {"action": action, "note": "隔离凭证"}, expected)


async def test_zbb_signoff_prevents_legacy_grant_before_posting(workflows_db):
    initiative = StrategicInitiative(
        initiative_id="ISO-ZBB", initiative_name="会签举措", owner_center="C001", owner_manager="author",
        strategic_intent_l1="创新研发", strategic_intent_l2="产品线A×华东", status="规划中",
    )
    workflows_db.add(initiative)
    workflows_db.commit()
    async with client() as api:
        body = {
            "request_id": str(uuid4()), "evidence": "审批依据", "year": 2026,
            "initiative_id": initiative.initiative_id, "constraint": "80.00",
            "lines": [{"name": "决策单元", "l3_code": "B3-TEST", "category": "A",
                       "level": "最低", "amount": "75.25", "justification": "已核查合同"}],
        }
        row = await post(api, ROOT + "/zbb/prepare", "author", body)
        repeated = await post(api, ROOT + "/zbb/prepare", "author", body)
        assert row["id"] == repeated["id"]
        item_id = row["source"]["allocations"][0]["budget_id"]
        await post(api, f"/api/budget/items/{item_id}/grant-a", "approver", {}, 409)
        await decide(api, row, "author", "review", 409)
        await decide(api, row, "bp", "review")
        await decide(api, row, "approver", "sign", 409)
        await decide(api, row, "committee", "sign")
        posted = await decide(api, row, "bp", "post")
        assert posted["state"] == "已入账"
        assert initiative.status == "执行中"
        budget = workflows_db.get(BudgetItem, item_id)
        assert budget.status == "已授予" and budget.available_amount == Decimal("75.25")


async def test_reserve_retry_checks_the_latest_balance(workflows_db):
    workflows_db.add(BudgetReserve(id=1, reserve_name="隔离", total_amount=100, available_amount=100))
    budget = BudgetItem(
        budget_id="ISO-RES-BUDGET", budget_name="隔离", budget_category="A", center_id="C001",
        l1_code="B3", quadrant="稳定", annual_amount=200, available_amount=200, status="已授予",
    )
    workflows_db.add(budget)
    workflows_db.commit()
    async with client() as api:
        first = await post(api, ROOT + "/reserve", "author", {
            "request_id": str(uuid4()), "evidence": "储备依据", "reason": "事由",
            "reserve_id": 1, "budget_id": budget.budget_id, "budget_year": 2026, "amount": "50.10",
        })
        await decide(api, first, "bp", "post", 409)
        await decide(api, first, "bp", "review")
        await decide(api, first, "committee", "sign")
        reserve = workflows_db.get(BudgetReserve, 1)
        reserve.available_amount = 40
        workflows_db.commit()
        await decide(api, first, "bp", "post", 409)
        assert budget.available_amount == 200
        reserve.available_amount = 100
        workflows_db.commit()
        posted = await decide(api, first, "bp", "post")
        again = await decide(api, first, "bp", "post")
        assert posted["result"] == again["result"]
        assert reserve.available_amount == 49.9
        assert budget.available_amount == Decimal("250.10")
