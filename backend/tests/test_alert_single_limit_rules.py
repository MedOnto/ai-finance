from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from engines.alert_monitor import AlertMonitorEngine
from models.alert import AlertRecord
from models.budget import BudgetItem
from models.database import Base
from models.expense import ExpenseReport


class _Adapter:
    __test__ = False

    def __init__(self, session):
        self.session = session

    async def get(self, *args, **kwargs):
        return self.session.get(*args, **kwargs)

    async def execute(self, *args, **kwargs):
        return self.session.execute(*args, **kwargs)

    async def flush(self):
        self.session.flush()

    def add(self, row):
        self.session.add(row)


def _session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine, tables=[m.__table__ for m in (BudgetItem, ExpenseReport, AlertRecord)]
    )
    return Session(engine)


def _travel_budget(budget_id: str, used: str) -> BudgetItem:
    return BudgetItem(
        budget_id=budget_id, budget_name="华东中心-维持性支出-差旅费", budget_category="A",
        l1_code="B3", quadrant="稳定", center_id="C003",
        annual_amount=Decimal("1200000"), used_amount=Decimal(used), status="执行中",
    )


def _expense(expense_id: str, budget_id: str, amount: str) -> ExpenseReport:
    return ExpenseReport(
        expense_id=expense_id, applicant_id="EMP-1", budget_id=budget_id, l1_code="B3",
        amount=Decimal(amount), status="已核销", center_id="C003",
    )


async def test_travel_cumulative_spend_without_large_single_expense_does_not_alert():
    with _session() as session:
        budget = _travel_budget("BG-T1", "580000")
        session.add_all([budget, _expense("E1", "BG-T1", "2200"), _expense("E2", "BG-T1", "48000")])
        session.commit()

        alerts = await AlertMonitorEngine()._check_b3_rules([budget], _Adapter(session))
        assert [a for a in alerts if a.budget_id == "BG-T1"] == []


async def test_repeated_scan_reuses_open_alert_instead_of_duplicating():
    with _session() as session:
        budget = _travel_budget("BG-T3", "580000")
        session.add_all([budget, _expense("E4", "BG-T3", "60000")])
        session.commit()
        engine, db = AlertMonitorEngine(), _Adapter(session)

        first = await engine._check_b3_rules([budget], db)
        second = await engine._check_b3_rules([budget], db)
        session.commit()

        rows = session.query(AlertRecord).filter_by(budget_id="BG-T3").all()
        assert len(rows) == 1
        assert second[0].alert_id == first[0].alert_id
        assert getattr(second[0], "_deduplicated", False) is True

        rows[0].alert_status = "已闭环"
        session.commit()
        third = await engine._check_b3_rules([budget], db)
        assert third[0].alert_id != first[0].alert_id


async def test_travel_single_expense_over_limit_alerts_with_plausible_deviation():
    with _session() as session:
        budget = _travel_budget("BG-T2", "580000")
        session.add_all([budget, _expense("E3", "BG-T2", "60000")])
        session.commit()

        alerts = await AlertMonitorEngine()._check_b3_rules([budget], _Adapter(session))
        travel = [a for a in alerts if a.budget_id == "BG-T2"]
        assert len(travel) == 1
        assert travel[0].trigger_value == Decimal("60000")
        assert travel[0].threshold_value == Decimal("50000")
        assert travel[0].deviation_rate == Decimal("20.00")
