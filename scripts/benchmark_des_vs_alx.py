"""T1–T6 自主 DES vs anyLogistix 同边界自动化对标与裁判脚本。

注：T1–T6 聚焦自主 DES 离散事件仿真内核与 anyLogistix Simulation 实验对标，
不包含最后一公里路径优化（LMO / VRP）验证。

用法:
    python scripts/benchmark_des_vs_alx.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from engine.des.contracts import DesConfig, DesExperimentResult  # noqa: E402
from engine.des.runner import run_des_experiment  # noqa: E402
from engine.parsers.alx_results import AlxScenarioMetrics, parse_alx_results_dir  # noqa: E402
from engine.scenario_loader import load_case_scenario  # noqa: E402
from engine.solvers.lastmile_vrp import solve_lastmile_vrp_and_gates  # noqa: E402

BENCHMARK_DES_CONFIG = DesConfig(
    n_replications=1,
    base_seed=42,
    demand_cv=0.0,
    lead_time_cv=0.0,
    sourcing_policy="closest",
    production_policy="fifo",
    consolidation_policy="immediate",
    backorder_mode="unlimited_backorder",
    facility_cost_basis="running_peak",
    enable_disruptions=True,
    parallel_mode="serial",
)

_CONFIG_BY_CASE: dict[str, DesConfig] = {
    "bm_t5a_lost_sales": BENCHMARK_DES_CONFIG.model_copy(
        update={"backorder_mode": "lost_sales", "allow_split_orders": False}
    ),
    "bm_t5b_ftl_consolidation": BENCHMARK_DES_CONFIG.model_copy(
        update={
            "consolidation_policy": "ftl_lanes_only",
            "min_load_factor": 0.70,
            "max_consolidation_wait_hours": 168.0,
        }
    ),
}

BENCHMARK_SPECS: tuple[tuple[str, str], ...] = (
    ("bm_t1_single_chain", "T1 极简单链确定性基准"),
    ("bm_t2_multi_route_failover", "T2 多厂多仓就近路由与断供切换"),
    ("bm_t3_changeover_bottleneck", "T3 单线瓶颈与序列换型"),
    ("bm_t4_bom_shortage", "T4 双料 BOM 齐套与缺料阻塞"),
    ("bm_t5a_lost_sales", "T5a 丢单模式与营收损失"),
    ("bm_t5b_ftl_consolidation", "T5b 干线 FTL 凑整车合运"),
)


def _read_alx_risk_replication_count(input_xlsx: Path) -> int | None:
    """读取 ALX 场景输入 Experiments 表声明的 Risk analysis 复制数。"""
    if not input_xlsx.is_file():
        return None
    try:
        settings = pd.read_excel(input_xlsx, sheet_name="Experiments")
    except (ValueError, OSError, ImportError):
        return None
    required = {"Experiment", "Property", "Value"}
    if not required.issubset(settings.columns):
        return None
    rows = settings.loc[
        settings["Experiment"].astype(str).str.strip().eq("Risk analysis")
        & settings["Property"].astype(str).str.strip().eq("replicationsNumber"),
        "Value",
    ].dropna()
    if len(rows) != 1:
        return None
    try:
        count = int(rows.iloc[0])
    except (TypeError, ValueError, OverflowError):
        return None
    return count if count > 0 else None


@dataclass(frozen=True)
class GateCheck:
    """单项对标指标门禁校验结果。"""

    metric: str
    des_value: float | None
    alx_value: float | None
    delta_label: str
    threshold_label: str
    status: str  # PASS | WARN | FAIL


# (label, kind, key, rel_tol_or_abs_tol)
# kind: pnl | total_cost | inv_net | otif | prod_qty | co_hours
_RULES_BY_CASE: dict[str, tuple[tuple[str, str, str, float], ...]] = {
    "bm_t1_single_chain": (
        ("Revenue (USD)", "pnl", "Revenue", 0.005),
        ("Inventory Spend (USD)", "pnl", "Inventory Spend", 0.005),
        ("Production Cost (USD)", "pnl", "Production Cost", 0.005),
        ("Other Cost (USD)", "pnl", "Other Cost", 0.005),
        ("Transportation Cost (USD)", "pnl", "Transportation Cost", 0.02),
        ("Inventory Carrying Cost (USD)", "pnl", "Inventory Carrying Cost", 0.02),
        ("Facility Cost (USD)", "pnl", "Facility Cost", 0.02),
        ("Total Cost (USD)", "total_cost", "Total Cost", 0.02),
        ("Total Network Inv Mean (pcs)", "inv_net", "total_network_mean", 0.02),
        ("OTIF", "otif", "orders_end_mean", 0.01),
    ),
    "bm_t2_multi_route_failover": (
        ("Revenue (USD)", "pnl", "Revenue", 0.02),
        ("Inventory Spend (USD)", "pnl", "Inventory Spend", 0.02),
        ("Production Cost (USD)", "pnl", "Production Cost", 0.02),
        ("Other Cost (USD)", "pnl", "Other Cost", 0.02),
        ("Facility Cost (USD)", "pnl", "Facility Cost", 0.05),
        ("Total Cost (USD)", "total_cost", "Total Cost", 0.05),
        ("Total Network Inv Mean (pcs)", "inv_net", "total_network_mean", 0.05),
        ("OTIF", "otif", "orders_end_mean", 0.03),
    ),
    "bm_t3_changeover_bottleneck": (
        ("Total Produced Qty (pcs)", "prod_qty", "total_produced_qty", 0.01),
        ("Production Cost (USD)", "pnl", "Production Cost", 0.01),
        ("Changeover Hours (h)", "co_hours", "changeover_total_hours", 0.05),
        ("Changeover Cost (USD)", "pnl", "Changeover Cost", 0.05),
        ("Total Cost (USD)", "total_cost", "Total Cost", 0.05),
        ("OTIF", "otif", "orders_end_mean", 0.03),
    ),
    "bm_t4_bom_shortage": (
        ("Total Produced Qty (pcs)", "prod_qty", "total_produced_qty", 0.02),
        ("Production Cost (USD)", "pnl", "Production Cost", 0.02),
        ("Inventory Spend (USD)", "pnl", "Inventory Spend", 0.03),
        ("Total Cost (USD)", "total_cost", "Total Cost", 0.05),
        ("OTIF", "otif", "orders_end_mean", 0.05),
    ),
    "bm_t5a_lost_sales": (
        ("Revenue (USD)", "pnl", "Revenue", 0.03),
        ("Production Cost (USD)", "pnl", "Production Cost", 0.03),
        ("Total Cost (USD)", "total_cost", "Total Cost", 0.05),
        ("Order Fill Rate (Lost Sales)", "otif_orders", "orders_end_mean", 0.03),
    ),
    "bm_t5b_ftl_consolidation": (
        ("Total Produced Qty (pcs)", "prod_qty", "total_produced_qty", 0.02),
        ("Total Cost (USD)", "total_cost", "Total Cost", 0.05),
        ("Total Network Inv Mean (pcs)", "inv_net", "total_network_mean", 0.08),
    ),
}


def _extract_des_value(res: DesExperimentResult, kind: str, key: str, cny_per_usd: float) -> float | None:
    if kind == "pnl":
        return round(float(res.pnl.get(key, 0.0)) / cny_per_usd, 4)
    if kind == "total_cost":
        return round(float(res.total_cost) / cny_per_usd, 4)
    if kind == "inv_net":
        v = res.inventory_summary.get("total_network_mean")
        return round(float(v), 4) if v is not None else None
    if kind in {"otif", "otif_orders"}:
        v = res.service_level_summary.get("orders_end_mean")
        return round(float(v), 4) if v is not None else None
    if kind == "prod_qty":
        return round(float(res.total_produced_qty), 4)
    if kind == "co_hours":
        return round(float(res.changeover_total_hours), 4)
    return None


def _extract_alx_value(alx: AlxScenarioMetrics, kind: str, key: str) -> float | None:
    if kind == "pnl":
        return round(float(alx.pnl[key]), 4) if key in alx.pnl else None
    if kind == "total_cost":
        return round(float(alx.total_cost), 4) if alx.pnl else None
    if kind == "inv_net":
        v = alx.inventory_summary.get("total_network_mean")
        return round(float(v), 4) if v is not None else None
    if kind == "otif_orders":
        v = alx.service_level_summary.get("orders_end_mean")
        return round(float(v), 4) if v is not None else None
    if kind == "otif":
        v = alx.service_level_summary.get("orders_end_mean")
        return round(float(v), 4) if v is not None else None
    if kind == "prod_qty":
        return round(float(alx.total_produced_qty), 4) if alx.production_orders_total > 0 else None
    if kind == "co_hours":
        return round(float(alx.changeover_total_hours), 4) if alx.pnl else None
    return None


def evaluate_benchmark_case(
    case_id: str,
    des_res: DesExperimentResult,
    alx_metrics: AlxScenarioMetrics | None,
    cny_per_usd: float = 7.2,
    extra_structural_notes: list[str] | None = None,
) -> dict[str, Any]:
    """按 T1–T5b 验收门禁评判单用例结果；无 ALX 实跑输出时返回 PENDING_ALX。"""
    rules = _RULES_BY_CASE.get(case_id, _RULES_BY_CASE["bm_t1_single_chain"])
    structural_notes: list[str] = list(extra_structural_notes or [])
    if not des_res.conservation_audit.passed or not des_res.pnl_balanced:
        structural_notes.append("DES 内部守恒或 P&L 勾稽校验未通过")

    if case_id == "bm_t2_multi_route_failover":
        dcs = {t["assigned_dc_id"] for t in des_res.representative_traces}
        facs = {f["origin_site_id"] for f in des_res.representative_flows}
        failover_hits = [
            f
            for f in des_res.representative_flows
            if f["origin_site_id"] == "PLT_NORTH" and f["dest_site_id"] in {"DC_EAST", "DC_CENTRAL"}
        ]
        if len(dcs) < 3 or len(facs) < 2 or des_res.events_triggered_count < 1 or not failover_hits:
            structural_notes.append(
                f"T2 路由、事件或断供切换未充分激活: dcs={sorted(dcs)}, facs={sorted(facs)}, "
                f"events={des_res.events_triggered_count}, failover_flows={len(failover_hits)}"
            )
    elif case_id == "bm_t3_changeover_bottleneck":
        util = float((des_res.line_stats.get("LINE_BN") or {}).get("utilization", 0.0))
        if des_res.changeover_total_hours <= 0.0 or util < 0.55:
            structural_notes.append(f"T3 瓶颈换型未充分激活: co_h={des_res.changeover_total_hours}, util={util}")
    elif case_id == "bm_t4_bom_shortage":
        if des_res.backlog_orders_count < 1 or des_res.conservation_audit.min_on_hand < -1e-6:
            structural_notes.append(
                f"T4 BOM 缺料阻塞未充分触发: backlog_orders={des_res.backlog_orders_count}, "
                f"min_on_hand={des_res.conservation_audit.min_on_hand}"
            )
    elif case_id == "bm_t5a_lost_sales":
        dropped = float(des_res.fulfillment_summary.get("dropped_qty", 0.0))
        if dropped <= 0.0:
            structural_notes.append("T5a 丢单机制未触发 (dropped_qty == 0)")

    if alx_metrics is None:
        checks = [
            GateCheck(
                metric=label,
                des_value=_extract_des_value(des_res, kind, key, cny_per_usd),
                alx_value=None,
                delta_label="-",
                threshold_label=f"±{tol:.2f}" if kind in {"otif", "otif_orders"} else f"±{tol * 100:.1f}%",
                status="PENDING_ALX",
            )
            for label, kind, key, tol in rules
        ]
        status = "FAIL" if structural_notes else "PENDING_ALX"
        return {
            "case_id": case_id,
            "status": status,
            "checks": checks,
            "structural_notes": structural_notes,
        }

    checks = []
    has_fail = bool(structural_notes)
    has_warn = False
    has_incomplete = False
    for label, kind, key, tol in rules:
        dv = _extract_des_value(des_res, kind, key, cny_per_usd)
        av = _extract_alx_value(alx_metrics, kind, key)
        thresh_str = f"≤ {tol:.2f}" if kind in {"otif", "otif_orders"} else f"≤ {tol * 100:.1f}%"
        if kind in {"otif", "otif_orders"}:
            des_order_count = des_res.orders_summary.get("total_orders")
            alx_order_count = (alx_metrics.orders_summary or {}).get("total_orders")
            if (
                des_order_count is not None
                and alx_order_count is not None
                and int(des_order_count) != int(alx_order_count)
            ):
                has_incomplete = True
                checks.append(
                    GateCheck(
                        label,
                        dv,
                        av,
                        f"订单数不匹配: DES={int(des_order_count)}, ALX={int(alx_order_count)}",
                        thresh_str,
                        "INCOMPLETE",
                    )
                )
                continue
        if dv is None or av is None:
            has_warn = True
            checks.append(GateCheck(label, dv, av, "N/A", thresh_str, "WARN"))
            continue

        if kind in {"otif", "otif_orders"}:
            diff = abs(dv - av)
            delta_str = f"{dv - av:+.4f}"
            ok = diff <= tol + 1e-9
        else:
            if abs(av) < 1e-9:
                ok = abs(dv) < 1e-6
                delta_str = f"{dv - av:+.4f}"
            else:
                rel = abs(dv - av) / abs(av)
                delta_str = f"{(dv - av) / abs(av) * 100:+.2f}%"
                ok = rel <= tol + 1e-9

        st = "PASS" if ok else "FAIL"
        if st == "FAIL":
            has_fail = True
        checks.append(GateCheck(label, dv, av, delta_str, thresh_str, st))

    overall = "FAIL" if has_fail else ("INCOMPLETE" if has_incomplete else ("WARN" if has_warn else "PASS"))
    return {
        "case_id": case_id,
        "status": overall,
        "checks": checks,
        "structural_notes": structural_notes,
    }


def evaluate_t6_sandbox_multirep(
    root_dir: Path = ROOT_DIR,
    n_replications: int = 20,
) -> dict[str, Any]:
    """在 sandbox_24w 3套方案上运行多 Replication DES，对照 ALX 实跑校验统计均值与决策排序一致性。"""
    case_dir = root_dir / "cases" / "examples" / "sandbox_24w"
    alx_sim_root = root_dir / "output" / "alx" / "sandbox_24w" / "outputs" / "sim"
    cfg_t6 = DesConfig(
        n_replications=n_replications,
        base_seed=42,
        demand_cv=0.10,
        lead_time_cv=0.08,
        sourcing_policy="closest",
        production_policy="min_changeover",
        consolidation_policy="ftl_lanes_only",
        backorder_mode="unlimited_backorder",
        facility_cost_basis="running_peak",
        enable_disruptions=True,
        parallel_mode="serial",
    )

    scenario_map = (
        ("baseline", "base", "基线方案"),
        ("shock_disruption", "shock", "冲击断供方案"),
        ("mitigation_buffer", "mitigation", "增库缓解方案"),
    )

    des_runs: dict[str, DesExperimentResult] = {}
    alx_runs: dict[str, AlxScenarioMetrics] = {}
    rates: dict[str, float] = {}
    all_conserved = True
    band_valid = True

    for sc_name, alx_folder, _ in scenario_map:
        bundle = load_case_scenario(case_dir, sc_name)
        rates[sc_name] = float(bundle.manifest.cny_per_usd)
        res = run_des_experiment(bundle, config=cfg_t6, run_id=f"T6_{sc_name}")
        des_runs[sc_name] = res
        if not res.conservation_audit.passed or not res.pnl_balanced:
            all_conserved = False
        cost_band = res.replication_bands.get("total_cost", [])
        if not cost_band or (cost_band[-1]["worst"] <= cost_band[-1]["best"] + 1e-6):
            band_valid = False
        alx_dir = alx_sim_root / alx_folder
        if alx_dir.is_dir() and any(alx_dir.glob("*.xlsx")):
            alx_runs[sc_name] = parse_alx_results_dir(alx_dir, scenario_id=bundle.scenario_id)

    def _des_usd(sc: str, key: str) -> float:
        r = des_runs[sc]
        val = r.total_cost if key == "Total Cost" else r.pnl.get(key, 0.0)
        return round(float(val) / rates[sc], 2)

    base_des_rev = _des_usd("baseline", "Revenue")
    base_des_cost = _des_usd("baseline", "Total Cost")
    base_alx_rev = float(alx_runs["baseline"].pnl.get("Revenue", 0.0)) if "baseline" in alx_runs else None
    base_alx_cost = float(alx_runs["baseline"].total_cost) if "baseline" in alx_runs else None

    rev_rel_ok = (
        base_alx_rev is not None and abs(base_des_rev - base_alx_rev) / max(1.0, base_alx_rev) <= 0.03
    )
    # 注：sandbox_24w ALX 实跑导出未开 benchmark_strict（VolumeDistance 简算运费 vs DES PER_KG_WITH_MIN 阶梯运费）
    cost_rel_ok = (
        base_alx_cost is not None and abs(base_des_cost - base_alx_cost) / max(1.0, base_alx_cost) <= 0.08
    )

    # 3 方案决策排序一致性断言（与 ALX 真实排序方向对齐）
    des_inv_mit_gt_base = (
        des_runs["mitigation_buffer"].inventory_summary["total_network_mean"]
        > des_runs["baseline"].inventory_summary["total_network_mean"]
    )
    des_fac_mit_gt_base = _des_usd("mitigation_buffer", "Facility Cost") > _des_usd("baseline", "Facility Cost")
    des_cost_mit_gt_base = _des_usd("mitigation_buffer", "Total Cost") > _des_usd("baseline", "Total Cost")
    des_cost_shock_ge_base = _des_usd("shock_disruption", "Total Cost") >= _des_usd("baseline", "Total Cost") * 0.995
    des_otif_mit_ge_base = (
        des_runs["mitigation_buffer"].service_level_summary["orders_end_mean"]
        >= des_runs["baseline"].service_level_summary["orders_end_mean"]
    )
    des_prof_base_gt_mit = _des_usd("baseline", "Profit") > _des_usd("mitigation_buffer", "Profit")

    alx_rank_ok = True
    if len(alx_runs) == 3:
        alx_rank_ok = (
            alx_runs["mitigation_buffer"].inventory_summary["total_network_mean"]
            > alx_runs["baseline"].inventory_summary["total_network_mean"]
            and alx_runs["mitigation_buffer"].total_cost > alx_runs["baseline"].total_cost
            and alx_runs["shock_disruption"].total_cost > alx_runs["baseline"].total_cost
            and alx_runs["baseline"].pnl["Profit"] > alx_runs["mitigation_buffer"].pnl["Profit"]
            and alx_runs["baseline"].pnl["Profit"] > alx_runs["shock_disruption"].pnl["Profit"]
        )

    ranking_ok = (
        des_inv_mit_gt_base
        and des_fac_mit_gt_base
        and des_cost_mit_gt_base
        and des_cost_shock_ge_base
        and des_otif_mit_ge_base
        and des_prof_base_gt_mit
        and alx_rank_ok
    )

    overall = (
        "PASS"
        if (all_conserved and band_valid and rev_rel_ok and cost_rel_ok and ranking_ok)
        else ("PENDING_ALX" if "baseline" not in alx_runs else "FAIL")
    )

    scenario_rows = []
    for sc_name, _, label in scenario_map:
        r = des_runs[sc_name]
        am = alx_runs.get(sc_name)
        scenario_rows.append(
            {
                "scenario_id": sc_name,
                "label": label,
                "des_revenue_usd": _des_usd(sc_name, "Revenue"),
                "alx_revenue_usd": round(float(am.pnl.get("Revenue", 0.0)), 2) if am else None,
                "des_total_cost_usd": _des_usd(sc_name, "Total Cost"),
                "alx_total_cost_usd": round(float(am.total_cost), 2) if am else None,
                "des_facility_cost_usd": _des_usd(sc_name, "Facility Cost"),
                "alx_facility_cost_usd": round(float(am.pnl.get("Facility Cost", 0.0)), 2) if am else None,
                "des_profit_usd": _des_usd(sc_name, "Profit"),
                "alx_profit_usd": round(float(am.pnl.get("Profit", 0.0)), 2) if am else None,
                "des_net_inv": round(float(r.inventory_summary["total_network_mean"]), 1),
                "alx_net_inv": round(float(am.inventory_summary.get("total_network_mean", 0.0)), 1) if am else None,
                "des_otif": round(float(r.service_level_summary["orders_end_mean"]), 4),
                "alx_otif": round(float(am.service_level_summary.get("orders_end_mean", 0.0)), 4) if am else None,
            }
        )

    return {
        "case_id": "bm_t6_sandbox_24w_multirep",
        "title": f"T6 综合多方案随机回归（sandbox_24w × {n_replications} Replications）",
        "status": overall,
        "n_replications": n_replications,
        "all_conserved": all_conserved,
        "band_valid": band_valid,
        "rev_rel_ok": rev_rel_ok,
        "cost_rel_ok": cost_rel_ok,
        "ranking_ok": ranking_ok,
        "scenario_rows": scenario_rows,
        "checks_detail": {
            "base_rev_delta_pct": round((base_des_rev - base_alx_rev) / base_alx_rev * 100, 2) if base_alx_rev else None,
            "base_cost_delta_pct": round((base_des_cost - base_alx_cost) / base_alx_cost * 100, 2) if base_alx_cost else None,
            "inv_mit_gt_base": des_inv_mit_gt_base,
            "fac_mit_gt_base": des_fac_mit_gt_base,
            "cost_mit_gt_base": des_cost_mit_gt_base,
            "cost_shock_ge_base": des_cost_shock_ge_base,
            "otif_mit_ge_base": des_otif_mit_ge_base,
            "prof_base_gt_mit": des_prof_base_gt_mit,
        },
    }


def _alx_lmo_shipments_totals(alx: AlxScenarioMetrics) -> dict[str, float]:
    """从 ALX LMO 导出的 装运表 + Milk Runs 中提取去重前真实全车次路线数、串点数、总件数与总里程。"""
    ss = alx.shipments_summary or {}
    ships = list(ss.get("shipments") or [])
    mruns = list(ss.get("milk_runs") or [])
    dist_map: dict[tuple[str, str], float] = {
        (str(m.get("source", "")).strip(), str(m.get("destinations", "")).strip()): float(m.get("distance_km", 0.0))
        for m in mruns
    }
    if ships:
        tot_routes = len(ships)
        multi_cnt = sum(1 for s in ships if len([d for d in str(s.get("destinations", "")).split(",") if d.strip()]) > 1)
        tot_qty = sum(float(s.get("amount_pcs", 0.0)) for s in ships)
        tot_dist = 0.0
        for s in ships:
            key = (str(s.get("source", "")).strip(), str(s.get("destinations", "")).strip())
            tot_dist += dist_map.get(key, 0.0)
        if tot_dist <= 0.0:
            tot_dist = float(ss.get("total_distance_km", 0.0))
        return {
            "total_routes": float(tot_routes),
            "multi_stop_routes": float(multi_cnt),
            "total_distance_km": round(tot_dist, 2),
            "total_delivered_qty": round(tot_qty, 2),
        }
    return {
        "total_routes": float(ss.get("milk_runs_count", 0)),
        "multi_stop_routes": float(
            sum(1 for m in mruns if len([d for d in str(m.get("destinations", "")).split(",") if d.strip()]) > 1)
        ),
        "total_distance_km": round(float(ss.get("total_distance_km", 0.0)), 2),
        "total_delivered_qty": round(float(ss.get("shipped_total_pcs", 0.0)), 2),
    }


def evaluate_t7_lmo_benchmark(
    root_dir: Path = ROOT_DIR,
    alx_t7a_override: AlxScenarioMetrics | None = None,
) -> dict[str, Any]:
    """运行 T7a (bm_t7_lmo_vrp 严格同边界 LMO) 与 T7b (sandbox_24w 已有 ALX 实跑交叉验证)。"""
    cases_root = root_dir / "cases" / "benchmarks"
    alx_root = root_dir / "output" / "alx" / "benchmarks"
    t7_case_dir = cases_root / "bm_t7_lmo_vrp"
    t7_alx_in = alx_root / "bm_t7_lmo_vrp" / "input" / "bm_t7_lmo_vrp_ALX_LMO.xlsx"
    t7_alx_out = alx_root / "bm_t7_lmo_vrp" / "alx_output"

    # --- T7a: 严格同边界 (1 仓 12 客 3 聚类, 150 件厢货, Straight 球面距离) ---
    bundle7 = load_case_scenario(t7_case_dir, "baseline")
    orders7 = bundle7.demand_orders.copy()
    flows7 = pd.DataFrame(
        [
            {
                "trace_id": str(r["trace_id"]),
                "dest_site_id": "DC_HUB",
                "dc_ready_at": str(r["order_created_at"]),
            }
            for _, r in orders7.iterrows()
        ]
    )
    vrp7 = solve_lastmile_vrp_and_gates(
        bundle7,
        "BENCH_T7A_LMO",
        orders7,
        flows7,
        distance_mode="straight_geodesic",
        stop_service_minutes=2.0,
        first_solution_strategy="PATH_MOST_CONSTRAINED_ARC",
        enforce_time_windows=True,
    )
    s7 = vrp7.summary
    t7a_notes: list[str] = []
    if int(s7["total_routes"]) != 3 or int(s7["multi_stop_routes"]) != 3:
        t7a_notes.append(f"T7a 未收敛为 3 条多点环线: total={s7['total_routes']}, multi={s7['multi_stop_routes']}")
    if int(s7["late_delivery_count"]) > 0 or abs(float(s7["total_delivered_qty"]) - 420.0) > 1e-3:
        t7a_notes.append(f"T7a 存在延迟或漏配: late={s7['late_delivery_count']}, qty={s7['total_delivered_qty']}")

    alx7a: AlxScenarioMetrics | None = alx_t7a_override
    if alx7a is None and t7_alx_out.is_dir():
        has_x = any(p for p in t7_alx_out.glob("*.xlsx") if not p.name.startswith("~$"))
        if has_x:
            alx7a = parse_alx_results_dir(t7_alx_out, scenario_id=bundle7.scenario_id)

    t7a_checks: list[GateCheck] = []
    if alx7a is not None and alx7a.shipments_summary:
        alx_t = _alx_lmo_shipments_totals(alx7a)
        rules7a = (
            ("路线数 / 发车数 (辆)", float(s7["total_routes"]), alx_t["total_routes"], 1.0, True),
            ("球面总行驶里程 (km)", float(s7["total_distance_km"]), alx_t["total_distance_km"], 0.03, False),
            ("末端总配送量 (pcs)", float(s7["total_delivered_qty"]), alx_t["total_delivered_qty"], 0.005, False),
        )
        t7a_fail = bool(t7a_notes)
        for label, dv, av, tol, is_abs in rules7a:
            thresh_str = f"≤ {tol:.0f}" if is_abs else f"≤ {tol * 100:.1f}%"
            if is_abs:
                ok = abs(dv - av) <= tol + 1e-9
                delta_str = f"{dv - av:+.0f}"
            else:
                rel = abs(dv - av) / max(1e-9, abs(av))
                ok = rel <= tol + 1e-9
                delta_str = f"{(dv - av) / max(1e-9, abs(av)) * 100:+.2f}%"
            st = "PASS" if ok else "FAIL"
            if st == "FAIL":
                t7a_fail = True
            t7a_checks.append(GateCheck(label, round(dv, 2), round(av, 2), delta_str, thresh_str, st))
        t7a_status = "FAIL" if t7a_fail else "PASS"
    else:
        for label, dv, thresh in (
            ("路线数 / 发车数 (辆)", float(s7["total_routes"]), "≤ 1"),
            ("球面总行驶里程 (km)", float(s7["total_distance_km"]), "±3.0%"),
            ("末端总配送量 (pcs)", float(s7["total_delivered_qty"]), "±0.5%"),
        ):
            t7a_checks.append(GateCheck(label, round(dv, 2), None, "-", thresh, "PENDING_ALX"))
        t7a_status = "FAIL" if t7a_notes else "PENDING_ALX"

    # --- T7b: 利用工作区已有 sandbox_24w/outputs/sim/mitigation 真实 ALX LMO 结果即时交叉验证 ---
    t7b_dir = root_dir / "output" / "alx" / "sandbox_24w" / "outputs" / "sim" / "mitigation"
    t7b_status = "PENDING_ALX"
    t7b_checks: list[GateCheck] = []
    t7b_vrp_summary: dict[str, Any] = {}
    t7b_alx_totals: dict[str, float] = {}
    if t7b_dir.is_dir() and (t7b_dir / "Milk Runs.xlsx").is_file() and (root_dir / "cases" / "examples" / "sandbox_24w" / "case.yaml").is_file():
        alx7b = parse_alx_results_dir(t7b_dir, scenario_id="Anylo_Sandbox_24W_Mitigation")
        t7b_alx_totals = _alx_lmo_shipments_totals(alx7b)
        b_mit = load_case_scenario(root_dir / "cases" / "examples" / "sandbox_24w", "mitigation_buffer")
        cust_rows = []
        flow_rows = []
        for idx, sh in enumerate((alx7b.shipments_summary or {}).get("shipments", []), 1):
            dests = [d.strip() for d in str(sh["destinations"]).split(",") if d.strip()]
            per_q = float(sh["amount_pcs"]) / max(1, len(dests))
            s_dt = pd.to_datetime(sh["start_date"])
            for j, dst in enumerate(dests, 1):
                tid = f"T7B_{idx}_{j}"
                cust_rows.append(
                    {
                        "trace_id": tid,
                        "customer_id": dst,
                        "order_qty": per_q,
                        "customer_due_at": (s_dt + pd.Timedelta(hours=12)).isoformat(),
                    }
                )
                flow_rows.append(
                    {
                        "trace_id": tid,
                        "dest_site_id": str(sh["source"]),
                        "dc_ready_at": (s_dt - pd.Timedelta(minutes=30)).isoformat(),
                    }
                )
        vrp7b = solve_lastmile_vrp_and_gates(
            b_mit,
            "BENCH_T7B_MITIGATION",
            pd.DataFrame(cust_rows),
            pd.DataFrame(flow_rows),
            distance_mode="road_detour",
        )
        t7b_vrp_summary = vrp7b.summary
        t7b_fail = False
        for label, dv, av, tol, is_abs in (
            ("总车次数 (辆)", float(t7b_vrp_summary["total_routes"]), t7b_alx_totals["total_routes"], 0.0, True),
            ("多点串点车次数 (辆)", float(t7b_vrp_summary["multi_stop_routes"]), t7b_alx_totals["multi_stop_routes"], 0.0, True),
            ("总配送量 (pcs)", float(t7b_vrp_summary["total_delivered_qty"]), t7b_alx_totals["total_delivered_qty"], 0.005, False),
            ("公路估计 vs ALX GIS 总里程 (km)", float(t7b_vrp_summary["total_distance_km"]), t7b_alx_totals["total_distance_km"], 0.10, False),
        ):
            thresh_str = f"≤ {tol:.0f}" if is_abs else f"≤ {tol * 100:.1f}%"
            if is_abs:
                ok = abs(dv - av) <= tol + 1e-9
                delta_str = f"{dv - av:+.0f}"
            else:
                rel = abs(dv - av) / max(1e-9, abs(av))
                ok = rel <= tol + 1e-9
                delta_str = f"{(dv - av) / max(1e-9, abs(av)) * 100:+.2f}%"
            st = "PASS" if ok else "FAIL"
            if st == "FAIL":
                t7b_fail = True
            t7b_checks.append(GateCheck(label, round(dv, 2), round(av, 2), delta_str, thresh_str, st))
        t7b_status = "FAIL" if t7b_fail else "PASS"

    return {
        "case_id": "bm_t7_lmo_vrp",
        "title": "T7 最后一公里路径优化与串点对标（OR-Tools CVRPTW vs ALX LMO）",
        "status": t7a_status if t7a_status != "PENDING_ALX" else t7b_status,
        "t7a_status": t7a_status,
        "t7a_checks": t7a_checks,
        "t7a_notes": t7a_notes,
        "t7a_vrp_summary": s7,
        "t7a_alx_input": str(t7_alx_in),
        "t7a_alx_output_dir": str(t7_alx_out),
        "t7b_status": t7b_status,
        "t7b_checks": t7b_checks,
        "t7b_vrp_summary": t7b_vrp_summary,
        "t7b_alx_totals": t7b_alx_totals,
    }


def evaluate_t8_risk_benchmark(
    root_dir: Path = ROOT_DIR,
    n_replications: int = 30,
    alx_t8a_override: AlxScenarioMetrics | None = None,
) -> dict[str, Any]:
    """运行 T8a (bm_t8_risk_analysis 30次随机风险分布) 与 T8b (sandbox_24w shock 已有实跑交叉验证)。"""
    cases_root = root_dir / "cases" / "benchmarks"
    alx_root = root_dir / "output" / "alx" / "benchmarks"
    t8_case_dir = cases_root / "bm_t8_risk_analysis"
    t8_alx_in = alx_root / "bm_t8_risk_analysis" / "input" / "bm_t8_risk_analysis_ALX_RISK.xlsx"
    t8_alx_out = alx_root / "bm_t8_risk_analysis" / "alx_output"

    # --- T8a: 严格同边界 4 态概率中断分布 (30 Replications) ---
    b8 = load_case_scenario(t8_case_dir, "baseline")
    rate8 = float(b8.manifest.cny_per_usd)
    cfg8 = BENCHMARK_DES_CONFIG.model_copy(
        update={
            "backorder_mode": "lost_sales",
            "allow_split_orders": False,
            "n_replications": n_replications,
            "enable_disruptions": True,
            "failure_service_level": 0.96,
            "recovery_service_level": 0.98,
        }
    )
    res8 = run_des_experiment(b8, config=cfg8, run_id="BENCH_T8_RISK")
    reps8 = res8.replications_summary
    profs8_usd = [round(float(r["profit"]) / rate8, 2) for r in reps8]
    costs8_usd = [round(float(r["total_cost"]) / rate8, 2) for r in reps8]
    revs8_usd = [round((float(r["total_cost"]) + float(r["profit"])) / rate8, 2) for r in reps8]
    ttrs8 = [float(r["alx_ttr_days"]) for r in reps8]
    hit_cnt8 = sum(1 for r in reps8 if int(r["events_triggered_count"]) > 0)
    trig_rate8 = round(hit_cnt8 / max(1, len(reps8)), 4)

    des8_dist = {
        "n_replications": len(reps8),
        "triggered_replications": hit_cnt8,
        "trigger_rate": trig_rate8,
        "revenue_mean_usd": round(float(np.mean(revs8_usd)), 2),
        "total_cost_mean_usd": round(float(np.mean(costs8_usd)), 2),
        "profit_mean_usd": round(float(np.mean(profs8_usd)), 2),
        "profit_best_usd": round(float(np.max(profs8_usd)), 2),
        "profit_worst_usd": round(float(np.min(profs8_usd)), 2),
        "profit_p10_usd": round(float(np.percentile(profs8_usd, 10)), 2),
        "profit_p90_usd": round(float(np.percentile(profs8_usd, 90)), 2),
        "alx_ttr_mean_days": round(float(np.mean(ttrs8)), 3),
        "alx_ttr_p90_days": round(float(np.percentile(ttrs8, 90)), 3),
        "alx_ttr_max_days": round(float(np.max(ttrs8)), 3),
        "otif_mean": round(float(res8.service_level_summary["orders_end_mean"]), 4),
        "all_conserved": bool(res8.conservation_audit.passed and res8.pnl_balanced),
    }

    t8a_notes: list[str] = []
    if not des8_dist["all_conserved"]:
        t8a_notes.append("T8a 多复制存在物质守恒或 P&L 勾稽偏差")
    if des8_dist["profit_best_usd"] <= des8_dist["profit_worst_usd"] + 1.0:
        t8a_notes.append("T8a 风险分布利润极差退化为 0")
    if des8_dist["alx_ttr_max_days"] <= 0.0:
        t8a_notes.append("T8a 停机后双阈值 TTR 仍为 0，缓冲过大未能检验恢复分布")
    if not (0.35 <= trig_rate8 <= 0.98):
        t8a_notes.append(f"T8a 事件触发率异常: {trig_rate8}")
    unhit_bad = [
        r for r in reps8 if int(r["events_triggered_count"]) == 0 and (float(r["alx_ttr_days"]) > 0.0 or float(r["dropped_qty"]) > 0.0)
    ]
    if unhit_bad:
        t8a_notes.append(f"T8a 未触发停机复制出现意外缺货 ({len(unhit_bad)}/{len(reps8)})")

    alx8a: AlxScenarioMetrics | None = alx_t8a_override
    if alx8a is None and t8_alx_out.is_dir():
        has_x = any(p for p in t8_alx_out.glob("*.xlsx") if not p.name.startswith("~$"))
        if has_x:
            alx8a = parse_alx_results_dir(t8_alx_out, scenario_id=b8.scenario_id)

    t8a_checks: list[GateCheck] = []
    if alx8a is not None and alx8a.risk_summary:
        rs = alx8a.risk_summary
        rs_rev = rs.get("revenue", {})
        rs_cost = rs.get("total_cost", {})
        rs_prof = rs.get("profit", {})
        rules8a = (
            ("至少1次中断触发占比", trig_rate8, float(rs.get("trigger_rate", 0.0)), 0.20, True),
            ("营收均值 Revenue Mean (USD)", des8_dist["revenue_mean_usd"], float(rs_rev.get("mean", 0.0)), 0.06, False),
            ("总成本均值 Total Cost Mean (USD)", des8_dist["total_cost_mean_usd"], float(rs_cost.get("mean", 0.0)), 0.06, False),
            ("利润均值 Profit Mean (USD)", des8_dist["profit_mean_usd"], float(rs_prof.get("mean", 0.0)), 0.10, False),
            ("最优复制利润 Best Profit (USD)", des8_dist["profit_best_usd"], float(rs_prof.get("best", 0.0)), 0.04, False),
            ("最差复制利润 Worst Profit (USD)", des8_dist["profit_worst_usd"], float(rs_prof.get("worst", 0.0)), 0.08, False),
            ("双阈值恢复时间均值 TTR Mean (天)", des8_dist["alx_ttr_mean_days"], float(rs.get("ttr_mean_days", 0.0)), 3.5, True),
            ("双阈值最差恢复时间 Worst TTR (天)", des8_dist["alx_ttr_max_days"], float(rs.get("ttr_max_days", 0.0)), 3.5, True),
        )
        t8a_fail = bool(t8a_notes)
        for label, dv, av, tol, is_abs in rules8a:
            thresh_str = f"≤ {tol:.2f}" if is_abs else f"≤ {tol * 100:.1f}%"
            if is_abs:
                ok = abs(dv - av) <= tol + 1e-9
                delta_str = f"{dv - av:+.3f}"
            else:
                rel = abs(dv - av) / max(1e-9, abs(av))
                ok = rel <= tol + 1e-9
                delta_str = f"{(dv - av) / max(1e-9, abs(av)) * 100:+.2f}%"
            st = "PASS" if ok else "FAIL"
            if st == "FAIL":
                t8a_fail = True
            t8a_checks.append(GateCheck(label, round(dv, 3), round(av, 3), delta_str, thresh_str, st))
        t8a_status = "FAIL" if t8a_fail else "PASS"
        required_t8a = (
            rs.get("n_replications"),
            rs.get("ttr_complete"),
            rs.get("ttr_censored"),
            rs.get("trigger_rate"),
            rs_rev.get("mean"),
            rs_cost.get("mean"),
            rs_prof.get("mean"),
            rs_prof.get("best"),
            rs_prof.get("worst"),
            rs.get("ttr_mean_days"),
            rs.get("ttr_max_days"),
        )
        if (
            any(value is None for value in required_t8a)
            or not rs["ttr_complete"]
            or rs["ttr_censored"]
            or int(rs["n_replications"]) != len(reps8)
        ):
            t8a_status = "INCOMPLETE"
            t8a_checks = [
                GateCheck(c.metric, c.des_value, None, "复制数或关键ALX指标缺失/不匹配", c.threshold_label, "INCOMPLETE")
                for c in t8a_checks
            ]
    else:
        for label, dv, thresh in (
            ("至少1次中断触发占比", trig_rate8, "≤ 0.20"),
            ("营收均值 Revenue Mean (USD)", des8_dist["revenue_mean_usd"], "±6.0%"),
            ("总成本均值 Total Cost Mean (USD)", des8_dist["total_cost_mean_usd"], "±6.0%"),
            ("利润均值 Profit Mean (USD)", des8_dist["profit_mean_usd"], "±10.0%"),
            ("最优复制利润 Best Profit (USD)", des8_dist["profit_best_usd"], "±4.0%"),
            ("最差复制利润 Worst Profit (USD)", des8_dist["profit_worst_usd"], "±8.0%"),
            ("双阈值恢复时间均值 TTR Mean (天)", des8_dist["alx_ttr_mean_days"], "≤ 3.50 天"),
            ("双阈值最差恢复时间 Worst TTR (天)", des8_dist["alx_ttr_max_days"], "≤ 3.50 天"),
        ):
            t8a_checks.append(GateCheck(label, round(dv, 3), None, "-", thresh, "PENDING_ALX"))
        t8a_status = "FAIL" if t8a_notes else "PENDING_ALX"

    # --- T8b: 既有 sandbox_24w/outputs/sim/shock 真实 ALX 10 复制 Risk analysis 即时交叉验证 ---
    t8b_dir = root_dir / "output" / "alx" / "sandbox_24w" / "outputs" / "sim" / "shock"
    t8b_status = "PENDING_ALX"
    t8b_checks: list[GateCheck] = []
    t8b_des_dist: dict[str, Any] = {}
    t8b_alx_dist: dict[str, Any] = {}
    if t8b_dir.is_dir() and (t8b_dir / "Events and Recovery （所有数据）.xlsx").is_file():
        b_shock = load_case_scenario(root_dir / "cases" / "examples" / "sandbox_24w", "shock_disruption")
        rate_s = float(b_shock.manifest.cny_per_usd)
        cfg_s = DesConfig(
            n_replications=20,
            base_seed=42,
            demand_cv=0.10,
            lead_time_cv=0.08,
            sourcing_policy="closest",
            production_policy="min_changeover",
            consolidation_policy="ftl_lanes_only",
            backorder_mode="unlimited_backorder",
            facility_cost_basis="running_peak",
            enable_disruptions=True,
            failure_service_level=0.96,
            recovery_service_level=0.98,
            parallel_mode="serial",
        )
        res_s = run_des_experiment(b_shock, config=cfg_s, run_id="BENCH_T8B_SHOCK")
        alx_s = parse_alx_results_dir(t8b_dir, scenario_id=b_shock.scenario_id)
        rs_s = alx_s.risk_summary or {}
        t8b_alx_dist = rs_s
        s_profs = [round(float(r["profit"]) / rate_s, 2) for r in res_s.replications_summary]
        s_costs = [round(float(r["total_cost"]) / rate_s, 2) for r in res_s.replications_summary]
        s_revs = [round((float(r["total_cost"]) + float(r["profit"])) / rate_s, 2) for r in res_s.replications_summary]
        s_ttrs = [float(r["alx_ttr_days"]) for r in res_s.replications_summary]
        s_trig = round(
            sum(1 for r in res_s.replications_summary if int(r["events_triggered_count"]) > 0)
            / max(1, len(res_s.replications_summary)),
            4,
        )
        t8b_des_dist = {
            "trigger_rate": s_trig,
            "revenue_mean_usd": round(float(np.mean(s_revs)), 2),
            "total_cost_mean_usd": round(float(np.mean(s_costs)), 2),
            "profit_mean_usd": round(float(np.mean(s_profs)), 2),
            "alx_ttr_mean_days": round(float(np.mean(s_ttrs)), 3),
            "alx_ttr_max_days": round(float(np.max(s_ttrs)), 3),
        }

        t8b_fail = not (res_s.conservation_audit.passed and res_s.pnl_balanced and t8b_des_dist["alx_ttr_max_days"] > 0.0)
        for label, dv, av, tol, is_abs in (
            ("中断触发复制占比", s_trig, float(rs_s.get("trigger_rate", 0.0)), 0.05, True),
            ("营收均值 Revenue Mean (USD)", t8b_des_dist["revenue_mean_usd"], float(rs_s.get("revenue", {}).get("mean", 0.0)), 0.05, False),
            ("总成本均值 Total Cost Mean (USD)", t8b_des_dist["total_cost_mean_usd"], float(rs_s.get("total_cost", {}).get("mean", 0.0)), 0.08, False),
            ("利润均值 Profit Mean (USD)", t8b_des_dist["profit_mean_usd"], float(rs_s.get("profit", {}).get("mean", 0.0)), 0.12, False),
            ("双阈值恢复时间均值 TTR Mean (天)", t8b_des_dist["alx_ttr_mean_days"], float(rs_s.get("ttr_mean_days", 0.0)), 3.5, True),
            ("双阈值最差恢复时间 Worst TTR (天)", t8b_des_dist["alx_ttr_max_days"], float(rs_s.get("ttr_max_days", 0.0)), 3.5, True),
        ):
            thresh_str = f"≤ {tol:.2f}" if is_abs else f"≤ {tol * 100:.1f}%"
            if is_abs:
                ok = abs(dv - av) <= tol + 1e-9
                delta_str = f"{dv - av:+.3f}"
            else:
                rel = abs(dv - av) / max(1e-9, abs(av))
                ok = rel <= tol + 1e-9
                delta_str = f"{(dv - av) / max(1e-9, abs(av)) * 100:+.2f}%"
            st = "PASS" if ok else "FAIL"
            if st == "FAIL":
                t8b_fail = True
            t8b_checks.append(GateCheck(label, round(dv, 3), round(av, 3), delta_str, thresh_str, st))
        required_t8b = (
            rs_s.get("n_replications"),
            rs_s.get("ttr_complete"),
            rs_s.get("ttr_censored"),
            rs_s.get("trigger_rate"),
            rs_s.get("revenue", {}).get("mean"),
            rs_s.get("total_cost", {}).get("mean"),
            rs_s.get("profit", {}).get("mean"),
            rs_s.get("ttr_mean_days"),
            rs_s.get("ttr_max_days"),
        )
        if (
            any(value is None for value in required_t8b)
            or not rs_s["ttr_complete"]
            or rs_s["ttr_censored"]
            or int(rs_s["n_replications"]) != len(res_s.replications_summary)
        ):
            t8b_status = "INCOMPLETE"
            t8b_checks = [
                GateCheck(c.metric, c.des_value, None, "复制数或关键ALX指标缺失/不匹配", c.threshold_label, "INCOMPLETE")
                for c in t8b_checks
            ]
        else:
            t8b_status = "FAIL" if t8b_fail else "PASS"

    return {
        "case_id": "bm_t8_risk_analysis",
        "title": f"T8 风险分布与恢复时间对标（DES {n_replications} reps vs ALX Risk analysis）",
        "status": t8a_status if t8a_status != "PENDING_ALX" else t8b_status,
        "t8a_status": t8a_status,
        "t8a_checks": t8a_checks,
        "t8a_notes": t8a_notes,
        "t8a_des_dist": des8_dist,
        "t8a_alx_input": str(t8_alx_in),
        "t8a_alx_output_dir": str(t8_alx_out),
        "t8b_status": t8b_status,
        "t8b_checks": t8b_checks,
        "t8b_des_dist": t8b_des_dist,
        "t8b_alx_dist": t8b_alx_dist,
    }


def run_all_benchmarks(
    root_dir: Path = ROOT_DIR,
    include_t6: bool = True,
    t6_replications: int = 20,
    include_t7_lmo: bool = False,
    include_t8_risk: bool = False,
) -> tuple[list[dict[str, Any]], Path]:
    """运行 T1–T8 DES/LMO/Risk 基准并与现有 ALX 结果目录比对，生成 Markdown 裁判报告。"""
    cases_root = root_dir / "cases" / "benchmarks"
    alx_root = root_dir / "output" / "alx" / "benchmarks"
    report_path = root_dir / "output" / "reports" / "des_alx_benchmark_report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    if include_t8_risk:
        title_span = "T1–T8"
    elif include_t7_lmo:
        title_span = "T1–T7"
    else:
        title_span = "T1–T6"
    lmo_note = (
        "T7-LMO 检验自主 OR-Tools CVRPTW 与 ALX `Last mile optimization` 的路线数、串点结构与行驶里程。"
        if include_t7_lmo
        else "本验证矩阵不包含最后一公里路径优化（LMO / VRP）。"
    )
    risk_note = (
        "T8-Risk 检验随机概率中断下的营收/成本/利润分布及双阈值恢复时间（TTR `0.96 → 0.98`）。"
        if include_t8_risk
        else ""
    )
    lines: list[str] = [
        f"# 自主 DES vs anyLogistix (ALX) 同边界基准对标报告 ({title_span})",
        "",
        f"说明：T1–T5b 聚焦确定性/机制隔离边界与 ALX `Simulation` 严格同边界对标；T6 检验 `sandbox_24w` 多 Replication 统计均值与多方案管理决策排序一致性。{lmo_note} {risk_note}".strip(),
        "",
    ]

    for bm_id, title in BENCHMARK_SPECS:
        case_dir = cases_root / bm_id
        if not (case_dir / "case.yaml").is_file():
            raise FileNotFoundError(f"缺少基准案例 {case_dir}，请先运行 scripts/build_des_benchmarks.py")

        bundle = load_case_scenario(case_dir, "baseline")
        cfg_case = _CONFIG_BY_CASE.get(bm_id, BENCHMARK_DES_CONFIG)
        des_res = run_des_experiment(bundle, config=cfg_case, run_id=f"BENCH_{bm_id}")
        rate = float(bundle.manifest.cny_per_usd)

        extra_notes: list[str] = []
        if bm_id == "bm_t5b_ftl_consolidation":
            res_imm = run_des_experiment(
                bundle,
                config=BENCHMARK_DES_CONFIG.model_copy(update={"consolidation_policy": "immediate"}),
                run_id=f"BENCH_{bm_id}_IMM",
            )
            ftl_trucks = len({f["flow_id"] for f in des_res.representative_flows})
            imm_trucks = len({f["flow_id"] for f in res_imm.representative_flows})
            if ftl_trucks >= imm_trucks:
                extra_notes.append(f"T5b FTL 合运未减少厂际发车数: ftl={ftl_trucks} vs immediate={imm_trucks}")

        alx_in = alx_root / bm_id / "input" / f"{bm_id}_ALX_SIM.xlsx"
        alx_out_dir = alx_root / bm_id / "alx_output"
        has_alx_xlsx = alx_out_dir.is_dir() and any(
            p for p in alx_out_dir.glob("*.xlsx") if not p.name.startswith("~$")
        )
        alx_metrics = parse_alx_results_dir(alx_out_dir, scenario_id=bundle.scenario_id) if has_alx_xlsx else None

        ev = evaluate_benchmark_case(bm_id, des_res, alx_metrics, cny_per_usd=rate, extra_structural_notes=extra_notes)
        ev["title"] = title
        ev["alx_input"] = str(alx_in)
        ev["alx_output_dir"] = str(alx_out_dir)
        ev["des_summary"] = {
            "revenue_usd": round(des_res.pnl.get("Revenue", 0.0) / rate, 2),
            "total_cost_usd": round(des_res.total_cost / rate, 2),
            "profit_usd": round(des_res.pnl.get("Profit", 0.0) / rate, 2),
            "otif": des_res.service_level_summary.get("orders_end_mean"),
            "produced_qty": des_res.total_produced_qty,
            "co_hours": des_res.changeover_total_hours,
            "net_inv_mean": des_res.inventory_summary.get("total_network_mean"),
            "dropped_qty": des_res.fulfillment_summary.get("dropped_qty", 0.0),
            "backlog_orders": des_res.backlog_orders_count,
            "distinct_trucks": len({f["flow_id"] for f in des_res.representative_flows}),
        }
        results.append(ev)

        lines.extend(
            [
                f"## {title}（`{bm_id}`）— 状态：`{ev['status']}`",
                "",
                f"- ALX 导入包：`{alx_in}`",
                f"- ALX 结果接收目录：`{alx_out_dir}`",
                f"- DES 内部守恒：`{'PASS' if des_res.conservation_audit.passed else 'FAIL'}`（最大绝对误差 `{des_res.conservation_audit.max_abs_error}`）｜P&L 勾稽：`{'PASS' if des_res.pnl_balanced else 'FAIL'}`",
            ]
        )
        if alx_metrics is not None and float(alx_metrics.pnl.get("Fleet cost", 0.0)) > 0.0:
            fleet_c = float(alx_metrics.pnl["Fleet cost"])
            ex_fleet_tot = round(float(alx_metrics.total_cost) - fleet_c, 2)
            lines.append(
                f"- 车队费提示：ALX 含 `Fleet cost = ${fleet_c:,.2f}`（扣除后总成本为 `${ex_fleet_tot:,.2f}`）"
            )
        lines.append("")
        if ev["structural_notes"]:
            for note in ev["structural_notes"]:
                lines.append(f"> [!CAUTION]\n> {note}")
            lines.append("")

        lines.extend(
            [
                "| 对标指标 | 自主 DES | ALX 实跑 | 偏差 | 门禁红线 | 结论 |",
                "| :--- | ---: | ---: | ---: | ---: | :---: |",
            ]
        )
        for chk in ev["checks"]:
            dv_s = f"{chk.des_value:,.2f}" if chk.des_value is not None else "-"
            av_s = f"{chk.alx_value:,.2f}" if chk.alx_value is not None else "待回填"
            lines.append(
                f"| {chk.metric} | {dv_s} | {av_s} | {chk.delta_label} | {chk.threshold_label} | `{chk.status}` |"
            )
        lines.append("")

    if include_t6 and (root_dir / "cases" / "examples" / "sandbox_24w" / "case.yaml").is_file():
        t6 = evaluate_t6_sandbox_multirep(root_dir=root_dir, n_replications=t6_replications)
        t6["des_summary"] = {
            "revenue_usd": t6["scenario_rows"][0]["des_revenue_usd"],
            "total_cost_usd": t6["scenario_rows"][0]["des_total_cost_usd"],
            "profit_usd": t6["scenario_rows"][0]["des_profit_usd"],
            "otif": t6["scenario_rows"][0]["des_otif"],
            "produced_qty": 0.0,
            "co_hours": 0.0,
            "net_inv_mean": t6["scenario_rows"][0]["des_net_inv"],
        }
        results.append(t6)
        cd = t6["checks_detail"]
        lines.extend(
            [
                f"## {t6['title']}（`{t6['case_id']}`）— 状态：`{t6['status']}`",
                "",
                f"- 全量 {t6['n_replications']}×3 次复制守恒：`{t6['all_conserved']}` ｜ 置信带非退化：`{t6['band_valid']}` ｜ 3 方案管理决策排序一致性：`{t6['ranking_ok']}`",
                f"- 基线对标偏差（非 `benchmark_strict` 实跑对照）：营收 `{cd['base_rev_delta_pct']}%`（红线 `±3%`）｜总成本 `{cd['base_cost_delta_pct']}%`（红线 `±8%`，含 `PER_KG_WITH_MIN` vs `VolumeDistance` 运价粒度差）",
                "",
                "| 方案 | DES 营收 (USD) | ALX 营收 (USD) | DES 总成本 (USD) | ALX 总成本 (USD) | DES 场地费 (USD) | ALX 场地费 (USD) | DES 时均库存 | ALX 时均库存 | DES OTIF | ALX OTIF |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for row in t6["scenario_rows"]:
            alx_rev_s = f"{row['alx_revenue_usd']:,.2f}" if row["alx_revenue_usd"] is not None else "-"
            alx_cost_s = f"{row['alx_total_cost_usd']:,.2f}" if row["alx_total_cost_usd"] is not None else "-"
            alx_fac_s = f"{row['alx_facility_cost_usd']:,.2f}" if row["alx_facility_cost_usd"] is not None else "-"
            alx_inv_s = f"{row['alx_net_inv']:,.1f}" if row["alx_net_inv"] is not None else "-"
            alx_otif_s = f"{row['alx_otif']:.4f}" if row["alx_otif"] is not None else "-"
            lines.append(
                f"| {row['label']} (`{row['scenario_id']}`) | {row['des_revenue_usd']:,.2f} | "
                f"{alx_rev_s} | {row['des_total_cost_usd']:,.2f} | {alx_cost_s} | "
                f"{row['des_facility_cost_usd']:,.2f} | {alx_fac_s} | "
                f"{row['des_net_inv']:,.1f} | {alx_inv_s} | "
                f"{row['des_otif']:.4f} | {alx_otif_s} |"
            )
        lines.append("")

    if include_t7_lmo and (cases_root / "bm_t7_lmo_vrp" / "case.yaml").is_file():
        t7 = evaluate_t7_lmo_benchmark(root_dir=root_dir)
        s7 = t7["t7a_vrp_summary"]
        t7["des_summary"] = {
            "revenue_usd": 0.0,
            "total_cost_usd": 0.0,
            "profit_usd": 0.0,
            "otif": 1.0 if s7["late_delivery_count"] == 0 else 0.0,
            "produced_qty": s7["total_delivered_qty"],
            "co_hours": 0.0,
            "net_inv_mean": s7["total_distance_km"],
        }
        results.append(t7)
        lines.extend(
            [
                f"## {t7['title']}（`{t7['case_id']}`）— 状态：T7a `{t7['t7a_status']}` / T7b `{t7['t7b_status']}`",
                "",
                f"- T7a 严格同边界导入包：`{t7['t7a_alx_input']}`",
                f"- T7a ALX 结果接收目录：`{t7['t7a_alx_output_dir']}`",
                f"- T7a OR-Tools 收敛结构：`{s7['total_routes']}` 条多点环线（每车 4 客户 140 件 / 150 件，装载率 `93.33%`，准时零延迟）",
                "",
                "### T7a 严格同边界基准（1 枢纽仓 × 12 客户 3 聚类 × `Straight=True` 球面距离）",
                "",
                "| 对标指标 | 自主 OR-Tools VRP | ALX LMO 实跑 | 偏差 | 门禁红线 | 结论 |",
                "| :--- | ---: | ---: | ---: | ---: | :---: |",
            ]
        )
        for chk in t7["t7a_checks"]:
            dv_s = f"{chk.des_value:,.2f}" if chk.des_value is not None else "-"
            av_s = f"{chk.alx_value:,.2f}" if chk.alx_value is not None else "待回填"
            lines.append(
                f"| {chk.metric} | {dv_s} | {av_s} | {chk.delta_label} | {chk.threshold_label} | `{chk.status}` |"
            )
        lines.append("")
        if t7["t7b_checks"]:
            lines.extend(
                [
                    "### T7b 已有实跑交叉验证（`sandbox_24w/outputs/sim/mitigation` 真实 ALX LMO 5 车次配发波次）",
                    "",
                    "| 对标指标 | 自主 OR-Tools VRP (`1.25×` 曲折) | ALX LMO 实跑 (GIS 路网) | 偏差 | 门禁红线 | 结论 |",
                    "| :--- | ---: | ---: | ---: | ---: | :---: |",
                ]
            )
            for chk in t7["t7b_checks"]:
                dv_s = f"{chk.des_value:,.2f}" if chk.des_value is not None else "-"
                av_s = f"{chk.alx_value:,.2f}" if chk.alx_value is not None else "-"
                lines.append(
                    f"| {chk.metric} | {dv_s} | {av_s} | {chk.delta_label} | {chk.threshold_label} | `{chk.status}` |"
                )
            lines.append("")

    if include_t8_risk and (cases_root / "bm_t8_risk_analysis" / "case.yaml").is_file():
        t8 = evaluate_t8_risk_benchmark(root_dir=root_dir)
        d8 = t8["t8a_des_dist"]
        t8["des_summary"] = {
            "revenue_usd": d8["revenue_mean_usd"],
            "total_cost_usd": d8["total_cost_mean_usd"],
            "profit_usd": d8["profit_mean_usd"],
            "otif": d8["otif_mean"],
            "produced_qty": 0.0,
            "co_hours": 0.0,
            "net_inv_mean": d8["alx_ttr_mean_days"],
        }
        results.append(t8)
        lines.extend(
            [
                f"## {t8['title']}（`{t8['case_id']}`）— 状态：T8a `{t8['t8a_status']}` / T8b `{t8['t8b_status']}`",
                "",
                f"- T8a 严格同边界导入包：`{t8['t8a_alx_input']}`",
                f"- T8a ALX 结果接收目录：`{t8['t8a_alx_output_dir']}`",
                f"- T8a DES 30 次复制守恒：`{'PASS' if d8['all_conserved'] else 'FAIL'}` ｜ 触发率 `{d8['triggered_replications']}/{d8['n_replications']} ({d8['trigger_rate']:.1%})` ｜ 利润区间 `${d8['profit_worst_usd']:,.2f}` ~ `${d8['profit_best_usd']:,.2f}` ｜ 双阈值 TTR (`0.96→0.98`) 均值 `{d8['alx_ttr_mean_days']} 天` / P90 `{d8['alx_ttr_p90_days']} 天` / 最差 `{d8['alx_ttr_max_days']} 天`",
                "",
                "### T8a 严格同边界基准（12 周日度订单 × 早停 8 天 `p=0.50` + 晚停 12 天 `p=0.50` × 30 Replications）",
                "",
                "| 对标指标 | 自主 DES | ALX Risk analysis | 偏差 | 门禁红线 | 结论 |",
                "| :--- | ---: | ---: | ---: | ---: | :---: |",
            ]
        )
        if t8["t8a_notes"]:
            for note in t8["t8a_notes"]:
                lines.append(f"> [!CAUTION]\n> {note}")
            lines.append("")
        for chk in t8["t8a_checks"]:
            dv_s = f"{chk.des_value:,.3f}" if chk.des_value is not None else "-"
            av_s = f"{chk.alx_value:,.3f}" if chk.alx_value is not None else "待回填"
            lines.append(
                f"| {chk.metric} | {dv_s} | {av_s} | {chk.delta_label} | {chk.threshold_label} | `{chk.status}` |"
            )
        lines.append("")
        if t8["t8b_checks"]:
            alx_b = t8["t8b_alx_dist"]
            des_b = t8["t8b_des_dist"]
            lines.extend(
                [
                    "### T8b 已有实跑交叉验证（`sandbox_24w/outputs/sim/shock` 真实 ALX `Risk analysis` 10 复制）",
                    "",
                    f"- 备注：ALX `shock` 导出为 10 次随机需求+断供复制，其双阈值 TTR 均值为 `{alx_b.get('ttr_mean_days', 0.0)} 天`（DES 20 复制全量均值为 `{des_b.get('alx_ttr_mean_days', 0.0)} 天`，受 `demand_cv` 尾部缺货差异影响，此处 T8b 门禁核对触发率、营收、总成本与利润均值分布）。",
                    "",
                    "| 对标指标 | 自主 DES (20 reps) | ALX Risk analysis (10 reps) | 偏差 | 门禁红线 | 结论 |",
                    "| :--- | ---: | ---: | ---: | ---: | :---: |",
                ]
            )
            for chk in t8["t8b_checks"]:
                dv_s = f"{chk.des_value:,.3f}" if chk.des_value is not None else "-"
                av_s = f"{chk.alx_value:,.3f}" if chk.alx_value is not None else "-"
                lines.append(
                    f"| {chk.metric} | {dv_s} | {av_s} | {chk.delta_label} | {chk.threshold_label} | `{chk.status}` |"
                )
            lines.append("")

    report_path.write_text("\n".join(lines), encoding="utf-8")
    return results, report_path


def main() -> None:
    results, report_path = run_all_benchmarks(
        ROOT_DIR,
        include_t6=True,
        t6_replications=20,
        include_t7_lmo=True,
        include_t8_risk=True,
    )
    print(f"=== DES vs ALX 基准报告已生成: {report_path} ===")
    for item in results:
        ds = item["des_summary"]
        print(
            f"  {item['case_id']} [{item['status']}]: "
            f"Rev=${ds['revenue_usd']:,.2f}, Cost=${ds['total_cost_usd']:,.2f}, "
            f"OTIF={ds['otif']}, Prod={ds['produced_qty']:.0f}, CO={ds['co_hours']:.2f}h, Inv={ds['net_inv_mean']}"
        )


if __name__ == "__main__":
    main()
