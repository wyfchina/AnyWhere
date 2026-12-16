"""FastAPI 依赖注入辅助工具（SQLAlchemy 会话与配置读取）。"""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from engine.storage.repository import init_project_db
from web.api.config import AppConfig
from web.api.jobs import JobManager


def get_app_config(request: Request) -> AppConfig:
    return request.app.state.config


def get_job_manager(request: Request) -> JobManager:
    return request.app.state.job_manager


def get_db_engine(request: Request) -> Engine:
    cfg: AppConfig = request.app.state.config
    return init_project_db(cfg.project_db)


def get_db_session(request: Request) -> Iterator[Session]:
    engine = get_db_engine(request)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()
