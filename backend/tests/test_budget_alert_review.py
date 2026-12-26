from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.alert import router
from api.deps import get_current_user
from engines.role_dashboard import RoleDashboardEngine
from models.alert import AlertClosure, AlertRecord, BudgetAlertReview
from models.budget import BudgetItem
from models.database import Base, get_db
from models.decision import DecisionRecordRow
from models.expense import ExpenseReport
from models.user import User


class TestSessionAdapter:
    """Run ORM statements in SQLite without an additional async DB driver."""

    __test__ = False

    def __init__(self, session):
        self.session = session

    async def get(self, *args, **kwargs):
        return self.session.get(*args, **kwargs)

    async def execute(self, *args, **kwargs):
        return self.session.execute(*args, **kwargs)

    async def flush(self):
        self.session.flush()

    async def refresh(self, instance):
        self.session.refresh(instance)

    @asynccontextmanager
    async def begin_nested(self):
        with self.session.begin_nested():
            yield

    def add(self, row):
        self.session.add(row)


async def test_alert_from_decision_brief_to_due_review():
    engine = create_engine("sqlite://")
    tables = (BudgetItem, AlertRecord, AlertClosure, BudgetAlertReview, ExpenseReport, DecisionRecordRow)
    Base.metadata.create_all(engine, tables=[model.__table__ for model in tables])
    with Session(engine) as session:
        budget = BudgetItem(
            budget_id="B-REVIEW", budget_name="试点预算", budget_category="A", l1_code="B1",
            quadrant="发展", center_id="C001", annual_amount=1000, used_amount=1200,
        )
        alert = AlertRecord(
            alert_id="AL-REVIEW", budget_id=budget.budget_id, alert_status="开放",
            alert_type="实时核销预警", alert_level="红色", trigger_value=1200, threshold_value=1000,
        )
        session.add_all([budget, alert])
        session.commit()

        db = TestSessionAdapter(session)
        brief = await RoleDashboardEngine().build_decision_brief(db, diagnosis_cards={})
        link = urlsplit(brief["items"][0]["href"])
        assert link.path == "/alert"
        alert_id = parse_qs(link.query)["alert_id"][0]
        assert alert_id == alert.alert_id

        async def db_override():
            try:
                yield db
                session.commit()
            except Exception:
                session.rollback()
                raise

        async def user_override(request: Request):
            actor = request.headers["X-Test-Actor"]
            return User(
                user_id=actor, username=actor, display_name=actor,
                role="employee" if actor == "business" else "finance_bp",
                center_id="C002" if actor == "other" else "C001",
            )

        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides.update({get_db: db_override, get_current_user: user_override})
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            path = f"/api/alerts/{alert_id}"
            business = {"X-Test-Actor": "business"}
            bp = {"X-Test-Actor": "bp"}
            other_center = {"X-Test-Actor": "other"}
            assert (await client.get(path, headers=other_center)).status_code == 404
            detail = (await client.get(path, headers=business)).json()["data"]
            assert detail["supports_budget_review"] is True

            response = await client.post(f"{path}/respond", headers=business, json={
                "response": "已核对超支来源，暂停后续非必要支出并重新核对预算余额。",
                "responder": "bp",
            })
            assert response.status_code == 200, response.text
            assert response.json()["data"]["business_responder"] == "business"

            confirmation = {"bp_confirmation": "同意整改方案，到期核对实际累计核销金额。"}
            assert (await client.post(f"{path}/confirm-closure", headers=business, json=confirmation)).status_code == 403
            response = await client.post(f"{path}/confirm-closure", headers=bp, json=confirmation)
            assert response.status_code == 200, response.text
            assert response.json()["data"]["bp_confirmer"] == "bp"
            detail = (await client.get(path, headers=bp)).json()["data"]
            assert detail["alert_status"] == "已闭环"
            assert detail["review_due"] is False

            conclusion = {"conclusion": "实际累计核销回落至预算以内，结束跟进。"}
            assert (await client.post(f"{path}/budget-review", headers=bp, json=conclusion)).status_code == 409
            review = session.get(BudgetAlertReview, alert_id)
            review.due_date -= timedelta(days=30)
            budget.used_amount = Decimal("950.00")
            session.commit()

            due_url = "/api/alerts/due-reviews"
            assert (await client.get(due_url, headers=other_center)).json()["data"] == []
            assert (await client.get(due_url, headers=bp)).json()["data"][0]["alert_id"] == alert_id
            response = await client.post(f"{path}/budget-review", headers=bp, json=conclusion)
            assert response.status_code == 200, response.text
            assert Decimal(str(response.json()["data"]["observed_used_amount"])) == Decimal("950.00")
            assert (await client.get(due_url, headers=bp)).json()["data"] == []

            budget.used_amount = Decimal("990.00")
            session.commit()
            retry = await client.post(f"{path}/budget-review", headers=bp, json=conclusion)
            assert retry.json()["data"] == response.json()["data"]
