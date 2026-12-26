from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from engines.alert_monitor import AlertMonitorEngine
from models.alert import AlertRecord, TrialBudgetActual
from models.budget import BudgetItem
from models.config import settings

TRIAL_TIMEZONE = ZoneInfo("Asia/Shanghai")


async def latest_actual(db: AsyncSession, budget_id: str, *, as_of: date | None = None):
    stmt = select(TrialBudgetActual).where(TrialBudgetActual.budget_id == budget_id)
    if as_of:
        stmt = stmt.where(TrialBudgetActual.as_of <= as_of)
    return (await db.scalars(stmt.order_by(TrialBudgetActual.as_of.desc()).limit(1))).first()


async def scan_trial_overspend(db: AsyncSession, budget_ids: list[str] | None = None) -> list[AlertRecord]:
    """Scan approved actuals only. The budget lock serializes repeated scans and imports."""
    if not settings.is_trial_mode:
        raise ValueError("试用预警扫描仅在试用模式运行")
    today = datetime.now(TRIAL_TIMEZONE).date()
    candidates = select(BudgetItem.budget_id).where(
        BudgetItem.center_id == settings.TRIAL_CENTER_ID,
        BudgetItem.status.in_(["已授予", "执行中"]),
    )
    if budget_ids is not None:
        candidates = candidates.where(BudgetItem.budget_id.in_(budget_ids))
    engine = AlertMonitorEngine()
    created = []
    for budget_id in (await db.scalars(candidates.order_by(BudgetItem.budget_id))).all():
        budget = await db.get(BudgetItem, budget_id, with_for_update=True)
        if not budget or budget.center_id != settings.TRIAL_CENTER_ID:
            continue
        actual = (await db.scalars(
            select(TrialBudgetActual).where(TrialBudgetActual.budget_id == budget_id, TrialBudgetActual.as_of <= today)
            .order_by(TrialBudgetActual.as_of.desc()).limit(1).with_for_update()
        )).first()
        if not actual or actual.annual_amount <= 0 or actual.used_amount <= actual.annual_amount:
            continue
        existing = (await db.scalars(
            select(AlertRecord.alert_id).where(
                AlertRecord.budget_id == budget_id,
                AlertRecord.alert_type == "实时核销预警",
                or_(
                    AlertRecord.alert_status != "已闭环",
                    (AlertRecord.trigger_value == actual.used_amount)
                    & (AlertRecord.threshold_value == actual.annual_amount),
                ),
            ).limit(1).with_for_update()
        )).first()
        if existing:
            continue
        deviation = (actual.used_amount - actual.annual_amount) / actual.annual_amount * 100
        alert = await engine._create_alert_record(
            alert_level="红色",
            alert_type="实时核销预警",
            l1_code=budget.l1_code,
            trigger_value=actual.used_amount,
            threshold_value=actual.annual_amount,
            deviation_rate=min(deviation.quantize(Decimal("0.01")), Decimal("999.99")),
            budget_id=budget_id,
            project_id=budget.project_id,
            responsible_person=None,
            db=db,
        )
        alert.response_hours = 24
        alert.response_deadline = datetime.now(TRIAL_TIMEZONE).replace(tzinfo=None) + timedelta(hours=24)
        created.append(alert)
    await db.flush()
    return created
