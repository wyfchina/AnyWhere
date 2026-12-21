"""Anylo 快慢双循环收敛编排器、蒙特卡洛实验引擎与快慢对账器（零案例硬编码）。"""

from __future__ import annotations

import random
import tempfile
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from engine.adapters import PythonShopfloorAdapter, ShopfloorAdapter
from engine.contracts import validate_canonical_dataset
from engine.parsers.alx_results import AlxScenarioMetrics
from engine.scenario_loader import CaseBundle
from engine.solvers import (
    materialize_interplant_flows,
    solve_interplant_fast,
    solve_lastmile_vrp_and_gates,
)
from engine.storage import save_fast_loop_run_to_db


@dataclass
class IterationRecord:
    """单轮三层闭环迭代记录。"""

    iter_no: int
    solver_status: str
    objective_value: float
    total_cost_cny: float
    otif_ratio: float
    missed_cutoff_rate: float
    avg_effective_cap_ratio: float
    changeover_hours: float
    avg_gate_wait_minutes: float
    max_cap_delta: float | None
    sl_delta: float | None


@dataclass
class FastLoopResult:
    """快循环多轮收敛输出包。"""

    run_id: str
    scenario_id: str
    seed: int
    converged: bool
    iterations: list[IterationRecord]
    summary: dict[str, Any]
    cost_breakdown_cny: dict[str, float]
    orders_trace_df: pd.DataFrame
    plant_orders_df: pd.DataFrame
    wo_feedback_df: pd.DataFrame
    capacity_feedback_df: pd.DataFrame
    interplant_flows_df: pd.DataFrame
    lastmile_schedule_df: pd.DataFrame
    routes_df: pd.DataFrame
    weekly_bullwhip_series: list[dict[str, Any]] = field(default_factory=list)
    validation_passed: bool = True
    validation_errors: list[str] = field(default_factory=list)
    kpi_publishable: bool = True
    kpi_gate_reason: str = ""
    oscillation_detected: bool = False
    oscillating_keys: list[str] = field(default_factory=list)


@dataclass
class MonteCarloResult:
    """多随机种子蒙特卡洛批量实验结果与分位数统计。"""

    scenario_id: str
    n_replications: int
    base_seed: int
    demand_cv: float
    converged_count: int
    metrics_stats: dict[str, dict[str, float]]
    replications: list[dict[str, Any]] = field(default_factory=list)
    kpi_publishable: bool = True
    publishable_count: int = 0


def _compute_cap_delta(prev_cap: pd.DataFrame | None, cur_cap: pd.DataFrame) -> float | None:
    if prev_cap is None:
        return None
    if prev_cap.empty and cur_cap.empty:
        return 0.0
    if prev_cap.empty or cur_cap.empty:
        return None
    key_cols = ["factory_id", "period_id", "line_or_family_id"]
    merged = prev_cap[key_cols + ["effective_cap_ratio"]].merge(
        cur_cap[key_cols + ["effective_cap_ratio"]],
        on=key_cols,
        suffixes=("_prev", "_cur"),
    )
    if merged.empty:
        return None
    diff = (merged["effective_cap_ratio_cur"] - merged["effective_cap_ratio_prev"]).abs()
    return round(float(diff.max()), 5)


def _detect_oscillation(
    history: list[pd.DataFrame],
    tol: float,
    max_keys: int = 12,
) -> tuple[bool, list[str], float]:
    """检测同一 (factory, period, line) 的有效产能比是否来回摆动。

    判据：最近两轮变化量都超过容差且符号相反（乒乓），即视为振荡。
    返回 ``(是否振荡, 振荡键列表, 最大摆幅)``。
    """
    if len(history) < 3:
        return False, [], 0.0
    key_cols = ["factory_id", "period_id", "line_or_family_id"]
    series: dict[tuple[str, str, str], list[float]] = {}
    for df in history:
        if df is None or df.empty:
            continue
        if not all(c in df.columns for c in key_cols + ["effective_cap_ratio"]):
            continue
        for _, r in df.iterrows():
            k = (str(r["factory_id"]), str(r["period_id"]), str(r["line_or_family_id"]))
            series.setdefault(k, []).append(float(r["effective_cap_ratio"]))
    flagged: list[tuple[float, str]] = []
    worst = 0.0
    for k, vals in series.items():
        if len(vals) < 3:
            continue
        d1 = vals[-2] - vals[-3]
        d2 = vals[-1] - vals[-2]
        if abs(d1) > tol and abs(d2) > tol and (d1 * d2) < 0.0:
            mag = min(abs(d1), abs(d2))
            worst = max(worst, mag)
            flagged.append((mag, f"{k[0]}|{k[1]}|{k[2]}"))
    flagged.sort(reverse=True)
    return bool(flagged), [x[1] for x in flagged[:max_keys]], round(worst, 5)


def _validate_fast_loop_tables(
    bundle: CaseBundle,
    orders_trace_df: pd.DataFrame,
    plant_orders_df: pd.DataFrame,
    wo_feedback_df: pd.DataFrame,
    capacity_feedback_df: pd.DataFrame,
    interplant_flows_df: pd.DataFrame,
    lastmile_schedule_df: pd.DataFrame,
) -> tuple[bool, list[str]]:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        canon_dir = tmp_root / "canonical"
        raw_dir = tmp_root / "raw"
        canon_dir.mkdir(parents=True)
        raw_dir.mkdir(parents=True)

        bundle.sites.to_csv(canon_dir / "sites.csv", index=False)
        bundle.products.to_csv(canon_dir / "products.csv", index=False)
        orders_trace_df.to_csv(canon_dir / "orders_trace.csv", index=False)
        plant_orders_df.to_csv(canon_dir / "plant_production_orders.csv", index=False)
        wo_feedback_df.to_csv(canon_dir / "shopfloor_wo_feedback.csv", index=False)
        capacity_feedback_df.to_csv(canon_dir / "shopfloor_capacity_feedback.csv", index=False)
        interplant_flows_df.to_csv(canon_dir / "interplant_and_dc_flows.csv", index=False)
        lastmile_schedule_df.to_csv(canon_dir / "lastmile_schedule_and_constraints.csv", index=False)

        if not bundle.transport_lanes.empty:
            bundle.transport_lanes.to_csv(raw_dir / "transport_lanes_and_rates.csv", index=False)
        if not bundle.bom.empty:
            bundle.bom.to_csv(raw_dir / "bom.csv", index=False)
        if not bundle.supplier_catalog.empty:
            bundle.supplier_catalog.to_csv(raw_dir / "supplier_catalog.csv", index=False)

        report = validate_canonical_dataset(canon_dir, raw_dir)
        return report.passed, report.errors


def _materials_without_supply_info(bundle: CaseBundle, plant_orders_df: pd.DataFrame) -> list[str]:
    """返回"既无初始库存、也无任何供应商供货渠道"的原料组件。

    这类原料的到货时间无法估计：工单照常下发（不硬阻断），但本轮 KPI 不得发布，
    避免用无法兑现的完工时间算出乐观的 OTIF 与交期。自产半成品不在此列，
    由 mapper / L1 的缺料规则处理。
    """
    if bundle.bom.empty or plant_orders_df is None or plant_orders_df.empty:
        return []
    if not {"factory_id", "sku_id"} <= set(plant_orders_df.columns):
        return []

    bom_by_fg: dict[str, list[str]] = {}
    for _, r in bundle.bom.iterrows():
        bom_by_fg.setdefault(str(r["finished_sku_id"]), []).append(str(r["component_sku_id"]))
    manufactured = {str(x) for x in bundle.bom["finished_sku_id"].tolist()}
    if not bundle.manufacturing_edges.empty:
        manufactured |= {str(x) for x in bundle.manufacturing_edges["sku_id"].tolist()}

    inv_map: dict[tuple[str, str], float] = {}
    if not bundle.inventory_policies.empty:
        for _, r in bundle.inventory_policies.iterrows():
            inv_map[(str(r["facility_id"]), str(r["sku_id"]))] = float(r["initial_on_hand"])
    sup_pairs: set[tuple[str, str]] = set()
    if not bundle.supply_edges.empty:
        for _, r in bundle.supply_edges.iterrows():
            sup_pairs.add((str(r["factory_id"]), str(r["raw_sku_id"])))

    missing: set[str] = set()
    for _, r in plant_orders_df.iterrows():
        fid = str(r["factory_id"])
        for comp in bom_by_fg.get(str(r["sku_id"]), []):
            if comp in manufactured:
                continue
            if inv_map.get((fid, comp), 0.0) > 0.0:
                continue
            if (fid, comp) in sup_pairs:
                continue
            missing.add(comp)
    return sorted(missing)


def run_fast_loop(
    bundle: CaseBundle,
    shopfloor_adapter: ShopfloorAdapter | None = None,
    max_iters: int = 5,
    cap_tol: float = 0.02,
    sl_tol: float = 0.005,
    seed: int = 42,
    info_delay_weeks: int = 1,
    shopfloor_overrides: dict[str, Any] | None = None,
    run_id: str | None = None,
    project_db: Path | str | None = None,
    validate_contracts: bool = True,
    max_vrp_seconds_per_wave: int = 1,
    routing_service: Any | None = None,
    routing_mode: str = "auto",
    capacity_adjust_penalty_cny_per_hour: float = 180.0,
) -> FastLoopResult:
    """执行内层快循环（厂际 GLOP ↔ L1/外部车间 ↔ 末端 CVRPTW+月台），直至收敛或达到上限。

    ``capacity_adjust_penalty_cny_per_hour`` 为产能调整惩罚单价：相对上一轮排产，
    每条产线每周负荷变动按产能小时计价，用于抑制多轮之间的产能来回搬运。
    """
    adapter = shopfloor_adapter or PythonShopfloorAdapter()
    rid = run_id or f"FAST_{bundle.scenario_id}_{uuid.uuid4().hex[:8]}"
    sf_base = dict(shopfloor_overrides or {})

    cap_fb: pd.DataFrame | None = None
    lt_fb: dict[str, float] = {}
    prev_otif: float | None = None
    prev_line_plan: dict[tuple[str, str, str, int], float] | None = None
    cap_history: list[pd.DataFrame] = []
    iterations: list[IterationRecord] = []
    converged = False

    last_fast = None
    last_wo = pd.DataFrame()
    last_cap = pd.DataFrame()
    last_flows = pd.DataFrame()
    last_lm = None

    n_iters = max(2, int(max_iters))
    for it in range(n_iters):
        fast_res = solve_interplant_fast(
            bundle=bundle,
            run_id=rid,
            capacity_feedback=cap_fb,
            iteration_round=it,
            info_delay_weeks=info_delay_weeks,
            lead_time_feedback_hours=lt_fb,
            seed=seed,
            routing_service=routing_service,
            routing_mode=routing_mode,
            prev_line_plan=prev_line_plan,
            capacity_adjust_penalty_cny_per_hour=capacity_adjust_penalty_cny_per_hour,
        )
        sf_params = {**sf_base, "bundle": bundle, "run_id": rid, "seed": seed}
        wo_df, cur_cap_df = adapter.run_schedule(fast_res.plant_orders_df, sf_params)
        flows_df = materialize_interplant_flows(
            bundle, rid, fast_res.orders_trace_df, wo_df, fast_res,
            routing_service=routing_service, routing_mode=routing_mode,
        )
        lm_res = solve_lastmile_vrp_and_gates(
            bundle=bundle,
            run_id=rid,
            orders_trace_df=fast_res.orders_trace_df,
            interplant_flows_df=flows_df,
            max_solve_seconds_per_wave=max_vrp_seconds_per_wave,
            routing_service=routing_service,
            routing_mode=routing_mode,
        )

        lm_sched = lm_res.lastmile_schedule_df
        total_orders = max(1, len(lm_sched))
        on_time_cnt = int((lm_sched["late_minutes"] <= 0.0).sum()) if not lm_sched.empty else 0
        otif_ratio = round(on_time_cnt / total_orders, 4)
        missed_rate = round(float(lm_res.summary["missed_cutoff_count"]) / total_orders, 4)
        avg_eff_cap = round(float(cur_cap_df["effective_cap_ratio"].mean()), 4) if not cur_cap_df.empty else 1.0
        co_hours = round(float(wo_df["changeover_minutes"].sum()) / 60.0, 2) if not wo_df.empty else 0.0
        total_cost_cny = round(sum(fast_res.cost_breakdown.values()), 2)

        cap_delta = _compute_cap_delta(cap_fb, cur_cap_df)
        sl_delta = round(abs(otif_ratio - prev_otif), 4) if prev_otif is not None else None

        iterations.append(
            IterationRecord(
                iter_no=it + 1,
                solver_status=fast_res.solver_status,
                objective_value=fast_res.objective_value,
                total_cost_cny=total_cost_cny,
                otif_ratio=otif_ratio,
                missed_cutoff_rate=missed_rate,
                avg_effective_cap_ratio=avg_eff_cap,
                changeover_hours=co_hours,
                avg_gate_wait_minutes=float(lm_res.summary["avg_gate_wait_minutes"]),
                max_cap_delta=cap_delta,
                sl_delta=sl_delta,
            )
        )

        last_fast = fast_res
        last_wo = wo_df
        last_cap = cur_cap_df
        last_flows = flows_df
        last_lm = lm_res

        cap_fb = cur_cap_df
        lt_fb = dict(lm_res.dc_lead_time_feedback_hours)
        prev_otif = otif_ratio
        prev_line_plan = dict(fast_res.line_production_plan)
        cap_history.append(cur_cap_df)

        if it >= 1 and cap_delta is not None and sl_delta is not None:
            if cap_delta < cap_tol and sl_delta < sl_tol:
                converged = True
                break

    assert last_fast is not None and last_lm is not None
    final_rec = iterations[-1]

    osc_detected, osc_keys, osc_worst = _detect_oscillation(cap_history, cap_tol)
    gate_reasons: list[str] = []
    if osc_detected:
        gate_reasons.append(f"检测到有效产能比来回摆动（振荡），最大摆幅 {osc_worst}")
    if not converged:
        gate_reasons.append(f"迭代 {len(iterations)} 轮仍未满足收敛判据（cap_tol={cap_tol}, sl_tol={sl_tol}）")
    unknown_materials = _materials_without_supply_info(bundle, last_fast.plant_orders_df)
    if unknown_materials:
        gate_reasons.append(
            "以下原料既无初始库存也无供应商供货渠道（到货时间无法估计），工单照常下发但本轮 KPI 不可发布: "
            + ", ".join(unknown_materials[:8])
        )
    kpi_publishable = not gate_reasons
    kpi_gate_reason = "；".join(gate_reasons)

    val_ok = True
    val_errs: list[str] = []
    if validate_contracts:
        val_ok, val_errs = _validate_fast_loop_tables(
            bundle=bundle,
            orders_trace_df=last_fast.orders_trace_df,
            plant_orders_df=last_fast.plant_orders_df,
            wo_feedback_df=last_wo,
            capacity_feedback_df=last_cap,
            interplant_flows_df=last_flows,
            lastmile_schedule_df=last_lm.lastmile_schedule_df,
        )

    reason_counts: dict[str, int] = {}
    if not last_wo.empty:
        for rc, cnt in last_wo["delay_reason_code"].value_counts().items():
            reason_counts[str(rc)] = int(cnt)

    summary = {
        "run_id": rid,
        "scenario_id": bundle.scenario_id,
        "iterations_count": len(iterations),
        "converged": converged,
        "solver_status": final_rec.solver_status,
        "total_cost_cny": final_rec.total_cost_cny,
        "otif_ratio": final_rec.otif_ratio,
        "missed_cutoff_rate": final_rec.missed_cutoff_rate,
        "avg_effective_cap_ratio": final_rec.avg_effective_cap_ratio,
        "changeover_hours": final_rec.changeover_hours,
        "avg_gate_wait_minutes": final_rec.avg_gate_wait_minutes,
        "total_routes": int(last_lm.summary["total_routes"]),
        "multi_stop_routes": int(last_lm.summary["multi_stop_routes"]),
        "total_distance_km": float(last_lm.summary["total_distance_km"]),
        "total_co2_kg": float(last_lm.summary["total_co2_kg"]),
        "bullwhip_mean": float(last_fast.bullwhip_mean),
        "stockout_orders_count": int(last_flows["stockout_flag"].sum()) if not last_flows.empty else 0,
        "delay_reason_counts": reason_counts,
        "validation_passed": val_ok,
        "kpi_publishable": kpi_publishable,
        "kpi_gate_reason": kpi_gate_reason,
        "oscillation_detected": osc_detected,
        "oscillating_keys": osc_keys,
        "oscillation_max_swing": osc_worst,
        "published_iteration": len(iterations) if kpi_publishable else 0,
        "capacity_adjust_penalty_cny_per_hour": capacity_adjust_penalty_cny_per_hour,
    }
    if routing_service is not None and hasattr(routing_service, "routing_metadata"):
        summary["routing"] = {
            "interplant": routing_service.routing_metadata("truck", routing_mode),
            "lastmile": routing_service.routing_metadata("van", routing_mode),
        }

    result = FastLoopResult(
        run_id=rid,
        scenario_id=bundle.scenario_id,
        seed=seed,
        converged=converged,
        iterations=iterations,
        summary=summary,
        cost_breakdown_cny=last_fast.cost_breakdown,
        orders_trace_df=last_fast.orders_trace_df,
        plant_orders_df=last_fast.plant_orders_df,
        wo_feedback_df=last_wo,
        capacity_feedback_df=last_cap,
        interplant_flows_df=last_flows,
        lastmile_schedule_df=last_lm.lastmile_schedule_df,
        routes_df=last_lm.routes_df,
        weekly_bullwhip_series=last_fast.weekly_series,
        validation_passed=val_ok,
        validation_errors=val_errs,
        kpi_publishable=kpi_publishable,
        kpi_gate_reason=kpi_gate_reason,
        oscillation_detected=osc_detected,
        oscillating_keys=osc_keys,
    )

    if project_db is not None:
        save_fast_loop_run_to_db(
            db_url_or_path=project_db,
            project_id=bundle.manifest.case_id,
            scenario_id=bundle.scenario_id,
            fast_result=result,
        )

    return result


def run_monte_carlo(
    bundle: CaseBundle,
    n_replications: int = 30,
    base_seed: int = 100,
    demand_cv: float = 0.10,
    shopfloor_adapter: ShopfloorAdapter | None = None,
    max_iters: int = 2,
    info_delay_weeks: int = 1,
    shopfloor_overrides: dict[str, Any] | None = None,
    routing_service: Any | None = None,
    routing_mode: str = "auto",
    capacity_adjust_penalty_cny_per_hour: float = 180.0,
) -> MonteCarloResult:
    """运行多随机种子蒙特卡洛快循环实验，输出核心 KPI 均值/标准差与 P10/P50/P90/P95 分位数。"""
    if n_replications < 1:
        raise ValueError("n_replications 必须大于等于 1")

    adapter = shopfloor_adapter or PythonShopfloorAdapter()
    rep_rows: list[dict[str, Any]] = []
    converged_cnt = 0

    for rep in range(n_replications):
        cur_seed = int(base_seed) + rep
        if demand_cv > 0 and not bundle.demand_orders.empty:
            rng = random.Random(cur_seed)
            dem_copy = bundle.demand_orders.copy()
            dem_copy["order_qty"] = [
                max(1.0, round(float(q) * max(0.5, rng.gauss(1.0, demand_cv)), 2))
                for q in dem_copy["order_qty"].tolist()
            ]
            rep_bundle = replace(bundle, demand_orders=dem_copy)
        else:
            rep_bundle = bundle

        res = run_fast_loop(
            bundle=rep_bundle,
            shopfloor_adapter=adapter,
            max_iters=max_iters,
            seed=cur_seed,
            info_delay_weeks=info_delay_weeks,
            shopfloor_overrides=shopfloor_overrides,
            run_id=f"MC_{bundle.scenario_id}_{cur_seed}",
            validate_contracts=False,
            routing_service=routing_service,
            routing_mode=routing_mode,
            capacity_adjust_penalty_cny_per_hour=capacity_adjust_penalty_cny_per_hour,
        )
        if res.converged:
            converged_cnt += 1
        rep_rows.append(
            {
                "replication": rep + 1,
                "seed": cur_seed,
                "converged": res.converged,
                "total_cost_cny": res.summary["total_cost_cny"],
                "otif_ratio": res.summary["otif_ratio"],
                "missed_cutoff_rate": res.summary["missed_cutoff_rate"],
                "avg_effective_cap_ratio": res.summary["avg_effective_cap_ratio"],
                "changeover_hours": res.summary["changeover_hours"],
                "avg_gate_wait_minutes": res.summary["avg_gate_wait_minutes"],
                "total_co2_kg": res.summary["total_co2_kg"],
                "bullwhip_mean": res.summary["bullwhip_mean"],
                "kpi_publishable": bool(res.kpi_publishable),
                "kpi_gate_reason": res.kpi_gate_reason,
            }
        )

    metric_keys = (
        "total_cost_cny",
        "otif_ratio",
        "missed_cutoff_rate",
        "avg_effective_cap_ratio",
        "changeover_hours",
        "avg_gate_wait_minutes",
        "total_co2_kg",
        "bullwhip_mean",
    )
    stats: dict[str, dict[str, float]] = {}
    publishable_rows = [r for r in rep_rows if bool(r.get("kpi_publishable"))]
    if publishable_rows:
        for mk in metric_keys:
            arr = np.array([float(r[mk]) for r in publishable_rows], dtype=float)
            stats[mk] = {
                "mean": round(float(np.mean(arr)), 4),
                "std": round(float(np.std(arr)), 4),
                "min": round(float(np.min(arr)), 4),
                "p10": round(float(np.percentile(arr, 10)), 4),
                "p50": round(float(np.percentile(arr, 50)), 4),
                "p90": round(float(np.percentile(arr, 90)), 4),
                "p95": round(float(np.percentile(arr, 95)), 4),
                "max": round(float(np.max(arr)), 4),
            }

    return MonteCarloResult(
        scenario_id=bundle.scenario_id,
        n_replications=n_replications,
        base_seed=base_seed,
        demand_cv=demand_cv,
        converged_count=converged_cnt,
        metrics_stats=stats,
        replications=rep_rows,
        kpi_publishable=bool(publishable_rows),
        publishable_count=len(publishable_rows),
    )


def render_monte_carlo_markdown(mc: MonteCarloResult) -> str:
    """渲染蒙特卡洛分布统计为中文 Markdown 报告。"""
    labels = {
        "total_cost_cny": "供应链代理总成本（CNY）",
        "otif_ratio": "按时交付率（OTIF）",
        "missed_cutoff_rate": "DC 截单延误比例",
        "avg_effective_cap_ratio": "车间平均有效产能比",
        "changeover_hours": "累计换型耗时（h）",
        "avg_gate_wait_minutes": "末端月台平均排队（min）",
        "total_co2_kg": "末端配送 CO₂ 排放（kg）",
        "bullwhip_mean": "牛鞭效应指数均值",
    }
    lines = [
        f"# 蒙特卡洛快循环实验分布报告（`{mc.scenario_id}`）",
        "",
        f"- **试验次数**：{mc.n_replications} 次（起始种子 `{mc.base_seed}`，需求波动系数 `CV={mc.demand_cv:.2f}`，收敛 {mc.converged_count}/{mc.n_replications} 次）",
        f"- **纳入 KPI 统计的重复试验**：{mc.publishable_count}/{mc.n_replications}（未收敛或检测到振荡的重复试验按门禁剔除）",
        "",
    ]
    if not mc.kpi_publishable:
        lines.append("> **KPI 未发布**：没有任何重复试验同时满足“已收敛且无振荡”，按门禁不得发布 KPI。")
        lines.append("")
    lines.extend(
        [
            "> **导读**：下表展示各核心指标在随机需求与随机设备故障扰动下的分布特征，重点关注 `P50`（中位预期）与 `P90/P95`（尾端抗压边界）。",
            "",
            "| 指标 | 均值 | 标准差 | P10 | P50 | P90 | P95 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for mk, st in mc.metrics_stats.items():
        lbl = labels.get(mk, mk)
        lines.append(
            f"| {lbl} | {st['mean']:,.4f} | {st['std']:,.4f} | "
            f"{st['p10']:,.4f} | {st['p50']:,.4f} | {st['p90']:,.4f} | {st['p95']:,.4f} |"
        )
    return "\n".join(lines)


def reconcile_fast_vs_alx(
    fast_res: FastLoopResult,
    alx_metrics: AlxScenarioMetrics,
    bundle: CaseBundle,
) -> dict[str, Any]:
    """对比快循环输出与 anyLogistix 3.4.3 慢校验结果，并归因结构性建模差异。"""
    rate = float(bundle.manifest.cny_per_usd)
    ccy = bundle.manifest.alx_export_currency

    fast_prod_usd = round(fast_res.cost_breakdown_cny.get("production_cost_cny", 0.0) / rate, 2)
    fast_tx_usd = round(fast_res.cost_breakdown_cny.get("transport_cost_cny", 0.0) / rate, 2)
    fast_rm_usd = round(fast_res.cost_breakdown_cny.get("procurement_cost_cny", 0.0) / rate, 2)
    fast_hold_usd = round(fast_res.cost_breakdown_cny.get("holding_cost_cny", 0.0) / rate, 2)
    fast_total_no_pen_usd = round(fast_prod_usd + fast_tx_usd + fast_rm_usd + fast_hold_usd, 2)

    alx_prod_usd = round(alx_metrics.pnl.get("Production Cost", 0.0), 2)
    alx_tx_usd = round(alx_metrics.pnl.get("Transportation Cost", 0.0), 2)
    alx_spend_usd = round(alx_metrics.pnl.get("Inventory Spend", 0.0), 2)
    alx_total_usd = round(alx_metrics.total_cost, 2)

    fast_sl = float(fast_res.summary["otif_ratio"])
    alx_elt_sl = (
        float(alx_metrics.service_level_summary["mean"])
        if alx_metrics.service_level_summary is not None
        else None
    )
    alx_ord_sl = (
        float(alx_metrics.service_level_summary["orders_end_mean"])
        if alx_metrics.service_level_summary and "orders_end_mean" in alx_metrics.service_level_summary
        else None
    )

    items = [
        {
            "metric": f"生产加工成本 ({ccy})",
            "fast_loop": fast_prod_usd,
            "alx_slow": alx_prod_usd,
            "delta": round(fast_prod_usd - alx_prod_usd, 2),
            "note": "快循环仅计入固定加工工时费率；ALX 含产线切换与补充批次产量",
        },
        {
            "metric": f"干线/物流运输成本 ({ccy})",
            "fast_loop": fast_tx_usd,
            "alx_slow": alx_tx_usd,
            "delta": round(fast_tx_usd - alx_tx_usd, 2),
            "note": "快循环按标称运距与单价估算；ALX 按实走路径与补货批流向累计",
        },
        {
            "metric": f"采购/原料支出 ({ccy})",
            "fast_loop": fast_rm_usd,
            "alx_slow": alx_spend_usd,
            "delta": round(fast_rm_usd - alx_spend_usd, 2),
            "note": "ALX Inventory Spend 含全网络补货触发支出，快循环按净 BOM 消耗计",
        },
        {
            "metric": f"代理/实跑总成本 ({ccy})",
            "fast_loop": fast_total_no_pen_usd,
            "alx_slow": alx_total_usd,
            "delta": round(fast_total_no_pen_usd - alx_total_usd, 2),
            "note": "不含快循环软缺货罚金；差异主要来自固定场地费与补货采购口径",
        },
        {
            "metric": "产线换型累计耗时 (h)",
            "fast_loop": round(float(fast_res.summary["changeover_hours"]), 2),
            "alx_slow": round(float(alx_metrics.changeover_total_hours), 2),
            "delta": round(float(fast_res.summary["changeover_hours"]) - float(alx_metrics.changeover_total_hours), 2),
            "note": "L1 按逐单精确排产与换型矩阵推进；ALX 按 PeriodicDemand 触发批次换型",
        },
        {
            "metric": "服务水平对比",
            "fast_loop": fast_sl,
            "alx_slow": alx_elt_sl,
            "delta": round(fast_sl - alx_elt_sl, 4) if alx_elt_sl is not None else None,
            "note": f"快循环为全订单 OTIF；ALX 为期末产品 ELT（订单期末服务水平={alx_ord_sl}）",
        },
    ]

    attributions = [
        "时间推进机制差异：快循环 L1 引擎基于真实班次、有限 WIP 缓冲与工单逐笔路由；ALX 3.4.3 默认 SIM 未设单产线 WIP 阻塞队列。",
        "末端与月台差异：快循环已包含 CVRPTW 多点拼车与多服务台月台排队，而当前 ALX SIM 实跑快照未启用月台与 LMO 拼车路径。",
        "需求生成口径差异：快循环直接消费确定性订单明细；ALX 3.4.3 消费 PeriodicDemand 分布参数并在 24 周内随机抽样发单。",
    ]

    return {
        "fast_run_id": fast_res.run_id,
        "fast_scenario_id": fast_res.scenario_id,
        "alx_scenario_id": alx_metrics.scenario_id,
        "currency": ccy,
        "cny_per_usd": rate,
        "items": items,
        "attributions": attributions,
    }


def render_fast_vs_alx_markdown(recon: dict[str, Any]) -> str:
    """将快慢对账结果渲染为中文 Markdown 报告。"""
    lines = [
        "# 快循环（L1+OR-Tools）与慢校验（anyLogistix 3.4.3）对账报告",
        "",
        f"- **快循环批次**：`{recon['fast_run_id']}`（场景 `{recon['fast_scenario_id']}`）",
        f"- **慢校验基线**：`{recon['alx_scenario_id']}`（折算汇率 `1 USD = {recon['cny_per_usd']} CNY`）",
        "",
        "> **导读**：两者面向同一物理网络但采用不同颗粒度的求解引擎，重点核对运输/换型/服务水平数量级一致性及差异来源。",
        "",
        "| 对账维度 | 快循环结果 | ALX 3.4.3 实跑 | 差值（快 - 慢） | 口径说明 |",
        "| :--- | :---: | :---: | :---: | :--- |",
    ]
    for it in recon["items"]:
        alx_v = "—" if it["alx_slow"] is None else f"{it['alx_slow']:,.4f}" if it["alx_slow"] <= 1.0 else f"{it['alx_slow']:,.2f}"
        f_v = f"{it['fast_loop']:,.4f}" if isinstance(it["fast_loop"], float) and it["fast_loop"] <= 1.0 else f"{it['fast_loop']:,.2f}"
        d_v = "—" if it["delta"] is None else f"{it['delta']:+,.4f}" if abs(it["delta"]) < 2.0 else f"{it['delta']:+,.2f}"
        lines.append(f"| {it['metric']} | {f_v} | {alx_v} | {d_v} | {it['note']} |")

    lines.extend(["", "## 结构性差异归因", ""])
    for attr in recon["attributions"]:
        lines.append(f"- {attr}")
    return "\n".join(lines)
