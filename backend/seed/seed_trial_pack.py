"""首轮试用数据包：单中心 + 实际超支预警样本。

用法（在 backend 目录）::

    # .env 中建议：
    # DEPLOYMENT_MODE=trial
    # TRIAL_CENTER_ID=C001
    # ENABLE_AI_WRITE=False
    # TRIAL_PASSWORD_BUSINESS=...
    # TRIAL_PASSWORD_FINANCE_BP=...
    # TRIAL_PASSWORD_CENTER_LEAD=...
    # TRIAL_PASSWORD_COORDINATOR=...

    python -m seed.seed_trial_pack
    python -m seed.seed_trial_pack --force   # 更新已配置的演练账号

勿在试用库执行 seed_all。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Allow `python -m seed.seed_trial_pack` from backend/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.auth import get_password_hash
from models.alert import AlertClosure, AlertRecord, BudgetAlertReview, TrialBudgetActual
from models.budget import BudgetItem, BudgetSubjectL1, BudgetSubjectL2, BudgetSubjectL3
from models.config import settings
from models.database import db_manager, init_db
from models.expense import BudgetWriteOff, ExpenseReport
from models.user import User, UserRole
from seed.seed_budget import L1_SUBJECTS, L2_SUBJECTS, L3_SUBJECTS
from services.trial_budget import TRIAL_TIMEZONE


DEFAULT_CENTER = "C001"

# 试用账号（与演示账号用户名分离，避免 trial 登录拦截 DEMO_USERNAMES）
TRIAL_USERS = [
    {
        "user_id": "TU-BIZ",
        "username": "trial_business",
        "display_name": "试用-业务负责人",
        "role": UserRole.DEPT_HEAD.value,
        "department_id": "D002",
        "password_env": "TRIAL_PASSWORD_BUSINESS",
    },
    {
        "user_id": "TU-BP",
        "username": "trial_finance_bp",
        "display_name": "试用-财务BP",
        "role": UserRole.FINANCE_BP.value,
        "department_id": "D001",
        "password_env": "TRIAL_PASSWORD_FINANCE_BP",
    },
    {
        "user_id": "TU-LEAD",
        "username": "trial_center_lead",
        "display_name": "试用-中心负责人",
        "role": UserRole.CENTER_MANAGER.value,
        "department_id": "C001",
        "password_env": "TRIAL_PASSWORD_CENTER_LEAD",
    },
    {
        "user_id": "TU-COORD",
        "username": "trial_coordinator",
        "display_name": "试用-协调人",
        "role": UserRole.EMPLOYEE.value,
        "department_id": "D001",
        "password_env": "TRIAL_PASSWORD_COORDINATOR",
    },
]


def _trial_budgets(center_id: str) -> list[dict]:
    """四类样本：实际超支 / 已恢复 / 仍偏离 / 数据待更新。"""
    return [
        {
            "budget_id": "TRIAL-BG-OVER",
            "budget_name": f"试用-{center_id}-市场推广-实际超支",
            "budget_category": "A",
            "l1_code": "B5",
            "l2_code": "B5-3",
            "l3_code": "B5-3-01",
            "quadrant": "发展",
            "annual_amount": Decimal("1000000.00"),
            "granted_amount": Decimal("1000000.00"),
            "frozen_amount": Decimal("1000000.00"),
            "used_amount": Decimal("1180000.00"),
            "available_amount": Decimal("0.00"),
            "grant_percentage": Decimal("100.00"),
            "status": "执行中",
            "center_id": center_id,
            "department_id": "D002",
            "scenario": "overspend",
        },
        {
            "budget_id": "TRIAL-BG-RECOVERED",
            "budget_name": f"试用-{center_id}-研发-已恢复",
            "budget_category": "A",
            "l1_code": "B2",
            "l2_code": None,
            "l3_code": "B2-00-03",
            "quadrant": "发展",
            "annual_amount": Decimal("800000.00"),
            "granted_amount": Decimal("800000.00"),
            "frozen_amount": Decimal("800000.00"),
            "used_amount": Decimal("760000.00"),
            "available_amount": Decimal("40000.00"),
            "grant_percentage": Decimal("100.00"),
            "status": "执行中",
            "center_id": center_id,
            "department_id": "D003",
            "scenario": "recovered",
        },
        {
            "budget_id": "TRIAL-BG-DRIFT",
            "budget_name": f"试用-{center_id}-维持性-仍偏离",
            "budget_category": "A",
            "l1_code": "B3",
            "l2_code": None,
            "l3_code": "B3-00-01",
            "quadrant": "稳定",
            "annual_amount": Decimal("500000.00"),
            "granted_amount": Decimal("500000.00"),
            "frozen_amount": Decimal("500000.00"),
            "used_amount": Decimal("560000.00"),
            "available_amount": Decimal("0.00"),
            "grant_percentage": Decimal("100.00"),
            "status": "执行中",
            "center_id": center_id,
            "department_id": "D002",
            "scenario": "still_drifting",
        },
        {
            "budget_id": "TRIAL-BG-STALE",
            "budget_name": f"试用-{center_id}-人力-数据待更新",
            "budget_category": "A",
            "l1_code": "B6",
            "l2_code": None,
            "l3_code": "B6-00-01",
            "quadrant": "稳定",
            "annual_amount": Decimal("2000000.00"),
            "granted_amount": Decimal("2000000.00"),
            "frozen_amount": Decimal("2000000.00"),
            "used_amount": Decimal("2100000.00"),
            "available_amount": Decimal("0.00"),
            "grant_percentage": Decimal("100.00"),
            "status": "执行中",
            "center_id": center_id,
            "department_id": "D001",
            "scenario": "stale_data",
        },
    ]


async def _seed_trial_users(db: AsyncSession, center_id: str, force: bool) -> list[str]:
    created = []
    for spec in TRIAL_USERS:
        password = getattr(settings, spec["password_env"], "") or ""
        if not password:
            logger.warning(
                f"Skip trial user {spec['username']}: set {spec['password_env']} in .env"
            )
            continue
        payload = {
            "user_id": spec["user_id"],
            "username": spec["username"],
            "password_hash": get_password_hash(password),
            "display_name": spec["display_name"],
            "role": spec["role"],
            "center_id": center_id,
            "department_id": spec["department_id"],
            "is_active": True,
        }
        existing = await db.get(User, spec["user_id"])
        if existing is None:
            db.add(User(**payload))
            created.append(spec["username"])
        elif force:
            for k, v in payload.items():
                if k != "user_id":
                    setattr(existing, k, v)
            created.append(spec["username"])
    await db.flush()
    return created


async def _seed_trial_budgets(db: AsyncSession, center_id: str, force: bool) -> None:
    for row in _trial_budgets(center_id):
        data = {k: v for k, v in row.items() if k != "scenario"}
        existing = await db.get(BudgetItem, data["budget_id"])
        if existing is None:
            db.add(BudgetItem(**data))
        elif force:
            for k, v in data.items():
                if k != "budget_id":
                    setattr(existing, k, v)
    await db.flush()


async def _seed_trial_alerts(db: AsyncSession, center_id: str, force: bool) -> dict:
    """返回 scenario → alert_id。"""
    now = datetime.now(TRIAL_TIMEZONE).replace(tzinfo=None)
    samples = [
        # 开放：待业务整改
        {
            "alert_id": "TRIAL-AL-OPEN",
            "budget_id": "TRIAL-BG-OVER",
            "alert_level": "红色",
            "alert_type": "实时核销预警",
            "alert_status": "开放",
            "l1_code": "B5",
            "trigger_value": Decimal("1180000.00"),
            "threshold_value": Decimal("1000000.00"),
            "deviation_rate": Decimal("18.00"),
            "responsible_person": "trial_business",
            "response_deadline": now + timedelta(hours=48),
            "response_hours": 48,
            "scenario": "overspend",
            "closure": None,
            "review_due": now.date() + timedelta(days=14),
            "reviewed": False,
        },
        # 响应中：业务已回、待 BP（用 closure 待 BP）
        {
            "alert_id": "TRIAL-AL-RESP",
            "budget_id": "TRIAL-BG-DRIFT",
            "alert_level": "橙色",
            "alert_type": "实时核销预警",
            "alert_status": "待闭环确认",
            "l1_code": "B3",
            "trigger_value": Decimal("560000.00"),
            "threshold_value": Decimal("500000.00"),
            "deviation_rate": Decimal("12.00"),
            "responsible_person": "trial_business",
            "response_deadline": now + timedelta(hours=24),
            "response_hours": 24,
            "scenario": "still_drifting",
            "closure": {
                "closure_id": "TRIAL-CL-RESP",
                "business_response": "已压降差旅申请，等待 BP 确认复核日期。",
                "business_responder": "trial_business",
                "business_response_at": now - timedelta(hours=2),
                "closure_status": "待BP确认",
            },
            "review_due": now.date() + timedelta(days=7),
            "reviewed": False,
        },
        # 已闭环 + 到期复核（已恢复样本：复核前 used 已回落）
        {
            "alert_id": "TRIAL-AL-DUE",
            "budget_id": "TRIAL-BG-RECOVERED",
            "alert_level": "橙色",
            "alert_type": "实时核销预警",
            "alert_status": "已闭环",
            "l1_code": "B2",
            "trigger_value": Decimal("880000.00"),
            "threshold_value": Decimal("800000.00"),
            "deviation_rate": Decimal("10.00"),
            "responsible_person": "trial_business",
            "response_deadline": now - timedelta(days=20),
            "response_hours": 48,
            "scenario": "recovered",
            "closure": {
                "closure_id": "TRIAL-CL-DUE",
                "business_response": "暂停非必要 CRO 排期，累计核销已回落。",
                "business_responder": "trial_business",
                "business_response_at": now - timedelta(days=21),
                "bp_confirmation": "同意整改，到期核对累计核销。",
                "bp_confirmer": "trial_finance_bp",
                "bp_confirmation_at": now - timedelta(days=20),
                "closure_status": "已闭环",
            },
            "review_due": now.date() - timedelta(days=1),
            "reviewed": False,
        },
        # 已闭环但数据待更新（复核结论可标「数据待更新」）
        {
            "alert_id": "TRIAL-AL-STALE",
            "budget_id": "TRIAL-BG-STALE",
            "alert_level": "黄色",
            "alert_type": "实时核销预警",
            "alert_status": "已闭环",
            "l1_code": "B6",
            "trigger_value": Decimal("2100000.00"),
            "threshold_value": Decimal("2000000.00"),
            "deviation_rate": Decimal("5.00"),
            "responsible_person": "trial_business",
            "response_deadline": now - timedelta(days=10),
            "response_hours": 72,
            "scenario": "stale_data",
            "closure": {
                "closure_id": "TRIAL-CL-STALE",
                "business_response": "人力成本流水疑似未刷新，待数据负责人确认。",
                "business_responder": "trial_business",
                "business_response_at": now - timedelta(days=11),
                "bp_confirmation": "先签认整改，复核时若流水未更新则标数据待更新。",
                "bp_confirmer": "trial_finance_bp",
                "bp_confirmation_at": now - timedelta(days=10),
                "closure_status": "已闭环",
            },
            "review_due": now.date() - timedelta(days=2),
            "reviewed": False,
        },
    ]

    mapping = {}
    for sample in samples:
        mapping[sample["scenario"]] = sample["alert_id"]
        alert_data = {
            k: v
            for k, v in sample.items()
            if k not in ("scenario", "closure", "review_due", "reviewed")
        }
        existing = await db.get(AlertRecord, sample["alert_id"])
        if existing is None:
            db.add(AlertRecord(**alert_data))
        elif force:
            for k, v in alert_data.items():
                if k != "alert_id":
                    setattr(existing, k, v)

        if sample["closure"]:
            c = sample["closure"]
            c_row = {
                "closure_id": c["closure_id"],
                "alert_id": sample["alert_id"],
                "business_response": c.get("business_response"),
                "business_responder": c.get("business_responder"),
                "business_response_at": c.get("business_response_at"),
                "bp_confirmation": c.get("bp_confirmation"),
                "bp_confirmer": c.get("bp_confirmer"),
                "bp_confirmation_at": c.get("bp_confirmation_at"),
                "closure_status": c["closure_status"],
                "retention_period": 3,
            }
            existing_c = await db.get(AlertClosure, c["closure_id"])
            if existing_c is None:
                db.add(AlertClosure(**c_row))
            elif force:
                for k, v in c_row.items():
                    if k != "closure_id":
                        setattr(existing_c, k, v)

        if sample["alert_status"] != "已闭环":
            continue
        review = await db.get(BudgetAlertReview, sample["alert_id"])
        review_data = {
            "alert_id": sample["alert_id"],
            "due_date": sample["review_due"],
            "reviewed_at": None,
            "reviewed_by": None,
            "observed_used_amount": None,
            "conclusion": None,
        }
        if review is None:
            db.add(BudgetAlertReview(**review_data))
        elif force and not review.reviewed_at:
            review.due_date = sample["review_due"]

    await db.flush()
    return mapping


async def _seed_writeoffs(db: AsyncSession, force: bool) -> None:
    """为超支预算挂一笔已核销报销，便于详情对账。"""
    expense_id = "TRIAL-EXP-001"
    write_off_id = "TRIAL-WO-001"
    expense = await db.get(ExpenseReport, expense_id)
    payload = {
        "expense_id": expense_id,
        "applicant_id": "TU-BIZ",
        "budget_id": "TRIAL-BG-OVER",
        "l1_code": "B5",
        "l2_code": "B5-3",
        "l3_code": "B5-3-01",
        "amount": Decimal("1180000.00"),
        "description": "试用样本：学术推广超支核销流水",
        "control_tag": "强管控",
        "status": "已核销",
        "center_id": settings.TRIAL_CENTER_ID or DEFAULT_CENTER,
    }
    # center_id may not exist on older schemas — set only if column present
    cols = set(ExpenseReport.__table__.columns.keys())
    payload = {k: v for k, v in payload.items() if k in cols}

    if expense is None:
        db.add(ExpenseReport(**payload))
    elif force:
        for k, v in payload.items():
            if k != "expense_id":
                setattr(expense, k, v)

    wo = await db.get(BudgetWriteOff, write_off_id)
    wo_payload = {
        "write_off_id": write_off_id,
        "expense_id": expense_id,
        "budget_id": "TRIAL-BG-OVER",
        "write_off_amount": Decimal("1180000.00"),
        "write_off_date": datetime.now() - timedelta(days=3),
        "execution_rate": Decimal("118.00"),
    }
    if wo is None:
        db.add(BudgetWriteOff(**wo_payload))
    elif force:
        for k, v in wo_payload.items():
            if k != "write_off_id":
                setattr(wo, k, v)
    await db.flush()


async def _seed_trial_reference_and_actuals(db: AsyncSession, *, center_id: str, references: bool) -> None:
    if references:
        for model, key, rows in (
            (BudgetSubjectL1, "l1_code", L1_SUBJECTS),
            (BudgetSubjectL2, "l2_code", L2_SUBJECTS),
            (BudgetSubjectL3, "l3_code", L3_SUBJECTS),
        ):
            for row in rows:
                if await db.get(model, row[key]) is None:
                    db.add(model(**row))
            await db.flush()
        return
    today = datetime.now(TRIAL_TIMEZONE).date()
    for row in _trial_budgets(center_id):
        budget_id = row["budget_id"]
        # The stale sample predates its review date. A rerun must not make it fresh.
        as_of = today - timedelta(days=14) if row["scenario"] == "stale_data" else today
        if (await db.scalars(
            select(TrialBudgetActual.budget_id).where(TrialBudgetActual.budget_id == budget_id).limit(1)
        )).first():
            continue
        db.add(TrialBudgetActual(
            budget_id=budget_id, as_of=as_of, period=as_of.strftime("%Y-%m"),
            annual_amount=row["annual_amount"], used_amount=row["used_amount"],
            source="合成演练样本", reconciled_by="演练数据", batch_id="trial-synthetic-v1",
        ))
    await db.flush()


async def seed_trial_pack(center_id: str | None = None, force: bool = False, accounts_only: bool = False) -> dict:
    center_id = center_id or settings.TRIAL_CENTER_ID or DEFAULT_CENTER
    if not settings.is_trial_mode or center_id != settings.TRIAL_CENTER_ID:
        raise ValueError("演练样本只能写入已配置试用中心的独立试用库")
    logger.info("=" * 60)
    logger.info(f"Seeding trial pack for center={center_id} force={force}")
    logger.info("=" * 60)

    summary: dict = {"center_id": center_id, "users": [], "alerts": {}}
    try:
        await init_db()
        async with db_manager.async_session_factory.begin() as session:
            await _seed_trial_reference_and_actuals(session, center_id=center_id, references=True)
            summary["users"] = await _seed_trial_users(session, center_id, force)
            if not accounts_only:
                await _seed_trial_budgets(session, center_id, False)
                await _seed_trial_reference_and_actuals(session, center_id=center_id, references=False)
                summary["alerts"] = await _seed_trial_alerts(session, center_id, False)
                await _seed_writeoffs(session, False)
        logger.info("Trial pack ready: users={} alerts={}", summary["users"], list(summary["alerts"].values()))
    finally:
        await db_manager.close_all()

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed first-round trial pack")
    parser.add_argument("--center", default=None, help="试用中心 ID，默认 TRIAL_CENTER_ID/C001")
    parser.add_argument("--force", action="store_true", help="仅刷新已配置的试用账号")
    parser.add_argument("--accounts-only", action="store_true", help="只准备科目和账号，供导入已对账预算数据")
    args = parser.parse_args()
    asyncio.run(seed_trial_pack(center_id=args.center, force=args.force, accounts_only=args.accounts_only))


if __name__ == "__main__":
    main()
