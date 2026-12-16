"""仿真运行管理、不定数量跨层对比、ALX 导出下载与实跑结果上传解析路由。"""

from __future__ import annotations

import json
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine.exporters import export_bundles_to_alx_sqlite, export_case_to_alx_excel
from engine.orchestrator import run_fast_loop, run_monte_carlo
from engine.parsers.alx_results import parse_alx_results_dir
from engine.reconcile import compare_run_snapshots
from engine.storage.models import ProjectRow, SimulationRunRow
from engine.storage.repository import load_bundle_from_db, save_alx_run_to_db, save_fast_loop_run_to_db
from web.api.config import AppConfig
from web.api.deps import get_app_config, get_db_session, get_job_manager
from web.api.jobs import JobManager

router = APIRouter(tags=["runs"])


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
        progress(35.0, "正在执行厂际-车间-末端三层跨层闭环求解")
        res = run_fast_loop(
            bundle,
            max_iters=req.max_iters,
            seed=req.seed,
            info_delay_weeks=req.info_delay_weeks,
            shopfloor_overrides=req.shopfloor_overrides,
            validate_contracts=True,
            max_vrp_seconds_per_wave=1,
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
        mc = run_monte_carlo(
            bundle,
            n_replications=req.n_replications,
            base_seed=req.base_seed,
            demand_cv=req.demand_cv,
            max_iters=req.max_iters,
            info_delay_weeks=req.info_delay_weeks,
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
    fmt: Literal["xlsx", "sqlite"] = Query(default="xlsx"),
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

    out_path = out_dir / f"{project_id}_{safe_sid}.xlsx"
    export_case_to_alx_excel(bundle, out_path)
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
