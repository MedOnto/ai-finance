from datetime import datetime
from math import isfinite
from re import fullmatch

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user, require_roles
from models.database import get_db
from models.user import User
from models.schemas import APIResponse
from models.business_review import BusinessReviewMeeting, MeetingResolution, ResolutionTracking
from engines.business_review_engine import BusinessReviewEngine

router = APIRouter()

engine = BusinessReviewEngine()


@router.post("/business-review/agenda", response_model=APIResponse)
async def generate_agenda(
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_roles(user, "admin", "cfo")
    try:
        meeting_type = body.get("meeting_type")
        period = body.get("period")
        if not all([meeting_type, period]):
            raise HTTPException(status_code=400, detail="meeting_type and period are required")

        meeting_type = {"monthly": "月度", "quarterly": "季度"}.get(meeting_type, meeting_type)
        if meeting_type not in ("月度", "季度") or not isinstance(period, str) or not fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period):
            raise HTTPException(422, "请选择会议类型及月份")
        result = await engine.generate_agenda(meeting_type, period, db)
        return APIResponse(success=True, data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/business-review/meetings", response_model=APIResponse)
async def list_review_meetings(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stmt = select(BusinessReviewMeeting)
    if user.role not in {"admin", "cfo"}:
        stmt = stmt.where(BusinessReviewMeeting.id.in_(select(MeetingResolution.meeting_id).where(
            MeetingResolution.owner == user.user_id,
        )))
    rows = await db.scalars(stmt.order_by(BusinessReviewMeeting.period.desc(), BusinessReviewMeeting.id.desc()).limit(100))
    return APIResponse(success=True, data=[
        {"meeting_id": row.id, "period": row.period, "meeting_type": row.meeting_type, "status": row.status}
        for row in rows
    ])


@router.get("/business-review/resolutions", response_model=APIResponse)
async def list_resolutions(
    meeting_id: int = Query(..., description="会议ID"),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        stmt = select(MeetingResolution).where(MeetingResolution.meeting_id == meeting_id)
        if user.role not in {"admin", "cfo"}:
            stmt = stmt.where(MeetingResolution.owner == user.user_id)
        resolutions = (await db.scalars(stmt.order_by(MeetingResolution.id))).all()
        history = {row.id: [] for row in resolutions}
        if history:
            updates = await db.scalars(select(ResolutionTracking).where(
                ResolutionTracking.resolution_id.in_(history),
            ).order_by(ResolutionTracking.id))
            for update in updates:
                history[update.resolution_id].append({
                    "updated_at": update.updated_at, "progress": update.progress_percent,
                    "risk_flag": update.risk_flag, "note": update.latest_update,
                })
        data = [
            {
                "id": r.id,
                "resolution_id": str(r.id),
                "meeting_id": str(r.meeting_id),
                "content": r.content,
                "owner": r.owner,
                "deadline": r.deadline.isoformat() if r.deadline else None,
                "completion_status": r.completion_status,
                "progress": float(r.progress or 0),
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "history": history[r.id],
                "risk_flag": history[r.id][-1]["risk_flag"] if history[r.id] else "on_track",
            }
            for r in resolutions
        ]
        return APIResponse(success=True, data=data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/business-review/resolutions", response_model=APIResponse)
async def record_resolution(
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_roles(user, "admin", "cfo")
    try:
        meeting_id = body.get("meeting_id")
        content = body.get("content")
        owner = body.get("owner")
        deadline = body.get("deadline")
        if not all([meeting_id, content, owner, deadline]):
            raise HTTPException(status_code=400, detail="meeting_id, content, owner, deadline are required")

        if not isinstance(content, str) or not isinstance(owner, str) or not content.strip() or not owner.strip():
            raise ValueError("决议内容与责任人必填")
        owner_account = await db.get(User, owner.strip())
        if owner_account is None or not owner_account.is_active:
            raise HTTPException(422, "责任人须为启用的用户编号")
        result = await engine.record_resolution(
            int(meeting_id), content.strip(), owner.strip(), datetime.fromisoformat(deadline), db,
        )
        return APIResponse(success=True, message="Resolution recorded", data=result)
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/business-review/resolutions/{resolution_id}/track", response_model=APIResponse)
async def track_resolution(
    resolution_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    try:
        progress = body.get("progress")
        risk_flag = body.get("risk_flag", "on_track")
        if isinstance(progress, bool) or not isinstance(progress, (int, float)) or not isfinite(progress) or not 0 <= progress <= 100:
            raise HTTPException(status_code=400, detail="进度须在 0 到 100 之间")

        if risk_flag not in ("on_track", "delayed", "at_risk", "blocked", "completed", "无", "低", "中", "高"):
            raise HTTPException(422, "风险标记无效")
        resolution = await db.get(MeetingResolution, resolution_id, with_for_update=True)
        if resolution is None or resolution.owner != user.user_id:
            raise HTTPException(404, "未找到可处理的决议")
        if resolution.completion_status in {"待复核", "已完成", "已取消"}:
            raise HTTPException(409, "当前决议状态不能更新进度")
        note = body.get("note", "")
        if not isinstance(note, str) or len(note) > 2000:
            raise HTTPException(422, "进展说明无效")
        if progress == 100:
            risk_flag = "on_track"
        result = await engine.track_resolution(resolution_id, progress, risk_flag, db)
        if progress == 100:
            resolution.completion_status = "待复核"
            result["completion_status"] = resolution.completion_status
        tracking = await db.get(ResolutionTracking, result["tracking_id"])
        tracking.latest_update = f"{user.user_id} · {note.strip() or '更新进度'}"
        await db.flush()
        return APIResponse(success=True, message="Resolution tracked", data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/business-review/resolutions/{resolution_id}/review", response_model=APIResponse)
async def review_resolution(
    resolution_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_roles(user, "admin", "cfo")
    row = await db.get(MeetingResolution, resolution_id, with_for_update=True)
    if row is None:
        raise HTTPException(404, "找不到决议")
    if row.owner == user.user_id:
        raise HTTPException(403, "决议须由其他授权人员复核")
    if row.completion_status != "待复核":
        raise HTTPException(409, "该决议当前无需复核")
    action, note = body.get("action"), body.get("note", "")
    if action not in ("通过", "退回") or not isinstance(note, str) or len(note) > 2000:
        raise HTTPException(422, "复核结果或说明无效")
    if action == "退回" and not note.strip():
        raise HTTPException(422, "退回决议须注明原因")
    row.completion_status = "已完成" if action == "通过" else "执行中"
    if action == "退回":
        row.progress = 0
    db.add(ResolutionTracking(
        resolution_id=row.id, progress_percent=row.progress,
        latest_update=f"{user.user_id} · 复核{action} · {note.strip()}",
        risk_flag="completed" if action == "通过" else "at_risk",
    ))
    await db.flush()
    return APIResponse(success=True, data={"resolution_id": str(row.id), "completion_status": row.completion_status})


@router.post("/business-review/cross-center-compare", response_model=APIResponse)
async def cross_center_compare(
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_roles(user, "admin", "cfo")
    try:
        period = body.get("period")
        center_ids = body.get("center_ids", [])
        if not period:
            raise HTTPException(status_code=400, detail="period is required")

        result = await engine.cross_center_compare(period, center_ids, db)
        return APIResponse(success=True, data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
