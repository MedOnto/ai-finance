from typing import Optional
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import get_db
from models.schemas import APIResponse, APIPageResponse
from api.deps import get_current_user, require_roles
from models.contract import Contract, ContractPayment
from models.organization import Department
from models.user import User, UserRole

router = APIRouter()

_GLOBAL_CONTRACT_ROLES = (UserRole.ADMIN, UserRole.CFO)
_CONTRACT_FIELDS = {
    "contract_code", "contract_name", "contract_type", "vendor_name", "amount", "currency",
    "sign_date", "start_date", "end_date", "department_id", "responsible_person", "budget_id",
    "l1_code", "status", "payment_terms", "attachments", "description",
}


def _contract_scope(user: User) -> list:
    if user.role in _GLOBAL_CONTRACT_ROLES:
        return []
    if not user.center_id:
        raise HTTPException(status_code=403, detail="账号未分配中心")
    departments = select(Department.dept_id).where(Department.center_id == user.center_id)
    return [Contract.department_id.in_(departments)]


async def _get_contract_for_user(contract_id: str, db: AsyncSession, user: User, *, lock: bool = False):
    stmt = select(Contract).where(Contract.id == contract_id, *_contract_scope(user))
    if lock:
        stmt = stmt.with_for_update()
    contract = (await db.scalars(stmt)).first()
    if contract is None:
        raise HTTPException(status_code=404, detail="合同不存在")
    return contract


def _contract_amount(value) -> Decimal:
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 <= amount < Decimal("10000000000000"):
            raise ValueError("金额无效")
        if amount != amount.quantize(Decimal("0.01")):
            raise ValueError("金额最多两位小数")
        return amount
    except InvalidOperation as exc:
        raise ValueError("金额无效") from exc


def _contract_fields(body: dict) -> dict:
    data = {key: value for key, value in body.items() if key in _CONTRACT_FIELDS}
    for key in {"sign_date", "start_date", "end_date"} & data.keys():
        data[key] = datetime.fromisoformat(data[key]) if data[key] else None
    if "amount" in data:
        data["amount"] = float(_contract_amount(data["amount"]))
    return data


async def _assert_contract_department(db: AsyncSession, user: User, department_id: str) -> None:
    if user.role in _GLOBAL_CONTRACT_ROLES:
        return
    department = await db.get(Department, department_id) if department_id else None
    if not department or not user.center_id or department.center_id != user.center_id:
        raise HTTPException(status_code=403, detail="仅可维护本中心合同")


def _payment_data(payment: ContractPayment) -> dict:
    return {col.name: getattr(payment, col.name) for col in payment.__table__.columns}


def _detail_sum(payments) -> Decimal:
    return sum((Decimal(str(payment.amount)) for payment in payments), Decimal("0"))


def _sync_paid_amount(contract: Contract, payments) -> Decimal:
    """Paid balance is the opening amount plus the payment lines, never an extra increment."""
    detail = _detail_sum(payments)
    if contract.opening_paid_amount is None:
        contract.opening_paid_amount = Decimal(str(contract.paid_amount or 0)) - detail
    opening = Decimal(str(contract.opening_paid_amount))
    contract.paid_amount = float(opening + detail)
    return opening


@router.get("/contracts", response_model=APIPageResponse)
async def list_contracts(
    status: Optional[str] = Query(None),
    department_id: Optional[str] = Query(None),
    vendor_name: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        conditions = _contract_scope(current_user)
        if status:
            conditions.append(Contract.status == status)
        if department_id:
            conditions.append(Contract.department_id == department_id)
        if vendor_name:
            conditions.append(Contract.vendor_name.like(f"%{vendor_name}%"))

        stmt = select(Contract).where(and_(*conditions)) if conditions else select(Contract)
        result = await db.execute(stmt)
        items = result.scalars().all()

        total = len(items)
        start = (page - 1) * page_size
        end = start + page_size
        page_items = items[start:end]

        data = [{c: getattr(r, c) for c in r.__table__.columns.keys()} for r in page_items]

        return APIPageResponse(
            success=True,
            total=total,
            page=page,
            page_size=page_size,
            data=data,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/contracts/expiring", response_model=APIResponse)
async def get_expiring_contracts(
    days: int = Query(30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        now = datetime.now()
        threshold = now + timedelta(days=days)
        stmt = select(Contract).where(
            *_contract_scope(current_user),
            and_(
                Contract.end_date != None,
                Contract.end_date >= now,
                Contract.end_date <= threshold,
            )
        )
        result = await db.execute(stmt)
        items = result.scalars().all()
        data = [{c: getattr(r, c) for c in r.__table__.columns.keys()} for r in items]
        return APIResponse(success=True, data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/contracts/{contract_id}", response_model=APIResponse)
async def get_contract(
    contract_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        contract = await _get_contract_for_user(contract_id, db, current_user)

        data = {c: getattr(contract, c) for c in contract.__table__.columns.keys()}
        return APIResponse(success=True, data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/contracts", response_model=APIResponse)
async def create_contract(
    contract_data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_roles(current_user, *_GLOBAL_CONTRACT_ROLES, UserRole.FINANCE_BP)
    try:
        fields = _contract_fields(contract_data)
        if not all(isinstance(fields.get(key), str) and fields[key].strip()
                   for key in ("contract_code", "contract_name", "contract_type")):
            raise ValueError("合同编号、名称和类别必填")
        await _assert_contract_department(db, current_user, fields.get("department_id"))
        contract = Contract(id=uuid4().hex, **fields)
        db.add(contract)
        await db.flush()
        data = {c: getattr(contract, c) for c in contract.__table__.columns.keys()}
        return APIResponse(success=True, message="Contract created", data=data)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/contracts/{contract_id}", response_model=APIResponse)
async def update_contract(
    contract_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_roles(current_user, *_GLOBAL_CONTRACT_ROLES, UserRole.FINANCE_BP)
    try:
        contract = await _get_contract_for_user(contract_id, db, current_user, lock=True)
        fields = _contract_fields(body)
        if "department_id" in fields:
            await _assert_contract_department(db, current_user, fields["department_id"])
        if Decimal(str(fields.get("amount", contract.amount or 0))) < Decimal(str(contract.paid_amount or 0)):
            raise ValueError("合同金额不得低于已付金额")

        for key, value in fields.items():
            setattr(contract, key, value)
        await db.flush()

        data = {c: getattr(contract, c) for c in contract.__table__.columns.keys()}
        return APIResponse(success=True, message="Contract updated", data=data)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/contracts/{contract_id}/payment", response_model=APIResponse)
async def get_contract_payments(
    contract_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        contract = await _get_contract_for_user(contract_id, db, current_user)
        payments = (await db.scalars(select(ContractPayment).where(
            ContractPayment.contract_id == contract_id,
        ).order_by(ContractPayment.payment_date.desc(), ContractPayment.recorded_at.desc()))).all()
        if contract.opening_paid_amount is None:
            historical_paid = Decimal(str(contract.paid_amount or 0)) - _detail_sum(payments)
        else:
            historical_paid = Decimal(str(contract.opening_paid_amount))
        return APIResponse(
            success=True,
            data={
                "contract_id": contract_id,
                "payments": [_payment_data(payment) for payment in payments],
                "historical_paid_without_details": historical_paid,
                "paid_amount": contract.paid_amount or 0,
                "amount": contract.amount or 0,
                "currency": contract.currency or "CNY",
            },
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/contracts/{contract_id}/payment", response_model=APIResponse)
async def record_payment(
    contract_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    require_roles(current_user, *_GLOBAL_CONTRACT_ROLES, UserRole.FINANCE_BP)
    try:
        payment_id = str(UUID(body.get("payment_id", "")))
        payment_amount = _contract_amount(body.get("amount"))
        payment_date = date.fromisoformat(body.get("payment_date", ""))
        description = body.get("description") or ""
        if payment_amount <= 0 or not isinstance(description, str):
            raise ValueError("付款金额必须大于零，并填写有效说明")
        contract = await _get_contract_for_user(contract_id, db, current_user, lock=True)
        existing = await db.get(ContractPayment, (contract_id, payment_id), with_for_update=True)
        if existing:
            if (existing.amount, existing.payment_date, existing.description) != (payment_amount, payment_date, description):
                raise HTTPException(status_code=409, detail="付款登记编号已经用于另一笔付款")
            return APIResponse(success=True, data=_payment_data(existing))
        recorded = (await db.scalars(select(ContractPayment).where(
            ContractPayment.contract_id == contract_id,
        ))).all()
        if contract.opening_paid_amount is None:
            contract.opening_paid_amount = Decimal(str(contract.paid_amount or 0)) - _detail_sum(recorded)
        opening = Decimal(str(contract.opening_paid_amount))
        if opening + _detail_sum(recorded) + payment_amount > Decimal(str(contract.amount or 0)):
            raise HTTPException(status_code=409, detail="付款累计金额超过合同金额")
        payment = ContractPayment(
            contract_id=contract_id, payment_id=payment_id, amount=payment_amount,
            payment_date=payment_date, description=description, recorded_by=current_user.user_id,
        )
        db.add(payment)
        await db.flush()
        _sync_paid_amount(contract, [*recorded, payment])
        contract.updated_at = datetime.now()
        await db.flush()

        return APIResponse(success=True, message="Payment recorded", data=_payment_data(payment))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=400, detail="付款编号、日期或金额无效") from exc
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
