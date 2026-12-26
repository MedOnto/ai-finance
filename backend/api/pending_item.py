from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user, require_roles
from models.user import User
from models.database import get_db
from models.schemas import APIResponse, APIPageResponse
from models.pending_item import DueReminder, PendingItem
from services.due_reminder import source_path

router = APIRouter()


def _pending_data(item: PendingItem, reminded: bool) -> dict:
    data = {column: getattr(item, column) for column in item.__table__.columns.keys()}
    if item.due_date is not None:
        data["due_date"] = item.due_date.isoformat()
    data["source_path"] = source_path(item)
    data["reminder_sent"] = reminded
    return data


async def _reminded_ids(db: AsyncSession, item_ids: list[str]) -> set[str]:
    if not item_ids:
        return set()
    rows = await db.scalars(select(DueReminder.pending_id).where(DueReminder.pending_id.in_(item_ids)))
    return set(rows.all())


@router.get("/pending-items", response_model=APIPageResponse)
async def list_pending_items(
    source_year: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        conditions = [] if user.role in {"admin", "cfo"} else [PendingItem.assigned_to == user.user_id]
        if source_year:
            conditions.append(PendingItem.source_year == source_year)
        if status:
            conditions.append(PendingItem.status == status)
        if priority:
            conditions.append(PendingItem.priority == priority)

        stmt = select(PendingItem).where(and_(*conditions)) if conditions else select(PendingItem)
        result = await db.execute(stmt)
        items = result.scalars().all()

        total = len(items)
        start = (page - 1) * page_size
        end = start + page_size
        page_items = items[start:end]

        reminded = await _reminded_ids(db, [item.id for item in page_items])
        data = [_pending_data(item, item.id in reminded) for item in page_items]
        return APIPageResponse(success=True, total=total, page=page, page_size=page_size, data=data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/pending-items/{item_id}", response_model=APIResponse)
async def get_pending_item(
    item_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        item = await db.get(PendingItem, item_id)
        if item is None or (user.role not in {"admin", "cfo"} and item.assigned_to != user.user_id):
            raise HTTPException(status_code=404, detail=f"PendingItem {item_id} not found")
        reminded = bool(await db.scalar(select(DueReminder.id).where(DueReminder.pending_id == item.id).limit(1)))
        return APIResponse(success=True, data=_pending_data(item, reminded))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/pending-items", response_model=APIResponse)
async def create_pending_item(
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_roles(user, "admin", "cfo")
    try:
        if body.get("source_type") == "次年建议采纳":
            raise HTTPException(409, "次年采纳待办由会签流程创建")
        item_id = body.get("id")
        if not item_id:
            raise HTTPException(status_code=400, detail="id is required")

        existing = await db.get(PendingItem, item_id)
        if existing:
            raise HTTPException(status_code=409, detail=f"PendingItem {item_id} already exists")

        item = PendingItem(**body)
        db.add(item)
        await db.flush()

        data = {c: getattr(item, c) for c in item.__table__.columns.keys()}
        return APIResponse(success=True, message="Pending item created", data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.put("/pending-items/{item_id}", response_model=APIResponse)
async def update_pending_item(
    item_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_roles(user, "admin", "cfo")
    try:
        item = await db.get(PendingItem, item_id, with_for_update=True)
        if item is None or (user.role not in {"admin", "cfo"} and item.assigned_to != user.user_id):
            raise HTTPException(status_code=404, detail=f"PendingItem {item_id} not found")
        if item.source_type == "次年建议采纳":
            raise HTTPException(409, "请在次年建议的原事项中完成待办")

        for key, value in body.items():
            if hasattr(item, key) and key not in ("id", "source_type"):
                setattr(item, key, value)

        await db.flush()

        data = {c: getattr(item, c) for c in item.__table__.columns.keys()}
        return APIResponse(success=True, message="Pending item updated", data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/pending-items/{item_id}/resolve", response_model=APIResponse)
async def resolve_pending_item(
    item_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        item = await db.get(PendingItem, item_id, with_for_update=True)
        if item is None or (user.role not in {"admin", "cfo"} and item.assigned_to != user.user_id):
            raise HTTPException(status_code=404, detail=f"PendingItem {item_id} not found")
        if item.source_type == "次年建议采纳":
            raise HTTPException(409, "请在次年建议的原事项中完成待办")

        from datetime import datetime
        item.status = "已解决"
        item.resolution = body.get("resolution", "")
        item.resolved_at = datetime.now()

        await db.flush()

        data = {c: getattr(item, c) for c in item.__table__.columns.keys()}
        return APIResponse(success=True, message="Pending item resolved", data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/inbox", response_model=APIResponse)
async def get_inbox(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    from datetime import datetime
    from urllib.parse import urlencode

    from api.financial_workflow import _allowed as workflow_actions, _visible as visible_workflows
    from api.trial import budget_alert_tasks
    from models.approval import ApprovalRecord
    from models.expense import ExpenseReport

    tasks = []

    def add(task_id, kind, title, path, deadline=None):
        tasks.append({"id": task_id, "kind": kind, "title": title, "path": path,
                      "deadline": deadline.isoformat() if isinstance(deadline, datetime) else deadline})

    approvals = (await db.scalars(select(ApprovalRecord).where(
        ApprovalRecord.approver_id == user.user_id, ApprovalRecord.approval_action == "待审批",
    ).order_by(ApprovalRecord.deadline, ApprovalRecord.approval_id))).all()
    for approval in approvals:
        query = urlencode({"approval_id": approval.approval_id, "expense_id": approval.expense_id})
        add(approval.approval_id, "approval", f"审批报销 {approval.expense_id}", f"/approval?{query}", approval.deadline)

    drafts = (await db.scalars(select(ExpenseReport).where(
        ExpenseReport.applicant_id == user.user_id, ExpenseReport.status == "草稿",
    ))).all()
    for draft in drafts:
        query = urlencode({"expense_id": draft.expense_id})
        add(draft.expense_id, "expense", f"继续填写报销 {draft.expense_id}", f"/expense?{query}")

    pending = (await db.scalars(select(PendingItem).where(
        PendingItem.assigned_to == user.user_id, PendingItem.status != "已解决",
    ))).all()
    for item in pending:
        add(item.id, "pending", item.title, source_path(item), item.due_date)

    if user.center_id:
        stages = {"respond": "提交整改", "confirm": "确认整改", "review": "到期复核"}
        for alert in await budget_alert_tasks(db, user):
            if alert["mine"]:
                query = urlencode({"alert_id": alert["alert_id"]})
                add(alert["alert_id"], "alert", f"{stages[alert['stage']]} · {alert['budget_name']}",
                    f"/alert?{query}", alert["deadline"])

    rows = (await db.scalars(visible_workflows(user))).all()
    stage_labels = {"review": "财务会签", "sign": "签发", "publish": "发布", "post": "入账"}
    for row in rows:
        action = next((action for action in workflow_actions(user, row) if action in stage_labels), None)
        if action:
            query = urlencode({"kind": row.kind, "open": row.id})
            kind = "report" if row.kind == "consolidation" else "workflow"
            add(row.id, kind, f"{stage_labels[action]} · {row.subject_key or row.id}", f"/financial-workflows?{query}")

    for task in tasks:
        if task["deadline"] and not isinstance(task["deadline"], str):
            task["deadline"] = task["deadline"].isoformat()
    tasks.sort(key=lambda task: (task["deadline"] is None, task["deadline"] or "", str(task["id"])))
    counts = {
        "pending_expenses": sum(task["kind"] == "expense" for task in tasks),
        "pending_approvals": sum(task["kind"] == "approval" for task in tasks),
        "active_alerts": sum(task["kind"] == "alert" for task in tasks),
    }
    return APIResponse(success=True, data={"items": tasks, "badges": counts, "total": len(tasks)})
