"""Web 后端路径与运行环境配置（支持环境变量覆盖与测试隔离）。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


@dataclass
class AppConfig:
    """FastAPI 应用运行时配置。"""

    root_dir: Path
    project_db: Path
    cases_dir: Path
    runs_dir: Path
    exports_dir: Path
    ui_dist_dir: Path
    auto_bootstrap: bool = True
    examples_dir: Path | None = None
    routing_cache_db: Path | None = None
    graphhopper_url: str = "http://127.0.0.1:8989"
    osrm_url: str = "http://127.0.0.1:5000"
    routing_provider: str = "auto"
    routing_cache_namespace: str = "china-corridor-geofabrik-2026-12-20-gh9.0-flex-v1"


def resolve_examples_dir(cfg: AppConfig) -> Path:
    """解析内置示例库根目录（默认 ``<cases_dir>/examples``）。"""
    return cfg.examples_dir if cfg.examples_dir is not None else (cfg.cases_dir / "examples")


def get_config() -> AppConfig:
    """从环境变量或仓库默认路径构建 ``AppConfig``。"""
    db_raw = os.environ.get("ANYLO_PROJECT_DB")
    cases_raw = os.environ.get("ANYLO_CASES_DIR")
    runs_raw = os.environ.get("ANYLO_RUNS_DIR")
    exports_raw = os.environ.get("ANYLO_EXPORTS_DIR")
    ui_raw = os.environ.get("ANYLO_UI_DIST_DIR")
    rcache_raw = os.environ.get("ANYLO_ROUTING_CACHE_DB")
    examples_raw = os.environ.get("ANYLO_EXAMPLES_DIR")

    project_db = Path(db_raw) if db_raw else ROOT_DIR / "output" / "project.sqlite"
    return AppConfig(
        root_dir=ROOT_DIR,
        project_db=project_db,
        cases_dir=Path(cases_raw) if cases_raw else ROOT_DIR / "cases",
        runs_dir=Path(runs_raw) if runs_raw else ROOT_DIR / "output" / "alx",
        exports_dir=Path(exports_raw) if exports_raw else ROOT_DIR / "output" / "web_exports",
        ui_dist_dir=Path(ui_raw) if ui_raw else ROOT_DIR / "web" / "ui" / "dist",
        auto_bootstrap=os.environ.get("ANYLO_AUTO_BOOTSTRAP", "1") != "0",
        examples_dir=Path(examples_raw) if examples_raw else None,
        routing_cache_db=Path(rcache_raw) if rcache_raw else ROOT_DIR / "output" / "routing_cache.sqlite",
        graphhopper_url=os.environ.get("ANYLO_GRAPHHOPPER_URL", "http://127.0.0.1:8989"),
        osrm_url=os.environ.get("ANYLO_OSRM_URL", "http://127.0.0.1:5000"),
        routing_provider=os.environ.get("ANYLO_ROUTING_PROVIDER", "auto"),
        routing_cache_namespace=os.environ.get(
            "ANYLO_ROUTING_CACHE_NAMESPACE", "china-corridor-geofabrik-2026-12-20-gh9.0-flex-v1"
        ),
    )
