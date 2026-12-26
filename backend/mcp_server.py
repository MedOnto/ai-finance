"""只读 MCP 端点：供外部 Agent（Grok CFO bot）调用财务查询与分析能力。

- 仅暴露白名单内的只读工具，写工具（报销/授予/核销/预警闭环等）不在此端点出现
- 每次调用在外层事务内执行并始终回滚：引擎内部的 add/flush/commit（推理轨迹、分析缓存）不会落库
- Bearer 鉴权；未配置 MCP_BEARER_TOKEN 时不挂载
"""
import hmac
import json
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable, Dict, List

import mcp.types as types
from loguru import logger
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from models.config import settings
from models.database import db_manager

_FINANCE_AGENT_READ_TOOLS = [
    "get_budget_status",
    "get_execution_rate",
    "calculate_execution_rates",
    "scan_alerts",
    "get_alert_status",
    "get_alert_stats",
    "analyze_gap",
    "detect_anomalies",
    "root_cause_analysis",
    "predict_execution_trend",
    "cascade_risk_assess",
    "explain_strategic_budget",
    "search_ontology",
    "simulate_transfer",
]

_PERIOD = {"type": "string", "description": "期间 YYYY-MM，如 2026-05"}
_READ_ONLY = types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

Handler = Callable[[Dict[str, Any], AsyncSession], Awaitable[Dict[str, Any]]]


async def _cfo_dashboard(args: Dict[str, Any], db: AsyncSession) -> Dict[str, Any]:
    from engines.role_dashboard import RoleDashboardEngine

    return await RoleDashboardEngine().build(role="cfo", db=db, period=args.get("period"))


async def _decision_brief(args: Dict[str, Any], db: AsyncSession) -> Dict[str, Any]:
    from engines.role_dashboard import RoleDashboardEngine

    return await RoleDashboardEngine().build_decision_brief(db, period=args.get("period"))


async def _business_diagnosis_report(args: Dict[str, Any], db: AsyncSession) -> Dict[str, Any]:
    from engines.business_diagnosis import DiagnosisEngine

    return await DiagnosisEngine().generate_diagnosis_report(args["period"], db)


async def _cash_flow_forecast(args: Dict[str, Any], db: AsyncSession) -> Dict[str, Any]:
    from engines.cash_flow_engine import CashFlowEngine

    return await CashFlowEngine().forecast_cash_flow(args["period"], int(args.get("horizon_months", 3)), db)


async def _cash_flow_liquidity_gap(args: Dict[str, Any], db: AsyncSession) -> Dict[str, Any]:
    from engines.cash_flow_engine import CashFlowEngine

    return await CashFlowEngine().check_liquidity_gap(args["period"], db)


async def _cash_flow_profit_gap(args: Dict[str, Any], db: AsyncSession) -> Dict[str, Any]:
    from engines.cash_flow_engine import CashFlowEngine

    return await CashFlowEngine().analyze_profit_cash_gap(args["period"], db)


_ENGINE_TOOLS: Dict[str, tuple[types.Tool, Handler]] = {
    "cfo_dashboard": (
        types.Tool(
            name="cfo_dashboard",
            description="CFO 一把手驾驶舱：集团执行率、象限健康度、灯色分布、闭环率、趋势与关注清单",
            inputSchema={"type": "object", "properties": {"period": _PERIOD}},
            annotations=_READ_ONLY,
        ),
        _cfo_dashboard,
    ),
    "decision_brief": (
        types.Tool(
            name="decision_brief",
            description="本周拍板：集团范围内按金额与严重度排序的 Top 3 待决事项（金额 · 动作 · 理由）",
            inputSchema={"type": "object", "properties": {"period": _PERIOD}},
            annotations=_READ_ONLY,
        ),
        _decision_brief,
    ),
    "business_diagnosis_report": (
        types.Tool(
            name="business_diagnosis_report",
            description="经营诊断报告：9 张诊断卡（信号灯/判断/根因/建议）+ 杜邦、桥接、BCG、SAR 四框架",
            inputSchema={"type": "object", "properties": {"period": _PERIOD}, "required": ["period"]},
            annotations=_READ_ONLY,
        ),
        _business_diagnosis_report,
    ),
    "cash_flow_forecast": (
        types.Tool(
            name="cash_flow_forecast",
            description="现金流预测：按经营/投资/筹资分类，预测未来 1-12 个月现金流",
            inputSchema={
                "type": "object",
                "properties": {
                    "period": {**_PERIOD, "description": "预测起始期间 YYYY-MM"},
                    "horizon_months": {"type": "integer", "minimum": 1, "maximum": 12, "default": 3},
                },
                "required": ["period"],
            },
            annotations=_READ_ONLY,
        ),
        _cash_flow_forecast,
    ),
    "cash_flow_liquidity_gap": (
        types.Tool(
            name="cash_flow_liquidity_gap",
            description="流动性缺口检查：未来 3 个月预测现金流低于安全阈值的月份与缺口金额",
            inputSchema={"type": "object", "properties": {"period": _PERIOD}, "required": ["period"]},
            annotations=_READ_ONLY,
        ),
        _cash_flow_liquidity_gap,
    ),
    "cash_flow_profit_gap": (
        types.Tool(
            name="cash_flow_profit_gap",
            description="利润与现金流差异分析：分解应收、应付、折旧摊销等差异来源",
            inputSchema={"type": "object", "properties": {"period": _PERIOD}, "required": ["period"]},
            annotations=_READ_ONLY,
        ),
        _cash_flow_profit_gap,
    ),
}

server: Server = Server("ai-finance-readonly")
_finance_agent = None


def _get_finance_agent():
    global _finance_agent
    if _finance_agent is None:
        from agents.finance_agent import FinanceAgent

        _finance_agent = FinanceAgent()
    return _finance_agent


def _finance_agent_tools() -> List[types.Tool]:
    from agents.finance_agent import _TOOL_DEFINITIONS

    by_name = {d["function"]["name"]: d["function"] for d in _TOOL_DEFINITIONS}
    return [
        types.Tool(
            name=name,
            description=by_name[name]["description"],
            inputSchema=by_name[name]["parameters"],
            annotations=_READ_ONLY,
        )
        for name in _FINANCE_AGENT_READ_TOOLS
    ]


@server.list_tools()
async def _list_tools() -> List[types.Tool]:
    return _finance_agent_tools() + [tool for tool, _ in _ENGINE_TOOLS.values()]


async def _run_rolled_back(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    async with db_manager.async_engine.connect() as conn:
        outer = await conn.begin()
        session = AsyncSession(bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint")
        try:
            if name in _ENGINE_TOOLS:
                return await _ENGINE_TOOLS[name][1](args, session)
            return await _get_finance_agent()._execute_tool(name, args, session, {"source": "mcp"})
        finally:
            await session.close()
            await outer.rollback()


@server.call_tool()
async def _call_tool(name: str, arguments: Dict[str, Any]) -> List[types.TextContent]:
    if name not in _FINANCE_AGENT_READ_TOOLS and name not in _ENGINE_TOOLS:
        raise ValueError(f"未知或未开放的工具: {name}")
    logger.info(f"[mcp] call {name} args={json.dumps(arguments, ensure_ascii=False, default=str)}")
    result = await _run_rolled_back(name, arguments)
    return [types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False, default=str))]


session_manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)


class _BearerAuth:
    def __init__(self, app: ASGIApp, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            got = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(got, self.expected):
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


async def _handle(scope: Scope, receive: Receive, send: Send) -> None:
    await session_manager.handle_request(scope, receive, send)


def mcp_enabled() -> bool:
    return bool(settings.MCP_BEARER_TOKEN.strip()) and not settings.is_trial_mode


def build_mcp_app() -> ASGIApp:
    return _BearerAuth(_handle, settings.MCP_BEARER_TOKEN.strip())


@asynccontextmanager
async def mcp_lifespan():
    async with session_manager.run():
        logger.info(f"Read-only MCP endpoint mounted at /mcp ({len(_FINANCE_AGENT_READ_TOOLS) + len(_ENGINE_TOOLS)} tools)")
        yield
