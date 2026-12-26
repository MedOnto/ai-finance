from __future__ import annotations

import asyncio
import json
from uuid import uuid4

from models.config import settings
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine, Dict, Optional

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from zoneinfo import ZoneInfo

from models.analysis import MonthlyReport


class TaskScheduler:
    def __init__(self, *, redis=None) -> None:
        self._redis = redis
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._running = False
        self._async_tasks: Dict[str, asyncio.Task] = {}

    def schedule(self, task_id: str, cron: str, handler: Callable, *, run_on_start: bool = True) -> None:
        interval = self._parse_cron(cron)
        self._tasks[task_id] = {
            "task_id": task_id,
            "cron": cron,
            "interval": interval,
            "handler": handler,
            "run_on_start": run_on_start,
            "last_run": 0,
        }
        logger.info(f"TaskScheduler: scheduled task '{task_id}' with cron '{cron}' (interval={interval}s)")

    def cancel(self, task_id: str) -> bool:
        if task_id in self._tasks:
            del self._tasks[task_id]
            if task_id in self._async_tasks:
                self._async_tasks[task_id].cancel()
                del self._async_tasks[task_id]
            logger.info(f"TaskScheduler: cancelled task '{task_id}'")
            return True
        return False

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        logger.info("TaskScheduler: started")

        for task_id, task_info in self._tasks.items():
            self._async_tasks[task_id] = asyncio.create_task(
                self._run_periodic(task_id, task_info)
            )

    async def stop(self) -> None:
        self._running = False
        tasks = list(self._async_tasks.values())
        for async_task in tasks:
            async_task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._async_tasks.clear()
        logger.info("TaskScheduler: stopped")

    async def _run_periodic(self, task_id: str, task_info: Dict[str, Any]) -> None:
        interval = task_info["interval"]
        handler = task_info["handler"]

        if not task_info.get("run_on_start", True):
            try:
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                return

        while self._running:
            try:
                if self._redis is None and settings.scheduler_requires_redis:
                    raise RuntimeError("Redis unavailable for distributed job scheduling")
                if self._redis is not None:
                    mode = settings.DEPLOYMENT_MODE
                    center = settings.TRIAL_CENTER_ID if settings.is_trial_mode else "group"
                    key = f"finance:scheduler:{mode}:{center}:{task_id}"
                    if not await self._redis.set(f"{key}:lease", str(uuid4()), nx=True, ex=int(interval)):
                        await asyncio.sleep(interval)
                        continue
                task_info["last_started_at"] = datetime.now(timezone.utc).isoformat()
                async with asyncio.timeout(interval):
                    if asyncio.iscoroutinefunction(handler):
                        await handler()
                    else:
                        handler()
                task_info["last_run"] = asyncio.get_event_loop().time()
                task_info["last_finished_at"] = datetime.now(timezone.utc).isoformat()
                task_info["last_result"] = "ok"
                if self._redis is not None:
                    await self._redis.set(f"{key}:status", json.dumps(self.job_status()[task_id]), ex=2 * int(interval))
            except asyncio.CancelledError:
                break
            except Exception as e:
                task_info["last_finished_at"] = datetime.now(timezone.utc).isoformat()
                task_info["last_result"] = "failed"
                logger.error(f"TaskScheduler: task '{task_id}' error: {e}")

            await asyncio.sleep(interval)

    def job_status(self) -> dict:
        return {
            task_id: {
                "last_started_at": info.get("last_started_at"),
                "last_finished_at": info.get("last_finished_at"),
                "result": info.get("last_result", "pending"),
            }
            for task_id, info in self._tasks.items()
        }

    async def shared_job_status(self) -> dict:
        status = self.job_status()
        if self._redis is None:
            return status
        mode = settings.DEPLOYMENT_MODE
        center = settings.TRIAL_CENTER_ID if settings.is_trial_mode else "group"
        ids = list(status)
        if not ids:
            return status
        try:
            values = await self._redis.mget([f"finance:scheduler:{mode}:{center}:{task}:status" for task in ids])
        except Exception:
            return status
        for task, value in zip(ids, values):
            if value and status[task]["result"] == "pending":
                status[task] = json.loads(value)
        return status

    @staticmethod
    def _cron_field_is_int(field: str) -> bool:
        if field == "*":
            return False
        try:
            int(field)
            return True
        except ValueError:
            return False

    def _parse_cron(self, cron: str) -> float:
        mapping = {
            "every_minute": 60,
            "every_5_minutes": 300,
            "every_hour": 3600,
            "every_6_hours": 21600,
            "every_day": 86400,
            "every_week": 604800,
            "every_month": 2592000,
        }

        if cron in mapping:
            return mapping[cron]

        try:
            parts = cron.split()
            if len(parts) == 5:
                minute, hour, _day, _month, dow = parts
                if self._cron_field_is_int(dow):
                    return mapping["every_week"]
                if hour == "*" and minute == "0":
                    return mapping["every_hour"]
                if self._cron_field_is_int(minute) and self._cron_field_is_int(hour) and dow == "*":
                    return mapping["every_day"]
                return mapping["every_day"]
        except Exception:
            pass

        return 3600


# v12.0: 财务管理 5/8/10/12 日截点报告自动化
# 设计哲学 #2 引擎原生执行：截点报告由系统自动出具

# 截点类型定义
CUTOFF_TYPES = {
    5: {
        "code": "monthly_5",
        "name": "单体报表",
        "report_type": "monthly_5",
        "trigger_hour": 2,
    },
    8: {
        "code": "monthly_8",
        "name": "月度经营分析报告",
        "report_type": "monthly_8",
        "trigger_hour": 2,
    },
    10: {
        "code": "monthly_10",
        "name": "集团合并报表",
        "report_type": "monthly_10",
        "trigger_hour": 2,
    },
    12: {
        "code": "monthly_12",
        "name": "数据定稿（触发经营分析引擎）",
        "report_type": "monthly_12",
        "trigger_hour": 2,
    },
}


async def get_cutoff_status(db: AsyncSession, period: Optional[str] = None) -> Dict[str, Any]:
    period = period or datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")
    ids = {day: f"RPT-{period}-{day:02d}" for day in CUTOFF_TYPES}
    rows = await db.scalars(select(MonthlyReport).where(MonthlyReport.id.in_(ids.values())))
    reports = {row.id: row for row in rows}
    return {
        "period": period,
        "cutoffs": [
            {
                "day": day,
                "code": info["code"],
                "name": info["name"],
                "report_type": info["report_type"],
                "trigger_hour": info["trigger_hour"],
                "status": "generated" if ids[day] in reports else "pending",
                "report_id": ids[day] if ids[day] in reports else None,
                "generated_at": reports[ids[day]].created_at if ids[day] in reports else None,
            }
            for day, info in CUTOFF_TYPES.items()
        ],
    }


async def auto_generate_at_cutoff(day: int, period: Optional[str] = None) -> Dict[str, Any]:
    """截点报告自动出具（D2 决策：Asia/Shanghai 02:00 触发）

    Args:
        day: 5 / 8 / 10 / 12
        period: 期间 YYYY-MM（默认当月）

    Returns:
        {success, period, day, report_id, ...}
    """
    if day not in CUTOFF_TYPES:
        return {"success": False, "error": f"未定义截点 {day}"}

    if period is None:
        period = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m")

    info = CUTOFF_TYPES[day]
    logger.info(f"[截点自动化] {period} 第 {day} 日 {info['name']} 开始自动出具")

    try:
        # 1. 调用 report engine 出具报告
        from engines.report_engine import ReportEngine
        from models.database import db_manager

        engine = ReportEngine()
        async with db_manager.async_session_factory.begin() as db:
            result = await engine.generate_at_cutoff(period=period, report_type=info["report_type"], db=db)
            if not result.get("success"):
                raise RuntimeError(result.get("error") or "截点报告出具失败")
            report_id = result["report_id"]

        # 2. 12 日截点：触发经营分析引擎
        if day == 12 and result["created"]:
            try:
                from engines.business_analysis import BusinessAnalysisEngine
                async with db_manager.async_session_factory.begin() as db:
                    analyzer = BusinessAnalysisEngine()
                    await analyzer.run_quarterly_review(period=period, db=db)
            except Exception as e:
                logger.warning(f"经营分析引擎触发失败（12 日截点）: {e}")

        return {
            "success": True,
            "period": period,
            "day": day,
            "code": info["code"],
            "name": info["name"],
            "report_id": report_id,
            "generated_at": datetime.now().isoformat(),
        }
    except Exception as e:
        logger.error(f"截点 {day} 日自动出具失败: {e}")
        return {"success": False, "period": period, "day": day, "error": str(e)}


async def cutoff_daily_checker() -> None:
    """Check hourly and catch up on the same cutoff day after 02:00 Shanghai time."""
    today = datetime.now(ZoneInfo("Asia/Shanghai"))
    info = CUTOFF_TYPES.get(today.day)
    if info and today.hour >= info["trigger_hour"]:
        await auto_generate_at_cutoff(today.day, today.strftime("%Y-%m"))
