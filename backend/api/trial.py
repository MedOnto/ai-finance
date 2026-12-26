from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, WebSocketException
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from api.alert import REVIEW_TIMEZONE
from api.deps import get_current_user
from api.trial_expense import router as trial_expense_router
from models.alert import AlertClosure, AlertRecord, BudgetAlertReview
from models.budget import BudgetItem
from models.config import settings
from models.database import get_db
from models.schemas import APIResponse
from models.user import User, UserRole

router = APIRouter()

TRIAL_ROUTES = {
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/refresh"),
    ("GET", "/api/auth/me"),
    ("GET", "/api/health"),
    ("GET", "/api/health/ping"),
    ("GET", "/api/budget/items"),
    ("GET", "/api/alerts/{alert_id}"),
    ("POST", "/api/alerts/{alert_id}/respond"),
    ("POST", "/api/alerts/{alert_id}/confirm-closure"),
    ("POST", "/api/alerts/{alert_id}/budget-review"),
}


TRIAL_FEATURE_ROUTES = {
    "ai_read": {
        ("POST", "/api/stream/chat"), ("GET", "/api/chat/sessions"), ("GET", "/api/chat/sessions/{session_id}"),
        ("GET", "/api/decisions/explain/expense/{expense_id}"),
    },
    "analysis_read": {("GET", "/api/analysis/dashboard"), ("GET", "/api/analysis/execution-rates")},
}


async def enforce_trial_routes(connection: HTTPConnection) -> None:
    if not settings.is_trial_mode:
        return
    if connection.scope["type"] == "websocket":
        raise WebSocketException(code=1008)
    route = connection.scope.get("route")
    candidate = (connection.scope["method"], getattr(route, "path", None))
    enabled = any(candidate in TRIAL_FEATURE_ROUTES[feature] for feature in settings.trial_features)
    if candidate not in TRIAL_ROUTES and not enabled:
        raise HTTPException(status_code=403, detail="此功能未在本轮试用开放")


@router.get("/trial-mode")
async def trial_mode():
    return {"trial": settings.is_trial_mode, "features": sorted(settings.trial_features)}


@router.get("/trial/alerts", response_model=APIResponse)
async def trial_alerts(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not settings.is_trial_mode:
        raise HTTPException(status_code=404, detail="试用工作台未开放")
    return APIResponse(success=True, data=await budget_alert_tasks(db, user))


async def budget_alert_tasks(db: AsyncSession, user: User) -> list[dict]:
    pending_bp = (
        select(AlertClosure.closure_id)
        .where(AlertClosure.alert_id == AlertRecord.alert_id, AlertClosure.closure_status == "待BP确认")
        .exists()
    )
    stmt = (
        select(AlertRecord, BudgetItem.budget_name, BudgetAlertReview, pending_bp.label("pending_bp"))
        .join(BudgetItem, AlertRecord.budget_id == BudgetItem.budget_id)
        .outerjoin(BudgetAlertReview, AlertRecord.alert_id == BudgetAlertReview.alert_id)
        .where(
            BudgetItem.center_id == user.center_id,
            or_(
                AlertRecord.alert_type == "实时核销预警",
                and_(AlertRecord.alert_type == "L1专项", AlertRecord.l1_code == "B8"),
            ),
            AlertRecord.threshold_value > 0,
            AlertRecord.trigger_value > AlertRecord.threshold_value,
        )
    )
    now = datetime.now(REVIEW_TIMEZONE)
    items = []
    for alert, budget_name, review, awaiting_bp in (await db.execute(stmt)).all():
        if review and review.reviewed_at:
            stage = "reviewed"
        elif review:
            stage = "review" if review.due_date <= now.date() else "scheduled"
        elif alert.alert_status == "已闭环":
            stage = "closed"
        elif awaiting_bp:
            stage = "confirm"
        else:
            stage = "respond"
        mine = (stage == "respond" and user.role == UserRole.DEPT_HEAD) or (
            stage in ("confirm", "review") and user.role == UserRole.FINANCE_BP
        )
        items.append({
            "alert_id": alert.alert_id,
            "budget_id": alert.budget_id,
            "budget_name": budget_name,
            "stage": stage,
            "mine": mine,
            "trigger_value": alert.trigger_value,
            "threshold_value": alert.threshold_value,
            "deadline": review.due_date if review else alert.response_deadline,
            "overdue": (
                review.due_date < now.date() if stage == "review" else
                stage in ("respond", "confirm") and bool(
                    alert.response_deadline and alert.response_deadline < now.replace(tzinfo=None)
                )
            ),
        })
    items.sort(key=lambda item: (
        item["deadline"] is None,
        item["deadline"].isoformat() if item["deadline"] else "",
        item["alert_id"],
    ))
    return items


router.include_router(trial_expense_router)
