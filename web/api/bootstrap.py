"""工作区自动发现、内置示例库按需载入与规范工程库幂等同步（严格零案例硬编码）。"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.parsers.alx_results import parse_alx_results_dir
from engine.scenario_loader import load_case_scenario
from engine.storage.models import ProjectRow
from engine.storage.repository import init_project_db, save_alx_run_to_db, sync_case_to_db
from web.api.config import AppConfig, resolve_examples_dir


def _match_run_folder_to_scenario(folder_name: str, scenario_map: dict[str, str]) -> str:
    """通用匹配 runs/ 子目录名到工程内的 scenario_id（不依赖固定案例名）。"""
    low = folder_name.strip().lower()
    # scenario_map: yaml_stem -> scenario_id
    for stem, sid in scenario_map.items():
        if low == stem.lower() or low == sid.lower():
            return sid
    for stem, sid in scenario_map.items():
        if stem.lower().startswith(low) or low in stem.lower() or low in sid.lower():
            return sid
    return folder_name


def _count_csv_data_rows(csv_path: Path) -> int:
    if not csv_path.is_file():
        return 0
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fp:
        reader = csv.reader(fp)
        rows = sum(1 for _ in reader)
    return max(0, rows - 1)


def _find_candidate_run_dirs(
    cfg: AppConfig,
    cdir: Path,
    project_id: str,
    allow_single_root_runs_fallback: bool = False,
) -> list[Path]:
    local_runs_dir = cdir / "runs"
    norm_sim_dir = cfg.runs_dir / project_id / "outputs" / "sim"
    candidate_run_dirs: list[Path] = []
    if local_runs_dir.is_dir():
        candidate_run_dirs.extend(sorted([d for d in local_runs_dir.iterdir() if d.is_dir()]))
    elif norm_sim_dir.is_dir():
        candidate_run_dirs.extend(sorted([d for d in norm_sim_dir.iterdir() if d.is_dir()]))
    elif allow_single_root_runs_fallback and cfg.runs_dir.is_dir():
        candidate_run_dirs.extend(
            sorted([d for d in cfg.runs_dir.iterdir() if d.is_dir() and any(d.glob("*.xlsx"))])
        )
    return [d for d in candidate_run_dirs if any(d.glob("*.xlsx"))]


def import_case_dir_to_db(
    cfg: AppConfig,
    cdir: Path,
    include_demo_runs: bool = True,
    allow_single_root_runs_fallback: bool = False,
) -> dict[str, Any]:
    """将单个声明式案例包目录（含可选实跑结果）幂等导入规范工程库。"""
    manifest_raw = yaml.safe_load((cdir / "case.yaml").read_text(encoding="utf-8")) or {}
    project_id = str(manifest_raw.get("case_id") or cdir.name)
    scen_dir = cdir / "scenarios"
    scen_files = sorted(scen_dir.glob("*.yaml")) if scen_dir.is_dir() else []
    scen_names = [sf.stem for sf in scen_files] or ["baseline"]

    sync_case_to_db(cdir, cfg.project_db, scenario_names=scen_names)

    stem_to_sid: dict[str, str] = {}
    for sname in scen_names:
        bundle = load_case_scenario(cdir, sname)
        stem_to_sid[sname] = bundle.scenario_id

    runs_imported = 0
    if include_demo_runs:
        for rdir in _find_candidate_run_dirs(
            cfg, cdir, project_id, allow_single_root_runs_fallback=allow_single_root_runs_fallback
        ):
            sid = _match_run_folder_to_scenario(rdir.name, stem_to_sid)
            metrics = parse_alx_results_dir(rdir, scenario_id=sid)
            run_id = f"RUN_ALX_{project_id}_{rdir.name}"
            save_alx_run_to_db(
                cfg.project_db,
                project_id=project_id,
                scenario_id=sid,
                metrics=metrics,
                run_id=run_id,
                backend="ALX_SIM",
            )
            runs_imported += 1

    return {
        "project_id": project_id,
        "scenarios": list(stem_to_sid.values()),
        "runs_imported": runs_imported,
    }


def sync_workspace_to_db(cfg: AppConfig) -> dict[str, Any]:
    """扫描工作区一级工程 ``cases/*/case.yaml`` 与 ``runs/*``，幂等入库。"""
    init_project_db(cfg.project_db).dispose()
    synced_projects: list[dict[str, Any]] = []

    if not cfg.cases_dir.is_dir():
        return {"synced_projects": [], "runs_imported": 0}

    case_dirs = sorted([p.parent for p in cfg.cases_dir.glob("*/case.yaml")])
    runs_imported = 0
    allow_fallback = len(case_dirs) == 1

    for cdir in case_dirs:
        res = import_case_dir_to_db(
            cfg,
            cdir,
            include_demo_runs=True,
            allow_single_root_runs_fallback=allow_fallback,
        )
        runs_imported += int(res["runs_imported"])
        synced_projects.append({"project_id": res["project_id"], "scenarios": res["scenarios"]})

    return {"synced_projects": synced_projects, "runs_imported": runs_imported}


def list_available_examples(cfg: AppConfig) -> list[dict[str, Any]]:
    """扫描示例库目录 ``cases/examples/*/case.yaml``，返回可按需载入的内置示例清单。"""
    ex_root = resolve_examples_dir(cfg)
    if not ex_root.is_dir():
        return []

    engine = init_project_db(cfg.project_db)
    try:
        with Session(engine) as session:
            loaded_ids = set(session.scalars(select(ProjectRow.project_id)).all())
    finally:
        engine.dispose()

    items: list[dict[str, Any]] = []
    for manifest_path in sorted(ex_root.glob("*/case.yaml")):
        cdir = manifest_path.parent
        raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        project_id = str(raw.get("case_id") or cdir.name)
        scen_dir = cdir / "scenarios"
        scen_count = len(list(scen_dir.glob("*.yaml"))) if scen_dir.is_dir() else 0
        base_dir = cdir / "base"
        demo_dirs = _find_candidate_run_dirs(cfg, cdir, project_id, allow_single_root_runs_fallback=False)
        items.append(
            {
                "example_id": cdir.name,
                "project_id": project_id,
                "description": str(raw.get("description") or project_id),
                "horizon_weeks": int(raw.get("horizon_weeks") or 0),
                "currency": str(raw.get("currency") or "CNY"),
                "scenario_count": max(1, scen_count),
                "site_count": _count_csv_data_rows(base_dir / "sites.csv"),
                "sku_count": _count_csv_data_rows(base_dir / "products.csv"),
                "has_demo_runs": len(demo_dirs) > 0,
                "demo_runs_count": len(demo_dirs),
                "already_loaded": project_id in loaded_ids,
            }
        )
    return items


def load_example_project(
    cfg: AppConfig,
    example_id: str,
    include_demo_runs: bool = True,
) -> dict[str, Any]:
    """按需将内置示例库中的指定示例工程导入规范工程库。"""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", example_id):
        raise ValueError(f"非法示例编号: {example_id}")
    ex_root = resolve_examples_dir(cfg)
    cdir = ex_root / example_id
    if not (cdir / "case.yaml").is_file():
        raise FileNotFoundError(f"示例工程不存在: {example_id}")

    init_project_db(cfg.project_db).dispose()
    res = import_case_dir_to_db(
        cfg,
        cdir,
        include_demo_runs=include_demo_runs,
        allow_single_root_runs_fallback=False,
    )
    return {
        "example_id": example_id,
        "project_id": res["project_id"],
        "scenarios": res["scenarios"],
        "runs_imported": res["runs_imported"],
    }
