"""阶段 S2 18 个月月度 S&OP FastAPI 路由（``/api/sop/*``，双模同源 + 代表周标定 + ALX 导出）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from engine.erp import export_sop_plan_for_erp_review, run_erp_circuit_breaker
from engine.exporters import export_sop_to_alx_gfa_excel, export_sop_to_alx_no_excel
from engine.parsers import parse_alx_no_results, reconcile_sop_mode_a_vs_b
from engine.sop import (
    FirmWorkOrderLock,
    MonthlyActualRecord,
    PreviousPlanBaseline,
    SolverPreference,
    SopRunConfig,
    SopStrategyPreset,
    TimeGranularity,
    apply_monthly_snapshot_to_sop,
    build_sop_data_package,
    evaluate_plan_vs_actual,
    probe_available_solvers,
    run_representative_week_calibration,
)
from engine.sop.contracts import OperationalSnapshot
from engine.sop.no_adapter import (
    compare_sop_strategies_via_no,
    diagnose_sop_infeasibility_via_no,
    solve_sop_plan_via_no,
)
from engine.storage.repository import load_bundle_from_db
from web.api.config import AppConfig
from web.api.deps import get_app_config
from web.api.run_gate import enforce_run_gate

router = APIRouter(prefix="/sop", tags=["sop"])


class SopPlanRequest(BaseModel):
    project_id: str
    scenario_id: str
    horizon_months: int = Field(default=18, ge=1, le=36)
    granularity: TimeGranularity = "monthly_18"
    demand_version: str = "CONSENSUS"
    strategy: SopStrategyPreset = "mip_optimal"
    compare_all: bool = True
    calibrated_line_ratios: dict[str, float] = Field(default_factory=dict)
    run_calibration: bool = False
    snapshot: OperationalSnapshot | None = None
    frozen_months: int = Field(default=0, ge=0, le=12)
    slushy_months: int = Field(default=0, ge=0, le=12)
    churn_penalty_cny_per_unit: float = Field(default=0.0, ge=0.0)
    firm_work_orders: list[FirmWorkOrderLock] = Field(default_factory=list)
    previous_plan_baseline: PreviousPlanBaseline | None = None
    solver_preference: SolverPreference = "AUTO"
    mip_gap: float = Field(default=0.005, ge=0.0, le=0.5)
    time_limit_seconds: float = Field(default=120.0, gt=0.0, le=3600.0)
    strict_hard_constraints: bool = False
    require_full_demand_fulfillment: bool = False


class SopCalibrateRequest(BaseModel):
    project_id: str
    scenario_id: str
    horizon_months: int = Field(default=18, ge=1, le=36)
    demand_version: str = "CONSENSUS"
    target_month_id: str | None = None
    seed: int = 42


class SopExportAlxRequest(BaseModel):
    project_id: str
    scenario_id: str
    export_type: Literal["NO", "GFA"] = "NO"
    horizon_months: int = Field(default=18, ge=1, le=36)
    demand_version: str = "CONSENSUS"
    include_existing_dcs: bool = True
    calibrated_line_ratios: dict[str, float] = Field(default_factory=dict)


class SopReconcileAlxNoRequest(BaseModel):
    project_id: str
    scenario_id: str
    no_path: str | None = None
    iteration: int = Field(default=1, ge=1)
    horizon_months: int = Field(default=18, ge=1, le=36)
    demand_version: str = "CONSENSUS"
    mode_b_strategy: SopStrategyPreset = "mip_optimal"


def _discover_no_result_sources(cfg: AppConfig, project_id: str | None = None) -> list[dict[str, Any]]:
    candidates: list[Path] = []

    def _collect_no_root(no_root: Path) -> None:
        if not no_root.is_dir():
            return
        if any(f for f in no_root.glob("*.xlsx") if not f.name.startswith("~$")):
            candidates.append(no_root)
        for sub in sorted(no_root.iterdir()):
            if sub.is_dir():
                candidates.append(sub)

    if project_id:
        _collect_no_root(cfg.root_dir / "output" / "alx" / project_id / "outputs" / "no")
    else:
        alx_root = cfg.root_dir / "output" / "alx"
        if alx_root.is_dir():
            for case_dir in sorted(alx_root.iterdir()):
                _collect_no_root(case_dir / "outputs" / "no")

    alx_runs_root = cfg.root_dir / "output" / "sop" / "alx_no_runs"
    if alx_runs_root.is_dir():
        for sub in sorted(alx_runs_root.iterdir()):
            if sub.is_dir():
                candidates.append(sub)

    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for p in candidates:
        if not p.exists():
            continue
        xlsx_files = sorted(f.name for f in p.glob("*.xlsx") if not f.name.startswith("~$"))
        if xlsx_files:
            try:
                rel = str(p.relative_to(cfg.root_dir)).replace("\\", "/")
            except ValueError:
                rel = str(p)
            if rel in seen:
                continue
            seen.add(rel)
            found.append({"label": p.name, "path": rel, "files": xlsx_files})
    return found


def _apply_line_ratios(pkg: Any, ratios: dict[str, float]) -> None:
    if not ratios or pkg.production_shift_tiers.empty:
        return
    df = pkg.production_shift_tiers
    for idx_r, row in df.iterrows():
        lid = str(row["line_id"])
        if lid in ratios:
            val = max(0.35, min(1.0, float(ratios[lid])))
            df.at[idx_r, "calibrated_effective_cap_ratio"] = round(val, 4)


@router.get("/meta")
def sop_meta(
    project_id: str = Query(...),
    scenario_id: str = Query(...),
    horizon_months: int = Query(default=18, ge=1, le=36),
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """返回指定工程场景的 S&OP 可用需求版本、增量契约表状态及已发现的本地 ALX NO 结果路径。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    pkg = build_sop_data_package(bundle, horizon_months=horizon_months)
    return {
        "project_id": project_id,
        "scenario_id": scenario_id,
        "horizon_months": horizon_months,
        "available_demand_versions": pkg.available_demand_versions,
        "derived_tables": pkg.derived_tables,
        "contract_counts": {
            "warehouse_capacities": int(len(pkg.warehouse_capacities)),
            "production_shift_tiers": int(len(pkg.production_shift_tiers)),
            "transport_capacity_pools": int(len(pkg.transport_capacity_pools)),
            "monthly_demand_plan": int(len(pkg.monthly_demand_plan)),
        },
        "available_alx_no_sources": _discover_no_result_sources(cfg, project_id=project_id),
        "available_solvers": probe_available_solvers(),
        "default_solver": "AUTO",
    }


@router.post("/plan")
def sop_run_plan(
    req: SopPlanRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """运行模式 B（OR-Tools 18 月 MIP）单策略或 4 策略一键比选。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    snapshot_meta: dict[str, Any] | None = None
    if req.snapshot is not None:
        bundle, pkg, snapshot_meta = apply_monthly_snapshot_to_sop(
            bundle,
            req.snapshot,
            horizon_months=req.horizon_months,
            demand_version=req.demand_version,
        )
    else:
        pkg = build_sop_data_package(
            bundle,
            horizon_months=req.horizon_months,
            demand_version=req.demand_version,
        )

    calibration_info: dict[str, Any] | None = None
    if req.run_calibration:
        cal = run_representative_week_calibration(
            bundle,
            sop_package=pkg,
            demand_version=req.demand_version,
            horizon_months=req.horizon_months,
        )
        pkg = cal["calibrated_package"]
        calibration_info = {
            "target_month_id": cal["target_month_id"],
            "shopfloor_calibration": cal["shopfloor_calibration"],
            "lastmile_calibration": cal["lastmile_calibration"],
            "sop_impact": cal["sop_impact"],
            "calibrated_line_ratios": cal["calibrated_line_ratios"],
        }

    _apply_line_ratios(pkg, req.calibrated_line_ratios)

    if req.compare_all:
        cmp_df, results = compare_sop_strategies_via_no(
            bundle=bundle,
            horizon_months=req.horizon_months,
            granularity=req.granularity,
            demand_version=req.demand_version,
            sop_package=pkg,
            frozen_months=req.frozen_months,
            slushy_months=req.slushy_months,
            churn_penalty_cny_per_unit=req.churn_penalty_cny_per_unit,
            firm_work_orders=req.firm_work_orders,
            previous_plan_baseline=req.previous_plan_baseline,
            solver_preference=req.solver_preference,
            mip_gap=req.mip_gap,
            time_limit_seconds=req.time_limit_seconds,
            strict_hard_constraints=req.strict_hard_constraints,
            require_full_demand_fulfillment=req.require_full_demand_fulfillment,
        )
        active = results[req.strategy]
        strategies_payload = {
            st: {
                "summary": res.summary,
                "cost_breakdown_cny": res.cost_breakdown_cny,
                "monthly_pnl": res.monthly_pnl_df.to_dict("records"),
                "heatmap": res.to_heatmap_records(),
                "stability_metrics": res.stability_metrics,
                "diagnostics": res.diagnostics,
                "iis_report": res.iis_report,
                "plan_baseline": res.to_previous_baseline(f"{req.scenario_id}_{st}").model_dump(),
            }
            for st, res in results.items()
        }
        return {
            "project_id": req.project_id,
            "scenario_id": req.scenario_id,
            "active_strategy": req.strategy,
            "comparison_table": cmp_df.to_dict("records"),
            "strategies": strategies_payload,
            "active_result": strategies_payload[req.strategy],
            "calibration": calibration_info,
            "snapshot_meta": snapshot_meta,
            "periods": [m.month_id for m in pkg.periods_monthly],
            "summary": active.summary,
        }

    res = solve_sop_plan_via_no(
        bundle=bundle,
        config=SopRunConfig(
            horizon_months=req.horizon_months,
            granularity=req.granularity,
            demand_version=req.demand_version,
            strategy=req.strategy,
            solver_preference=req.solver_preference,
            mip_gap=req.mip_gap,
            time_limit_seconds=req.time_limit_seconds,
            strict_hard_constraints=req.strict_hard_constraints,
            require_full_demand_fulfillment=req.require_full_demand_fulfillment,
            frozen_months=req.frozen_months,
            slushy_months=req.slushy_months,
            churn_penalty_cny_per_unit=req.churn_penalty_cny_per_unit,
            firm_work_orders=req.firm_work_orders,
            previous_plan_baseline=req.previous_plan_baseline,
        ),
        sop_package=pkg,
    )
    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "active_strategy": req.strategy,
        "comparison_table": [res.summary],
        "active_result": {
            "summary": res.summary,
            "cost_breakdown_cny": res.cost_breakdown_cny,
            "monthly_pnl": res.monthly_pnl_df.to_dict("records"),
            "heatmap": res.to_heatmap_records(),
            "stability_metrics": res.stability_metrics,
            "diagnostics": res.diagnostics,
            "iis_report": res.iis_report,
            "plan_baseline": res.to_previous_baseline(f"{req.scenario_id}_{req.strategy}").model_dump(),
        },
        "calibration": calibration_info,
        "snapshot_meta": snapshot_meta,
        "periods": [m.month_id for m in pkg.periods_monthly],
        "summary": res.summary,
    }


class SopDiagnoseIisRequest(BaseModel):
    project_id: str
    scenario_id: str
    horizon_months: int = Field(default=18, ge=1, le=36)
    granularity: TimeGranularity = "monthly_18"
    demand_version: str = "CONSENSUS"
    strategy: SopStrategyPreset = "mip_optimal"
    solver_preference: SolverPreference = "AUTO"
    require_full_demand_fulfillment: bool = True
    calibrated_line_ratios: dict[str, float] = Field(default_factory=dict)
    frozen_months: int = Field(default=0, ge=0, le=12)
    firm_work_orders: list[FirmWorkOrderLock] = Field(default_factory=list)
    previous_plan_baseline: PreviousPlanBaseline | None = None


@router.post("/diagnose-iis")
def sop_diagnose_iis(
    req: SopDiagnoseIisRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """在严格硬约束口径下执行不可行冲突核（IIS / Conflict Refiner）溯源并返回中文业务诊断。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    pkg = build_sop_data_package(
        bundle,
        horizon_months=req.horizon_months,
        demand_version=req.demand_version,
    )
    _apply_line_ratios(pkg, req.calibrated_line_ratios)
    report = diagnose_sop_infeasibility_via_no(
        bundle=bundle,
        config=SopRunConfig(
            horizon_months=req.horizon_months,
            granularity=req.granularity,
            demand_version=req.demand_version,
            strategy=req.strategy,
            solver_preference=req.solver_preference,
            strict_hard_constraints=True,
            require_full_demand_fulfillment=req.require_full_demand_fulfillment,
            frozen_months=req.frozen_months,
            firm_work_orders=req.firm_work_orders,
            previous_plan_baseline=req.previous_plan_baseline,
        ),
        sop_package=pkg,
    )
    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "strategy": req.strategy,
        **report,
    }


@router.post("/calibrate")
def sop_calibrate(
    req: SopCalibrateRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """抽取峰值代表周运行车间排程与末端 VRP/月台排队，返回标定参数及 18 个月传导对比。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    cal = run_representative_week_calibration(
        bundle=bundle,
        target_month_id=req.target_month_id,
        demand_version=req.demand_version,
        horizon_months=req.horizon_months,
        seed=req.seed,
    )
    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "target_month_id": cal["target_month_id"],
        "shopfloor_calibration": cal["shopfloor_calibration"],
        "lastmile_calibration": cal["lastmile_calibration"],
        "sop_impact": cal["sop_impact"],
        "calibrated_line_ratios": cal["calibrated_line_ratios"],
    }


@router.post("/export-alx")
def sop_export_alx(
    req: SopExportAlxRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """导出模式 A ALX 3.4.3 60 表 NO 或 33 表 GFA 工作簿。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    pkg = build_sop_data_package(
        bundle,
        horizon_months=req.horizon_months,
        demand_version=req.demand_version,
    )
    _apply_line_ratios(pkg, req.calibrated_line_ratios)

    out_dir = cfg.exports_dir / "sop"
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_scen = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in req.scenario_id)
    if req.export_type == "NO":
        fname = f"{req.project_id}_{safe_scen}_{req.horizon_months}m_NO.xlsx"
        out_path = export_sop_to_alx_no_excel(bundle, out_dir / fname, sop_package=pkg)
    else:
        fname = f"{req.project_id}_{safe_scen}_{req.horizon_months}m_GFA.xlsx"
        out_path = export_sop_to_alx_gfa_excel(
            bundle,
            out_dir / fname,
            sop_package=pkg,
            include_existing_dcs=req.include_existing_dcs,
        )

    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "export_type": req.export_type,
        "file_name": out_path.name,
        "file_path": str(out_path),
        "download_url": f"/api/sop/download/{out_path.name}",
    }


@router.get("/download/{file_name}")
def sop_download_export(
    file_name: str,
    cfg: AppConfig = Depends(get_app_config),
) -> FileResponse:
    """下载由 ``/api/sop/export-alx`` 生成的 NO/GFA Excel 文件。"""
    clean_name = Path(file_name).name
    fp = cfg.exports_dir / "sop" / clean_name
    if not fp.is_file():
        raise HTTPException(status_code=404, detail=f"导出文件不存在: {clean_name}")
    return FileResponse(
        path=fp,
        filename=clean_name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/reconcile-alx-no")
def sop_reconcile_alx_no(
    req: SopReconcileAlxNoRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """解析真实 ALX NO 结果工作簿并返回模式 A 热力图与模式 A/B 对账报告。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    raw_no_path = req.no_path
    if not raw_no_path:
        discovered = _discover_no_result_sources(cfg, project_id=req.project_id)
        if not discovered:
            raise HTTPException(status_code=404, detail="未检测到任何已导出的 ALX NO 结果目录")
        raw_no_path = str(discovered[0]["path"])

    raw_p = Path(raw_no_path)
    target = raw_p if raw_p.is_absolute() else (cfg.root_dir / raw_p)
    try:
        mode_a = parse_alx_no_results(target, bundle=bundle, iteration=req.iteration)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"ALX NO 结果解析失败: {exc}") from exc

    pkg = build_sop_data_package(
        bundle,
        horizon_months=req.horizon_months,
        demand_version=req.demand_version,
    )
    mode_b = solve_sop_plan_via_no(
        bundle,
        config=SopRunConfig(
            horizon_months=req.horizon_months,
            demand_version=req.demand_version,
            strategy=req.mode_b_strategy,
        ),
        sop_package=pkg,
    )
    reconciliation = reconcile_sop_mode_a_vs_b(mode_a, mode_b)
    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "mode_a": {
            "summary": mode_a.summary,
            "cost_breakdown_cny": mode_a.cost_breakdown_cny,
            "monthly_pnl": mode_a.monthly_pnl_df.to_dict("records"),
            "heatmap": mode_a.to_heatmap_records(),
        },
        "reconciliation": reconciliation,
    }


class SopErpCheckRequest(BaseModel):
    project_id: str
    scenario_id: str
    horizon_months: int = Field(default=18, ge=1, le=36)
    demand_version: str = "CONSENSUS"
    snapshot: OperationalSnapshot | dict[str, Any] | None = None
    firm_work_orders: list[dict[str, Any]] = Field(default_factory=list)


@router.post("/erp-check")
def sop_erp_check(
    req: SopErpCheckRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """执行 ERP 脏数据熔断与业务一致性 6 项门禁校验。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    pkg = build_sop_data_package(bundle, horizon_months=req.horizon_months, demand_version=req.demand_version)
    report = run_erp_circuit_breaker(
        bundle=bundle,
        snapshot=req.snapshot,
        firm_work_orders=req.firm_work_orders,
        sop_package=pkg,
    )
    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "report": report.to_dict(),
    }


@router.post("/export-erp-review")
def sop_export_erp_review(
    req: SopPlanRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """求解并导出供 ERP/TMS 人工复核签字的标准生产、调拨与运力 CSV/Excel 包。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    pkg = build_sop_data_package(bundle, horizon_months=req.horizon_months, demand_version=req.demand_version)
    _apply_line_ratios(pkg, req.calibrated_line_ratios)
    res = solve_sop_plan_via_no(
        bundle,
        config=SopRunConfig(
            horizon_months=req.horizon_months,
            granularity=req.granularity,
            demand_version=req.demand_version,
            strategy=req.strategy,
            frozen_months=req.frozen_months,
            slushy_months=req.slushy_months,
            churn_penalty_cny_per_unit=req.churn_penalty_cny_per_unit,
            firm_work_orders=req.firm_work_orders,
            previous_plan_baseline=req.previous_plan_baseline,
        ),
        sop_package=pkg,
    )
    out_dir = cfg.exports_dir / "sop"
    safe_scen = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in req.scenario_id)
    prefix = f"{req.project_id}_{safe_scen}_erp_review"
    paths = export_sop_plan_for_erp_review(res, out_dir, file_prefix=prefix)
    xlsx_path = paths["review_workbook_xlsx"]
    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "file_name": xlsx_path.name,
        "file_path": str(xlsx_path),
        "download_url": f"/api/sop/download/{xlsx_path.name}",
        "files": {k: str(v) for k, v in paths.items()},
    }


class SopPlanVsActualRequest(SopPlanRequest):
    actuals: list[MonthlyActualRecord] = Field(default_factory=list)
    simulate_actuals: bool = True
    seed: int = 42


@router.post("/plan-vs-actual")
def sop_plan_vs_actual(
    req: SopPlanVsActualRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """执行月度 Plan vs Actual 滚动偏差分析与下月参数校准建议。"""
    import numpy as np

    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    pkg = build_sop_data_package(bundle, horizon_months=req.horizon_months, demand_version=req.demand_version)
    _apply_line_ratios(pkg, req.calibrated_line_ratios)
    res = solve_sop_plan_via_no(
        bundle,
        config=SopRunConfig(
            horizon_months=req.horizon_months,
            granularity=req.granularity,
            demand_version=req.demand_version,
            strategy=req.strategy,
            frozen_months=req.frozen_months,
            slushy_months=req.slushy_months,
            churn_penalty_cny_per_unit=req.churn_penalty_cny_per_unit,
            firm_work_orders=req.firm_work_orders,
            previous_plan_baseline=req.previous_plan_baseline,
        ),
        sop_package=pkg,
    )

    actuals = list(req.actuals)
    if not actuals and req.simulate_actuals:
        rng = np.random.default_rng(req.seed)
        pnl_rows = res.monthly_pnl_df.head(3)
        tot_con_fr = float(res.cost_breakdown_cny.get("contract_transport_cny", 0.0))
        tot_con_pal = (
            max(1e-6, float(res.transport_load_df["contract_used_pallets"].sum()))
            if not res.transport_load_df.empty
            else 1.0
        )
        for idx_r, (_, row) in enumerate(pnl_rows.iterrows()):
            pid = str(row["period_id"])
            dem_factor = float(1.0 + rng.uniform(-0.08, 0.12))
            att_factor = float(0.89 if idx_r == 1 else rng.uniform(0.93, 1.01))
            line_map: dict[str, float] = {}
            if not res.plan_production_df.empty:
                sub = res.plan_production_df[res.plan_production_df["period_id"] == pid]
                for lid, grp in sub.groupby("line_id"):
                    # 其中一条产线模拟略低达产以演示自动校准建议
                    f_l = att_factor * (0.94 if str(lid).endswith("2") else 1.0)
                    line_map[str(lid)] = round(float(grp["planned_qty"].sum()) * f_l, 1)

            con_share = (
                float(
                    res.transport_load_df.loc[
                        res.transport_load_df["period_id"] == pid, "contract_used_pallets"
                    ].sum()
                )
                / tot_con_pal
                if not res.transport_load_df.empty
                else 0.0
            )
            plan_fr = float(row.get("spot_transport_cny", 0.0)) + tot_con_fr * con_share
            actuals.append(
                MonthlyActualRecord(
                    period_id=pid,
                    demand_actual_qty=round(float(row["demand_qty"]) * dem_factor, 1),
                    delivered_actual_qty=round(float(row["delivered_qty"]) * min(1.0, dem_factor * 0.98), 1),
                    production_actual_by_line=line_map,
                    freight_actual_cny=round(plan_fr * float(rng.uniform(0.98, 1.14)), 0),
                    ending_inventory_actual_qty=round(float(row["working_capital_cny"]) / 180.0, 1),
                )
            )

    report = evaluate_plan_vs_actual(res, actuals)
    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "simulated": len(req.actuals) == 0 and req.simulate_actuals,
        "report": report.to_dict(),
    }
