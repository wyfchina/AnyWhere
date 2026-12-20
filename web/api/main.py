"""Anylo FastAPI 应用主入口（支持独立 API 服务及托管已构建的前端静态包）。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from web.api.bootstrap import sync_workspace_to_db
from web.api.config import AppConfig, get_config
from web.api.jobs import JobManager
from web.api.routers import (
    analytics,
    des,
    governance,
    jobs,
    projects,
    reports,
    routing,
    runs,
    simio,
    sop,
    studio,
    twin,
)


def create_app(config: AppConfig | None = None) -> FastAPI:
    """构建并返回配置完整的 FastAPI 实例（支持测试环境注入隔离配置）。"""
    cfg = config or get_config()

    @asynccontextmanager
    async def _lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        app_instance.state.config = cfg
        jm = JobManager(cfg.project_db)
        app_instance.state.job_manager = jm
        if cfg.auto_bootstrap:
            sync_workspace_to_db(cfg)
        try:
            yield
        finally:
            jm.shutdown()

    app = FastAPI(
        title="Anylo Cross-Layer Workbench API",
        version="0.4.1",
        description="基于规范工程库 project.sqlite 的厂际-车间-末端跨层仿真分析工作台后端服务",
        lifespan=_lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:4173",
            "http://127.0.0.1:4173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    api_router = APIRouter(prefix="/api")

    @api_router.get("/health")
    def health_check() -> dict[str, str]:
        return {"status": "ok", "version": app.version}

    api_router.include_router(projects.router)
    api_router.include_router(runs.router)
    api_router.include_router(analytics.router)
    api_router.include_router(studio.router)
    api_router.include_router(reports.router)
    api_router.include_router(jobs.router)
    api_router.include_router(simio.router)
    api_router.include_router(twin.router)
    api_router.include_router(sop.router)
    api_router.include_router(routing.router)
    api_router.include_router(des.router)
    api_router.include_router(governance.router)

    app.include_router(api_router)

    # 若 web/ui/dist 已完成构建，则静态托管 SPA 资源
    ui_dist = cfg.ui_dist_dir
    if ui_dist.is_dir() and (ui_dist / "index.html").is_file():
        assets_dir = ui_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="ui-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = ui_dist / full_path
            if full_path and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(ui_dist / "index.html")

    return app


app = create_app()
