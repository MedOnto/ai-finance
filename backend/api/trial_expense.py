"""Scoped second-batch expense workflow."""
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Text, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user
from engines.approval_engine import ApprovalEngine
from engines.expense_reimbursement import ExpenseReimbursementEngine
from models.approval import ApprovalRecord
from models.budget import BudgetItem, BudgetSubjectL3
from models.budget_occupation import BudgetOccupation
from models.config import settings
from models.database import get_db
from models.decision import DecisionRecordRow
from models.expense import BudgetWriteOff, ExpenseCorrection, ExpenseReport, InvoiceRecord, SharedFinanceFlow
from models.user import User
from ontology.decision_recorder import emit_decision

router = APIRouter(prefix="/trial/expenses")
expenses = ExpenseReimbursementEngine()
approvals = ApprovalEngine()
STEPS = (
    ("组织管理线", "财务BP", "finance_bp"),
    ("组织管理线", "中心总经理", "center_manager"),
    ("法人架构线", "法人财务负责人", "finance_bp"),
)
ACTIVE = ("待审批", "组织线审批中", "法人线审批中")


class Submission(BaseModel):
    request_id: UUID
    budget_id: str = Field(min_length=1, max_length=20)
    amount: Decimal = Field(gt=0, le=500000, decimal_places=2)
    description: str = Field(min_length=1, max_length=500)
    invoice_number: str = Field(min_length=1, max_length=50)


class Decision(BaseModel):
    approval_id: str
    action: str
    comment: str = Field(min_length=1, max_length=500)


class ApprovedDocument(BaseModel):
    document_id: UUID
    kind: Literal["invoice", "payment_voucher", "shared_flow"]
    reference: str = Field(min_length=1, max_length=64)
    amount: Decimal = Field(gt=0, decimal_places=2, max_digits=15)


class VoucherLink(BaseModel):
    document_id: UUID


class ExpenseCorrectionBody(BaseModel):
    delta: Decimal = Field(max_digits=15, decimal_places=2)
    reason: str = Field(min_length=1, max_length=500)
    voucher_ref: str = Field(min_length=1, max_length=64)


HANDLERS = {
    "failure": {"role": "finance_bp", "who": "中心财务BP", "action": "重试核销；失败不会留下半笔占用外的入账"},
    "rejection": {"role": "current_approver", "who": "当前审批人", "action": "驳回并释放预算占用"},
    "withdrawal": {"role": "applicant", "who": "申请人", "action": "审批开始前撤回并释放预算占用"},
    "correction": {"role": "finance_bp", "who": "非申请人的财务BP", "action": "订正已核销金额，保留原核销记录"},
}


async def trial_user(user: User = Depends(get_current_user)) -> User:
    if not settings.is_trial_mode or not settings.TRIAL_EXPENSE_APPROVERS:
        raise HTTPException(404, "报销试用未开放")
    if user.center_id != settings.TRIAL_CENTER_ID:
        raise HTTPException(403, "账号不在试用中心")
    return user


def _visible(user: User):
    return or_(ExpenseReport.applicant_id == user.user_id, select(ApprovalRecord.approval_id).where(
        ApprovalRecord.expense_id == ExpenseReport.expense_id,
        ApprovalRecord.approver_id == user.user_id,
    ).exists())


async def _expense(db, user, expense_id, *, lock=False):
    stmt = select(ExpenseReport).where(
        ExpenseReport.expense_id == expense_id, ExpenseReport.expense_id.startswith("TX-"),
        ExpenseReport.center_id == user.center_id, _visible(user)
    )
    row = (await db.scalars(stmt.with_for_update() if lock else stmt)).first()
    if row is None:
        raise HTTPException(404, "报销单不存在")
    return row


async def _steps(db, expense_id, *, lock=False):
    stmt = select(ApprovalRecord).where(ApprovalRecord.expense_id == expense_id).order_by(ApprovalRecord.approval_step)
    return (await db.scalars(stmt.with_for_update() if lock else stmt)).all()


def _summary(row):
    return {key: getattr(row, key) for key in (
        "expense_id", "budget_id", "amount", "description", "status", "applicant_id"
    )}


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def _same(left, right) -> bool:
    return _money(left) == _money(right)


async def _finance_bp(db, user: User) -> User:
    if user.role != "finance_bp" or user.user_id == "":
        raise HTTPException(403, "仅财务BP可以处理核销失败、凭证和订正")
    return user


@router.get("")
async def list_trial_expenses(db: AsyncSession = Depends(get_db), user: User = Depends(trial_user)):
    pending = (await db.scalars(select(ExpenseReport).where(
        ExpenseReport.expense_id.startswith("TX-"), ExpenseReport.center_id == user.center_id, _visible(user)
    ).order_by(ExpenseReport.created_at.desc()))).all()
    return [_summary(row) for row in pending]


@router.post("/documents")
async def register_approved_document(
    body: ApprovedDocument, db: AsyncSession = Depends(get_db), user: User = Depends(trial_user),
):
    await _finance_bp(db, user)
    reference = body.reference.strip()
    existing = await db.get(SharedFinanceFlow, str(body.document_id))
    payload = (body.kind, reference, user.center_id)
    if existing is not None:
        if (existing.kind, existing.reference, existing.center_id) != payload or not _same(existing.amount, body.amount) or existing.status != "已批准":
            raise HTTPException(409, "凭证编号已用于另一笔已批准资料")
        return {"document_id": existing.document_id, "kind": existing.kind, "reference": existing.reference}
    duplicate = (await db.scalars(select(SharedFinanceFlow.document_id).where(
        SharedFinanceFlow.kind == body.kind, SharedFinanceFlow.reference == reference,
    ).limit(1))).first()
    if duplicate:
        raise HTTPException(409, "该发票、付款凭证或流水已经登记")
    row = SharedFinanceFlow(
        document_id=str(body.document_id), kind=body.kind, reference=reference, amount=body.amount,
        center_id=user.center_id, status="已批准",
    )
    db.add(row)
    await db.flush()
    return {"document_id": row.document_id, "kind": row.kind, "reference": row.reference}


@router.post("")
async def submit_trial_expense(
    body: Submission, db: AsyncSession = Depends(get_db), user: User = Depends(trial_user),
):
    if user.role not in ("employee", "dept_head") or not user.department_id:
        raise HTTPException(403, "仅已分配部门的申请人可提交")
    description = body.description.strip()
    invoice = body.invoice_number.strip()
    if not description or not invoice:
        raise HTTPException(400, "用途和发票号必填")
    ids = [item.strip() for item in settings.TRIAL_EXPENSE_APPROVERS.split(",")]
    if len(ids) != len(STEPS) or len(set(ids + [user.user_id])) != 4:
        raise HTTPException(409, "须配置三名不同审批人且不得自审")
    # Serialize intake against the same designated approver so invoice checks and request retries agree.
    for index, actor_id in enumerate(ids):
        actor = await db.get(User, actor_id, with_for_update=index == 0)
        if not actor or not actor.is_active or actor.center_id != user.center_id or actor.role != STEPS[index][2]:
            raise HTTPException(409, "审批人账号、中心或角色配置无效")

    expense_id = "TX-" + sha256(f"{user.user_id}:{body.request_id}".encode()).hexdigest()[:17]
    existing = await db.get(ExpenseReport, expense_id, with_for_update=True)
    if existing:
        existing_invoice = (await db.scalars(select(InvoiceRecord.invoice_number).where(
            InvoiceRecord.expense_id == expense_id
        ).limit(1).with_for_update())).first()
        if (existing.applicant_id, existing.budget_id, existing.amount, existing.description, existing_invoice) != (
            user.user_id, body.budget_id, body.amount, description, invoice
        ):
            raise HTTPException(409, "提交编号已用于另一份报销单")
        return _summary(existing)

    budget = await db.get(BudgetItem, body.budget_id, with_for_update=True)
    if not budget or budget.center_id != user.center_id or budget.department_id != user.department_id:
        raise HTTPException(404, "未找到本部门预算")
    subject = await db.get(BudgetSubjectL3, budget.l3_code) if budget.l3_code else None
    if not subject or subject.control_tag != "中心弱管控" or budget.status not in ("已授予", "执行中"):
        raise HTTPException(409, "仅支持已授予或执行中的同部门中心弱管控预算")
    duplicate = (await db.scalars(select(InvoiceRecord.invoice_id).where(
        InvoiceRecord.invoice_number == invoice,
    ).limit(1).with_for_update())).first()
    if duplicate:
        raise HTTPException(409, "发票已登记")
    context = {}
    try:
        row = await expenses.submit_expense({
            "expense_id": expense_id, "applicant_id": user.user_id, "submitter": user.user_id,
            "budget_id": budget.budget_id, "amount": body.amount, "description": description,
            "invoices": [{"invoice_number": invoice, "invoice_amount": body.amount}],
        }, db, approval_context=context)
        if context["strategic_alignment_score"] < 40:
            raise HTTPException(409, "此单需要战略审核，超出当前试用流程")
        await expenses.occupy_budget(budget.budget_id, row.expense_id, float(body.amount), db)
        row.status = "组织线审批中"
        for index, ((line, role, _), actor_id) in enumerate(zip(STEPS, ids), 1):
            db.add(ApprovalRecord(
                approval_id="AP-" + uuid4().hex[:16], expense_id=row.expense_id,
                approval_line=line, approval_step=index, approver_id=actor_id, approver_role=role,
                deadline=datetime.now() + timedelta(hours=48),
            ))
        await db.flush()
        return _summary(row)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{expense_id}")
async def trial_expense_detail(expense_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(trial_user)):
    row = await _expense(db, user, expense_id)
    steps = await _steps(db, expense_id)
    current = next((step for step in steps if step.approval_action == "待审批"), None)
    writeoff = (await db.scalars(select(BudgetWriteOff).where(BudgetWriteOff.expense_id == expense_id))).first()
    occupation = (await db.scalars(select(BudgetOccupation).where(BudgetOccupation.expense_id == expense_id))).first()
    invoice = (await db.scalars(select(InvoiceRecord).where(InvoiceRecord.expense_id == expense_id).limit(1))).first()
    voucher = None
    if writeoff and writeoff.voucher_ref:
        voucher = (await db.scalars(select(SharedFinanceFlow).where(
            SharedFinanceFlow.expense_id == expense_id, SharedFinanceFlow.reference == writeoff.voucher_ref,
        ).limit(1))).first()
    corrections = (await db.scalars(select(ExpenseCorrection).where(
        ExpenseCorrection.expense_id == expense_id,
    ).order_by(ExpenseCorrection.created_at))).all()
    decisions = (await db.scalars(select(DecisionRecordRow).where(
        cast(DecisionRecordRow.entity_ids, Text).contains(f'"{expense_id}"', autoescape=True)
    ).order_by(DecisionRecordRow.recorded_at, DecisionRecordRow.decision_id))).all()
    amounts = [row.amount]
    if occupation is not None:
        amounts.append(occupation.occupied_amount)
    if writeoff is not None:
        amounts.append(writeoff.write_off_amount)
    if voucher is not None:
        amounts.append(voucher.amount)
    is_bp = user.role == "finance_bp" and user.user_id != row.applicant_id
    return {
        **_summary(row),
        "approval_id": current.approval_id if current and current.approver_id == user.user_id and row.status in ACTIVE else None,
        "can_cancel": row.applicant_id == user.user_id and row.status in ACTIVE and all(s.approval_action == "待审批" for s in steps),
        "can_retry_writeoff": is_bp and row.status == "核销失败",
        "can_attach_voucher": is_bp and row.status in ("已核销", "已订正"),
        "can_correct": is_bp and row.status in ("已核销", "已订正"),
        "steps": [{
            "id": s.approval_id, "role": s.approver_role, "actor": s.approver_id,
            "action": s.approval_action, "comment": s.approval_comment, "at": s.approved_at,
        } for s in steps],
        "occupation": occupation.status if occupation else None,
        "writeoff": {"id": writeoff.write_off_id, "amount": writeoff.write_off_amount, "at": writeoff.write_off_date,
                     "voucher_ref": writeoff.voucher_ref, "voucher_kind": writeoff.voucher_kind} if writeoff else None,
        "reconciliation": {
            "application": {"budget_id": row.budget_id, "amount": str(row.amount), "invoice": invoice.invoice_number if invoice else None},
            "occupation": {"status": occupation.status, "amount": str(_money(occupation.occupied_amount))} if occupation else None,
            "approvals": [{"actor": step.approver_id, "action": step.approval_action} for step in steps],
            "writeoff": {"id": writeoff.write_off_id, "amount": str(writeoff.write_off_amount)} if writeoff else None,
            "voucher": {"kind": voucher.kind, "reference": voucher.reference, "amount": str(voucher.amount)} if voucher else None,
            "corrections": [{"id": item.correction_id, "delta": str(item.delta), "amount": str(item.corrected_amount),
                             "actor": item.actor_id, "reason": item.reason} for item in corrections],
            "balanced": voucher is not None and all(_same(amount, amounts[0]) for amount in amounts),
            "handlers": HANDLERS,
        },
        "decisions": [{"id": d.decision_id, "category": d.category, "outcome": d.outcome, "reason": d.reasoning} for d in decisions],
    }


@router.post("/{expense_id}/retry-writeoff")
async def retry_trial_writeoff(expense_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(trial_user)):
    await _finance_bp(db, user)
    row = await _expense(db, user, expense_id, lock=True)
    if user.user_id == row.applicant_id:
        raise HTTPException(403, "申请人不能重试自己的核销")
    if row.status != "核销失败":
        raise HTTPException(409, "只有核销失败的报销可以重试")
    try:
        await expenses.write_off_budget(expense_id, db)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _summary(row)


@router.post("/{expense_id}/voucher")
async def attach_trial_voucher(
    expense_id: str, body: VoucherLink, db: AsyncSession = Depends(get_db), user: User = Depends(trial_user),
):
    await _finance_bp(db, user)
    row = await _expense(db, user, expense_id, lock=True)
    if user.user_id == row.applicant_id or row.status not in ("已核销", "已订正"):
        raise HTTPException(409, "只有已核销报销可以由其他财务BP接通凭证")
    document = await db.get(SharedFinanceFlow, str(body.document_id), with_for_update=True)
    invoice = (await db.scalars(select(InvoiceRecord.invoice_number).where(InvoiceRecord.expense_id == expense_id).limit(1))).first()
    writeoff = (await db.scalars(select(BudgetWriteOff).where(
        BudgetWriteOff.expense_id == expense_id,
    ).limit(1).with_for_update())).first()
    if document is None or document.status != "已批准" or document.center_id != user.center_id:
        raise HTTPException(404, "找不到本中心已批准的发票、付款凭证或流水")
    if document.expense_id not in (None, expense_id):
        raise HTTPException(409, "该凭证已经接通另一笔报销")
    if not _same(document.amount, row.amount) or (document.kind == "invoice" and document.reference != invoice):
        raise HTTPException(409, "凭证金额或发票号与报销申请不一致")
    if writeoff is None:
        raise HTTPException(409, "尚未核销，不能接通凭证")
    document.expense_id = expense_id
    writeoff.voucher_kind = document.kind
    writeoff.voucher_ref = document.reference
    await db.flush()
    return _summary(row)


@router.post("/{expense_id}/correct")
async def correct_trial_expense(
    expense_id: str, body: ExpenseCorrectionBody, db: AsyncSession = Depends(get_db), user: User = Depends(trial_user),
):
    await _finance_bp(db, user)
    row = await _expense(db, user, expense_id, lock=True)
    if user.user_id == row.applicant_id or row.status not in ("已核销", "已订正"):
        raise HTTPException(403, "仅非申请人的财务BP可以订正已核销报销")
    delta = _money(body.delta)
    if delta == 0:
        raise HTTPException(422, "订正差额不能为零")
    budget = await db.get(BudgetItem, row.budget_id, with_for_update=True)
    writeoff = (await db.scalars(select(BudgetWriteOff).where(
        BudgetWriteOff.expense_id == expense_id,
    ).limit(1).with_for_update())).first()
    if budget is None or writeoff is None:
        raise HTTPException(409, "缺少原预算或原核销，不能订正")
    corrected = _money(writeoff.write_off_amount) + sum((
        _money(item.delta) for item in (await db.scalars(select(ExpenseCorrection).where(
            ExpenseCorrection.expense_id == expense_id,
        ))).all()
    ), Decimal("0")) + delta
    used = _money(budget.used_amount) + delta
    available = _money(budget.available_amount) - delta
    if corrected <= 0 or used < 0 or available < 0:
        raise HTTPException(422, "订正后金额不能为负")
    budget.used_amount = used
    budget.available_amount = available
    row.status = "已订正"
    correction = ExpenseCorrection(
        correction_id="EC-" + uuid4().hex[:16], expense_id=expense_id, write_off_id=writeoff.write_off_id,
        delta=delta, corrected_amount=corrected, reason=body.reason.strip(), actor_id=user.user_id,
        voucher_ref=body.voucher_ref.strip(),
    )
    db.add(correction)
    await emit_decision(
        category="expense_correction", scenario=f"订正报销 {expense_id}", outcome="adjusted",
        reasoning=body.reason.strip(), decision_maker=user.user_id, actor_type="person",
        entity_ids=[expense_id, writeoff.write_off_id, correction.correction_id], db=db,
    )
    await db.flush()
    return {**_summary(row), "correction_id": correction.correction_id, "corrected_amount": str(corrected)}


@router.post("/{expense_id}/decision")
async def decide_trial_expense(
    expense_id: str, body: Decision, db: AsyncSession = Depends(get_db), user: User = Depends(trial_user),
):
    row = await _expense(db, user, expense_id, lock=True)
    steps = await _steps(db, expense_id, lock=True)
    target = next((s for s in steps if s.approval_id == body.approval_id), None)
    if not target or target.approver_id != user.user_id or row.applicant_id == user.user_id:
        raise HTTPException(403, "仅登记的审批人可以操作")
    if body.action not in ("通过", "驳回") or not body.comment.strip():
        raise HTTPException(400, "审批动作或意见无效")
    if target.approval_action == body.action:
        return _summary(row)
    current = next((s for s in steps if s.approval_action == "待审批"), None)
    if row.status not in ACTIVE or current != target:
        raise HTTPException(409, "当前审批阶段不可操作")
    try:
        await approvals.approve_step(target.approval_id, body.action, body.comment.strip(), db)
        if body.action == "驳回":
            await db.get(BudgetItem, row.budget_id, with_for_update=True)
            await expenses.release_occupation(expense_id, db)
        return _summary(row)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/{expense_id}/cancel")
async def cancel_trial_expense(expense_id: str, db: AsyncSession = Depends(get_db), user: User = Depends(trial_user)):
    row = await _expense(db, user, expense_id, lock=True)
    if row.applicant_id != user.user_id:
        raise HTTPException(403, "仅申请人可以撤回")
    if row.status == "已取消":
        return _summary(row)
    if row.status not in ACTIVE or any(s.approval_action != "待审批" for s in await _steps(db, expense_id, lock=True)):
        raise HTTPException(409, "审批已开始，无法撤回")
    await db.get(BudgetItem, row.budget_id, with_for_update=True)
    await expenses.release_occupation(expense_id, db)
    row.status = "已取消"
    await emit_decision(
        category="expense_cancel", scenario=f"撤回报销 {expense_id}", outcome="reversed",
        reasoning="申请人在审批前撤回，预算占用已释放", decision_maker=user.user_id,
        actor_type="person", entity_ids=[expense_id, row.budget_id], db=db,
    )
    await db.flush()
    return _summary(row)
