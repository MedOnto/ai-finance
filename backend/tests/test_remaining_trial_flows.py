from contextlib import asynccontextmanager
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from api.auth import create_access_token
from engines.report_engine import ReportEngine
from main import app
from models.analysis import MonthlyReport
from models.budget import BudgetItem
from models.config import settings
from models.database import Base, get_db
from models.form import FormTemplate
from models.rnd_pipeline import Pipeline, RnDMilestone, RnDProject
from models.user import User
from services.scheduler import get_cutoff_status
from tests.test_trial_workspace import TrialSession


class IsolatedSession(TrialSession):
    async def scalar(self, *args, **kwargs):
        return self.session.scalar(*args, **kwargs)

    @asynccontextmanager
    async def begin_nested(self):
        with self.session.begin_nested():
            yield


@pytest.fixture
def isolated_db(monkeypatch):
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "demo")
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        for identifier, role, center in (
            ("author", "center_manager", "C001"),
            ("bp", "finance_bp", "C001"),
            ("outsider", "finance_bp", "C002"),
            ("approver", "cfo", None),
        ):
            session.add(User(
                user_id=identifier, username=identifier, display_name=identifier, password_hash="unused",
                role=role, center_id=center,
            ))
        session.commit()

        async def override():
            try:
                yield IsolatedSession(session)
                session.commit()
            except Exception:
                session.rollback()
                raise

        monkeypatch.setitem(app.dependency_overrides, get_db, override)
        yield session
    engine.dispose()


def auth(actor):
    return {"Authorization": f"Bearer {create_access_token({'sub': actor})}"}


def client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_form_review_return_and_resubmission(isolated_db):
    isolated_db.add(FormTemplate(
        id="T1", form_code="TEST", form_name="测试表单", category="expense",
        form_type="expense", fields=["金额", {"key": "memo", "required": True}],
    ))
    isolated_db.commit()
    root = "/api/forms/submissions"
    async with client() as api:
        bad = {"form_code": "TEST", "field_values": {"金额": "100"}}
        assert (await api.post(root, json=bad)).status_code == 401
        assert (await api.post(root, headers=auth("author"), json=bad)).status_code == 422
        data = {**bad, "submitter_id": "approver", "org_id": "C002", "field_values": {"金额": "100", "memo": "初次"}}
        response = await api.post(root, headers=auth("author"), json=data)
        assert response.status_code == 200, response.text
        row = response.json()["data"]
        assert (row["submitter_id"], row["org_id"]) == ("author", "C001")
        detail = f"{root}/{row['submission_id']}"
        assert (await api.get(detail, headers=auth("outsider"))).status_code == 404
        assert (await api.post(detail + "/review", headers=auth("author"), json={"action": "通过"})).status_code == 403
        assert (await api.post(detail + "/review", headers=auth("bp"), json={"action": "退回"})).status_code == 422
        rejected = await api.post(detail + "/review", headers=auth("bp"), json={"action": "退回", "comment": "补充凭证"})
        assert rejected.json()["data"]["status"] == "已驳回"
        resubmitted = await api.post(detail + "/resubmit", headers=auth("author"), json={"field_values": {"金额": "120", "memo": "已补"}})
        assert resubmitted.json()["data"]["status"] == "已提交"
        signed = await api.post(detail + "/review", headers=auth("bp"), json={"action": "通过", "reviewer_id": "outsider"})
        assert signed.json()["data"]["reviewer_id"] == "bp"
        history = (await api.get(detail, headers=auth("author"))).json()["data"]["history"]
        assert [item["action"] for item in history] == ["提交", "退回", "重新提交", "通过"]
        assert [history[index]["field_values"]["金额"] for index in (0, 2)] == ["100", "120"]


async def test_cutoff_report_archive_survives_new_session(isolated_db):
    db = IsolatedSession(isolated_db)
    first = await ReportEngine().generate_at_cutoff("2026-10", "monthly_5", db)
    assert first["success"], first
    assert first["created"] is True
    assert "caliber_reconciliation" in first["content"]
    isolated_db.commit()
    isolated_db.expunge_all()

    status = await get_cutoff_status(IsolatedSession(isolated_db), "2026-10")
    assert status["cutoffs"][0]["report_id"] == first["report_id"]
    assert status["cutoffs"][1]["status"] == "pending"
    second = await ReportEngine().generate_at_cutoff("2026-10", "monthly_5", IsolatedSession(isolated_db))
    assert second["created"] is False and first["content"] == second["content"]
    rows = isolated_db.scalars(select(MonthlyReport).where(MonthlyReport.period == "2026-10")).all()
    assert len(rows) == 1
    async with client() as api:
        saved = await api.get(f"/api/reports/{first['report_id']}", headers=auth("approver"))
        assert saved.status_code == 200, saved.text
        assert saved.json()["data"]["id"] == first["report_id"]


async def test_transfer_approval_balance_recheck_and_retry(isolated_db):
    for identifier in ("FROM", "TO"):
        isolated_db.add(BudgetItem(
            budget_id=identifier, budget_name=identifier, budget_category="A", l1_code="B3",
            center_id="C001", department_id="D1", quadrant="稳定", status="已授予",
            annual_amount=100, available_amount=100,
        ))
    isolated_db.commit()
    root = "/api/budgets/transfers"
    async with client() as api:
        data = {"from_budget_id": "FROM", "to_budget_id": "TO", "amount": "40.01"}
        assert (await api.post(root, headers=auth("outsider"), json=data)).status_code == 403
        assert (await api.post(root, headers=auth("author"), json={**data, "amount": "-1"})).status_code == 400
        response = await api.post(root, headers=auth("author"), json=data)
        assert response.status_code == 200, response.text
        path = f"{root}/{response.json()['data']['transfer_id']}"
        assert (await api.post(path + "/execute", headers=auth("approver"), json={})).status_code == 400
        approved = await api.post(path + "/approve", headers=auth("approver"), json={"approved_by": "author"})
        assert approved.json()["data"]["approved_by"] == "approver"
        source = isolated_db.get(BudgetItem, "FROM")
        source.available_amount = Decimal("39")
        isolated_db.commit()
        assert (await api.post(path + "/execute", headers=auth("approver"), json={})).status_code == 400
        source.available_amount = Decimal("100")
        isolated_db.commit()
        for _ in range(2):
            executed = await api.post(path + "/execute", headers=auth("approver"), json={})
            assert executed.status_code == 200, executed.text
        assert source.available_amount == Decimal("59.99")
        assert isolated_db.get(BudgetItem, "TO").available_amount == Decimal("140.01")


async def test_pipeline_milestone_evidence_and_history(isolated_db):
    isolated_db.add(Pipeline(pipeline_id="P1", name="演练", current_stage="发现", total_budget=10, consumed_budget=3))
    isolated_db.add(RnDProject(project_id="PR1", name="演练项目", pipeline_id="P1"))
    isolated_db.add(RnDMilestone(id=1, project_id="PR1", name="演练里程碑", status="已完成"))
    isolated_db.commit()
    path = "/api/pipelines/P1"
    async with client() as api:
        data = {"target_stage": "临床前", "go_nogo": "Go", "milestone_id": 1, "evidence_ref": "演练档案 #1"}
        assert (await api.post(path + "/advance", headers=auth("author"), json=data)).status_code == 403
        assert (await api.post(path + "/advance", headers=auth("approver"), json={**data, "evidence_ref": ""})).status_code == 422
        result = await api.post(path + "/advance", headers=auth("approver"), json=data)
        assert result.status_code == 200, result.text
        assert result.json()["data"]["remaining_budget"] == 7
        assert (await api.post(path + "/advance", headers=auth("approver"), json=data)).status_code == 409
        status = await api.get(path + "/status", headers=auth("approver"))
        assert status.status_code == 200, status.text
        assert status.json()["data"]["stage_decisions"][0]["evidence_ref"] == data["evidence_ref"]


async def test_meeting_resolution_can_be_resumed_by_assigned_person(isolated_db):
    async with client() as api:
        root = "/api/business-review"
        meeting = await api.post(root + "/agenda", headers=auth("approver"), json={
            "meeting_type": "monthly", "period": "2026-10",
        })
        assert meeting.status_code == 200, meeting.text
        meeting_id = meeting.json()["data"]["meeting_id"]
        payload = {"meeting_id": meeting_id, "content": "核对预算与来源凭证", "owner": "author", "deadline": "2026-12-01"}
        created = await api.post(root + "/resolutions", headers=auth("approver"), json=payload)
        assert created.status_code == 200, created.text
        identifier = created.json()["data"]["resolution_id"]

        meetings = (await api.get(root + "/meetings", headers=auth("author"))).json()["data"]
        assert [row["meeting_id"] for row in meetings] == [meeting_id]
        track = f"{root}/resolutions/{identifier}/track"
        progress = {"progress": 75, "risk_flag": "on_track", "note": "已完成底账核对"}
        assert (await api.post(track, headers=auth("outsider"), json=progress)).status_code == 404
        response = await api.post(track, headers=auth("author"), json=progress)
        assert response.status_code == 200, response.text
        records = await api.get(f"{root}/resolutions?meeting_id={meeting_id}", headers=auth("approver"))
        saved = records.json()["data"][0]
        assert saved["progress"] == 75
        assert saved["history"][-1]["note"] == "author · 已完成底账核对"
        submitted = await api.post(track, headers=auth("author"), json={**progress, "progress": 100})
        assert submitted.json()["data"]["completion_status"] == "待复核"
        review = f"{root}/resolutions/{identifier}/review"
        assert (await api.post(review, headers=auth("author"), json={"action": "通过"})).status_code == 403
        approved = await api.post(review, headers=auth("approver"), json={"action": "通过", "note": "底账一致"})
        assert approved.json()["data"]["completion_status"] == "已完成"


async def test_next_cycle_uses_frozen_year_and_center(isolated_db):
    from engines.budget_versioning import budget_versioning_engine

    for identifier, center, used in (("B-C1", "C001", 80), ("B-C2", "C002", 10)):
        isolated_db.add(BudgetItem(
            budget_id=identifier, budget_name=identifier, budget_category="A", l1_code="B3",
            center_id=center, quadrant="稳定", status="已授予", annual_amount=100, used_amount=used,
        ))
    version = await budget_versioning_engine.snapshot(IsolatedSession(isolated_db), freeze=True, budget_year=2025)
    isolated_db.commit()
    isolated_db.get(BudgetItem, "B-C1").used_amount = 5
    isolated_db.commit()
    async with client() as api:
        path = "/api/pdca/harvest-next-cycle"
        assert (await api.post(path, headers=auth("bp"), json={"year": 2024})).status_code == 422
        assert (await api.post(path, headers=auth("bp"), json={"year": 2025, "organization_id": "C002"})).status_code == 403
        result = await api.post(path, headers=auth("bp"), json={"year": 2025})
        assert result.status_code == 200, result.text
        data = result.json()["data"]
        assert data["source_version_id"] == version.version_id
        assert data["source_budget_ids"] == ["B-C1"]
        assert data["total_used"] == 80


async def test_scenario_comparison_and_stress_use_stored_assumptions(isolated_db):
    async with client() as api:
        path = "/api/scenarios"
        headers = auth("approver")
        payload = {"name": "基准情景", "scenario_type": "基准", "period": "2026", "assumptions": {
            "base_revenue": 100, "base_cost": 60, "revenue_decline": 0.2, "cost_increase": 0.1,
        }}
        first = await api.post(path, headers=headers, json=payload)
        assert first.status_code == 200, first.text
        second = await api.post(path, headers=headers, json={
            **payload, "name": "空基准", "scenario_type": "悲观", "assumptions": {},
        })
        assert second.status_code == 200, second.text
        ids = [response.json()["data"]["id"] for response in (first, second)]
        compared = await api.post(path + "/compare", headers=headers, json={"scenario_ids": ids})
        assert compared.status_code == 200, compared.text
        assert len(compared.json()["data"]["key_differences"]) == 4
        stress = await api.post(path + "/stress-test", headers=headers, json={"scenario_id": ids[0]})
        assert stress.status_code == 200, stress.text
        assert stress.json()["data"]["stressed"]["profit"] == pytest.approx(14)
        invalid = await api.post(path + "/stress-test", headers=headers, json={"scenario_id": ids[1]})
        assert invalid.status_code == 422, invalid.text
