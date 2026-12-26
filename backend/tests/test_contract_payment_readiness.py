from decimal import Decimal
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.auth import create_access_token
from main import app
from models.config import settings
from models.contract import Contract, ContractPayment
from models.database import Base, get_db
from models.organization import Department
from models.user import User
from tests.test_trial_workspace import TrialSession


async def test_contract_payment_is_scoped_and_idempotent(monkeypatch):
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "demo")
    monkeypatch.setattr(settings, "SECRET_KEY", "isolated-contract-test-key-not-for-deployment")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        model.__table__ for model in (Contract, ContractPayment, Department, User)
    ])
    with Session(engine, expire_on_commit=False) as session:
        session.add_all([
            Department(dept_id="D-PAY", dept_name="试用部门", center_id="C001"),
            Contract(id="CON-1", contract_code="CON-1", contract_name="测试合同",
                     contract_type="采购", department_id="D-PAY", amount=1000, paid_amount=100),
            *[User(user_id=user_id, username=user_id, display_name=user_id,
                   password_hash="unused-bearer-only", role=role, center_id=center, is_active=True)
              for user_id, role, center in (
                  ("contract-bp", "finance_bp", "C001"), ("contract-reader", "center_manager", "C001"),
                  ("outside-contract-bp", "finance_bp", "C022"),
              )],
        ])
        session.commit()

        async def override_db():
            try:
                yield TrialSession(session)
                session.commit()
            except Exception:
                session.rollback()
                raise

        def bearer(user_id):
            return {"Authorization": f"Bearer {create_access_token({'sub': user_id})}"}

        monkeypatch.setitem(app.dependency_overrides, get_db, override_db)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            path = "/api/contracts/CON-1/payment"
            payment = {
                "payment_id": str(uuid4()), "payment_date": "2026-11-20", "amount": "250.50",
                "description": "首笔试用款",
            }
            assert (await client.get(path, headers=bearer("outside-contract-bp"))).status_code == 404
            assert (await client.post(path, json=payment, headers=bearer("contract-reader"))).status_code == 403
            headers = bearer("contract-bp")
            first = await client.post(path, json=payment, headers=headers)
            assert first.status_code == 200, first.text
            assert (await client.post(path, json=payment, headers=headers)).json()["data"] == first.json()["data"]
            assert (await client.post(path, json={**payment, "amount": "400.00"}, headers=headers)).status_code == 409
            assert (await client.post(path, json={
                **payment, "payment_id": str(uuid4()), "amount": "650.00",
            }, headers=headers)).status_code == 409
            summary = (await client.get(path, headers=headers)).json()["data"]
            assert len(summary["payments"]) == 1
            assert Decimal(str(summary["paid_amount"])) == Decimal("350.50")
            assert Decimal(str(summary["historical_paid_without_details"])) == Decimal("100.00")
