"""Import a reconciled trial budget snapshot from CSV."""

import argparse
import asyncio
import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import StringIO
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from models.alert import TrialBudgetActual
from models.budget import BudgetItem, BudgetSubjectL1
from models.config import settings
from models.database import db_manager, init_db
from services.trial_budget import TRIAL_TIMEZONE, latest_actual, scan_trial_overspend

FIELDS = {"budget_id", "budget_name", "l1_code", "period", "as_of", "annual_amount", "used_amount"}


def _amount(raw: str) -> Decimal:
    try:
        amount = Decimal(raw)
        if not amount.is_finite() or not 0 <= amount < Decimal("10000000000000"):
            raise ValueError("金额超出有效范围")
        if amount != amount.quantize(Decimal("0.01")):
            raise ValueError("金额最多两位小数")
        return amount
    except InvalidOperation as exc:
        raise ValueError("金额格式无效") from exc


def _read_rows(raw: bytes) -> list[dict]:
    reader = csv.DictReader(StringIO(raw.decode("utf-8-sig")))
    if not reader.fieldnames or set(reader.fieldnames) != FIELDS or len(reader.fieldnames) != len(FIELDS):
        raise ValueError("CSV 列须为 " + ", ".join(sorted(FIELDS)))
    today = datetime.now(TRIAL_TIMEZONE).date()
    by_budget = {}
    for line, row in enumerate(reader, start=2):
        try:
            if None in row or not all(row.values()):
                raise ValueError("缺少必填字段")
            budget_id, name, l1_code = (row[key].strip() for key in ("budget_id", "budget_name", "l1_code"))
            if not 1 <= len(budget_id) <= 20 or not 1 <= len(name) <= 200 or len(l1_code) != 2:
                raise ValueError("预算 ID、名称或科目格式无效")
            if budget_id in by_budget:
                raise ValueError("同一批次中预算 ID 重复")
            actual_date = date.fromisoformat(row["as_of"])
            if actual_date > today or row["period"] != actual_date.strftime("%Y-%m"):
                raise ValueError("期间须与数据日期一致，数据日期不得晚于今天")
            by_budget[budget_id] = {
                "budget_id": budget_id, "budget_name": name, "l1_code": l1_code,
                "period": row["period"], "as_of": actual_date,
                "annual_amount": _amount(row["annual_amount"]), "used_amount": _amount(row["used_amount"]),
            }
        except ValueError as exc:
            raise ValueError(f"CSV 第 {line} 行 · {exc}") from exc
    if not by_budget:
        raise ValueError("CSV 无数据")
    return [by_budget[key] for key in sorted(by_budget)]


async def apply_trial_budget_import(
    db: AsyncSession, raw: bytes, *, source: str, reconciled_by: str,
) -> dict:
    if not settings.is_trial_mode:
        raise ValueError("预算实际数据导入仅在试用模式运行")
    source, reconciled_by = source.strip(), reconciled_by.strip()
    if not 1 <= len(source) <= 200 or not 1 <= len(reconciled_by) <= 100:
        raise ValueError("请填入有效的数据来源及对账责任人")
    rows = _read_rows(raw)
    batch_id = sha256(raw).hexdigest()
    imported = 0
    for row in rows:
        budget_id = row["budget_id"]
        if not await db.get(BudgetSubjectL1, row["l1_code"]):
            raise ValueError(f"预算 {budget_id} 的一级科目不存在")
        budget = await db.get(BudgetItem, budget_id, with_for_update=True)
        if budget and (budget.center_id != settings.TRIAL_CENTER_ID or budget.l1_code != row["l1_code"]):
            raise ValueError(f"预算 {budget_id} 的中心或科目与试用数据不一致")
        if budget is None:
            budget = BudgetItem(
                budget_id=budget_id, budget_name=row["budget_name"], budget_category="A",
                l1_code=row["l1_code"], quadrant="稳定", status="执行中", center_id=settings.TRIAL_CENTER_ID,
            )
            db.add(budget)
            await db.flush()
        key = (budget_id, row["as_of"])
        existing = await db.get(TrialBudgetActual, key, with_for_update=True)
        if existing:
            if existing.batch_id != batch_id and (
                existing.annual_amount != row["annual_amount"] or existing.used_amount != row["used_amount"]
            ):
                raise ValueError(f"预算 {budget_id} 同日已对账金额不同，保留原记录并请财务核对")
            continue
        previous = await latest_actual(db, budget_id)
        if previous is None or previous.as_of < row["as_of"]:
            budget.budget_name = row["budget_name"]
            budget.annual_amount = row["annual_amount"]
            budget.used_amount = row["used_amount"]
        db.add(TrialBudgetActual(
            budget_id=budget_id, as_of=row["as_of"], period=row["period"],
            annual_amount=row["annual_amount"], used_amount=row["used_amount"],
            source=source, reconciled_by=reconciled_by, batch_id=batch_id,
        ))
        imported += 1
    await db.flush()
    alerts = await scan_trial_overspend(db, [row["budget_id"] for row in rows])
    return {"batch_id": batch_id, "imported": imported, "alerts": [alert.alert_id for alert in alerts]}


async def _run(path: Path, source: str, reconciled_by: str) -> None:
    if not settings.is_trial_mode:
        raise SystemExit("请先将独立试用环境配置为 DEPLOYMENT_MODE=trial")
    raw = path.read_bytes()
    _read_rows(raw)
    try:
        await init_db()
        async with db_manager.async_session_factory.begin() as db:
            result = await apply_trial_budget_import(db, raw, source=source, reconciled_by=reconciled_by)
        print(result)
    finally:
        await db_manager.close_all()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--reconciled-by", required=True)
    args = parser.parse_args()
    asyncio.run(_run(args.csv_path, args.source, args.reconciled_by))
