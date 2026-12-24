"""仿真运行管理、不定数量跨层对比、ALX 导出下载与实跑结果上传解析路由。"""

from __future__ import annotations

import json
import shutil
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.exporters import export_bundles_to_alx_sqlite, export_case_to_alx_excel
from engine.exporters.alx_inventory_policy import AlxPolicyExportBlocked, sidecar_path_for
from engine.orchestrator import run_fast_loop, run_monte_carlo
from engine.parsers.alx_results import parse_alx_results_dir
from engine.reconcile import compare_run_snapshots
from engine.routing import CachedRoutingService, GraphHopperProvider, OsrmProvider
from engine.storage.models import ProjectRow, ScenarioRow, SimulationRunRow
from engine.storage.repository import (
    load_bundle_from_db,
    load_inventory_policy_config,
    save_alx_run_to_db,
    save_fast_loop_run_to_db,
)
from web.api.bootstrap import _match_run_folder_to_scenario
from web.api.config import AppConfig
from web.api.deps import get_app_config, get_db_session, get_job_manager
from web.api.jobs import JobManager

router = APIRouter(tags=["runs"])


def _production_routing_service(cfg: AppConfig) -> CachedRoutingService:
    return CachedRoutingService(
        cache_db_path=cfg.routing_cache_db or (cfg.root_dir / "output" / "routing_cache.sqlite"),
        graphhopper=GraphHopperProvider(cfg.graphhopper_url, timeout=60.0, health_timeout=5.0),
        osrm=OsrmProvider(cfg.osrm_url),
        require_real_road=True,
        cache_namespace=cfg.routing_cache_namespace,
    )


class CompareRunsRequest(BaseModel):
    run_ids: list[str] = Field(min_length=1)
    benchmark_run_id: str | None = None
    mode: Literal["union", "intersection"] = "union"
    scope: Literal["all", "interplant", "shopfloor", "lastmile", "coupled"] = "all"
    currency: Literal["USD", "CNY"] = "USD"
    cny_per_usd: float = Field(default=7.2, gt=0.0)


class FastLoopRequest(BaseModel):
    project_id: str
    scenario_id: str
    max_iters: int = Field(default=4, ge=1, le=10)
    seed: int = 42
    info_delay_weeks: int = Field(default=1, ge=0, le=8)
    shopfloor_overrides: dict[str, Any] | None = None


class MonteCarloRequest(BaseModel):
    project_id: str
    scenario_id: str
    n_replications: int = Field(default=10, ge=2, le=100)
    base_seed: int = 100
    demand_cv: float = Field(default=0.10, ge=0.0, le=0.5)
    max_iters: int = Field(default=2, ge=1, le=5)
    info_delay_weeks: int = Field(default=1, ge=0, le=8)


def _row_to_run_snapshot(row: SimulationRunRow) -> dict[str, Any]:
    sjson = json.loads(row.summary_json or "{}")
    return {
        "run_id": row.run_id,
        "project_id": row.project_id,
        "scenario_id": row.scenario_id,
        "backend": row.backend,
        "scope": sjson.get("scope", "coupled"),
        "native_currency": sjson.get("native_currency", "CNY" if row.backend.startswith("L1") else "USD"),
        "seed": row.seed,
        "iter_no": row.iter_no,
        "status": row.status,
        "converged": row.converged,
        "source_dir": row.source_dir,
        "capabilities": sjson.get("capabilities", []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "summary": sjson,
    }


@router.get("/runs")
def list_runs(
    project_id: str | None = None,
    scope: str | None = None,
    backend: str | None = None,
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    stmt = select(SimulationRunRow).order_by(SimulationRunRow.created_at.desc())
    if project_id:
        stmt = stmt.where(SimulationRunRow.project_id == project_id)
    if backend:
        stmt = stmt.where(SimulationRunRow.backend == backend)

    rows = session.scalars(stmt).all()
    items: list[dict[str, Any]] = []
    for r in rows:
        snap = _row_to_run_snapshot(r)
        if scope and scope != "all" and snap["scope"] != scope and snap["scope"] != "coupled":
            continue
        items.append(
            {
                "run_id": snap["run_id"],
                "project_id": snap["project_id"],
                "scenario_id": snap["scenario_id"],
                "backend": snap["backend"],
                "scope": snap["scope"],
                "native_currency": snap["native_currency"],
                "status": snap["status"],
                "converged": snap["converged"],
                "capabilities": snap["capabilities"],
                "parsed_files_count": len(snap["summary"].get("parsed_files", [])),
                "created_at": snap["created_at"],
            }
        )
    return {"runs": items}


@router.get("/runs/{run_id}")
def get_run_detail(run_id: str, session: Session = Depends(get_db_session)) -> dict[str, Any]:
    row = session.get(SimulationRunRow, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"未找到运行记录: {run_id}")
    return _row_to_run_snapshot(row)


@router.post("/runs/compare")
def compare_runs_endpoint(
    req: CompareRunsRequest,
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    rows_by_id: dict[str, SimulationRunRow] = {}
    for rid in req.run_ids:
        row = session.get(SimulationRunRow, rid)
        if row is None:
            raise HTTPException(status_code=404, detail=f"未找到运行记录: {rid}")
        rows_by_id[rid] = row

    snapshots = [_row_to_run_snapshot(rows_by_id[rid]) for rid in req.run_ids]
    cny_rate = req.cny_per_usd
    if snapshots:
        proj = session.get(ProjectRow, snapshots[0]["project_id"])
        if proj is not None and req.cny_per_usd == 7.2:
            cny_rate = float(proj.cny_per_usd)

    return compare_run_snapshots(
        snapshots,
        benchmark_run_id=req.benchmark_run_id,
        mode=req.mode,
        scope=req.scope,
        currency=req.currency,
        cny_per_usd=cny_rate,
    )


@router.post("/runs/fast-loop")
def trigger_fast_loop(
    req: FastLoopRequest,
    cfg: AppConfig = Depends(get_app_config),
    jm: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    try:
        load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    def _task(progress: Any) -> dict[str, Any]:
        progress(15.0, "从工程库加载标准化场景数据包")
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
        routing_service = _production_routing_service(cfg)
        progress(35.0, "正在执行厂际-车间-末端三层跨层闭环求解")
        res = run_fast_loop(
            bundle,
            max_iters=req.max_iters,
            seed=req.seed,
            info_delay_weeks=req.info_delay_weeks,
            shopfloor_overrides=req.shopfloor_overrides,
            validate_contracts=True,
            max_vrp_seconds_per_wave=1,
            routing_service=routing_service,
            routing_mode=cfg.routing_provider,
        )
        progress(85.0, "保存全链路台账与四段式归因至工程库")
        rid = save_fast_loop_run_to_db(cfg.project_db, req.project_id, req.scenario_id, res, backend="L1_FAST")
        return {
            "run_id": rid,
            "scenario_id": req.scenario_id,
            "converged": res.converged,
            "iterations": len(res.iterations),
            "summary": res.summary,
        }

    return jm.submit_job("fast_loop", req.project_id, req.scenario_id, _task, initial_message="快循环求解任务已提交")


@router.post("/runs/monte-carlo")
def trigger_monte_carlo(
    req: MonteCarloRequest,
    cfg: AppConfig = Depends(get_app_config),
    jm: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    try:
        load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    def _task(progress: Any) -> dict[str, Any]:
        progress(15.0, f"加载场景并准备 {req.n_replications} 次随机实验")
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
        routing_service = _production_routing_service(cfg)
        mc = run_monte_carlo(
            bundle,
            n_replications=req.n_replications,
            base_seed=req.base_seed,
            demand_cv=req.demand_cv,
            max_iters=req.max_iters,
            info_delay_weeks=req.info_delay_weeks,
            routing_service=routing_service,
            routing_mode=cfg.routing_provider,
        )
        progress(95.0, "整理 P10/P50/P90/P95 分位统计")
        return {
            "scenario_id": mc.scenario_id,
            "n_replications": mc.n_replications,
            "converged_count": mc.converged_count,
            "demand_cv": mc.demand_cv,
            "metrics_stats": mc.metrics_stats,
            "replications": mc.replications,
        }

    return jm.submit_job("monte_carlo", req.project_id, req.scenario_id, _task, initial_message="蒙特卡洛实验已提交")


@router.get("/projects/{project_id}/scenarios/{scenario_id}/export-alx")
def export_alx_scenario(
    project_id: str,
    scenario_id: str,
    fmt: Literal["xlsx", "sqlite", "policy_sources"] = Query(default="xlsx"),
    cfg: AppConfig = Depends(get_app_config),
) -> FileResponse:
    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    out_dir = cfg.exports_dir / "alx_exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_sid = "".join(c if c.isalnum() or c in "-_" else "_" for c in scenario_id)

    if fmt == "sqlite":
        out_path = out_dir / f"{project_id}_{safe_sid}.db"
        tpl_db = cfg.root_dir / "data" / "alx_export_template" / "sim" / "shock_disruption.db"
        export_bundles_to_alx_sqlite([bundle], out_path, template_db=tpl_db if tpl_db.is_file() else None)
        return FileResponse(out_path, filename=out_path.name, media_type="application/octet-stream")

    # 库存策略配置随导出生效（口径见 engine/exporters/alx_inventory_policy.py）
    policy_config = load_inventory_policy_config(cfg.project_db, project_id, scenario_id)
    out_path = out_dir / f"{project_id}_{safe_sid}.xlsx"
    try:
        export_case_to_alx_excel(bundle, out_path, policy_config=policy_config)
    except AlxPolicyExportBlocked as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "ALX 导出被阻断：存在 ALX 无等价映射的库存策略配置（未静默改成 MinMax）",
                "blockers": exc.blockers,
            },
        ) from exc

    if fmt == "policy_sources":
        src_path = sidecar_path_for(out_path)
        return FileResponse(src_path, filename=src_path.name, media_type="text/csv; charset=utf-8")

    return FileResponse(
        out_path,
        filename=out_path.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/projects/{project_id}/scenarios/{scenario_id}/import-alx-results")
async def import_alx_results(
    project_id: str,
    scenario_id: str,
    files: list[UploadFile] = File(...),
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    if session.get(ProjectRow, project_id) is None:
        raise HTTPException(status_code=404, detail=f"未找到工程: {project_id}")
    if not files:
        raise HTTPException(status_code=400, detail="请至少上传一个 .xlsx 或 .zip 文件")

    stage_dir = cfg.exports_dir / "alx_uploads" / f"{project_id}_{uuid.uuid4().hex[:8]}"
    stage_dir.mkdir(parents=True, exist_ok=True)

    try:
        for uf in files:
            fname = Path(uf.filename or "upload.bin").name
            dst = stage_dir / fname
            with dst.open("wb") as f:
                shutil.copyfileobj(uf.file, f)
            if fname.lower().endswith(".zip"):
                with zipfile.ZipFile(dst, "r") as zf:
                    for member in zf.infolist():
                        if member.is_dir() or not member.filename.lower().endswith(".xlsx"):
                            continue
                        bname = Path(member.filename).name
                        if not bname or bname.startswith("~$"):
                            continue
                        with zf.open(member, "r") as src, (stage_dir / bname).open("wb") as out_f:
                            shutil.copyfileobj(src, out_f)
                dst.unlink(missing_ok=True)

        metrics = parse_alx_results_dir(stage_dir, scenario_id=scenario_id)
        run_id = save_alx_run_to_db(
            cfg.project_db,
            project_id=project_id,
            scenario_id=scenario_id,
            metrics=metrics,
            backend="ALX_SIM",
        )
        return {
            "run_id": run_id,
            "project_id": project_id,
            "scenario_id": scenario_id,
            "capabilities": metrics.capabilities,
            "parsed_files": metrics.parsed_files,
            "total_cost": metrics.total_cost,
        }
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ScanAlxDirRequest(BaseModel):
    dir_path: str | None = None
    scan_all_subdirs: bool = False


def _collect_scenario_stem_map(
    cfg: AppConfig,
    project_id: str,
    case_dir: str | None,
    session: Session,
) -> dict[str, str]:
    stem_map: dict[str, str] = {}
    scen_rows = session.scalars(select(ScenarioRow).where(ScenarioRow.project_id == project_id)).all()
    for sr in scen_rows:
        stem_map[sr.scenario_name] = sr.scenario_id
        stem_map[sr.scenario_id] = sr.scenario_id
    cpath = Path(case_dir) if case_dir else (cfg.cases_dir / project_id)
    scen_dir = cpath / "scenarios"
    if scen_dir.is_dir():
        for sf in sorted(scen_dir.glob("*.yaml")):
            stem_map.setdefault(sf.stem, sf.stem)
    return stem_map


def _discover_alx_result_dirs(
    cfg: AppConfig,
    project_id: str,
    case_dir: str | None,
    stem_map: dict[str, str],
) -> tuple[str, list[dict[str, Any]]]:
    norm_sim_dir = cfg.runs_dir / project_id / "outputs" / "sim"
    cpath = Path(case_dir) if case_dir else (cfg.cases_dir / project_id)
    roots_to_scan = [norm_sim_dir, cpath / "runs", cfg.runs_dir / project_id / "sim"]

    seen_resolved: set[Path] = set()
    candidates: list[Path] = []
    for root in roots_to_scan:
        if not root.is_dir():
            continue
        if any(f for f in root.glob("*.xlsx") if not f.name.startswith("~$")):
            rp = root.resolve()
            if rp not in seen_resolved:
                seen_resolved.add(rp)
                candidates.append(root)
        for sub in sorted([d for d in root.iterdir() if d.is_dir()]):
            if any(f for f in sub.glob("*.xlsx") if not f.name.startswith("~$")):
                rp = sub.resolve()
                if rp not in seen_resolved:
                    seen_resolved.add(rp)
                    candidates.append(sub)

    items: list[dict[str, Any]] = []
    for d in candidates:
        xlsxs = [f for f in d.glob("*.xlsx") if not f.name.startswith("~$")]
        latest_ts = max((f.stat().st_mtime for f in xlsxs), default=0.0)
        latest_iso = (
            datetime.fromtimestamp(latest_ts, tz=timezone.utc).isoformat(timespec="seconds")
            if latest_ts > 0
            else ""
        )
        try:
            rel = d.resolve().relative_to(cfg.root_dir.resolve()).as_posix()
        except ValueError:
            rel = str(d.resolve())
        items.append(
            {
                "path": str(d.resolve()),
                "rel_path": rel,
                "folder_name": d.name,
                "xlsx_count": len(xlsxs),
                "latest_mtime": latest_iso,
                "suggested_scenario_id": _match_run_folder_to_scenario(d.name, stem_map),
            }
        )
    return str(norm_sim_dir), items


@router.get("/projects/{project_id}/alx-output-dirs")
def list_alx_output_dirs(
    project_id: str,
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """自动扫描工程默认 ALX 实跑导出目录，返回可用结果文件夹与推荐场景映射。"""
    proj = session.get(ProjectRow, project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail=f"未找到工程: {project_id}")
    stem_map = _collect_scenario_stem_map(cfg, project_id, proj.case_dir, session)
    default_root, dirs = _discover_alx_result_dirs(cfg, project_id, proj.case_dir, stem_map)
    return {
        "project_id": project_id,
        "default_root": default_root,
        "directories": dirs,
    }


@router.post("/projects/{project_id}/scenarios/{scenario_id}/scan-alx-dir")
def scan_alx_result_dir(
    project_id: str,
    scenario_id: str,
    req: ScanAlxDirRequest,
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    """一键扫描本地 ALX 导出文件夹（单个或批量子目录），自动解析并幂等入库。"""
    proj = session.get(ProjectRow, project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail=f"未找到工程: {project_id}")

    raw_dir = (req.dir_path or "").strip()
    if raw_dir:
        cand = Path(raw_dir)
        target_dir = cand if cand.is_absolute() else (cfg.root_dir / cand)
    else:
        target_dir = cfg.runs_dir / project_id / "outputs" / "sim"

    if not target_dir.is_dir():
        raise HTTPException(status_code=400, detail=f"未找到指定结果目录: {target_dir}")

    stem_map = _collect_scenario_stem_map(cfg, project_id, proj.case_dir, session)
    known_scenarios = set(stem_map.values())

    dirs_to_parse: list[tuple[Path, str]] = []
    if req.scan_all_subdirs:
        subdirs = [
            sub
            for sub in sorted([d for d in target_dir.iterdir() if d.is_dir()])
            if any(f for f in sub.glob("*.xlsx") if not f.name.startswith("~$"))
        ]
        if subdirs:
            for sub in subdirs:
                matched = _match_run_folder_to_scenario(sub.name, stem_map)
                eff_sid = matched if matched in known_scenarios else scenario_id
                dirs_to_parse.append((sub, eff_sid))
        elif any(f for f in target_dir.glob("*.xlsx") if not f.name.startswith("~$")):
            dirs_to_parse.append((target_dir, scenario_id))
    else:
        if any(f for f in target_dir.glob("*.xlsx") if not f.name.startswith("~$")):
            dirs_to_parse.append((target_dir, scenario_id))
        else:
            # 若选中的是父级目录但未勾选批量，回退尝试扫描其中含 .xlsx 的子目录
            subdirs = [
                sub
                for sub in sorted([d for d in target_dir.iterdir() if d.is_dir()])
                if any(f for f in sub.glob("*.xlsx") if not f.name.startswith("~$"))
            ]
            if len(subdirs) == 1:
                dirs_to_parse.append((subdirs[0], scenario_id))
            elif subdirs:
                raise HTTPException(
                    status_code=400,
                    detail=f"目录 {target_dir.name} 下包含 {len(subdirs)} 个子结果集，请指定具体子目录或启用批量扫描",
                )

    if not dirs_to_parse:
        raise HTTPException(status_code=400, detail=f"目录 {target_dir} 中未发现可用的 ALX .xlsx 结果文件")

    imported_runs: list[dict[str, Any]] = []
    try:
        for rdir, eff_sid in dirs_to_parse:
            metrics = parse_alx_results_dir(rdir, scenario_id=eff_sid)
            rid = f"RUN_ALX_{project_id}_{rdir.name}"
            save_alx_run_to_db(
                cfg.project_db,
                project_id=project_id,
                scenario_id=eff_sid,
                metrics=metrics,
                run_id=rid,
                backend="ALX_SIM",
            )
            imported_runs.append(
                {
                    "run_id": rid,
                    "scenario_id": eff_sid,
                    "folder_name": rdir.name,
                    "parsed_files": metrics.parsed_files,
                    "capabilities": metrics.capabilities,
                    "total_cost": metrics.total_cost,
                }
            )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    first = imported_runs[0]
    return {
        "project_id": project_id,
        "scenario_id": scenario_id,
        "run_id": first["run_id"],
        "parsed_files": first["parsed_files"],
        "capabilities": first["capabilities"],
        "total_cost": first["total_cost"],
        "imported_count": len(imported_runs),
        "imported_runs": imported_runs,
    }
