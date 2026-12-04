import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import (
    routes_a2a,
    routes_agent,
    routes_auth,
    routes_batches,
    routes_bgm,
    routes_clients,
    routes_dashboard,
    routes_drama,
    routes_edge,
    routes_license,
    routes_products,
    routes_smart_edit,
    routes_tasks,
    routes_templates,
)
from app.core.config import get_settings
from app.core.database import get_session_factory, init_db
from app.services.audio_library_catalog import seed_builtin_sfx_tracks
from app.services.auth_service import CloudAuthEnforcementMiddleware, seed_default_admin_user
from app.services.drama_audio_service import seed_builtin_bgm_tracks
from app.services.license_guard import LicenseEnforcementMiddleware, license_guard
from app.services.seed_templates import seed_default_templates
from app.services.short_drama_skill_engine import recover_orphaned_agent_runs
from app.services.us_tiktok_compliance import seed_us_tiktok_risk_policy_kb
from app.services.worker import worker_instance

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
)
logger = logging.getLogger(__name__)


def create_app(start_worker: bool = True) -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if settings.auto_create_tables:
            await init_db()
        factory = get_session_factory()
        async with factory() as db:
            await seed_default_templates(db)
            await seed_builtin_bgm_tracks(db)
            await seed_builtin_sfx_tracks(db)
            await seed_default_admin_user(db)
            await seed_us_tiktok_risk_policy_kb(db)
            await recover_orphaned_agent_runs(db)
        if start_worker:
            await worker_instance.start()
            await license_guard.start_background_loop()
        yield
        if start_worker:
            await license_guard.stop_background_loop()
            await worker_instance.stop()

    app = FastAPI(
        title="电商 AI 视频批量制作系统",
        description="基于 Nano Banana 2.1 + Omni Flash 1.2 + 本地 FFmpeg 混剪的低成本电商短视频批量生产平台",
        version="1.0.0",
        lifespan=lifespan,
    )

    # 中间件按栈顺序包裹（最后添加的在最外层）：确保 CORS 头始终附加到 401/402/403 拦截响应上
    app.add_middleware(LicenseEnforcementMiddleware)
    app.add_middleware(CloudAuthEnforcementMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 挂载本地存储目录以供前端预览商品图、首尾关键帧与最终成片
    app.mount("/media", StaticFiles(directory=str(settings.storage_root)), name="media")

    app.include_router(routes_auth.router)
    app.include_router(routes_clients.router)
    app.include_router(routes_dashboard.router)
    app.include_router(routes_products.router)
    app.include_router(routes_templates.router)
    app.include_router(routes_tasks.router)
    app.include_router(routes_batches.router)
    app.include_router(routes_drama.router)
    app.include_router(routes_bgm.router)
    app.include_router(routes_agent.router)
    app.include_router(routes_smart_edit.router)
    app.include_router(routes_a2a.router)
    app.include_router(routes_edge.router)
    app.include_router(routes_license.router)

    @app.get("/health")
    async def health():
        return {"status": "ok", "mock_ai_mode": settings.mock_ai_mode}

    return app


app = create_app(start_worker=True)
