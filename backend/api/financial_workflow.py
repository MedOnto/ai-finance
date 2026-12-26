"""Financial close workflows with explicit actors and immutable source material."""
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user, require_roles
from engines.budget_versioning import budget_versioning_engine
from engines.pdca_review import PDCAReviewEngine
from models.analysis import MonthlyReport
from models.archive import ArchiveRecord
from models.budget import B2AConversion, BudgetItem, BudgetSubjectL3
from models.milestone import Milestone
from models.config import settings
from models.database import get_db
from models.financial_workflow import FinancialWorkflow, FinancialWorkflowEvent, WorkflowBudget
from models.pending_item import PendingItem
from models.report_signoff import ReportSignoff
from models.scenario import BudgetReserve
from models.strategic import StrategicInitiative
from models.user import User
from models.zero_based_budget import ZBBDecisionUnit, ZBBPackage, ZBBReview

router = APIRouter(prefix="/financial-workflows")
Db = Annotated[AsyncSession, Depends(get_db)]
Actor = Annotated[User, Depends(get_current_user)]
Ref = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
Money = Annotated[Decimal, Field(gt=0, max_digits=15, decimal_places=2)]
SignedMoney = Annotated[Decimal, Field(max_digits=15, decimal_places=2)]
Kind = Literal["zbb", "next-cycle", "consolidation", "reserve", "b2a", "correction"]
CENT_ROLES = {"finance_bp", "center_manager"}
GROUP_ROLES = {"cfo", "admin"}
PENDING = "待财务会签"
COMMITTEE = "待管委会签认"
REJECTED = "已退回"


class Application(BaseModel):
    request_id: UUID
    evidence: Ref


class ZbbAllocation(BaseModel):
    package_id: int = Field(gt=0)
    budget_id: Code


class ZbbApplication(Application):
    review_id: int = Field(gt=0)
    initiative_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]
    allocations: list[ZbbAllocation] = Field(min_length=1, max_length=100)


class NextCycleApplication(Application):
    source_year: int = Field(ge=2000, le=9998)
    version_id: str = Field(min_length=1, max_length=24)
    center_id: Code
    l1_code: str = Field(min_length=2, max_length=2)
    l3_code: str = Field(min_length=1, max_length=10)
    assignee_id: Code
    due_date: date


class ReserveApplication(Application):
    budget_year: int = Field(ge=2000, le=9998)
    reserve_id: int = Field(gt=0)
    budget_id: Code
    amount: Money
    reason: Ref


class BalanceLine(BaseModel):
    account: Code
    balance: SignedMoney


class EntityBalance(BaseModel):
    entity: Code
    source_ref: Ref
    lines: list[BalanceLine] = Field(min_length=2, max_length=1000)


class Elimination(BaseModel):
    source_ref: Ref
    lines: list[BalanceLine] = Field(min_length=2, max_length=500)


class Rate(BaseModel):
    currency: str = Field(min_length=3, max_length=3)
    rate: Decimal = Field(gt=0, max_digits=18, decimal_places=8)


class AccountMapLine(BaseModel):
    source: Code
    target: Code


class Caliber(BaseModel):
    purpose: Literal["管理试算表"] = "管理试算表"
    entities: list[Code] = Field(default_factory=list, max_length=100)
    account_map: list[AccountMapLine] = Field(default_factory=list, max_length=500)
    rates: list[Rate] = Field(default_factory=list, max_length=20)
    elimination_basis: Ref = "内部交易抵销，以抵销凭证引用为据"
    signer_duty: Ref = "签发人不得与编制人、财务复核人为同一人"


class LedgerLine(BaseModel):
    entity: Code
    source_ref: Ref
    account: Code
    currency: str = Field(default="CNY", min_length=3, max_length=3)
    amount: SignedMoney


class ConsolidationApplication(Application):
    period: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    entities: list[EntityBalance] = Field(default_factory=list, max_length=100)
    eliminations: list[Elimination] = Field(default_factory=list, max_length=100)
    caliber: Caliber = Field(default_factory=Caliber)
    ledger: list[LedgerLine] = Field(default_factory=list, max_length=2000)


class B2AApplication(Application):
    budget_year: int = Field(ge=2000, le=9998)
    budget_id: Code
    release_amount: Money
    milestone_evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500)]


class CorrectionApplication(Application):
    original_id: UUID
    budget_year: int = Field(ge=2000, le=9998)
    budget_id: Code
    delta: SignedMoney
    reason: Ref


class Decision(BaseModel):
    action: Literal["submit", "review", "sign", "post", "publish", "return", "complete"]
    note: Ref


def _id_set(raw: str) -> set[str]:
    return {part.strip() for part in raw.split(",") if part.strip()}


def _committee(user: User) -> bool:
    return user.role in GROUP_ROLES and user.user_id in _id_set(settings.COMMITTEE_APPROVER_IDS)


def _finance_reviewer(actor: User, center_id: str | None) -> bool:
    allowed = actor.role in GROUP_ROLES or (actor.role == "finance_bp" and actor.center_id == center_id)
    listed = _id_set(settings.FINANCE_REVIEWER_IDS)
    if listed and actor.user_id not in listed:
        return False
    return allowed


def _center(actor: User, center_id: str):
    require_roles(actor, *CENT_ROLES, *GROUP_ROLES)
    if actor.role not in GROUP_ROLES and (not actor.center_id or actor.center_id != center_id):
        raise HTTPException(403, "该中心不在账号权限范围")


def _visible(actor: User):
    visibility = [
        FinancialWorkflow.author_id == actor.user_id,
        select(PendingItem.id).where(
            PendingItem.id == FinancialWorkflow.id, PendingItem.assigned_to == actor.user_id,
        ).exists(),
    ]
    if actor.role == "finance_bp" and not actor.center_id:
        visibility.append(FinancialWorkflow.kind == "consolidation")
    if actor.role in GROUP_ROLES:
        return select(FinancialWorkflow)
    if actor.role in CENT_ROLES and actor.center_id:
        visibility.append(FinancialWorkflow.center_id == actor.center_id)
    return select(FinancialWorkflow).where(or_(*visibility))


def _event(db, row, actor, action, note):
    db.add(FinancialWorkflowEvent(
        workflow_id=row.id, actor_id=actor.user_id, action=action, state=row.state, note=note,
    ))


def _view(row):
    return {key: getattr(row, key) for key in FinancialWorkflow.__table__.columns.keys()}


async def _existing(db, actor, kind, application):
    row = await db.get(FinancialWorkflow, str(application.request_id))
    if row is not None and (
        row.author_id != actor.user_id or row.kind != kind or row.request != application.model_dump(mode="json")
    ):
        raise HTTPException(409, "请求编号已使用")
    return row


async def _create(db, actor, kind, application, key, center, source, state=PENDING):
    row = FinancialWorkflow(
        id=str(application.request_id), kind=kind, subject_key=key, center_id=center, author_id=actor.user_id,
        state=state, request=application.model_dump(mode="json"), source=source,
    )
    try:
        async with db.begin_nested():
            db.add(row)
            _event(db, row, actor, "create", application.evidence)
            if kind == "zbb":
                for line in source["allocations"]:
                    db.add(WorkflowBudget(budget_id=line["budget_id"], workflow_id=row.id))
            if kind == "b2a":
                db.add(WorkflowBudget(budget_id=source["budget_id"], workflow_id=row.id))
            await db.flush()
    except IntegrityError:
        existing = await db.get(FinancialWorkflow, str(application.request_id), with_for_update=True)
        if (existing is not None and existing.author_id == actor.user_id and existing.kind == kind
                and existing.request == application.model_dump(mode="json")):
            return _view(existing)
        raise HTTPException(409, "该事项已有在办或已完成记录")
    return _view(row)


async def _budget(db, budget_id):
    row = await db.get(BudgetItem, budget_id, with_for_update=True, populate_existing=True)
    if row is None:
        raise HTTPException(404, f"找不到预算 {budget_id}")
    return row


def _money(value) -> Decimal:
    result = Decimal(str(value or 0))
    if not result.is_finite():
        raise HTTPException(422, "金额不是有效数值")
    return result.quantize(Decimal("0.01"))


def _amount_view(budget: BudgetItem) -> dict:
    return {
        "annual": str(_money(budget.annual_amount)),
        "granted": str(_money(budget.granted_amount)),
        "frozen": str(_money(budget.frozen_amount)),
        "available": str(_money(budget.available_amount)),
    }


def _affected_budgets(row: FinancialWorkflow) -> set[str]:
    if row.kind == "zbb":
        return {line["budget_id"] for line in row.source.get("allocations", [])}
    if row.kind in ("b2a", "reserve"):
        return {row.request["budget_id"]}
    return set()


async def _zbb_snapshot(db, initiative, review, allocations):
    result = []
    units = set()
    budget_ids = set()
    for line in sorted(allocations, key=lambda line: line.budget_id):
        budget = await _budget(db, line.budget_id)
        package = await db.get(ZBBPackage, line.package_id)
        unit = await db.get(ZBBDecisionUnit, package.unit_id) if package else None
        if unit is None or unit.review_id != review.id or unit.id in units or budget.budget_id in budget_ids:
            raise HTTPException(422, "每个决策单元只可选择一个所属决策包，每个预算只可对应一个决策包")
        if (
            budget.status != "编制中" or budget.center_id != initiative.owner_center
            or budget.strategy_initiative_id != initiative.initiative_id
            or budget.strategic_intent_l1 != initiative.strategic_intent_l1
            or budget.strategic_intent_l2 != initiative.strategic_intent_l2
            or any((budget.granted_amount, budget.used_amount, budget.frozen_amount, budget.available_amount))
        ):
            raise HTTPException(409, "预算须为该战略举措的同中心、同战略口径未授予草案")
        amount = _money(package.amount)
        if amount <= 0 or not (package.justification or "").strip():
            raise HTTPException(422, "决策包须具备正金额和必要性说明")
        result.append({
            "budget_id": budget.budget_id, "category": budget.budget_category,
            "package_id": package.id, "unit_id": unit.id, "level": package.level,
            "amount": str(amount), "justification": package.justification,
        })
        units.add(unit.id)
        budget_ids.add(budget.budget_id)
    total = sum(Decimal(item["amount"]) for item in result)
    constraint = _money(review.total_budget_constraint)
    if total > constraint:
        raise HTTPException(422, "选定决策包合计超出零基预算约束")
    return {
        "review_id": review.id, "initiative_id": initiative.initiative_id, "period": review.period,
        "initiative": initiative.initiative_name, "center": initiative.owner_center,
        "intent_l1": initiative.strategic_intent_l1, "intent_l2": initiative.strategic_intent_l2,
        "constraint": str(constraint), "total": str(total), "allocations": result,
    }


@router.post("/zbb")
async def submit_zbb(body: ZbbApplication, db: Db, actor: Actor):
    existing = await _existing(db, actor, "zbb", body)
    if existing is not None:
        return _view(existing)
    initiative = await db.get(StrategicInitiative, body.initiative_id, with_for_update=True)
    review = await db.get(ZBBReview, body.review_id, with_for_update=True)
    if initiative is None or review is None:
        raise HTTPException(404, "战略举措或零基审视不存在")
    _center(actor, initiative.owner_center)
    if initiative.status != "规划中" or review.status not in {"启动", "编制中", "排序中"}:
        raise HTTPException(409, "仅规划中举措和未会签的审视可以提交")
    if not review.period.isdigit() or len(review.period) != 4:
        raise HTTPException(422, "零基审视须对应四位预算年度")
    source = await _zbb_snapshot(db, initiative, review, body.allocations)
    view = await _create(db, actor, "zbb", body, f"zbb:{review.id}", initiative.owner_center, source)
    review.status = "会签中"
    await db.flush()
    return view


@router.post("/next-cycle")
async def submit_next_cycle(body: NextCycleApplication, db: Db, actor: Actor):
    existing = await _existing(db, actor, "next-cycle", body)
    if existing is not None:
        return _view(existing)
    _center(actor, body.center_id)
    assignee = await db.get(User, body.assignee_id)
    subject = await db.get(BudgetSubjectL3, body.l3_code)
    if assignee is None or not assignee.is_active or assignee.center_id != body.center_id:
        raise HTTPException(422, "责任人须为该中心的启用账号")
    if subject is None or subject.l1_code != body.l1_code:
        raise HTTPException(422, "预算明细科目须属于建议的一级科目")
    if body.due_date < date.today():
        raise HTTPException(422, "待办截止日期不能早于今天")
    try:
        data = await PDCAReviewEngine().harvest_next_cycle(body.source_year, db, body.center_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if data.get("source_version_id") != body.version_id:
        raise HTTPException(409, "正式预算版本已变更，请重新采集")
    draft = next((item for item in data["bp_draft"] if item["l1_code"] == body.l1_code), None)
    if draft is None or _money(draft["suggested_amount"]) <= 0:
        raise HTTPException(422, "该中心和科目没有可采纳的预算建议")
    source = {
        **draft, "source_year": body.source_year, "next_year": data["next_year"],
        "version_id": body.version_id, "source_budget_ids": data["source_budget_ids"],
    }
    key = f"next:{body.source_year}:{body.center_id}:{body.l1_code}"
    return await _create(db, actor, "next-cycle", body, key, body.center_id, source)


@router.post("/reserve")
async def submit_reserve(body: ReserveApplication, db: Db, actor: Actor):
    existing = await _existing(db, actor, "reserve", body)
    if existing is not None:
        return _view(existing)
    budget = await _budget(db, body.budget_id)
    if not budget.center_id or budget.status not in ("已授予", "执行中") or budget.budget_category != "A":
        raise HTTPException(422, "接收预算须为已授予或执行中的 A 类预算")
    _center(actor, budget.center_id)
    reserve = await db.get(BudgetReserve, body.reserve_id)
    if reserve is None:
        raise HTTPException(404, "找不到预算储备")
    if _money(reserve.available_amount) < body.amount:
        raise HTTPException(422, "储备可用余额不足")
    source = {"reserve": reserve.reserve_name, "budget": budget.budget_name, "amount": str(body.amount)}
    return await _create(db, actor, "reserve", body, None, budget.center_id, source)


@router.post("/consolidation")
async def submit_consolidation(body: ConsolidationApplication, db: Db, actor: Actor):
    require_roles(actor, "finance_bp", "cfo", "admin")
    if actor.role not in GROUP_ROLES and actor.center_id:
        raise HTTPException(403, "集团合并编制需要集团财务账号")
    existing = await _existing(db, actor, "consolidation", body)
    if existing is not None:
        return _view(existing)
    entities = _management_entities(body)
    if len({item.entity for item in entities}) != len(entities):
        raise HTTPException(422, "每个法人只可提供一份试算平衡表")
    if len({item.source_ref for item in body.eliminations}) != len(body.eliminations):
        raise HTTPException(422, "抵销凭证引用须唯一")
    scope = list(body.caliber.entities) or [item.entity for item in entities]
    if set(scope) != {item.entity for item in entities}:
        raise HTTPException(422, "试算表法人与确认的法人范围不一致")
    accounts = defaultdict(Decimal)
    adjustments = defaultdict(Decimal)
    for input_row in [*entities, *body.eliminations]:
        if len({line.account for line in input_row.lines}) != len(input_row.lines):
            raise HTTPException(422, "请先汇总同一来源下的重复科目")
        if sum(line.balance for line in input_row.lines) != 0:
            raise HTTPException(422, f"来源 {input_row.source_ref} 借贷不平")
        totals = accounts if isinstance(input_row, EntityBalance) else adjustments
        for line in input_row.lines:
            totals[line.account] += line.balance
    caliber = body.caliber.model_dump(mode="json")
    caliber["entities"] = scope
    source = {
        "period": body.period, "currency": "CNY", "purpose": "管理试算表", "statutory_reporting": False,
        "caliber": caliber, "ledger_imported": bool(body.ledger), "rows": [
            {"account": account, "before": str(accounts[account]), "elimination": str(adjustments[account]),
             "consolidated": str(accounts[account] + adjustments[account])}
            for account in sorted(accounts.keys() | adjustments.keys())
        ],
    }
    return await _create(db, actor, "consolidation", body, f"consolidation:{body.period}", None, source, "编制中")


def _management_entities(body: ConsolidationApplication) -> list[EntityBalance]:
    if not body.ledger:
        if len(body.entities) < 2:
            raise HTTPException(422, "至少提供两个法人的管理试算表")
        return body.entities
    rates = {item.currency.upper(): item.rate for item in body.caliber.rates}
    rates.setdefault("CNY", Decimal("1"))
    mapping = {item.source: item.target for item in body.caliber.account_map}
    grouped: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(dict)
    exceptions: list[str] = []
    for line in body.ledger:
        currency = line.currency.upper()
        if body.caliber.entities and line.entity not in body.caliber.entities:
            exceptions.append(f"法人 {line.entity} 不在确认范围内")
            continue
        if mapping and line.account not in mapping:
            exceptions.append(f"科目 {line.account} 未映射")
            continue
        if currency not in rates:
            exceptions.append(f"缺少 {currency} 兑人民币汇率")
            continue
        account = mapping.get(line.account, line.account)
        amount = (line.amount * rates[currency]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        grouped[(line.entity, line.source_ref)][account] = grouped[(line.entity, line.source_ref)].get(account, Decimal("0")) + amount
    if exceptions:
        raise HTTPException(422, "；".join(dict.fromkeys(exceptions)))
    entities = []
    for (entity, source_ref), totals in grouped.items():
        if sum(totals.values(), Decimal("0")) != 0:
            difference = sum(totals.values(), Decimal("0"))
            raise HTTPException(422, f"来源 {source_ref} 折算后借贷不平，差额 {difference}")
        lines = [BalanceLine(account=account, balance=balance) for account, balance in totals.items() if balance != 0]
        if len(lines) < 2:
            raise HTTPException(422, f"法人 {entity} 折算后科目不足")
        entities.append(EntityBalance(entity=entity, source_ref=source_ref, lines=lines))
    if len({item.entity for item in entities}) < 2:
        raise HTTPException(422, "脱敏账套至少包含两个法人")
    return entities


@router.post("/b2a")
async def submit_b2a(body: B2AApplication, db: Db, actor: Actor):
    existing = await _existing(db, actor, "b2a", body)
    if existing is not None:
        return _view(existing)
    budget = await _budget(db, body.budget_id)
    if not budget.center_id or budget.budget_category != "B" or budget.status not in ("待审批", "编制中"):
        raise HTTPException(422, "仅未释放的 B 类预算可以申请转换")
    _center(actor, budget.center_id)
    if _money(budget.annual_amount) != body.release_amount or _money(budget.granted_amount) != 0:
        raise HTTPException(422, "额度释放口径为年度预算全额，且当前尚未释放")
    milestones = (await db.scalars(select(Milestone).where(Milestone.budget_id == budget.budget_id))).all()
    completed = [item for item in milestones if item.status == "completed" and (item.evidence or "").strip()]
    if len(completed) < 2:
        raise HTTPException(422, "B 类转 A 需要至少两个已完成且有证据的里程碑")
    stated = [_money(item.amount_release) for item in completed if item.amount_release is not None]
    if stated and sum(stated, Decimal("0")) != body.release_amount:
        raise HTTPException(422, "里程碑释放金额合计与年度预算不一致")
    source = {
        "budget_id": budget.budget_id, "budget": budget.budget_name, "release_caliber": "年度预算全额",
        "release_amount": str(body.release_amount), "receiving_budget": budget.budget_id,
        "milestone_evidence": body.milestone_evidence,
        "milestones": [{"id": item.milestone_id, "evidence": item.evidence} for item in completed],
        "before": {"category": budget.budget_category, "status": budget.status,
                   "granted": str(_money(budget.granted_amount)), "available": str(_money(budget.available_amount))},
    }
    return await _create(db, actor, "b2a", body, f"b2a:{budget.budget_id}", budget.center_id, source)


@router.post("/correction")
async def submit_correction(body: CorrectionApplication, db: Db, actor: Actor):
    if body.delta == 0:
        raise HTTPException(422, "订正差额不能为零")
    existing = await _existing(db, actor, "correction", body)
    if existing is not None:
        return _view(existing)
    original = await db.get(FinancialWorkflow, str(body.original_id))
    if original is None or original.state != "已入账" or original.kind not in ("zbb", "b2a", "reserve"):
        raise HTTPException(422, "只能订正已入账的授予、B→A 或储备拨付")
    affected = _affected_budgets(original)
    if body.budget_id not in affected:
        raise HTTPException(422, "订正预算不属于原入账事项")
    budget = await _budget(db, body.budget_id)
    if not budget.center_id:
        raise HTTPException(422, "预算未分配中心")
    _center(actor, budget.center_id)
    source = {
        "original_id": original.id, "original_kind": original.kind,
        "original_version_id": (original.result or {}).get("budget_version_id"),
        "budget_id": budget.budget_id, "delta": str(body.delta), "reason": body.reason,
        "before": _amount_view(budget),
    }
    return await _create(
        db, actor, "correction", body, f"correction:{original.id}:{budget.budget_id}", budget.center_id, source,
    )


async def _post_zbb(db, row, actor):
    initiative = await db.get(StrategicInitiative, row.source["initiative_id"], with_for_update=True)
    review = await db.get(ZBBReview, row.source["review_id"], with_for_update=True)
    if initiative is None or review is None or initiative.status != "规划中" or review.status != "会签中":
        raise HTTPException(409, "战略或零基审视的状态已改变")
    allocations = [ZbbAllocation.model_validate(line) for line in row.source["allocations"]]
    if await _zbb_snapshot(db, initiative, review, allocations) != row.source:
        raise HTTPException(409, "审批依据已改变，请重新提交会签")
    grants = []
    for line in row.source["allocations"]:
        item = await _budget(db, line["budget_id"])
        amount = Decimal(line["amount"])
        item.annual_amount = amount
        if item.budget_category == "A":
            item.granted_amount = amount
            item.frozen_amount = amount
            item.available_amount = amount
            item.grant_percentage = Decimal("100")
            item.status = "已授予"
        else:
            # B-class selection only authorizes its plan. Milestone conversion controls release.
            item.status = "待审批"
        grants.append({"budget_id": item.budget_id, "annual_amount": str(amount), "status": item.status})
    initiative.budget_allocated = Decimal(row.source["total"])
    initiative.status = "执行中"
    review.status = "已执行"
    version = await budget_versioning_engine.snapshot(
        db, budget_year=int(review.period), change_summary=f"战略与零基预算会签 {row.id}",
        created_by=actor.user_id, freeze=True,
    )
    return {"budget_version_id": version.version_id, "budgets": grants}


async def _post_next_cycle(db, row, actor):
    body = NextCycleApplication.model_validate(row.request)
    from models.budget_version import BudgetVersion

    source = await db.get(BudgetVersion, body.version_id, with_for_update=True, populate_existing=True)
    if source is None or not source.is_current or source.status != "FROZEN":
        raise HTTPException(409, "来源版本已更新，请重新采集和会签")
    assignee = await db.get(User, body.assignee_id)
    subject = await db.get(BudgetSubjectL3, body.l3_code)
    if assignee is None or not assignee.is_active or assignee.center_id != row.center_id:
        raise HTTPException(409, "责任人的账号或中心已变更")
    if subject is None or subject.l1_code != body.l1_code:
        raise HTTPException(409, "预算明细科目已变更")
    budget_id = f"NC-{row.id.replace('-', '')[:16]}"
    db.add(BudgetItem(
        budget_id=budget_id, budget_name=f"{row.source['next_year']}年 {body.l1_code} 预算草案",
        budget_category="A", l1_code=body.l1_code, l3_code=body.l3_code, center_id=row.center_id,
        quadrant="稳定", annual_amount=_money(row.source["suggested_amount"]), status="编制中",
    ))
    db.add(PendingItem(
        id=row.id, source_type="次年建议采纳", source_id=body.version_id, source_year=body.source_year,
        title=f"完善 {budget_id} 次年预算草案", description=body.evidence,
        assigned_to=body.assignee_id, due_date=body.due_date, target_year=row.source["next_year"],
        tags=["财务会签", "次年采集"],
    ))
    await db.flush()
    version = await budget_versioning_engine.snapshot(
        db, budget_year=row.source["next_year"], change_summary=f"次年建议采纳 {row.id}",
        created_by=actor.user_id, budget_ids=[budget_id],
    )
    return {"adoption": "采纳", "budget_id": budget_id, "budget_version_id": version.version_id, "pending_id": row.id,
            "assignee_id": body.assignee_id, "due_date": body.due_date.isoformat()}


async def _post_reserve(db, row, actor):
    body = ReserveApplication.model_validate(row.request)
    reserve = await db.get(BudgetReserve, body.reserve_id, with_for_update=True, populate_existing=True)
    budget = await _budget(db, body.budget_id)
    if reserve is None or _money(reserve.available_amount) < body.amount:
        raise HTTPException(409, "储备余额已变化，可用额度不足")
    if budget.center_id != row.center_id or budget.budget_category != "A" or budget.status not in ("已授予", "执行中"):
        raise HTTPException(409, "接收预算的归属或状态已变化")
    if any(_money(getattr(budget, column)) + body.amount >= Decimal("10000000000000")
           for column in ("annual_amount", "available_amount", "granted_amount", "frozen_amount")):
        raise HTTPException(422, "拨付后金额超出预算上限")
    reserve_before = _money(reserve.available_amount)
    budget_before = budget.available_amount
    reserve.available_amount = float(reserve_before - body.amount)
    reserve.used_amount = float(_money(reserve.used_amount) + body.amount)
    budget.annual_amount += body.amount
    budget.granted_amount += body.amount
    budget.frozen_amount += body.amount
    budget.available_amount += body.amount
    version = await budget_versioning_engine.snapshot(
        db, budget_year=body.budget_year, change_summary=f"紧急储备拨付 {row.id}",
        created_by=actor.user_id, freeze=True,
    )
    return {"reserve_id": body.reserve_id, "budget_id": body.budget_id, "amount": str(body.amount),
            "reserve_before": str(reserve_before), "reserve_after": str(reserve_before - body.amount),
            "budget_available_before": str(budget_before), "budget_available_after": str(budget.available_amount),
            "budget_version_id": version.version_id}


async def _post_b2a(db, row, actor):
    body = B2AApplication.model_validate(row.request)
    budget = await _budget(db, body.budget_id)
    current_before = {
        "category": budget.budget_category, "status": budget.status,
        "granted": str(_money(budget.granted_amount)), "available": str(_money(budget.available_amount)),
    }
    if current_before != row.source["before"] or _money(budget.annual_amount) != body.release_amount:
        raise HTTPException(409, "B 类预算或额度释放口径已变化，请重新提交")
    from engines.budget_grant import BudgetGrantEngine
    try:
        await BudgetGrantEngine().b2a_convert(body.budget_id, body.milestone_evidence, db)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    conversion = (await db.scalars(select(B2AConversion).where(
        B2AConversion.budget_id == body.budget_id,
    ).order_by(B2AConversion.created_at.desc()))).first()
    if conversion is not None:
        conversion.approver = row.signer_id
    version = await budget_versioning_engine.snapshot(
        db, budget_year=body.budget_year, change_summary=f"B→A 额度释放 {row.id}",
        created_by=actor.user_id, freeze=True, budget_ids=[body.budget_id],
    )
    return {
        "budget_id": body.budget_id, "receiving_budget": body.budget_id,
        "release_caliber": "年度预算全额", "release_amount": str(body.release_amount),
        "before": row.source["before"], "after": _amount_view(budget),
        "conversion_id": conversion.conversion_id if conversion else None,
        "budget_version_id": version.version_id,
        "reviewer_id": row.reviewer_id, "signer_id": row.signer_id,
    }


async def _post_correction(db, row, actor):
    body = CorrectionApplication.model_validate(row.request)
    original = await db.get(FinancialWorkflow, str(body.original_id), with_for_update=True)
    budget = await _budget(db, body.budget_id)
    if original is None or original.state != "已入账" or _amount_view(budget) != row.source["before"]:
        raise HTTPException(409, "原入账或预算金额已变化，请重新提交订正")
    delta = body.delta
    for column in ("annual_amount", "granted_amount", "frozen_amount", "available_amount"):
        updated = _money(getattr(budget, column)) + delta
        if updated < 0 or updated >= Decimal("10000000000000"):
            raise HTTPException(422, "订正后金额超出允许范围")
        setattr(budget, column, updated)
    reserve_after = None
    if original.kind == "reserve":
        reserve = await db.get(BudgetReserve, original.request["reserve_id"], with_for_update=True, populate_existing=True)
        if reserve is None:
            raise HTTPException(409, "原储备不存在")
        available = _money(reserve.available_amount) - delta
        used = _money(reserve.used_amount) + delta
        if available < 0 or used < 0:
            raise HTTPException(422, "储备余额不足以按该差额订正")
        reserve.available_amount = float(available)
        reserve.used_amount = float(used)
        reserve_after = str(available)
    version = await budget_versioning_engine.snapshot(
        db, budget_year=body.budget_year, change_summary=f"账后订正 {row.id}",
        created_by=actor.user_id, freeze=True, budget_ids=[body.budget_id],
    )
    return {
        "original_id": original.id, "original_version_id": row.source.get("original_version_id"),
        "budget_id": budget.budget_id, "delta": str(delta), "before": row.source["before"],
        "after": _amount_view(budget), "reserve_available_after": reserve_after,
        "budget_version_id": version.version_id,
        "reviewer_id": row.reviewer_id, "signer_id": row.signer_id,
    }


async def _publish_report(db, row):
    import json

    report_id = f"GRP-{row.id.replace('-', '')[:16]}"
    stamp = datetime.now()
    period = row.source["period"]
    db.add(MonthlyReport(
        id=report_id, period=period, report_type="集团合并报表", status="已发布", finalized_at=stamp,
        content=json.dumps({"workflow_id": row.id, **row.source}, ensure_ascii=False),
    ))
    sign = await db.scalar(select(ReportSignoff).where(ReportSignoff.report_id == report_id))
    if sign is None or sign.status != "已签发":
        raise HTTPException(409, "不存在有效的签发记录")
    sign.status = "已发布"
    sign.publish_date = stamp
    db.add(ArchiveRecord(
        id=row.id, archive_code=report_id, archive_type="集团合并报表",
        title=f"{period} 集团管理试算表", related_entity_type="MonthlyReport", related_entity_id=report_id,
        archived_by=row.signer_id, description=f"管理试算表，不是法定财务报表。口径、来源和抵销凭证见财务流程 {row.id}",
    ))
    return {"report_id": report_id, "archive_id": row.id, "published_at": stamp.isoformat()}


def _allowed(actor, row):
    if row.state == "编制中" and actor.user_id == row.author_id:
        return ["submit"]
    if row.state in (PENDING, COMMITTEE) and actor.user_id == row.author_id:
        return ["return"]
    if row.state == PENDING and actor.user_id != row.author_id and _finance_reviewer(actor, row.center_id):
        return ["review", "return"]
    if row.state == COMMITTEE and _committee(actor) and actor.user_id not in (row.author_id, row.reviewer_id):
        return ["sign", "return"]
    if row.state == "已签发" and (actor.user_id == row.reviewer_id or actor.role in GROUP_ROLES):
        return ["publish"]
    if row.state == "待入账" and actor.user_id != row.author_id and (
        actor.role in GROUP_ROLES or actor.user_id == row.reviewer_id
    ):
        return ["post", "return"]
    if row.kind == "next-cycle" and row.state == "待办处理中" and row.result["assignee_id"] == actor.user_id:
        return ["complete"]
    return []


def _actor_view(actor, row):
    data = _view(row)
    data["actions"] = _allowed(actor, row)
    if row.state == "待办处理中":
        data["overdue"] = date.fromisoformat(row.result["due_date"]) < date.today()
    return data


@router.get("")
async def list_workflows(db: Db, actor: Actor, kind: Kind | None = None, mine: bool = False):
    stmt = _visible(actor)
    if kind:
        stmt = stmt.where(FinancialWorkflow.kind == kind)
    if mine:
        stmt = stmt.where(
            select(PendingItem.id).where(
                PendingItem.id == FinancialWorkflow.id, PendingItem.assigned_to == actor.user_id,
            ).exists(),
        )
    rows = await db.scalars(stmt.order_by(FinancialWorkflow.created_at.desc(), FinancialWorkflow.id).limit(100))
    return [_actor_view(actor, row) for row in rows]


@router.get("/roster")
async def workflow_roster(db: Db, actor: Actor):
    require_roles(actor, *CENT_ROLES, *GROUP_ROLES)
    finance_ids = _id_set(settings.FINANCE_REVIEWER_IDS)
    committee_ids = _id_set(settings.COMMITTEE_APPROVER_IDS)
    users = (await db.scalars(select(User).where(User.is_active.is_(True)).order_by(User.user_id))).all()

    def brief(user: User):
        return {"user_id": user.user_id, "name": user.display_name, "role": user.role, "center_id": user.center_id}

    return {
        "finance_reviewers": [brief(user) for user in users if user.user_id in finance_ids],
        "committee": [brief(user) for user in users if user.user_id in committee_ids and user.role in GROUP_ROLES],
        "finance_list_configured": bool(finance_ids),
        "committee_list_configured": bool(committee_ids),
    }


@router.get("/{workflow_id}")
async def get_workflow(workflow_id: UUID, db: Db, actor: Actor):
    row = await db.scalar(_visible(actor).where(FinancialWorkflow.id == str(workflow_id)))
    if row is None:
        raise HTTPException(404, "找不到财务事项")
    events = await db.scalars(select(FinancialWorkflowEvent).where(
        FinancialWorkflowEvent.workflow_id == row.id,
    ).order_by(FinancialWorkflowEvent.id))
    return {**_actor_view(actor, row), "history": [
        {key: getattr(event, key) for key in FinancialWorkflowEvent.__table__.columns.keys()}
        for event in events
    ]}


@router.post("/{workflow_id}/decisions")
async def decide_workflow(workflow_id: UUID, body: Decision, db: Db, actor: Actor):
    row = await db.scalar(_visible(actor).where(FinancialWorkflow.id == str(workflow_id)).with_for_update())
    if row is None:
        raise HTTPException(404, "找不到财务事项")
    if body.action not in _allowed(actor, row):
        previous = await db.scalar(select(FinancialWorkflowEvent.id).where(
            FinancialWorkflowEvent.workflow_id == row.id, FinancialWorkflowEvent.action == body.action,
            FinancialWorkflowEvent.actor_id == actor.user_id, FinancialWorkflowEvent.note == body.note,
            FinancialWorkflowEvent.state == row.state,
        ).limit(1))
        if previous is not None:
            return _actor_view(actor, row)
        raise HTTPException(409, "当前状态或账号不可执行该操作")

    if body.action == "return":
        if row.kind == "zbb":
            review = await db.get(ZBBReview, row.source["review_id"], with_for_update=True)
            if review is not None:
                review.status = "编制中"
            for line in row.source["allocations"]:
                link = await db.get(WorkflowBudget, line["budget_id"])
                if link is not None:
                    await db.delete(link)
        if row.kind == "b2a":
            link = await db.get(WorkflowBudget, row.source["budget_id"])
            if link is not None and link.workflow_id == row.id:
                await db.delete(link)
        if row.kind == "next-cycle":
            row.result = {
                "adoption": "退回", "actor_id": actor.user_id, "note": body.note,
                "assignee_id": row.request.get("assignee_id"),
            }
        if row.kind == "consolidation":
            report_id = f"GRP-{row.id.replace('-', '')[:16]}"
            sign = await db.scalar(select(ReportSignoff).where(ReportSignoff.report_id == report_id))
            if sign is not None:
                sign.status = "已驳回"
        row.state = REJECTED
        row.subject_key = None
    elif body.action == "submit":
        row.state = PENDING
        db.add(ReportSignoff(
            report_id=f"GRP-{row.id.replace('-', '')[:16]}", period=row.source["period"],
            report_type="集团合并报表", author=actor.user_id, status="待审核",
        ))
    elif body.action == "review":
        row.reviewer_id = actor.user_id
        row.state = COMMITTEE
        if row.kind == "consolidation":
            sign = await db.scalar(select(ReportSignoff).where(
                ReportSignoff.report_id == f"GRP-{row.id.replace('-', '')[:16]}",
            ))
            sign.reviewer = actor.user_id
            sign.status = "待签发"
    elif body.action == "sign":
        row.signer_id = actor.user_id
        row.state = "已签发" if row.kind == "consolidation" else "待入账"
        if row.kind == "consolidation":
            sign = await db.scalar(select(ReportSignoff).where(
                ReportSignoff.report_id == f"GRP-{row.id.replace('-', '')[:16]}",
            ))
            sign.signer = actor.user_id
            sign.status = "已签发"
            sign.signoff_date = datetime.now()
    elif body.action == "post":
        posting = {
            "zbb": _post_zbb, "next-cycle": _post_next_cycle, "reserve": _post_reserve,
            "b2a": _post_b2a, "correction": _post_correction,
        }
        row.result = await posting[row.kind](db, row, actor)
        row.state = "待办处理中" if row.kind == "next-cycle" else "已入账"
        if row.kind == "correction":
            row.subject_key = None
    elif body.action == "publish":
        row.result = await _publish_report(db, row)
        row.state = "已发布"
    elif body.action == "complete":
        task = await db.get(PendingItem, row.id, with_for_update=True)
        if task is None or task.assigned_to != actor.user_id:
            raise HTTPException(409, "待办已变更")
        task.status = "已解决"
        task.resolution = body.note
        task.resolved_at = datetime.now()
        row.state = "已完成"

    _event(db, row, actor, body.action, body.note)
    await db.flush()
    return _actor_view(actor, row)


class ZbbDraftLine(BaseModel):
    name: Ref
    l3_code: str = Field(min_length=1, max_length=10)
    category: Literal["A", "B"]
    level: Literal["最低", "当前", "增强"]
    amount: Money
    justification: Ref


class ZbbDraft(Application):
    year: int = Field(ge=2000, le=9998)
    initiative_id: str = Field(min_length=1, max_length=50)
    constraint: Money
    lines: list[ZbbDraftLine] = Field(min_length=1, max_length=20)


@router.post("/zbb/prepare")
async def prepare_zbb(body: ZbbDraft, db: Db, actor: Actor):
    existing = await _existing(db, actor, "zbb", body)
    if existing is not None:
        return _view(existing)
    initiative = await db.get(StrategicInitiative, body.initiative_id, with_for_update=True)
    if initiative is None:
        raise HTTPException(404, "未找到战略举措")
    _center(actor, initiative.owner_center)
    raced = await db.get(FinancialWorkflow, str(body.request_id), with_for_update=True)
    if raced is not None:
        if raced.author_id == actor.user_id and raced.request == body.model_dump(mode="json"):
            return _view(raced)
        raise HTTPException(409, "请求编号已使用")
    if initiative.status != "规划中":
        raise HTTPException(409, "仅规划中的举措可提交")
    total = sum(line.amount for line in body.lines)
    if total > body.constraint:
        raise HTTPException(422, "决策包合计超出预算约束")
    review = ZBBReview(
        period=str(body.year), status="会签中", decision_unit_count=len(body.lines),
        total_budget_constraint=float(body.constraint),
    )
    db.add(review)
    await db.flush()
    allocations = []
    from uuid import uuid4
    for line in body.lines:
        subject = await db.get(BudgetSubjectL3, line.l3_code)
        if subject is None:
            raise HTTPException(422, f"找不到明细科目 {line.l3_code}")
        unit = ZBBDecisionUnit(review_id=review.id, name=line.name[:200], owner=actor.user_id)
        db.add(unit)
        await db.flush()
        package = ZBBPackage(
            unit_id=unit.id, level=line.level, amount=float(line.amount),
            justification=line.justification, strategic_alignment=0,
        )
        budget = BudgetItem(
            budget_id=f"Z-{uuid4().hex[:18]}", budget_name=line.name[:200],
            budget_category=line.category, l1_code=subject.l1_code, l3_code=subject.l3_code,
            quadrant="稳定", annual_amount=line.amount, status="编制中",
            center_id=initiative.owner_center, strategy_initiative_id=initiative.initiative_id,
            strategic_intent_l1=initiative.strategic_intent_l1, strategic_intent_l2=initiative.strategic_intent_l2,
        )
        db.add_all((package, budget))
        await db.flush()
        allocations.append(ZbbAllocation(package_id=package.id, budget_id=budget.budget_id))
    source = await _zbb_snapshot(db, initiative, review, allocations)
    key = f"zbb-initiative:{initiative.initiative_id}:{body.year}"
    return await _create(db, actor, "zbb", body, key, initiative.owner_center, source)


@router.get("/options/{kind}")
async def workflow_options(kind: Kind, db: Db, actor: Actor):
    require_roles(actor, *CENT_ROLES, *GROUP_ROLES)
    if kind == "zbb":
        stmt = select(StrategicInitiative).where(StrategicInitiative.status == "规划中")
        if actor.role not in GROUP_ROLES:
            stmt = stmt.where(StrategicInitiative.owner_center == actor.center_id)
        rows = await db.scalars(stmt.order_by(StrategicInitiative.initiative_id).limit(100))
        return [{"id": row.initiative_id, "label": row.initiative_name} for row in rows]
    if kind == "reserve":
        rows = await db.scalars(select(BudgetReserve).order_by(BudgetReserve.id).limit(100))
        return [{"id": row.id, "label": row.reserve_name} for row in rows]
    if kind == "b2a":
        stmt = select(BudgetItem).where(BudgetItem.budget_category == "B", BudgetItem.status.in_(("待审批", "编制中")))
        if actor.role not in GROUP_ROLES:
            stmt = stmt.where(BudgetItem.center_id == actor.center_id)
        rows = await db.scalars(stmt.order_by(BudgetItem.budget_id).limit(100))
        return [{"id": row.budget_id, "label": row.budget_name} for row in rows]
    return []


async def guard_workflow_budget(db: AsyncSession, budget_id: str):
    """Use the budget lock to serialize legacy operations with workflow submission."""
    item = await db.get(BudgetItem, budget_id, with_for_update=True)
    if item is None:
        return
    relation = await db.get(WorkflowBudget, budget_id, with_for_update=True)
    if relation is not None:
        state = await db.scalar(select(FinancialWorkflow.state).where(FinancialWorkflow.id == relation.workflow_id))
        if state != "已入账":
            raise HTTPException(409, "该预算须通过战略会签流程")
