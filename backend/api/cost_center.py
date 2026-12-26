from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_user, require_roles, require_group_finance
from models.user import User
from models.database import get_db
from models.schemas import APIResponse
from engines.cost_center_engine import CostCenterEngine

async def _group_finance(user: User = Depends(get_current_user)):
    require_roles(user, "admin", "cfo")


router = APIRouter(dependencies=[Depends(_group_finance)])

engine = CostCenterEngine()


@router.post("/cost-centers/standard-costs", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def set_standard_cost(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    try:
        center_id = body.get("center_id")
        cost_item = body.get("cost_item")
        quantity = body.get("quantity")
        price = body.get("price")
        if not all([center_id, cost_item, quantity is not None, price is not None]):
            raise HTTPException(status_code=400, detail="center_id, cost_item, quantity, price are required")

        result = await engine.set_standard_cost(center_id, cost_item, quantity, price, db)
        if result.get("error"):
            raise HTTPException(422, result["error"])
        return APIResponse(success=True, message="Standard cost set", data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/cost-centers/{center_id}/variance", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def variance_analysis(
    center_id: str,
    period: str = Query(..., description="期间, 如 2024-06"),
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await engine.variance_analysis(center_id, period, db)
        if result.get("error"):
            raise HTTPException(422, result["error"])
        return APIResponse(success=True, data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/cost-centers/allocate/{allocation_id}", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def allocate_cost(
    allocation_id: str,
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await engine.allocate_cost(allocation_id, db)
        if result.get("error"):
            raise HTTPException(422, result["error"])
        return APIResponse(success=True, message="Cost allocated", data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/cost-centers/settle", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def settle_internal(
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    try:
        provider_id = body.get("provider_id")
        consumer_id = body.get("consumer_id")
        volume = body.get("volume")
        price = body.get("price")
        if not all([provider_id, consumer_id, volume is not None, price is not None]):
            raise HTTPException(status_code=400, detail="provider_id, consumer_id, volume, price are required")

        result = await engine.settle_internal(provider_id, consumer_id, volume, price, db)
        if result.get("error"):
            raise HTTPException(422, result["error"])
        return APIResponse(success=True, message="Internal settlement completed", data=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
