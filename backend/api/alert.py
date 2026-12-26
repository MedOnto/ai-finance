from datetime import date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from loguru import logger
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import get_db
from models.config import settings
from models.schemas import APIResponse, APIPageResponse
from models.alert import AlertRecord, AlertClosure, BudgetAlertReview, TrialBudgetReviewEntry
from engines.alert_monitor import AlertMonitorEngine
from api.deps import get_current_user, get_center_filter_for_user, require_group_finance
from models.user import User, UserRole
from models.budget import BudgetItem
from engines.alert_ai import AlertAIEngine
from services.trial_budget import latest_actual

router = APIRouter()

alert_engine = AlertMonitorEngine()
alert_ai_engine = AlertAIEngine()

REVIEW_TIMEZONE = ZoneInfo("Asia/Shanghai")


async def _alert_for_user(alert_id: str, db: AsyncSession, user: User, *, lock: bool = False):
    alert = await db.get(AlertRecord, alert_id, with_for_update=lock)
    if alert is None:
        raise HTTPException(status_code=404, detail="预警不存在")
    budget = await db.get(BudgetItem, alert.budget_id) if alert.budget_id else None
    if settings.is_trial_mode and (
        budget is None or budget.center_id != settings.TRIAL_CENTER_ID or not _supports_budget_review(alert)
    ):
        raise HTTPException(status_code=404, detail="预警不存在")
    if user.role not in (UserRole.ADMIN, UserRole.CFO):
        if not budget or not user.center_id or user.center_id != budget.center_id:
            raise HTTPException(status_code=404, detail="预警不存在")
    return alert, budget


def _supports_budget_review(alert: AlertRecord) -> bool:
    # These rules use actual cumulative write-offs against the annual budget.
    is_actual = alert.alert_type == "实时核销预警" or (
        alert.alert_type == "L1专项" and alert.l1_code == "B8"
    )
    return bool(
        is_actual and alert.budget_id and alert.threshold_value
        and alert.threshold_value > 0 and alert.trigger_value is not None
        and alert.trigger_value > alert.threshold_value
    )


def _review_data(review: BudgetAlertReview) -> dict:
    return {column.name: getattr(review, column.name) for column in review.__table__.columns}


# v11.0: 预警类型 → 本体规则 ID 映射
# 让前端能展示"依据 SR-xxx"标签
ALERT_TYPE_RULE_MAP = {
    "月度执行进度": ["SR-001", "SR-002", "SR-003"],
    "季度滚动预测": ["SR-004", "SR-005", "SR-006"],
    "B类膨胀预警": ["SR-007"],
    "实时核销预警": ["SR-101"],
    "实时冻结预警": ["SR-102"],
    "实时释放预警": ["SR-103"],
    "实时授予预警": ["SR-104"],
    "实时事件预警": ["SR-105"],
    "预测超支": ["SR-201"],
    "资源闲置": ["SR-202"],
    "战略维度": ["SR-301"],
    "里程碑": ["SR-501"],
    "L1专项": ["SR-601"],
}


def _attach_rule_ids(rows: list[dict]) -> list[dict]:
    """v11.0: 给 alert 响应附加 rule_ids 字段"""
    for row in rows:
        atype = row.get("alert_type")
        if atype and atype in ALERT_TYPE_RULE_MAP:
            row["rule_ids"] = ALERT_TYPE_RULE_MAP[atype]
        else:
            row["rule_ids"] = []
    return rows


def _alerts_scoped(user: User):
    """Alert select scoped by user center (same join as list_alerts)."""
    user_center_filter = get_center_filter_for_user(user)
    if user_center_filter:
        return (
            select(AlertRecord)
            .join(BudgetItem, AlertRecord.budget_id == BudgetItem.budget_id, isouter=True)
            .where(BudgetItem.center_id == user_center_filter)
        )
    return select(AlertRecord)


@router.get("/alerts/stats", response_model=APIResponse)
async def get_alert_stats(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        result = await db.execute(_alerts_scoped(current_user))
        alerts = result.scalars().all()

        by_level = {"蓝色": 0, "黄色": 0, "橙色": 0, "红色": 0}
        by_status = {"开放": 0, "响应中": 0, "待闭环确认": 0, "已闭环": 0, "已升级": 0}
        by_l1: dict[str, int] = {}

        for a in alerts:
            by_level[a.alert_level] = by_level.get(a.alert_level, 0) + 1
            by_status[a.alert_status] = by_status.get(a.alert_status, 0) + 1
            if a.l1_code:
                by_l1[a.l1_code] = by_l1.get(a.l1_code, 0) + 1

        active_count = sum(
            1 for a in alerts if a.alert_status in ("开放", "响应中", "待闭环确认")
        )

        stats = {
            "total": len(alerts),
            "active_count": active_count,
            "by_level": by_level,
            "by_status": by_status,
            "by_l1": by_l1,
        }

        return APIResponse(success=True, data=stats)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/alerts/dashboard", response_model=APIResponse)
async def get_alert_dashboard(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        result = await db.execute(_alerts_scoped(current_user))
        alerts = result.scalars().all()

        by_level = {"蓝色": 0, "黄色": 0, "橙色": 0, "红色": 0}
        by_status = {"开放": 0, "响应中": 0, "待闭环确认": 0, "已闭环": 0, "已升级": 0}
        by_type = {}

        for a in alerts:
            by_level[a.alert_level] = by_level.get(a.alert_level, 0) + 1
            by_status[a.alert_status] = by_status.get(a.alert_status, 0) + 1
            by_type[a.alert_type] = by_type.get(a.alert_type, 0) + 1

        high_priority_open = sum(
            1 for a in alerts
            if a.alert_level in ("红色", "橙色") and a.alert_status in ("开放", "响应中")
        )

        dashboard = {
            "total": len(alerts),
            "by_level": by_level,
            "by_status": by_status,
            "by_type": by_type,
            "high_priority_open": high_priority_open,
        }

        return APIResponse(success=True, data=dashboard)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/alerts/scan", response_model=APIResponse)
async def trigger_daily_scan(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role not in (UserRole.ADMIN.value, UserRole.CFO.value, "admin", "cfo"):
        raise HTTPException(status_code=403, detail="仅管理员或 CFO 可触发全量扫描")
    try:
        alerts = await alert_engine.daily_scan(db)
        data = [{c: getattr(r, c) for c in r.__table__.columns.keys()} for r in alerts]
        _attach_rule_ids(data)
        return APIResponse(success=True, message=f"Daily scan complete: {len(alerts)} alerts generated", data=data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/alerts", response_model=APIPageResponse)
async def list_alerts(
    level: Optional[str] = Query(None, description="预警级别: 蓝色/黄色/橙色/红色"),
    status: Optional[str] = Query(None, description="预警状态"),
    l1_code: Optional[str] = Query(None),
    budget_id: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    user_center_filter = get_center_filter_for_user(current_user)
    try:
        conditions = []
        # Apply center-based data permission via join with BudgetItem
        if user_center_filter:
            stmt = select(AlertRecord).join(
                BudgetItem, AlertRecord.budget_id == BudgetItem.budget_id, isouter=True
            ).where(BudgetItem.center_id == user_center_filter)
        else:
            stmt = select(AlertRecord)

        if level:
            conditions.append(AlertRecord.alert_level == level)
        if status:
            conditions.append(AlertRecord.alert_status == status)
        if l1_code:
            conditions.append(AlertRecord.l1_code == l1_code)
        if budget_id:
            conditions.append(AlertRecord.budget_id == budget_id)

        if conditions:
            stmt = stmt.where(and_(*conditions))

        result = await db.execute(stmt)
        items = result.scalars().all()

        total = len(items)
        start = (page - 1) * page_size
        end = start + page_size
        page_items = items[start:end]

        data = [{c: getattr(r, c) for c in r.__table__.columns.keys()} for r in page_items]
        _attach_rule_ids(data)

        return APIPageResponse(
            success=True,
            total=total,
            page=page,
            page_size=page_size,
            data=data,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# Static path must be registered before /alerts/{alert_id}, otherwise
# GET /alerts/fatigue is treated as alert_id="fatigue" and 404s.
@router.get("/alerts/fatigue", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def fatigue(
    months: int = Query(3, description="近 N 月"),
    db: AsyncSession = Depends(get_db),
):
    """预警疲劳度分析

    返回 5 维度指标 + 合并/降级/取消建议
    """
    try:
        result = await alert_engine.analyze_alert_fatigue(db, months)
        return APIResponse(success=True, message="疲劳度分析完成", data=result)
    except Exception as e:
        logger.error(f"fatigue 失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/alerts/due-reviews", response_model=APIResponse)
async def list_due_budget_reviews(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.FINANCE_BP or not current_user.center_id:
        return APIResponse(success=True, data=[])
    today = datetime.now(REVIEW_TIMEZONE).date()
    stmt = (
        select(BudgetAlertReview.alert_id, BudgetAlertReview.due_date, BudgetItem.budget_name)
        .select_from(BudgetAlertReview)
        .join(AlertRecord, AlertRecord.alert_id == BudgetAlertReview.alert_id)
        .join(BudgetItem, BudgetItem.budget_id == AlertRecord.budget_id)
        .where(
            BudgetItem.center_id == current_user.center_id,
            BudgetAlertReview.due_date <= today,
            BudgetAlertReview.reviewed_at.is_(None),
        )
        .order_by(BudgetAlertReview.due_date, BudgetAlertReview.alert_id)
    )
    rows = (await db.execute(stmt)).mappings().all()
    return APIResponse(success=True, data=[dict(row) for row in rows])


@router.get("/alerts/{alert_id}", response_model=APIResponse)
async def get_alert(
    alert_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        alert, budget = await _alert_for_user(alert_id, db, current_user)

        data = {c: getattr(alert, c) for c in alert.__table__.columns.keys()}
        _attach_rule_ids([data])

        stmt = select(AlertClosure).where(AlertClosure.alert_id == alert_id).order_by(
            AlertClosure.created_at.desc(), AlertClosure.closure_id.desc()
        )
        result = await db.execute(stmt)
        closures = result.scalars().all()
        data["closures"] = [{c: getattr(r, c) for c in r.__table__.columns.keys()} for r in closures]
        data["budget_name"] = budget.budget_name if budget else None
        data["supports_budget_review"] = _supports_budget_review(alert)
        if data["supports_budget_review"]:
            review = await db.get(BudgetAlertReview, alert_id)
            data["budget_review"] = _review_data(review) if review else None
            data["review_due"] = bool(
                review and not review.reviewed_at and review.due_date <= datetime.now(REVIEW_TIMEZONE).date()
            )
            data["current_used_amount"] = budget.used_amount if budget else None
            if settings.is_trial_mode and budget:
                actual = await latest_actual(db, budget.budget_id)
                data["trial_actual"] = {
                    "as_of": actual.as_of, "period": actual.period,
                    "annual_amount": actual.annual_amount, "used_amount": actual.used_amount,
                    "source": actual.source, "batch_id": actual.batch_id,
                    "fresh_for_review": bool(review and actual.as_of >= review.due_date),
                } if actual else None
                entries = (await db.scalars(
                    select(TrialBudgetReviewEntry).where(TrialBudgetReviewEntry.alert_id == alert_id)
                    .order_by(TrialBudgetReviewEntry.due_date.desc())
                )).all()
                data["review_history"] = [_review_data(entry) for entry in entries]

        return APIResponse(success=True, data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/alerts/{alert_id}/respond", response_model=APIResponse)
async def respond_alert(
    alert_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        if settings.is_trial_mode and current_user.role != UserRole.DEPT_HEAD:
            raise HTTPException(status_code=403, detail="仅业务负责人可以提交试用整改")
        response = body.get("response", body.get("action_description"))
        if not isinstance(response, str) or len(response.strip()) < 20:
            raise HTTPException(status_code=400, detail="业务整改方案内容不得少于20字(HR-013)")

        alert, _ = await _alert_for_user(alert_id, db, current_user, lock=True)
        closure = await alert_engine.respond_alert(alert.alert_id, response.strip(), current_user.user_id, db)
        data = {c: getattr(closure, c) for c in closure.__table__.columns.keys()}
        return APIResponse(success=True, message="Alert responded", data=data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/alerts/{alert_id}/confirm-closure", response_model=APIResponse)
async def confirm_closure(
    alert_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        if current_user.role != UserRole.FINANCE_BP:
            raise HTTPException(status_code=403, detail="仅财务BP可以确认整改")
        alert, _ = await _alert_for_user(alert_id, db, current_user, lock=True)
        bp_confirmation = body.get("bp_confirmation", "")
        bp_confirmer = current_user.user_id
        if not isinstance(bp_confirmation, str) or not bp_confirmation.strip():
            raise HTTPException(status_code=400, detail="bp_confirmation is required")

        stmt = select(AlertClosure).where(
            AlertClosure.alert_id == alert_id, AlertClosure.closure_status == "待BP确认"
        ).order_by(AlertClosure.created_at.desc(), AlertClosure.closure_id.desc()).limit(1).with_for_update()
        result = await db.execute(stmt)
        closure = result.scalars().first()
        if closure is None:
            raise HTTPException(status_code=404, detail=f"No closure record found for alert {alert_id}")

        if closure.business_responder in (bp_confirmer, current_user.username, current_user.display_name):
            raise HTTPException(status_code=400, detail="财务BP确认人不能与业务响应人为同一人(HR-013)")

        due_date = None
        if _supports_budget_review(alert):
            today = datetime.now(REVIEW_TIMEZONE).date()
            requested_date = body.get("review_due_date")
            if requested_date is not None and not isinstance(requested_date, str):
                raise HTTPException(status_code=400, detail="复核日期须为 YYYY-MM-DD")
            due_date = date.fromisoformat(requested_date) if requested_date else today + timedelta(days=7)
            if due_date < today:
                raise HTTPException(status_code=400, detail="复核日期不得早于今天")

        updated = await alert_engine.confirm_closure(closure.closure_id, bp_confirmation.strip(), bp_confirmer, db)
        if due_date:
            review = await db.get(BudgetAlertReview, alert_id, with_for_update=True)
            if not review:
                db.add(BudgetAlertReview(alert_id=alert_id, due_date=due_date))
            elif not review.reviewed_at:
                review.due_date = due_date
            await db.flush()
        data = {c: getattr(updated, c) for c in updated.__table__.columns.keys()}
        return APIResponse(success=True, message="Closure confirmed", data=data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/alerts/{alert_id}/budget-review", response_model=APIResponse)
async def complete_budget_review(
    alert_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if current_user.role != UserRole.FINANCE_BP:
        raise HTTPException(status_code=403, detail="仅财务BP可以复核")
    alert, budget = await _alert_for_user(alert_id, db, current_user, lock=True)
    review = await db.get(BudgetAlertReview, alert_id, with_for_update=True)
    if not review or alert.alert_status != "已闭环":
        raise HTTPException(status_code=404, detail="该预警没有待复核记录")
    if settings.is_trial_mode:
        return await _record_trial_review(db, review, budget, body, current_user)
    if review.reviewed_at:
        return APIResponse(success=True, data=_review_data(review))
    now = datetime.now(REVIEW_TIMEZONE)
    if review.due_date > now.date():
        raise HTTPException(status_code=409, detail="复核尚未到期")
    conclusion = body.get("conclusion")
    if not isinstance(conclusion, str) or not conclusion.strip():
        raise HTTPException(status_code=400, detail="请填写复核结论")
    if budget is None or budget.used_amount is None:
        raise HTTPException(status_code=409, detail="累计核销金额不可用，暂时无法复核")
    review.reviewed_at = now.replace(tzinfo=None)
    review.reviewed_by = current_user.user_id
    review.observed_used_amount = budget.used_amount
    review.conclusion = conclusion.strip()
    await db.flush()
    return APIResponse(success=True, data=_review_data(review))


async def _record_trial_review(
    db: AsyncSession, review: BudgetAlertReview, budget: BudgetItem, body: dict, user: User,
):
    try:
        expected_due = date.fromisoformat(body.get("due_date", ""))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="缺少有效复核日期，请重新打开事项") from exc
    existing_entry = await db.get(TrialBudgetReviewEntry, (review.alert_id, expected_due), with_for_update=True)
    if existing_entry:
        return APIResponse(success=True, data=_review_data(review))
    if review.reviewed_at or expected_due != review.due_date:
        raise HTTPException(status_code=409, detail="复核状态已变化，请刷新")
    now = datetime.now(REVIEW_TIMEZONE)
    if review.due_date > now.date():
        raise HTTPException(status_code=409, detail="复核尚未到期")
    outcome = body.get("outcome")
    conclusion = body.get("conclusion")
    if outcome not in ("resolved", "follow_up", "data_pending") or not isinstance(conclusion, str) or not conclusion.strip():
        raise HTTPException(status_code=400, detail="请选择复核结果并填写说明")
    actual = await latest_actual(db, budget.budget_id, as_of=now.date())
    is_fresh = actual is not None and actual.as_of >= review.due_date
    if not is_fresh and outcome != "data_pending":
        raise HTTPException(status_code=409, detail="缺少复核日或之后的对账数据，请记录为数据待更新")
    if outcome == "resolved" and actual.used_amount > actual.annual_amount:
        raise HTTPException(status_code=409, detail="累计核销仍超当前预算，请继续跟进")
    next_due = None
    if outcome != "resolved":
        try:
            next_due = date.fromisoformat(body.get("next_due_date", ""))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="请填写下一次复核日期") from exc
        if next_due <= now.date():
            raise HTTPException(status_code=400, detail="下一次复核日期必须晚于今天")
    occurred_at = now.replace(tzinfo=None)
    db.add(TrialBudgetReviewEntry(
        alert_id=review.alert_id, due_date=expected_due, outcome=outcome,
        reviewed_at=occurred_at, reviewed_by=user.user_id,
        actual_date=actual.as_of if actual else None,
        observed_used_amount=actual.used_amount if actual else None,
        observed_annual_amount=actual.annual_amount if actual else None,
        conclusion=conclusion.strip(), next_due_date=next_due,
    ))
    if next_due:
        review.due_date = next_due
    else:
        review.reviewed_at = occurred_at
        review.reviewed_by = user.user_id
        review.observed_used_amount = actual.used_amount
        review.conclusion = conclusion.strip()
    await db.flush()
    return APIResponse(success=True, data=_review_data(review))


@router.post("/alerts/{alert_id}/escalate", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def escalate_alert(
    alert_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        escalation = await alert_engine.escalate_alert(alert_id, db)
        data = {c: getattr(escalation, c) for c in escalation.__table__.columns.keys()}
        return APIResponse(success=True, message="Alert escalated", data=data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/alerts/cascade-risk", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def cascade_risk_assess(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    """级联风险评估：当L1科目触发红色预警时，评估对L2科目和战略意图的影响"""
    try:
        l1_code = body.get("l1_code")
        if not l1_code:
            raise HTTPException(status_code=400, detail="l1_code is required")
        data = await alert_engine.cascade_risk_assess(l1_code, db)
        return APIResponse(success=True, message="Cascade risk assessment complete", data=data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# === v12.0: 超时升级扫描（文档 §4.4.7） ===

@router.post("/alerts/scan-timeouts", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def scan_alert_timeouts(
    db: AsyncSession = Depends(get_db),
):
    """扫描超时未响应的预警，按四色分级触发升级通知（蓝色3日/黄色2日/橙色1日/红色1小时）"""
    try:
        from engines.notification_engine import NotificationEngine
        notif_engine = NotificationEngine()
        escalations = await notif_engine.scan_timeouts(db)
        return APIResponse(
            success=True,
            message=f"扫描完成：发现 {len(escalations)} 条超时预警需升级",
            data={"escalations": escalations, "count": len(escalations)},
        )
    except Exception as e:
        logger.error(f"scan-timeouts 失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/alerts/pattern-analysis", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def alert_pattern_analysis(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    """预警模式分析：识别系统性问题和反复出现的风险"""
    try:
        l1_code = body.get("l1_code")
        lookback_months = body.get("lookback_months", 6)
        data = await alert_engine.alert_pattern_analysis(l1_code, db, lookback_months)
        return APIResponse(success=True, message="Alert pattern analysis complete", data=data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# === v4.1 新增：5 层根因下钻 + 疲劳度分析 ===

@router.get("/alerts/{alert_id}/drill-down", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def drill_down(
    alert_id: str,
    db: AsyncSession = Depends(get_db),
):
    """预警 5 层根因下钻

    返回 L1 → L2 → Center → Trend → Peer 5 层节点 + AI 根因总结
    """
    try:
        result = await alert_engine.drill_down_alert(alert_id, db)
        if "error" in result and "l1_node" not in result:
            raise HTTPException(status_code=404, detail=result.get("error", "预警不存在"))
        return APIResponse(success=True, message="下钻分析完成", data=result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"drill-down 失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ══════════════════════════════════════════════════════════════════════════
# v12.1: 阶段 5 — 实时预警 AI 智能引擎（5 大能力）
# ══════════════════════════════════════════════════════════════════════════

@router.get("/alerts/ai/fatigue-detect", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def ai_fatigue_detect(
    days: int = Query(7, ge=1, le=90),
    threshold: int = Query(10, ge=1),
    db: AsyncSession = Depends(get_db),
):
    """v12.1: AI 预警疲劳检测"""
    try:
        result = await alert_ai_engine.detect_fatigue(days, threshold, db)
        return APIResponse(
            success=True,
            message=f"疲劳检测完成：{result['fatigue_rule_count']} 个疲劳规则（{days} 天）",
            data=result,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/alerts/ai/cluster", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def ai_alert_cluster(
    days: int = Query(7, ge=1, le=90),
    db: AsyncSession = Depends(get_db),
):
    """v12.1: AI 告警聚类（系统性风险识别）"""
    try:
        result = await alert_ai_engine.cluster_alerts(days, db)
        return APIResponse(
            success=True,
            message=f"聚类完成：{result['cluster_count']} 个聚类，{result['systemic_risk_count']} 个系统性风险",
            data=result,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/alerts/ai/{alert_id}/smart-escalation", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def ai_smart_escalation(
    alert_id: str,
    db: AsyncSession = Depends(get_db),
):
    """v12.1: AI 智能升级路径"""
    try:
        result = await alert_ai_engine.smart_escalation(alert_id, db)
        return APIResponse(
            success=True,
            message=f"智能升级完成：{len(result['escalation_chain'])} 级路径",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/alerts/ai/{alert_id}/priority", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def ai_priority(
    alert_id: str,
    db: AsyncSession = Depends(get_db),
):
    """v12.1: AI 告警优先级打分（5 维加权）"""
    try:
        result = await alert_ai_engine.priority_score(alert_id, db)
        return APIResponse(
            success=True,
            message=f"优先级：{result['priority']}（{result['priority_score']}）",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/alerts/ai/dedup", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def ai_dedup(
    window_hours: int = Query(24, ge=1, le=168),
    db: AsyncSession = Depends(get_db),
):
    """v12.1: AI 重复告警去重"""
    try:
        result = await alert_ai_engine.dedup(window_hours, db)
        return APIResponse(
            success=True,
            message=f"去重扫描完成：{result['deduplicated_count']} 条可去重（{result['dedup_groups']} 组）",
            data=result,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
