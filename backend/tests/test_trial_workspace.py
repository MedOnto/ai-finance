from datetime import datetime, timedelta

from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.auth import create_access_token, get_password_hash
from main import app
from models.alert import (
    AlertClosure, AlertRecord, BudgetAlertReview, TrialBudgetActual, TrialBudgetReviewEntry,
)
from models.budget import BudgetItem, BudgetSubjectL1
from models.config import settings
from models.database import Base, get_db
from models.decision import DecisionRecordRow
from models.user import User
from seed.import_trial_budget import apply_trial_budget_import
from seed.seed_budget import L1_SUBJECTS
from services.trial_budget import TRIAL_TIMEZONE
from tests.test_budget_alert_review import TestSessionAdapter


class TrialSession(TestSessionAdapter):
    async def scalars(self, *args, **kwargs):
        return self.session.scalars(*args, **kwargs)


async def test_trial_workspace_from_ledger_snapshot_to_review(monkeypatch):
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "trial")
    monkeypatch.setattr(settings, "TRIAL_CENTER_ID", "C001")
    monkeypatch.setattr(settings, "SECRET_KEY", "isolated-test-key-not-for-deployment")
    engine = create_engine("sqlite://")
    tables = (
        User, AlertRecord, AlertClosure, BudgetAlertReview, TrialBudgetActual, TrialBudgetReviewEntry,
        BudgetItem, BudgetSubjectL1, DecisionRecordRow,
    )
    Base.metadata.create_all(engine, tables=[model.__table__ for model in tables])

    with Session(engine, expire_on_commit=False) as session:
        session.add(BudgetSubjectL1(**next(row for row in L1_SUBJECTS if row["l1_code"] == "B1")))
        password = "local-test-password"
        password_hash = get_password_hash(password)
        for actor, role, center in (
            ("pilot-biz", "dept_head", "C001"), ("pilot-bp", "finance_bp", "C001"),
            ("pilot-lead", "center_manager", "C001"), ("outside-bp", "finance_bp", "C002"),
        ):
            session.add(User(
                user_id=actor, username=actor, display_name=actor, password_hash=password_hash,
                role=role, center_id=center, is_active=True,
            ))
        session.commit()

        db = TrialSession(session)
        today = datetime.now(TRIAL_TIMEZONE).date()
        yesterday = today - timedelta(days=1)

        def snapshot(day, used_amount, budget_id="PILOT-BG-01"):
            return (
                "budget_id,budget_name,l1_code,period,as_of,annual_amount,used_amount\n"
                f"{budget_id},试用预算,B1,{day:%Y-%m},{day},1000,{used_amount}\n"
            ).encode()

        imported = await apply_trial_budget_import(
            db, snapshot(yesterday, 1200), source="预算核销对账单001", reconciled_by="BP",
        )
        session.commit()
        alert_id, = imported["alerts"]
        retry = await apply_trial_budget_import(
            db, snapshot(yesterday, 1200), source="预算核销对账单001", reconciled_by="BP",
        )
        assert retry["alerts"] == [] and retry["imported"] == 0
        second = await apply_trial_budget_import(
            db, snapshot(yesterday, 1300, "PILOT-BG-02"), source="预算核销对账单001", reconciled_by="BP",
        )
        second_alert_id, = second["alerts"]
        first_alert = session.get(AlertRecord, alert_id)
        second_alert = session.get(AlertRecord, second_alert_id)
        second_alert.response_deadline = first_alert.response_deadline + timedelta(hours=2)
        session.get(AlertRecord, alert_id).alert_status = "已升级"
        session.commit()

        async def override_db():
            try:
                yield db
                session.commit()
            except Exception:
                session.rollback()
                raise

        monkeypatch.setitem(app.dependency_overrides, get_db, override_db)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            async def sign_in(username):
                return await client.post("/api/auth/login", json={"username": username, "password": password})

            actors = {}
            for actor in ("pilot-biz", "pilot-bp", "pilot-lead"):
                response = await sign_in(actor)
                assert response.status_code == 200, response.text
                actors[actor] = response.json()

            def bearer(actor, token_type="access_token"):
                return {"Authorization": f"Bearer {actors[actor][token_type]}"}

            assert (await sign_in("outside-bp")).status_code == 403
            assert (await client.get("/api/trial/alerts", headers=bearer("pilot-bp", "refresh_token"))).status_code == 401
            assert (await client.get("/api/trial/alerts", headers={
                "Authorization": f"Bearer {create_access_token({'sub': 'outside-bp'})}",
            })).status_code == 403
            assert (await client.post("/api/budget/items", json={}, headers=bearer("pilot-bp"))).status_code == 403
            assert (await client.get("/api/alerts/fatigue", headers=bearer("pilot-bp"))).status_code == 403
            assert (await client.get("/api/budget/items", headers=bearer("pilot-biz"))).status_code == 200

            async def tasks(actor):
                response = await client.get("/api/trial/alerts", headers=bearer(actor))
                assert response.status_code == 200, response.text
                return response.json()["data"]

            base = f"/api/alerts/{alert_id}"
            listing = await tasks("pilot-biz")
            assert [item["alert_id"] for item in listing if item["mine"]] == [alert_id, second_alert_id]
            assert listing[0]["stage"] == "respond" and listing[0]["budget_id"] == "PILOT-BG-01"
            repair = {"response": "已定位超支原因，暂停非必要支出并安排财务复核累计核销金额。"}
            assert (await client.post(f"{base}/respond", headers=bearer("pilot-lead"), json=repair)).status_code == 403
            response = await client.post(f"{base}/respond", headers=bearer("pilot-biz"), json=repair)
            assert response.status_code == 200, response.text
            assert [item["alert_id"] for item in await tasks("pilot-biz") if item["mine"]] == [second_alert_id]
            assert [(item["alert_id"], item["stage"]) for item in await tasks("pilot-bp") if item["mine"]] == [
                (alert_id, "confirm"),
            ]
            confirmation = {"bp_confirmation": "同意方案，复核累计核销和最新预算。", "review_due_date": str(today)}
            response = await client.post(f"{base}/confirm-closure", headers=bearer("pilot-bp"), json=confirmation)
            assert response.status_code == 200, response.text
            detail = (await client.get(base, headers=bearer("pilot-lead"))).json()["data"]
            assert detail["review_due"] is True and detail["trial_actual"]["fresh_for_review"] is False
            assert [(item["alert_id"], item["stage"], item["deadline"]) for item in await tasks("pilot-bp") if item["mine"]] == [
                (alert_id, "review", str(today)),
            ]

            outcome = {"due_date": str(today), "outcome": "resolved", "conclusion": "确认累计核销回落。"}
            assert (await client.post(f"{base}/budget-review", headers=bearer("pilot-bp"), json=outcome)).status_code == 409
            await apply_trial_budget_import(db, snapshot(today, 900), source="预算核销对账单002", reconciled_by="BP")
            session.commit()
            response = await client.post(f"{base}/budget-review", headers=bearer("pilot-bp"), json=outcome)
            assert response.status_code == 200, response.text
            sign_in_again = await sign_in("pilot-bp")
            assert sign_in_again.status_code == 200
            actors["pilot-bp"] = sign_in_again.json()
            completed = next(item for item in await tasks("pilot-bp") if item["alert_id"] == alert_id)
            assert completed["stage"] == "reviewed" and not completed["mine"]
            detail = (await client.get(base, headers=bearer("pilot-bp"))).json()["data"]
            assert detail["review_history"][0]["outcome"] == "resolved"
            assert detail["review_history"][0]["reviewed_by"] == "pilot-bp"
            assert detail["closures"][0]["business_responder"] == "pilot-biz"
            assert detail["trigger_value"] == "1200.00"
            assert detail["threshold_value"] == "1000.00"
            assert detail["trial_actual"]["source"] == "预算核销对账单002"
            assert detail["trial_actual"]["used_amount"] == "900.00"

            second_base = f"/api/alerts/{second_alert_id}"
            response = await client.post(f"{second_base}/respond", headers=bearer("pilot-biz"), json=repair)
            assert response.status_code == 200, response.text
            tomorrow = str(today + timedelta(days=1))
            response = await client.post(f"{second_base}/confirm-closure", headers=bearer("pilot-bp"), json={
                **confirmation, "review_due_date": tomorrow,
            })
            assert response.status_code == 200, response.text
            scheduled = next(item for item in await tasks("pilot-bp") if item["alert_id"] == second_alert_id)
            assert scheduled["stage"] == "scheduled" and scheduled["deadline"] == tomorrow and not scheduled["mine"]
