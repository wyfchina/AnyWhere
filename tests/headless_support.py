"""Phase 3 / 3.3：CLI / SDK / MCP 三套端到端测试的共享夹具工具。

* 真实案例 ``cases/benchmarks/bm_t1_single_chain`` 的 ``base/`` 缺 ``production_shift_tiers.csv``，
  因此统一在**临时副本**中补 DEFAULT 阶梯行；``cases/`` 只读目录本身不被改动；
* 含 ERROR 输入（``order_qty = -5``）与不可行输入（需求 × 1000 + 强制全额履约）同样走临时副本；
* 有状态批跑夹具用**临时 project DB + 临时 cases_dir**（``sync_workspace_to_db`` 导入后
  ``confirm_scenario_inputs`` 确认），**绝不指向** ``output/project.sqlite``。
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CASE_SOURCE = ROOT / "cases" / "benchmarks" / "bm_t1_single_chain"
CASE_NAME = CASE_SOURCE.name

#: 与 3.2 验收一致的 NO 配置（30 天 × 6 期）
SOLVE_CONFIG: dict[str, Any] = {"period_days": 30, "num_periods": 6, "time_limit_seconds": 60.0}

#: 不可行夹具配置（需求 × 1000 且禁止缺货）
INFEASIBLE_CONFIG: dict[str, Any] = {
    "period_days": 30,
    "num_periods": 6,
    "time_limit_seconds": 60.0,
    "allow_unmet_demand": False,
}

TIER_COLUMNS = (
    "line_id",
    "base_shifts",
    "max_shifts",
    "hours_per_shift_month",
    "calibrated_effective_cap_ratio",
    "extra_shift_fixed_cost_cny_per_month",
    "max_overtime_hours_per_month",
    "overtime_cost_cny_per_hour",
    "subcontract_allowed",
    "subcontract_max_units_per_month",
    "subcontract_premium_cny_per_unit",
)

_TIER_ROW_SUFFIX = ("1", "3", "160.0", "1.0", "1000.0", "40.0", "50.0", "True", "0.0", "0.0")


def _write_shift_tiers(case_dir: Path) -> None:
    """按 ``production_lines.csv`` 的产线补 DEFAULT 班次阶梯行。"""
    lines_csv = case_dir / "base" / "production_lines.csv"
    line_ids = [
        row.split(",")[0].strip()
        for row in lines_csv.read_text(encoding="utf-8").splitlines()[1:]
        if row.strip()
    ]
    rows = [",".join(TIER_COLUMNS)]
    for line_id in line_ids:
        rows.append(",".join([line_id, *_TIER_ROW_SUFFIX]))
    (case_dir / "base" / "production_shift_tiers.csv").write_text(
        "\n".join(rows) + "\n", encoding="utf-8"
    )


def _rewrite_order_qty(case_dir: Path, transform: Any) -> None:
    path = case_dir / "base" / "customer_demand_orders.csv"
    frame = pd.read_csv(path, keep_default_na=True)
    frame["order_qty"] = transform(frame["order_qty"].astype(float))
    frame.to_csv(path, index=False, encoding="utf-8")


def make_case_copy(target: Path) -> Path:
    """真实案例的临时副本 + 班次阶梯夹具。"""
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(CASE_SOURCE, target)
    _write_shift_tiers(target)
    return target


def make_error_case(target: Path) -> Path:
    """含 1 个 ``ERROR``（``order_qty = -5``）的临时副本。"""
    case_dir = make_case_copy(target)
    path = case_dir / "base" / "customer_demand_orders.csv"
    frame = pd.read_csv(path, keep_default_na=True)
    frame.loc[0, "order_qty"] = -5.0
    frame.to_csv(path, index=False, encoding="utf-8")
    return case_dir


def make_infeasible_case(target: Path) -> Path:
    """不可行临时副本（需求 × 1000，配合 ``allow_unmet_demand=False``）。"""
    case_dir = make_case_copy(target)
    _rewrite_order_qty(case_dir, lambda series: series * 1000.0)
    return case_dir


def make_project_config(case_dir: Path, base: Path) -> Any:
    """临时工程库 + 临时案例库的 ``AppConfig``（不指向 ``output/project.sqlite``）。"""
    from web.api.config import AppConfig

    cases_dir = base / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(case_dir, cases_dir / case_dir.name, dirs_exist_ok=True)

    return AppConfig(
        root_dir=ROOT,
        project_db=base / "project.sqlite",
        cases_dir=cases_dir,
        runs_dir=base / "runs",
        exports_dir=base / "exports",
        ui_dist_dir=base / "ui_dist",
        auto_bootstrap=True,
        routing_cache_db=base / "routing_cache.sqlite",
        headless_state_db=base / "headless_state.sqlite",
        headless_max_concurrency=2,
        headless_enabled=True,
    )


def sync_and_confirm(cfg: Any) -> tuple[str, str]:
    """导入案例到临时工程库并确认输入版本，返回 ``(project_id, scenario_id)``。

    必须在**最后一次** ``sync_workspace_to_db`` 之后调用（否则运行硬门禁会判 ``DATA_CHANGED``）。
    """
    from engine.run_gate import confirm_scenario_inputs
    from web.api.bootstrap import sync_workspace_to_db

    synced = sync_workspace_to_db(cfg)
    assert synced["synced_projects"], "临时案例未导入工程库"
    project = synced["synced_projects"][0]
    project_id = str(project["project_id"])
    scenario_id = str(project["scenarios"][0])
    decision = confirm_scenario_inputs(cfg.project_db, project_id, scenario_id)
    assert decision.passed, f"夹具输入版本确认失败：{decision.to_dict()}"
    return project_id, scenario_id


def prepare_project(case_dir: Path, base: Path) -> tuple[Any, str, str]:
    """临时工程库 + 已确认输入版本（无 lifespan 场景，如 CLI 子进程）。"""
    cfg = make_project_config(case_dir, base)
    project_id, scenario_id = sync_and_confirm(cfg)
    return cfg, project_id, scenario_id
