import asyncio
from collections.abc import Awaitable

from fastapi import APIRouter, Request, Response
from sqlalchemy import text
from models.database import get_db, db_manager
from models.schemas import APIResponse
from models.config import settings

router = APIRouter()

_LLM_PLACEHOLDER_KEYS = frozenset({"", "your-api-key-here", "your-llm-api-key"})


def _llm_status() -> str:
    key = settings.LLM_API_KEY or ""
    return "mock" if key in _LLM_PLACEHOLDER_KEYS else "configured"


async def _ping_neo4j() -> str:
    if not db_manager.neo4j_driver:
        return "disabled"
    try:
        await db_manager.neo4j_driver.verify_connectivity()
        return "ok"
    except Exception as e:
        return f"degraded: {str(e)[:50]}"


async def _ping_redis() -> str:
    if not db_manager.redis_client:
        return "disabled"
    try:
        await db_manager.redis_client.ping()
        return "ok"
    except Exception as e:
        return f"degraded: {str(e)[:50]}"


async def _ping_elasticsearch() -> str:
    if not db_manager.es_client:
        return "disabled"
    try:
        ok = await db_manager.es_client.ping()
        return "ok" if ok else "degraded: ping returned false"
    except Exception as e:
        return f"degraded: {str(e)[:50]}"


async def _bounded_probe(probe: Awaitable[str]) -> str:
    try:
        return (await asyncio.wait_for(probe, timeout=3)).partition(":")[0]
    except TimeoutError:
        return "degraded"


async def _ping_mysql() -> str:
    try:
        async with db_manager.async_session_factory() as session:
            await session.execute(text("SELECT 1"))
        return "ok"
    except Exception:
        return "degraded"


@router.get("/health", response_model=APIResponse)
async def health_check(request: Request, response: Response):
    deps = {
        "database": "unknown",
        "neo4j": "unknown",
        "redis": "unknown",
        "elasticsearch": "unknown",
        "llm": _llm_status(),
    }

    keys = ["database", "neo4j", "redis", "elasticsearch"]
    checks = await asyncio.gather(*(
        _bounded_probe(probe) for probe in (_ping_mysql(), _ping_neo4j(), _ping_redis(), _ping_elasticsearch())
    ))
    deps.update(zip(keys, checks))
    scheduler = getattr(request.app.state, "scheduler", None)
    jobs = {}
    if scheduler:
        shared_status = getattr(scheduler, "shared_job_status", None)
        jobs = await shared_status() if shared_status else scheduler.job_status()

    info = {
        "deployment_mode": settings.DEPLOYMENT_MODE,
        "ai_write": "enabled" if settings.ai_write_enabled else "disabled",
        "trial_center_id": settings.TRIAL_CENTER_ID if settings.is_trial_mode else None,
        "jobs": jobs,
    }

    ready = deps["database"] == "ok"
    if settings.is_trial_mode:
        ready = ready and all(jobs.get(job, {}).get("result") == "ok"
                              for job in ("trial_overspend_scan", "auto_escalate"))
    if not ready:
        response.status_code = 503
    all_ok = ready and "degraded" not in deps.values()

    return APIResponse(
        success=all_ok,
        message="healthy" if all_ok else "degraded",
        data={**deps, **info},
    )


@router.get("/health/ping", response_model=APIResponse)
async def ping():
    return APIResponse(success=True, message="pong")
