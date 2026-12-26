from agents.base import BaseAgent, ToolCapableBaseAgent, register, get_all, get
from agents.finance_agent import FinanceAgent

AgentRegistry = type("AgentRegistry", (), {"register": register, "get_all": get_all, "get": get})

__all__ = [
    "BaseAgent",
    "ToolCapableBaseAgent",
    "AgentRegistry",
    "register",
    "get_all",
    "get",
    "FinanceAgent"
]
