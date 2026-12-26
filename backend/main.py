from contextlib import asynccontextmanager, nullcontext
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from loguru import logger
from starlette.routing import Route
import sys

from models.config import settings
from models.database import init_db, db_manager
from api import api_router, public_router
from mcp_server import build_mcp_app, mcp_enabled, mcp_lifespan
from websocket import router as ws_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.remove()
    logger.add(
        sys.stderr,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="INFO",
    )
    logger.info("Starting system...")

    if settings.DEPLOYMENT_MODE.strip().lower() in {"trial", "prod"} and (
        len(settings.SECRET_KEY) < 32 or settings.SECRET_KEY == "your-secret-key-here"
    ):
        raise RuntimeError("试用及生产环境需要配置至少 32 个字符的独立 JWT 签名密钥")
    if settings.is_trial_mode and not settings.TRIAL_CENTER_ID.strip():
        raise RuntimeError("试用环境需要配置中心")
    await init_db()
    logger.info("Database initialized")

    # ── v12.2: 可选启动 seed（开发环境 SEED_ON_START=True 时自动填充演示数据） ──
    if settings.is_trial_mode and settings.SEED_ON_START:
        logger.warning(
            "DEPLOYMENT_MODE=trial 且 SEED_ON_START=True：请改用 "
            "`python -m seed.seed_trial_pack`，禁止启动时跑全量演示 seed"
        )
    elif settings.SEED_ON_START:
        try:
            from seed.seed_all import seed_all
            if settings.SEED_FORCE_RELOAD:
                logger.warning("SEED_FORCE_RELOAD=True, clearing all data and re-seeding...")
            logger.info("Running seed_all (SEED_ON_START=True)...")
            await seed_all(force_reload=settings.SEED_FORCE_RELOAD)
            logger.info("Seed completed successfully")
        except Exception as e:
            logger.warning(f"Seed failed (non-fatal): {e}")

    # ── Ontology initialization ──
    try:
        from ontology.instances import get_instance_manager
        from ontology.events import get_event_bus, setup_default_subscribers
        from ontology.search import init_search_engine
        from ontology.consistency_check import OntologyConsistencyChecker
        from models.database import db_manager

        # Initialize instance manager with DB session
        inst_mgr = get_instance_manager()
        async with db_manager.async_session_factory() as session:
            await inst_mgr.load_from_db(session)
        logger.info(f"Ontology instances loaded: {len(inst_mgr._object_instances)} objects, {len(inst_mgr._relation_instances)} relations")

        # Initialize event bus (session will be injected per-request via API)
        event_bus = get_event_bus()
        setup_default_subscribers()
        logger.info("Ontology event bus initialized")

        # Initialize graph store (Memory + optional Neo4j dual-write) then hydrate
        from storage.runtime import init_graph_store
        from ontology.graph_query import OntologyGraphQuery, set_graph_query
        from ontology.graph_projection import hydrate_from_instances

        neo4j_driver = getattr(db_manager, "neo4j_driver", None)
        store = await init_graph_store(neo4j_driver=neo4j_driver, database=settings.NEO4J_DATABASE)
        await hydrate_from_instances(inst_mgr, store=store)
        gq = OntologyGraphQuery(inst_mgr, store=store)
        set_graph_query(gq)
        from ontology.decision_recorder import get_decision_recorder

        async with db_manager.async_session_factory() as session:
            loaded = await get_decision_recorder().hydrate_from_db(session, store=store)
        logger.info(
            f"Graph query initialized (store={type(store).__name__}, "
            f"Neo4j: {'connected' if neo4j_driver else 'not available'}, "
            f"decisions={loaded})"
        )

        # Initialize search engine with ES
        es_client = getattr(db_manager, 'es_client', None)
        init_search_engine(es_client)
        if es_client:
            from ontology.search import get_search_engine
            await get_search_engine().ensure_index()
        logger.info(f"Search engine initialized (ES: {'connected' if es_client else 'not available'})")

        # Run startup consistency check
        checker = OntologyConsistencyChecker()
        issues = checker.check_all()
        if issues:
            logger.warning(f"Ontology consistency check found {len(issues)} issues")
            for issue in issues[:5]:
                logger.warning(f"  [{issue.severity}] {issue.message}")
        else:
            logger.info("Ontology consistency check passed")
    except Exception as e:
        logger.warning(f"Ontology initialization partial failure: {e}")

    # ── Register scheduled tasks ──
    scheduler = None
    try:
        from services.scheduler import TaskScheduler, cutoff_daily_checker
        from engines.alert_monitor import AlertMonitorEngine
        from services.trial_budget import scan_trial_overspend

        scheduler = TaskScheduler(redis=db_manager.redis_client)
        alert_engine = AlertMonitorEngine()

        async def _run_daily_alert_scan():
            async with db_manager.async_session_factory() as db:
                try:
                    await alert_engine.daily_scan(db)
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise

        async def _run_trial_scan():
            async with db_manager.async_session_factory.begin() as db:
                await scan_trial_overspend(db)

        async def _run_auto_escalate():
            async with db_manager.async_session_factory() as db:
                try:
                    await alert_engine.auto_escalate_timeout_alerts(
                        db, center_id=settings.TRIAL_CENTER_ID if settings.is_trial_mode else None,
                    )
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise

        async def _run_predictive_scan():
            async with db_manager.async_session_factory() as db:
                try:
                    await alert_engine.predictive_scan(db)
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise

        async def _run_due_reminders():
            from services.due_reminder import scan_due_reminders
            async with db_manager.async_session_factory.begin() as db:
                await scan_due_reminders(db)

        scheduler.schedule("auto_escalate", "every_hour", _run_auto_escalate)
        scheduler.schedule("due_reminder", "every_day", _run_due_reminders)
        if settings.is_trial_mode:
            scheduler.schedule("trial_overspend_scan", "every_hour", _run_trial_scan)
        else:
            scheduler.schedule("report_cutoff", "every_hour", cutoff_daily_checker)
            # Full scans wait one interval so dev restarts (uvicorn --reload) do not rescan every time
            scheduler.schedule("daily_alert_scan", "every_day", _run_daily_alert_scan, run_on_start=False)
            scheduler.schedule("predictive_scan", "every_week", _run_predictive_scan, run_on_start=False)

        await scheduler.start()
        app.state.scheduler = scheduler
        logger.info("Scheduled tasks registered")
    except Exception as e:
        logger.warning(f"Failed to register scheduled tasks: {e}")

    logger.info("system started successfully")
    async with (mcp_lifespan() if mcp_enabled() else nullcontext()):
        yield

    if scheduler is not None:
        try:
            await scheduler.stop()
        except Exception as e:
            logger.warning(f"Scheduler stop failed: {e}")

    await db_manager.close_all()
    logger.info("system shutdown complete")


app = FastAPI(
    title="集团财务管理AI原生一体化系统",
    description="基于本体驱动的集团财务管理AI原生一体化系统，涵盖预算编制、费用报销、预警监控、经营分析、PDCA复盘、报表出具等全流程",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from api.trial import enforce_trial_routes, router as trial_router

app.include_router(trial_router, prefix="/api")
app.include_router(public_router, dependencies=[Depends(enforce_trial_routes)])
app.include_router(api_router, dependencies=[Depends(enforce_trial_routes)])
app.include_router(ws_router, dependencies=[Depends(enforce_trial_routes)])

if mcp_enabled():
    app.router.routes.append(Route("/mcp", endpoint=build_mcp_app(), methods=["GET", "POST", "DELETE"]))


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse(url="/docs")


@app.get("/api", include_in_schema=False)
async def api_root():
    return RedirectResponse(url="/docs")
