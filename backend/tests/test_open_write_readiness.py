"""Acceptance coverage for the four write-open items: reconciliation, countersign correction, management trial balance, and due handoff."""
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from api.auth import create_access_token
from main import app
from models.budget import BudgetItem, BudgetSubjectL1, BudgetSubjectL3
from models.budget_version import BudgetVersion
from models.config import settings
from models.database import Base, get_db
from models.financial_workflow import FinancialWorkflow
from models.milestone import Milestone
from models.schema_upgrades import EXPENSE_STATUS, apply_mysql_schema_upgrades, mysql_enum_statements
from models.user import User
from seed.seed_budget import L1_SUBJECTS
from services.due_reminder import scan_due_reminders
from tests.test_financial_workflows import WorkflowSession, auth, client, decide, post, workflows_db
from tests.test_remaining_trial_flows import isolated_db
from tests.test_trial_workspace import TrialSession

ROOT = "/api/financial-workflows"


def test_mysql_reimbursement_enum_upgrade_includes_failure_and_correction():
    assert {"核销失败", "已订正"} <= set(EXPENSE_STATUS)
    sql = "\n".join(mysql_enum_statements())
    assert "ALTER TABLE `expense_report`" in sql and "核销失败" in sql and "已订正" in sql


async def test_sqlite_schema_upgrade_is_a_noop():
    class Engine:
        class dialect:
            name = "sqlite"

    await apply_mysql_schema_upgrades(Engine())
    await apply_mysql_schema_upgrades(None)


async def test_b2a_release_correction_and_roster_keep_both_versions(workflows_db, monkeypatch):
    monkeypatch.setattr(settings, "FINANCE_REVIEWER_IDS", "bp")
    monkeypatch.setattr(settings, "COMMITTEE_APPROVER_IDS", "committee")
    when = datetime(2026, 6, 1, 9, 0, 0)
    budget = BudgetItem(
        budget_id="B2A-READY", budget_name="里程碑预算", budget_category="B", center_id="C001",
        l1_code="B3", quadrant="稳定", annual_amount=Decimal("80.00"), status="待审批",
        granted_amount=0, frozen_amount=0, available_amount=0, used_amount=0,
    )
    workflows_db.add(budget)
    workflows_db.add_all([
        Milestone(
            milestone_id="MS-B2A-1", budget_id=budget.budget_id, name="一季度", status="completed",
            evidence="验收完成，进度与费用正常", planned_date=when, actual_date=when, quarter=1,
            amount_release=Decimal("30.00"),
        ),
        Milestone(
            milestone_id="MS-B2A-2", budget_id=budget.budget_id, name="二季度", status="completed",
            evidence="验收完成，进度与费用正常", planned_date=when, actual_date=when, quarter=2,
            amount_release=Decimal("50.00"),
        ),
    ])
    workflows_db.commit()
    async with client() as api:
        roster = (await api.get(ROOT + "/roster", headers=auth("author"))).json()
        assert roster["finance_list_configured"] and roster["finance_reviewers"][0]["user_id"] == "bp"
        assert roster["committee"][0]["user_id"] == "committee"
        body = {
            "request_id": str(uuid4()), "evidence": "里程碑验收单", "budget_year": 2026,
            "budget_id": budget.budget_id, "release_amount": "80.00",
            "milestone_evidence": "两个季度里程碑均已验收",
        }
        row = await post(api, ROOT + "/b2a", "author", body)
        direct_url = f"/api/budget/items/{budget.budget_id}/b2a-convert"
        direct_body = {"milestone_evidence": "未经会签的里程碑说明"}
        assert (await api.post(direct_url, json=direct_body)).status_code == 401
        assert (await api.post(direct_url, headers=auth("committee"), json=direct_body)).status_code == 409
        await decide(api, row, "approver", "review", 409)
        await decide(api, row, "bp", "review")
        await decide(api, row, "committee", "sign")
        posted = await decide(api, row, "bp", "post")
        assert posted["state"] == "已入账"
        assert posted["result"]["release_amount"] == "80.00"
        assert posted["result"]["after"]["available"] == "80.00"
        assert posted["result"]["signer_id"] == "committee"
        original_version = posted["result"]["budget_version_id"]
        correction = await post(api, ROOT + "/correction", "author", {
            "request_id": str(uuid4()), "evidence": "错账说明", "original_id": posted["id"],
            "budget_year": 2026, "budget_id": budget.budget_id, "delta": "-5.00", "reason": "多释放五元",
        })
        await decide(api, correction, "bp", "review")
        await decide(api, correction, "committee", "sign")
        corrected = await decide(api, correction, "bp", "post")
        assert corrected["result"]["delta"] == "-5.00"
        assert corrected["result"]["after"]["available"] == "75.00"
        assert corrected["result"]["original_version_id"] == original_version
        assert corrected["result"]["budget_version_id"] != original_version
        original = await api.get(f"{ROOT}/{posted['id']}", headers=auth("author"))
        assert original.json()["state"] == "已入账"
        assert original.json()["result"]["budget_version_id"] == original_version
        assert workflows_db.get(BudgetVersion, original_version) is not None
        assert workflows_db.get(BudgetVersion, corrected["result"]["budget_version_id"]) is not None
        assert budget.available_amount == Decimal("75.00")


async def test_management_trial_balance_imports_desensitized_ledgers(workflows_db, monkeypatch):
    monkeypatch.setattr(settings, "COMMITTEE_APPROVER_IDS", "committee,signer")
    workflows_db.add(User(
        user_id="signer", username="signer", display_name="signer", password_hash="unused",
        role="admin", is_active=True,
    ))
    workflows_db.commit()
    async with client() as api:
        rejected = await post(api, ROOT + "/consolidation", "approver", {
            "request_id": str(uuid4()), "evidence": "缺汇率", "period": "2026-11",
            "caliber": {"entities": ["EA", "EB"], "account_map": [{"source": "1001", "target": "CASH"}, {"source": "2001", "target": "AP"}]},
            "ledger": [
                {"entity": "EA", "source_ref": "EA-1", "account": "1001", "currency": "USD", "amount": "10.00"},
                {"entity": "EA", "source_ref": "EA-1", "account": "2001", "currency": "USD", "amount": "-10.00"},
            ],
        }, 422)
        assert "汇率" in rejected["detail"]
        row = await post(api, ROOT + "/consolidation", "approver", {
            "request_id": str(uuid4()), "evidence": "脱敏账套", "period": "2026-11",
            "caliber": {
                "purpose": "管理试算表", "entities": ["EA", "EB"],
                "account_map": [{"source": "1001", "target": "CASH"}, {"source": "2001", "target": "AP"}],
                "rates": [{"currency": "USD", "rate": "7.00"}],
                "elimination_basis": "内部往来对账函", "signer_duty": "签发人与编制人、复核人分离",
            },
            "eliminations": [{"source_ref": "EL-1", "lines": [
                {"account": "CASH", "balance": "-10.00"}, {"account": "AP", "balance": "10.00"},
            ]}],
            "ledger": [
                {"entity": "EA", "source_ref": "EA-1", "account": "1001", "currency": "USD", "amount": "10.00"},
                {"entity": "EA", "source_ref": "EA-1", "account": "2001", "currency": "USD", "amount": "-10.00"},
                {"entity": "EB", "source_ref": "EB-1", "account": "1001", "currency": "CNY", "amount": "20.00"},
                {"entity": "EB", "source_ref": "EB-1", "account": "2001", "currency": "CNY", "amount": "-20.00"},
            ],
        })
        assert row["source"]["purpose"] == "管理试算表" and row["source"]["statutory_reporting"] is False
        cash = next(item for item in row["source"]["rows"] if item["account"] == "CASH")
        assert cash["before"] == "90.00" and cash["elimination"] == "-10.00" and cash["consolidated"] == "80.00"
        await decide(api, row, "approver", "submit")
        await decide(api, row, "committee", "review")
        await decide(api, row, "signer", "sign")
        published = await decide(api, row, "approver", "publish")
        assert published["state"] == "已发布"
        again = await api.get(f"{ROOT}/{row['id']}", headers=auth("approver"))
        assert again.json()["source"]["caliber"]["elimination_basis"] == "内部往来对账函"


async def test_next_cycle_records_adoption_and_reminds_once(workflows_db):
    workflows_db.add(User(
        user_id="owner", username="owner", display_name="owner", password_hash="unused",
        role="employee", center_id="C001", is_active=True,
    ))
    workflows_db.add(BudgetVersion(
        version_id="BV-SRC", budget_year=2025, version_no="V1", status="FROZEN", is_current=True,
        change_summary="正式版本",
    ))
    adopted_id = str(uuid4())
    returned_id = str(uuid4())
    request = {
        "request_id": adopted_id, "evidence": "次年建议依据", "source_year": 2025, "version_id": "BV-SRC",
        "center_id": "C001", "l1_code": "B3", "l3_code": "B3-TEST", "assignee_id": "owner",
        "due_date": "2020-01-01",
    }
    workflows_db.add(FinancialWorkflow(
        id=adopted_id, kind="next-cycle", subject_key="next:2025:C001:B3", center_id="C001",
        state="待入账", author_id="author", reviewer_id="bp", request=request,
        source={"suggested_amount": "100.00", "next_year": 2026, "l1_code": "B3"},
    ))
    workflows_db.add(FinancialWorkflow(
        id=returned_id, kind="next-cycle", subject_key="next:2025:C001:B1", center_id="C001",
        state="待财务会签", author_id="author", request={**request, "request_id": returned_id},
        source={"suggested_amount": "10.00", "next_year": 2026},
    ))
    workflows_db.commit()
    async with client() as api:
        posted = await decide(api, {"id": adopted_id}, "bp", "post")
        assert posted["result"]["adoption"] == "采纳"
        assert posted["result"]["assignee_id"] == "owner"
        returned = await decide(api, {"id": returned_id}, "bp", "return")
        assert returned["result"]["adoption"] == "退回"
        created = await scan_due_reminders(WorkflowSession(workflows_db))
        workflows_db.commit()
        assert [item.pending_id for item in created] == [adopted_id]
        assert await scan_due_reminders(WorkflowSession(workflows_db)) == []
        listed = await api.get("/api/pending-items", headers=auth("owner"))
        task = listed.json()["data"][0]
        assert task["source_path"] == f"/financial-workflows?kind=next-cycle&open={adopted_id}"
        assert task["reminder_sent"] is True


async def test_expense_reconciles_application_occupation_approval_writeoff_and_voucher(monkeypatch):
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
        for actor, role in (("employee", "employee"), ("bp", "finance_bp"), ("lead", "center_manager"), ("legal", "finance_bp")):
            session.add(User(
                user_id=actor, username=actor, display_name=actor, role=role, center_id="C001",
                department_id="D1", password_hash="unused", is_active=True,
            ))
        session.commit()

        async def override():
            try:
                yield TrialSession(session)
                session.commit()
            except Exception:
                session.rollback()
                raise

        monkeypatch.setitem(app.dependency_overrides, get_db, override)

        def bearer(actor):
            return {"Authorization": f"Bearer {create_access_token({'sub': actor})}"}

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api:
            root = "/api/trial/expenses"
            submitted = await api.post(root, headers=bearer("employee"), json={
                "request_id": str(uuid4()), "budget_id": budget.budget_id, "amount": "100.00",
                "description": "差旅报销", "invoice_number": "INV-OPEN-1",
            })
            assert submitted.status_code == 200, submitted.text
            expense_id = submitted.json()["expense_id"]
            detail = (await api.get(f"{root}/{expense_id}", headers=bearer("employee"))).json()
            assert detail["reconciliation"]["handlers"]["withdrawal"]["who"] == "申请人"
            assert detail["reconciliation"]["handlers"]["rejection"]["who"] == "当前审批人"
            for actor, step in zip(("bp", "lead", "legal"), detail["steps"]):
                response = await api.post(f"{root}/{expense_id}/decision", headers=bearer(actor), json={
                    "approval_id": step["id"], "action": "通过", "comment": "同意",
                })
                assert response.status_code == 200, response.text
            document_id = str(uuid4())
            registered = await api.post(root + "/documents", headers=bearer("bp"), json={
                "document_id": document_id, "kind": "invoice", "reference": "INV-OPEN-1", "amount": "100.00",
            })
            assert registered.status_code == 200, registered.text
            assert (await api.post(root + "/documents", headers=bearer("bp"), json={
                "document_id": document_id, "kind": "invoice", "reference": "INV-OPEN-1", "amount": "100.00",
            })).status_code == 200
            attached = await api.post(f"{root}/{expense_id}/voucher", headers=bearer("legal"), json={"document_id": document_id})
            assert attached.status_code == 200, attached.text
            final = (await api.get(f"{root}/{expense_id}", headers=bearer("bp"))).json()
            recon = final["reconciliation"]
            assert recon["balanced"] is True
            assert recon["application"]["amount"] == recon["occupation"]["amount"] == recon["writeoff"]["amount"] == recon["voucher"]["amount"]
            assert recon["approvals"][-1]["action"] == "通过"
            original_writeoff = recon["writeoff"]["id"]
            corrected = await api.post(f"{root}/{expense_id}/correct", headers=bearer("legal"), json={
                "delta": "-10.00", "reason": "发票实付少于申请", "voucher_ref": "INV-OPEN-1",
            })
            assert corrected.status_code == 200, corrected.text
            after = (await api.get(f"{root}/{expense_id}", headers=bearer("bp"))).json()
            assert after["status"] == "已订正"
            assert after["reconciliation"]["writeoff"]["id"] == original_writeoff
            assert after["reconciliation"]["writeoff"]["amount"] == "100.00"
            assert after["reconciliation"]["corrections"][0]["amount"] == "90.00"
            assert budget.used_amount == Decimal("90.00") and budget.available_amount == Decimal("910.00")
