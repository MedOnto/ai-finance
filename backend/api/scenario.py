from math import isfinite
from re import fullmatch

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.financial_workflow import ReserveApplication, submit_reserve
from api.deps import get_current_user, require_roles, require_group_finance
from models.database import get_db
from models.user import User
from models.schemas import APIResponse
from engines.scenario_engine import ScenarioEngine

def _require_portfolio_access(user: User = Depends(get_current_user)) -> User:
    require_roles(user, "admin", "cfo")
    return user


router = APIRouter(dependencies=[Depends(_require_portfolio_access)])

engine = ScenarioEngine()


@router.get("/scenarios", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def list_scenarios(
    scenario_type: Optional[str] = Query(None),
    period: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    try:
        from sqlalchemy import select
        from models.scenario import Scenario
        conditions = []
        if scenario_type:
            conditions.append(Scenario.scenario_type == scenario_type)
        if period:
            conditions.append(Scenario.period == period)
        stmt = select(Scenario).where(*conditions) if conditions else select(Scenario)
        result = await db.execute(stmt)
        scenarios = result.scalars().all()
        data = [{c: getattr(s, c) for c in s.__table__.columns.keys()} for s in scenarios]
        return APIResponse(success=True, data=data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/scenarios", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def create_scenario(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    try:
        name = body.get("name")
        scenario_type = body.get("scenario_type")
        assumptions = body.get("assumptions", {})
        period = body.get("period")
        if not name or not scenario_type or not period:
            raise HTTPException(status_code=400, detail="name, scenario_type, period are required")

        if (
            not isinstance(name, str) or not name.strip() or len(name) > 200
            or scenario_type not in ("乐观", "基准", "悲观", "压力测试")
            or not isinstance(assumptions, dict) or not isinstance(period, str)
            or not fullmatch(r"\d{4}", period)
        ):
            raise HTTPException(422, "请填写有效情景类型、四位预算年度和假设对象")
        scenario = await engine.create_scenario(name.strip(), scenario_type, assumptions, period, db)
        data = {key: getattr(scenario, key) for key in scenario.__table__.columns.keys()}
        return APIResponse(success=True, message="情景已创建", data=data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/scenarios/compare", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def compare_scenarios(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    try:
        scenario_ids = body.get("scenario_ids")
        if (
            not isinstance(scenario_ids, list) or not 2 <= len(scenario_ids) <= 10
            or any(type(identifier) is not int or identifier <= 0 for identifier in scenario_ids)
            or len(set(scenario_ids)) != len(scenario_ids)
        ):
            raise HTTPException(422, "请选择 2 到 10 个不同的情景")

        result = await engine.compare_scenarios(scenario_ids, db)
        if result.get("error"):
            raise HTTPException(422, result["error"])
        return APIResponse(success=True, data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/scenarios/elastic-adjustment", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def apply_elastic_adjustment(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    try:
        budget_id = body.get("budget_id")
        actual_volume = body.get("actual_volume")
        if budget_id is None or actual_volume is None:
            raise HTTPException(status_code=400, detail="budget_id and actual_volume are required")

        if isinstance(actual_volume, bool) or not isinstance(actual_volume, (int, float)) or not isfinite(actual_volume) or actual_volume < 0:
            raise HTTPException(422, "实际业务量须为非负数")
        result = await engine.apply_elastic_adjustment(budget_id, actual_volume, db)
        if result.get("error"):
            raise HTTPException(422, result["error"])
        return APIResponse(success=True, message="弹性测算结果已保存", data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/scenarios/stress-test", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def run_stress_test(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    try:
        scenario_id = body.get("scenario_id")
        if scenario_id is None:
            raise HTTPException(status_code=400, detail="scenario_id is required")

        result = await engine.run_stress_test(scenario_id, db)
        if result.get("error"):
            raise HTTPException(422, result["error"])
        return APIResponse(success=True, data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/scenarios/emergency-allocation", response_model=APIResponse)
async def emergency_allocation(
    body: ReserveApplication,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await submit_reserve(body, db, user)
    return APIResponse(success=True, message="储备拨付申请已提交会签", data=result)
