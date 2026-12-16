"""工作区自动发现与规范工程库幂等同步（严格零案例硬编码）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from engine.parsers.alx_results import parse_alx_results_dir
from engine.scenario_loader import load_case_scenario
from engine.storage.repository import init_project_db, save_alx_run_to_db, sync_case_to_db
from web.api.config import AppConfig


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


def sync_workspace_to_db(cfg: AppConfig) -> dict[str, Any]:
    """扫描 ``cases/*/case.yaml`` 与 ``runs/*``，幂等入库。"""
    init_project_db(cfg.project_db).dispose()
    synced_projects: list[dict[str, Any]] = []

    if not cfg.cases_dir.is_dir():
        return {"synced_projects": [], "runs_imported": 0}

    case_dirs = sorted([p.parent for p in cfg.cases_dir.glob("*/case.yaml")])
    runs_imported = 0

    for cdir in case_dirs:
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

        # 按优先级扫描每个案例的 ALX SIM 实跑输出目录：
        # 1) 案例自含 <case_dir>/runs/；2) 规范多案例目录 <runs_dir>/<project_id>/outputs/sim/*；
        # 3) 单案例沙盘/测试夹具直挂在 cfg.runs_dir/*/*.xlsx
        local_runs_dir = cdir / "runs"
        norm_sim_dir = cfg.runs_dir / project_id / "outputs" / "sim"
        candidate_run_dirs: list[Path] = []
        if local_runs_dir.is_dir():
            candidate_run_dirs.extend(sorted([d for d in local_runs_dir.iterdir() if d.is_dir()]))
        elif norm_sim_dir.is_dir():
            candidate_run_dirs.extend(sorted([d for d in norm_sim_dir.iterdir() if d.is_dir()]))
        elif len(case_dirs) == 1 and cfg.runs_dir.is_dir():
            candidate_run_dirs.extend(
                sorted([d for d in cfg.runs_dir.iterdir() if d.is_dir() and any(d.glob("*.xlsx"))])
            )

        for rdir in candidate_run_dirs:
            if not any(rdir.glob("*.xlsx")):
                continue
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

        synced_projects.append({"project_id": project_id, "scenarios": list(stem_to_sid.values())})

    return {"synced_projects": synced_projects, "runs_imported": runs_imported}
