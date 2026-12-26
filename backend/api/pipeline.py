from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user, require_roles, require_group_finance
from models.database import get_db
from models.user import User
from models.schemas import APIResponse
from models.rnd_pipeline import Pipeline, RnDProject, ClinicalTrial, RnDMilestone, PipelineStageDecision
from engines.pipeline_engine import PipelineEngine
from services.pipeline_cognitive import (
    evaluate_pipeline_value,
    compute_value_matrix,
    evaluate_go_nogo,
)

def _require_portfolio_access(user: User = Depends(get_current_user)) -> User:
    require_roles(user, "admin", "cfo")
    return user


router = APIRouter(dependencies=[Depends(_require_portfolio_access)])

engine = PipelineEngine()


@router.post("/pipelines/{pipeline_id}/advance", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def advance_pipeline(
    pipeline_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(_require_portfolio_access),
):
    try:
        target_stage = body.get("target_stage")
        go_nogo = body.get("go_nogo")
        if target_stage is None or go_nogo is None:
            raise HTTPException(status_code=400, detail="target_stage and go_nogo are required")

        milestone_id = body.get("milestone_id")
        evidence = body.get("evidence_ref")
        if type(milestone_id) is not int or not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 500:
            raise HTTPException(422, "请填写里程碑编号和证据归档引用")
        pipeline = await db.scalar(select(Pipeline).where(Pipeline.pipeline_id == pipeline_id).with_for_update())
        if pipeline is None:
            raise HTTPException(404, "管线不存在")
        milestone = await db.scalar(
            select(RnDMilestone).join(RnDProject, RnDProject.project_id == RnDMilestone.project_id).where(
                RnDMilestone.id == milestone_id, RnDProject.pipeline_id == pipeline_id,
            ),
        )
        if milestone is None or (go_nogo == "Go" and milestone.status != "已完成"):
            raise HTTPException(422, "请选择该管线的有效里程碑，Go 决策需要里程碑已完成")
        previous = pipeline.current_stage
        if pipeline.go_nogo_status == "No-Go":
            raise HTTPException(409, "管线已进入终止评估")
        used = await db.scalar(select(PipelineStageDecision.id).where(
            PipelineStageDecision.pipeline_id == pipeline_id,
            PipelineStageDecision.milestone_id == milestone_id,
        ).limit(1))
        if used is not None:
            raise HTTPException(409, "该里程碑已有阶段决策")
        result = await engine.advance_pipeline(pipeline_id, target_stage, go_nogo, db)
        if result.get("error"):
            raise HTTPException(409, result["error"])
        entry = PipelineStageDecision(
            pipeline_id=pipeline_id, milestone_id=milestone_id, evidence_ref=evidence.strip(),
            actor_id=user.user_id, previous_stage=previous, target_stage=target_stage, decision=go_nogo,
        )
        db.add(entry)
        await db.flush()
        return APIResponse(success=True, data={
            **result, "previous_stage": previous, "decision_id": entry.id,
            "milestone_id": milestone_id, "evidence_ref": entry.evidence_ref,
            "remaining_budget": (pipeline.total_budget or 0) - (pipeline.consumed_budget or 0),
        })
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/pipelines/{pipeline_id}/terminate", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def terminate_pipeline(
    pipeline_id: str,
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    try:
        action = body.get("action")
        reason = body.get("reason", "")
        if not action:
            raise HTTPException(status_code=400, detail="action is required")

        result = await engine.terminate_pipeline(pipeline_id, action, reason, db)
        if result.get("error"):
            raise HTTPException(409, result["error"])
        return APIResponse(success=True, message="Pipeline terminated", data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/pipelines/{pipeline_id}/status", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def get_pipeline_status(
    pipeline_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await engine.get_pipeline_status(pipeline_id, db)
        if result.get("error"):
            raise HTTPException(404, result["error"])
        decisions = await db.scalars(select(PipelineStageDecision).where(
            PipelineStageDecision.pipeline_id == pipeline_id,
        ).order_by(PipelineStageDecision.id.desc()))
        result["stage_decisions"] = [
            {key: getattr(row, key) for key in PipelineStageDecision.__table__.columns.keys()}
            for row in decisions
        ]
        return APIResponse(success=True, data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# === Module E.3：管线认知深度（价值矩阵 + Go/No-Go 决策） ===


@router.get("/pipelines", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def list_pipelines(
    status: Optional[str] = Query(None, description="状态筛选：活跃/已终止/已暂停"),
    db: AsyncSession = Depends(get_db),
):
    """拉取管线列表（用于价值矩阵和总览）。"""
    try:
        stmt = select(Pipeline)
        if status:
            stmt = stmt.where(Pipeline.status == status)
        result = await db.execute(stmt)
        items = result.scalars().all()
        data = [
            {
                "pipeline_id": p.pipeline_id,
                "name": p.name,
                "indication": p.indication,
                "current_stage": p.current_stage,
                "go_nogo_status": p.go_nogo_status,
                "total_budget": float(p.total_budget) if p.total_budget else 0,
                "consumed_budget": float(p.consumed_budget) if p.consumed_budget else 0,
                "status": p.status,
                "estimated_launch_date": p.estimated_launch_date.isoformat() if p.estimated_launch_date else None,
            }
            for p in items
        ]
        return APIResponse(success=True, data=data, message="管线列表拉取完成")
    except Exception as e:
        logger.error(f"list pipelines 失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/pipelines/cognitive/value-matrix", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def get_value_matrix(
    db: AsyncSession = Depends(get_db),
):
    """管线价值矩阵：所有管线的 rNPV + 上市概率 + 价值分层 + BCG 象限。

    价值评估公式：
    - 累计成功率 = 当前阶段→上市的行业连乘概率
    - 预期价值 = 累计成功率 × 峰值销售 × 净利率
    - rNPV = 预期价值 - 累计投入
    """
    try:
        stmt = select(Pipeline)
        result = await db.execute(stmt)
        items = result.scalars().all()

        matrix = compute_value_matrix(list(items))
        return APIResponse(success=True, data=matrix, message="价值矩阵计算完成")
    except Exception as e:
        logger.error(f"value-matrix 失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/pipelines/cognitive/value/{pipeline_id}", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def get_pipeline_value(
    pipeline_id: str,
    db: AsyncSession = Depends(get_db),
):
    """单管线价值评估详情。"""
    try:
        stmt = select(Pipeline).where(Pipeline.pipeline_id == pipeline_id)
        result = await db.execute(stmt)
        pipeline = result.scalar_one_or_none()
        if pipeline is None:
            raise HTTPException(status_code=404, detail=f"Pipeline {pipeline_id} not found")

        stmt_all = select(Pipeline)
        result_all = await db.execute(stmt_all)
        all_pipelines = result_all.scalars().all()

        val = evaluate_pipeline_value(pipeline, list(all_pipelines))
        return APIResponse(success=True, data=val.to_dict(), message="管线价值评估完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"pipeline value 失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/pipelines/cognitive/go-nogo/{pipeline_id}", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def get_go_nogo_decision(
    pipeline_id: str,
    db: AsyncSession = Depends(get_db),
):
    """单管线 Go/No-Go 决策评估。

    5 因素加权评分：
    - 科学性 20% + 临床数据 25% + 竞争格局 15% + 商业前景 20% + 财务可行性 20%

    决策阈值：
    - 总分 ≥ 70: Go
    - 50 ≤ 总分 < 70: Conditional
    - 总分 < 50: No-Go
    """
    try:
        stmt = select(Pipeline).where(Pipeline.pipeline_id == pipeline_id)
        result = await db.execute(stmt)
        pipeline = result.scalar_one_or_none()
        if pipeline is None:
            raise HTTPException(status_code=404, detail=f"Pipeline {pipeline_id} not found")

        stmt_p = select(RnDProject).where(RnDProject.pipeline_id == pipeline_id)
        result_p = await db.execute(stmt_p)
        projects = result_p.scalars().all()

        stmt_t = select(ClinicalTrial).where(ClinicalTrial.pipeline_id == pipeline_id)
        result_t = await db.execute(stmt_t)
        trials = result_t.scalars().all()

        decision = evaluate_go_nogo(pipeline, list(projects), list(trials))
        return APIResponse(success=True, data=decision.to_dict(), message="Go/No-Go 决策完成")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"go-nogo 失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))
