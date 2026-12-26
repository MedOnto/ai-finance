from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from agents.base import get as get_agent_cls, get_all
from agents.finance_agent import available_tools
from agents.supervisor import get_supervisor
from api.deps import get_current_user, get_center_filter_for_user, require_group_finance
from models.database import get_db
from models.schemas import APIResponse
from models.user import User
from services.chat import ChatRequest, run_chat
from services.connectors import connector_status

router = APIRouter()


@router.get("/agents", response_model=APIResponse)
async def list_agents():
    return APIResponse(success=True, data=[
        {"name": agent.name, "description": agent.description, "supported_intents": agent.supported_intents}
        for agent in dict.fromkeys(get_all().values())
    ])


@router.get("/agents/metrics", response_model=APIResponse, dependencies=[Depends(require_group_finance)])
async def agent_metrics():
    return APIResponse(success=True, data={"scope": "worker", "connectors": connector_status(), **get_supervisor().get_metrics()})


@router.get("/agents/{name}", response_model=APIResponse)
async def get_agent_detail(name: str, user: User = Depends(get_current_user)):
    agent = get_agent_cls(name)
    if agent is None:
        raise HTTPException(404, "助手不存在")
    context = {"principal": user, "center_id": get_center_filter_for_user(user)}
    return APIResponse(success=True, data={
        "name": agent.name, "description": agent.description, "supported_intents": agent.supported_intents,
        "tools": [tool for tool in agent().get_default_tools() if tool["function"]["name"] in available_tools(context)],
    })


@router.post("/agents/{name}/execute", response_model=APIResponse)
async def execute_agent(name: str, request: ChatRequest, db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    if get_agent_cls(name) is None:
        raise HTTPException(404, "助手不存在")
    return APIResponse(success=True, data=await run_chat(request, user, db, lambda *_: None))
