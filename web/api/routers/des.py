"""自主表驱动离散事件仿真（DES）与安全库存自动寻参路由。"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from engine.des import (
    POLICY_META,
    VARIATION_PARAM_CATALOG,
    DesConfig,
    DesOptimizationConfig,
    DesRiskAnalysisConfig,
    DesVariationConfig,
    StochasticDisruptionSpec,
    VariationAxis,
    optimize_des_parameters,
    run_des_experiment,
    run_parameter_variation,
    run_risk_analysis,
    run_scenario_comparison,
    suggest_default_risk_specs,
)
from engine.des.compiler import compile_case_to_des_network
from engine.des.policy_binding import build_plan_for_network
from engine.inventory_policy import RunLevelDefaults
from engine.storage.repository import (
    get_run_policy_snapshot,
    load_bundle_from_db,
    load_inventory_policy_config,
    save_des_run_to_db,
    update_scenario_table_in_db,
)
from web.api.config import AppConfig
from web.api.deps import get_app_config
from web.api.run_gate import enforce_run_gate

router = APIRouter(prefix="/des", tags=["des"])


class DesRunRequest(BaseModel):
    project_id: str
    scenario_id: str
    config: DesConfig = Field(default_factory=DesConfig)
    persist_to_db: bool = True


class DesOptimizeRequest(BaseModel):
    project_id: str
    scenario_id: str
    opt_config: DesOptimizationConfig = Field(default_factory=DesOptimizationConfig)
    persist_best_run: bool = True
    apply_to_scenario: bool = False
    write_back_csv: bool = False


class DesVariationRequest(BaseModel):
    project_id: str
    scenario_id: str
    axes: list[VariationAxis] = Field(min_length=1, max_length=2)
    replications_per_point: int = Field(default=5, ge=1, le=50)
    base_config: DesConfig = Field(default_factory=DesConfig)


class DesRiskAnalysisRequest(BaseModel):
    project_id: str
    scenario_id: str
    n_replications: int = Field(default=20, ge=2, le=200)
    disruptions: list[StochasticDisruptionSpec] = Field(default_factory=list)
    include_scenario_events: bool = True
    base_config: DesConfig = Field(default_factory=DesConfig)
    persist_to_db: bool = True


class DesCompareScenariosRequest(BaseModel):
    project_id: str
    scenario_ids: list[str] = Field(min_length=2, max_length=8)
    config: DesConfig = Field(default_factory=DesConfig)
    persist_to_db: bool = True


@router.get("/meta")
def get_des_meta() -> dict[str, Any]:
    """返回 DES 4 大策略插槽枚举、参数变化维度与默认配置。"""
    return {
        **POLICY_META,
        "variation_params": VARIATION_PARAM_CATALOG,
        "default_config": DesConfig().model_dump(),
        "default_opt_config": DesOptimizationConfig().model_dump(),
    }


@router.post("/run")
def run_des_endpoint(
    req: DesRunRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """运行多 Replication 表驱动 DES 实验，并可选持久化至 project.sqlite。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    # P3.2 Slice C3-2：读取库存策略配置并解析为按组合计划；无任何配置时完全保持旧行为
    try:
        policy_config = load_inventory_policy_config(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if any(policy_config.values()):
        net = compile_case_to_des_network(bundle)
        plan = build_plan_for_network(
            net, policy_config, RunLevelDefaults.from_des_config(req.config)
        )
        res = run_des_experiment(bundle, config=req.config, network=net, policy_plan=plan)
    else:
        res = run_des_experiment(bundle, config=req.config)

    persisted_run_id: str | None = None
    if req.persist_to_db:
        persisted_run_id = save_des_run_to_db(
            cfg.project_db,
            req.project_id,
            req.scenario_id,
            res,
            backend="DES_NATIVE",
        )

    return {
        "run_id": persisted_run_id or res.run_id,
        "persisted": bool(persisted_run_id),
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "backend": "DES_NATIVE",
        "n_replications": res.n_replications,
        "elapsed_seconds": res.elapsed_seconds,
        "orders_per_second": res.orders_per_second,
        "pnl": res.pnl,
        "total_cost": res.total_cost,
        "pnl_balanced": res.pnl_balanced,
        "service_level_summary": res.service_level_summary,
        "inventory_summary": res.inventory_summary,
        "safety_stock_summary": res.safety_stock_summary,
        "lead_time_summary": res.lead_time_summary,
        "fulfillment_summary": res.fulfillment_summary,
        "shipments_summary": res.shipments_summary,
        "orders_summary": res.orders_summary,
        "bullwhip_summary": res.bullwhip_summary,
        "recovery_summary": res.recovery_summary,
        "line_stats": res.line_stats,
        "changeover_total_hours": res.changeover_total_hours,
        "co2_total": res.co2_total,
        "events_triggered_count": res.events_triggered_count,
        "replication_bands": res.replication_bands,
        "conservation_audit": asdict(res.conservation_audit),
        "replications_summary": res.replications_summary,
        "carrying_cost_summary": res.carrying_cost_summary,
        "policy_summary": res.policy_summary,
    }


@router.get("/runs/{run_id}/policy-snapshot")
def get_des_run_policy_snapshot(
    run_id: str,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """读取某次运行当时生效的库存策略解析快照（未写入快照时返回 404）。"""
    snap = get_run_policy_snapshot(cfg.project_db, run_id)
    if snap is None:
        raise HTTPException(status_code=404, detail=f"运行 {run_id} 没有库存策略快照")
    return snap


@router.post("/optimize")
def optimize_des_endpoint(
    req: DesOptimizeRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """对 DES (s, S) 安全库存与补货上限参数执行 CRN 自动寻优，可选应用至当前场景。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    opt_res = optimize_des_parameters(bundle, opt_config=req.opt_config)
    best_res = opt_res.best_result

    best_run_id: str | None = None
    if req.persist_best_run:
        best_run_id = save_des_run_to_db(
            cfg.project_db,
            req.project_id,
            req.scenario_id,
            best_res,
            backend="DES_OPT",
        )

    applied_rows = 0
    if req.apply_to_scenario and opt_res.recommended_policies:
        new_rows = [
            {
                "facility_id": p["facility_id"],
                "sku_id": p["sku_id"],
                "initial_on_hand": p["initial_on_hand"],
                "safety_stock_s": p["new_s"],
                "target_max_S": p["new_S"],
                "annual_holding_rate": p["annual_holding_rate"],
                "stockout_penalty_cny_per_unit": p["stockout_penalty_cny_per_unit"],
            }
            for p in opt_res.recommended_policies
        ]
        upd = update_scenario_table_in_db(
            db_url_or_path=cfg.project_db,
            project_id=req.project_id,
            scenario_id=req.scenario_id,
            table_name="inventory_policies",
            rows=new_rows,
            write_back_csv=req.write_back_csv,
        )
        applied_rows = int(upd.get("row_count", len(new_rows)))

    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "best_run_id": best_run_id or best_res.run_id,
        "persisted": bool(best_run_id),
        "applied_to_scenario": req.apply_to_scenario,
        "applied_rows": applied_rows,
        "elapsed_seconds": opt_res.elapsed_seconds,
        "dimension_names": opt_res.dimension_names,
        "best_params": opt_res.best_params,
        "baseline_summary": opt_res.baseline_summary,
        "best_summary": opt_res.best_summary,
        "best_pnl": best_res.pnl,
        "best_replication_bands": best_res.replication_bands,
        "conservation_audit": asdict(best_res.conservation_audit),
        "history": opt_res.history,
        "recommended_policies": opt_res.recommended_policies,
    }


@router.post("/variation")
def run_des_variation_endpoint(
    req: DesVariationRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """执行通用 1D / 2D 参数变化扫描实验（保持共同随机数 CRN）。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    var_cfg = DesVariationConfig(
        axes=req.axes,
        replications_per_point=req.replications_per_point,
        base_des_config=req.base_config,
    )
    try:
        res = run_parameter_variation(bundle, var_cfg)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "project_id": req.project_id,
        "scenario_id": res.scenario_id,
        "axes": res.axes,
        "n_points": res.n_points,
        "replications_per_point": res.replications_per_point,
        "elapsed_seconds": res.elapsed_seconds,
        "points": res.points,
        "best_profit_point": res.best_profit_point,
        "best_otif_point": res.best_otif_point,
        "lowest_cost_point": res.lowest_cost_point,
        "all_conserved": res.all_conserved,
    }


@router.get("/risk-presets")
def get_des_risk_presets(
    project_id: str,
    scenario_id: str,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """根据当前场景主数据动态提取设施/通道候选与默认随机风险规则。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {"project_id": project_id, **suggest_default_risk_specs(bundle)}


@router.post("/risk-analysis")
def run_des_risk_analysis_endpoint(
    req: DesRiskAnalysisRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """运行随机概率触发风险分析实验（输出 TTR/TTS 分布、VaR90 利润损失与薄弱节点排行）。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    risk_cfg = DesRiskAnalysisConfig(
        n_replications=req.n_replications,
        disruptions=req.disruptions,
        include_scenario_events=req.include_scenario_events,
        base_des_config=req.base_config,
    )
    res = run_risk_analysis(bundle, risk_cfg)
    persisted_run_id: str | None = None
    if req.persist_to_db:
        persisted_run_id = save_des_run_to_db(
            cfg.project_db,
            req.project_id,
            req.scenario_id,
            res.shock_experiment_result,
            backend="DES_RISK",
        )

    return {
        "project_id": req.project_id,
        "scenario_id": res.scenario_id,
        "run_id": persisted_run_id or res.shock_experiment_result.run_id,
        "persisted": bool(persisted_run_id),
        "n_replications": res.n_replications,
        "elapsed_seconds": res.elapsed_seconds,
        "baseline_summary": res.baseline_summary,
        "shock_summary": res.shock_summary,
        "risk_kpis": res.risk_kpis,
        "ttr_histogram": res.ttr_histogram,
        "profit_loss_histogram": res.profit_loss_histogram,
        "target_vulnerability": res.target_vulnerability,
        "shock_bands": res.shock_bands,
        "baseline_otif_curve": res.baseline_otif_curve,
        "baseline_profit_curve": res.baseline_profit_curve,
        "replication_records": res.replication_records,
        "conservation_audit": asdict(res.conservation_audit),
    }


@router.post("/compare-scenarios")
def compare_des_scenarios_endpoint(
    req: DesCompareScenariosRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """同随机种子（CRN）批量运行多场景 DES 并输出横向对比表。"""
    unique_ids = list(dict.fromkeys(req.scenario_ids))
    if len(unique_ids) < 2:
        raise HTTPException(status_code=400, detail="至少需要选择 2 个不同场景")

    for sid in unique_ids:
        enforce_run_gate(cfg, req.project_id, sid)

    bundles = []
    for sid in unique_ids:
        try:
            bundles.append(load_bundle_from_db(cfg.project_db, req.project_id, sid))
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=f"场景 {sid} 不存在: {exc}") from exc

    res = run_scenario_comparison(req.project_id, bundles, req.config)
    run_ids: dict[str, str] = {}
    if req.persist_to_db:
        for sid, exp_res in res.results_by_scenario.items():
            run_ids[sid] = save_des_run_to_db(
                cfg.project_db,
                req.project_id,
                sid,
                exp_res,
                backend="DES_NATIVE",
            )
    else:
        for sid, exp_res in res.results_by_scenario.items():
            run_ids[sid] = exp_res.run_id

    return {
        "project_id": res.project_id,
        "baseline_scenario_id": res.baseline_scenario_id,
        "n_replications": res.n_replications,
        "elapsed_seconds": res.elapsed_seconds,
        "rows": res.rows,
        "bands_by_scenario": res.bands_by_scenario,
        "all_conserved": res.all_conserved,
        "run_ids": run_ids,
    }
