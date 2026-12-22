"""多 Replication 并行 DES 实验编排与置信带聚合器。"""

from __future__ import annotations

import os
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from typing import Any

import numpy as np

from engine.des.compiler import CompiledDesNetwork, compile_case_to_des_network
from engine.des.contracts import ConservationAudit, DesConfig, DesExperimentResult, SingleRepResult
from engine.des.kernel import run_single_replication
from engine.inventory_policy import PolicyPlan
from engine.scenario_loader import CaseBundle


def _run_rep_worker(
    args: tuple[CompiledDesNetwork, dict[str, Any], int, int, PolicyPlan | None],
) -> SingleRepResult:
    """顶层可 pickle 多进程 worker。"""
    net, cfg_dict, seed, rep_idx, plan = args
    cfg = DesConfig.model_validate(cfg_dict)
    return run_single_replication(
        net=net, config=cfg, seed=seed, replication_idx=rep_idx, policy_plan=plan
    )


def _build_band_points(
    matrix: np.ndarray,
    higher_is_better: bool,
) -> list[dict[str, float]]:
    """从 shape=(n_reps, n_days) 构建每天 Best / Mean / Worst / P10 / P50 / P90 置信带。"""
    n_days = matrix.shape[1]
    pts: list[dict[str, float]] = []
    for d in range(n_days):
        col = matrix[:, d]
        c_min = float(np.min(col))
        c_max = float(np.max(col))
        c_mean = float(np.mean(col))
        c_p10 = float(np.percentile(col, 10))
        c_p50 = float(np.percentile(col, 50))
        c_p90 = float(np.percentile(col, 90))
        best = c_max if higher_is_better else c_min
        worst = c_min if higher_is_better else c_max
        pts.append(
            {
                "day_no": float(d + 1),
                "best": round(best, 4),
                "mean": round(c_mean, 4),
                "worst": round(worst, 4),
                "p10": round(c_p10, 4),
                "p50": round(c_p50, 4),
                "p90": round(c_p90, 4),
            }
        )
    return pts


def run_des_experiment(
    bundle: CaseBundle,
    config: DesConfig | None = None,
    run_id: str | None = None,
    network: CompiledDesNetwork | None = None,
    policy_plan: PolicyPlan | None = None,
) -> DesExperimentResult:
    """执行多 Replication 表驱动供应链离散事件仿真实验。

    ``policy_plan``（P3.2 Slice C3-2）为按（站点, 产品）解析完成的库存策略计划；
    ``None`` 时完全等价于旧行为（整场运行单一策略 + 全局盘点周期）。
    """
    cfg = config or DesConfig()
    t0 = time.perf_counter()

    net = network if network is not None else compile_case_to_des_network(bundle)
    n_reps = max(1, int(cfg.n_replications))
    rid = run_id or f"DES_{bundle.scenario_id}_{uuid.uuid4().hex[:8]}"

    workload = len(net.order_qty) * n_reps
    use_process = False
    if cfg.parallel_mode == "process" and n_reps >= 2:
        use_process = True
    elif cfg.parallel_mode == "auto" and workload >= 8000 and n_reps >= 4 and cfg.max_workers > 1:
        use_process = True

    reps: list[SingleRepResult] = []
    if use_process:
        cfg_dict = cfg.model_dump()
        tasks = [
            (net, cfg_dict, int(cfg.base_seed) + r, r + 1, policy_plan)
            for r in range(n_reps)
        ]
        n_workers = min(int(cfg.max_workers), n_reps, max(1, os.cpu_count() or 2))
        with ProcessPoolExecutor(max_workers=n_workers) as pool:
            reps = list(pool.map(_run_rep_worker, tasks))
    else:
        for r in range(n_reps):
            reps.append(
                run_single_replication(
                    net=net,
                    config=cfg,
                    seed=int(cfg.base_seed) + r,
                    replication_idx=r + 1,
                    policy_plan=policy_plan,
                )
            )

    elapsed = max(1e-5, time.perf_counter() - t0)
    total_sim_orders = max(1, len(net.order_qty)) * n_reps
    orders_per_sec = round(total_sim_orders / elapsed, 1)

    # 聚合 P&L 均值
    pnl_keys = (
        "Revenue",
        "Inventory Spend",
        "Production Cost",
        "Changeover Cost",
        "Transportation Cost",
        "Inventory Carrying Cost",
        "Facility Cost",
        "Other Cost",
        "Profit",
    )
    pnl_mean = {
        k: round(float(np.mean([r.pnl.get(k, 0.0) for r in reps])), 2)
        for k in pnl_keys
    }
    total_cost_arr = np.array([r.total_cost for r in reps], dtype=float)
    total_cost_mean = round(float(np.mean(total_cost_arr)), 2)

    # 选择最接近中位总成本的复制作为代表性复制
    med_cost = float(np.median(total_cost_arr))
    rep_idx_med = int(np.argmin(np.abs(total_cost_arr - med_cost)))
    med_rep = reps[rep_idx_med]

    otif_arr = np.array([r.otif_ratio for r in reps], dtype=float)
    prod_sl_arr = np.array([r.product_service_level for r in reps], dtype=float)
    lt_mean_arr = np.array([r.mean_lead_time_days for r in reps], dtype=float)
    lt_max_arr = np.array([r.max_lead_time_days for r in reps], dtype=float)
    inv_arr = np.array([r.available_inventory_mean for r in reps], dtype=float)
    tot_net_inv_arr = np.array([r.total_network_inventory_mean for r in reps], dtype=float)
    bw_arr = np.array([r.bullwhip_mean for r in reps], dtype=float)

    service_level_summary = {
        "mean": round(float(np.mean(prod_sl_arr)), 4),
        "p10": round(float(np.percentile(prod_sl_arr, 10)), 4),
        "p90": round(float(np.percentile(prod_sl_arr, 90)), 4),
        "orders_end_mean": round(float(np.mean(otif_arr)), 4),
        "orders_p10": round(float(np.percentile(otif_arr, 10)), 4),
        "orders_p90": round(float(np.percentile(otif_arr, 90)), 4),
    }

    inventory_summary = {
        "mean": round(float(np.mean(inv_arr)), 2),
        "p10": round(float(np.percentile(inv_arr, 10)), 2),
        "p90": round(float(np.percentile(inv_arr, 90)), 2),
        "total_network_mean": round(float(np.mean(tot_net_inv_arr)), 2),
    }

    safety_stock_summary = {
        "mean_units": round(float(np.mean([r.safety_stock_mean for r in reps])), 2),
    }

    lead_time_summary = {
        "mean_days": round(float(np.mean(lt_mean_arr)), 3),
        "max_days": round(float(np.max(lt_max_arr)), 3),
    }

    fulfillment_summary = {
        "on_time_qty": round(float(np.mean([r.on_time_qty for r in reps])), 2),
        "late_qty": round(float(np.mean([r.late_qty for r in reps])), 2),
        "dropped_qty": round(float(np.mean([r.dropped_qty for r in reps])), 2),
        "stockout_penalty_cny": round(float(np.mean([r.stockout_penalty_cny for r in reps])), 2),
    }

    shipments_summary = {
        "shipments_count": round(float(np.mean([r.shipments_count for r in reps])), 1),
        "total_distance_km": round(float(np.mean([r.total_distance_km for r in reps])), 2),
        "avg_load_factor": round(float(np.mean([r.avg_load_factor for r in reps])), 4),
        "milk_runs": [],
    }

    orders_summary = {
        "total_orders": med_rep.total_orders,
        "satisfied_ratio": round(float(np.mean([r.satisfied_orders / max(1, r.total_orders) for r in reps])), 4),
        "avg_actual_lead_time_days": round(float(np.mean(lt_mean_arr)), 3),
    }

    bullwhip_summary = {
        "mean": round(float(np.mean(bw_arr)), 4),
        "p90": round(float(np.percentile(bw_arr, 90)), 4),
    }

    rec_days = [r.recovery_mean_days for r in reps if r.events_triggered_count > 0]
    alx_ttrs_all = [r.alx_ttr_days for r in reps]
    alx_ttrs_hit = [r.alx_ttr_days for r in reps if r.events_triggered_count > 0]
    recovery_summary = {
        "mean_days": round(float(np.mean(rec_days)), 3) if rec_days else 0.0,
        "alx_ttr_mean_days": round(float(np.mean(alx_ttrs_all)), 3) if alx_ttrs_all else 0.0,
        "alx_ttr_p90_days": round(float(np.percentile(alx_ttrs_all, 90)), 3) if alx_ttrs_all else 0.0,
        "alx_ttr_max_days": round(float(np.max(alx_ttrs_all)), 3) if alx_ttrs_all else 0.0,
        "alx_ttr_triggered_mean_days": round(float(np.mean(alx_ttrs_hit)), 3) if alx_ttrs_hit else 0.0,
        "trigger_rate": round(len(alx_ttrs_hit) / max(1, len(reps)), 4),
    }

    # 复制置信带构建
    n_days = net.horizon_days
    # 将日度指标填充并抽取置信带
    rev_mat = np.array([r.daily_revenue for r in reps], dtype=float)
    cost_mat = np.array([r.daily_total_cost for r in reps], dtype=float)
    prof_mat = np.array([r.daily_profit for r in reps], dtype=float)
    inv_mat = np.array([r.daily_inventory for r in reps], dtype=float)
    sl_mat = np.array([r.daily_service_level for r in reps], dtype=float)
    lt_mat = np.array([r.daily_lead_time for r in reps], dtype=float)
    on_t_mat = np.cumsum(np.array([r.daily_on_time for r in reps], dtype=float), axis=1)
    late_mat = np.cumsum(np.array([r.daily_late for r in reps], dtype=float), axis=1)
    drop_mat = np.cumsum(np.array([r.daily_dropped for r in reps], dtype=float), axis=1)

    # 抽样避免 168+ 天过高图表点数；若 > 60 天按 3 天抽样保留首尾
    if n_days > 60:
        sample_cols = list(range(0, n_days, max(1, n_days // 56)))
        if (n_days - 1) not in sample_cols:
            sample_cols.append(n_days - 1)
    else:
        sample_cols = list(range(n_days))

    def _sub_band(mat: np.ndarray, higher_is_better: bool) -> list[dict[str, float]]:
        pts = _build_band_points(mat[:, sample_cols], higher_is_better)
        for p, orig_d in zip(pts, sample_cols, strict=True):
            p["day_no"] = float(orig_d + 1)
        return pts

    replication_bands: dict[str, list[dict[str, float]]] = {
        "profit": _sub_band(prof_mat, True),
        "total_cost": _sub_band(cost_mat, False),
        "revenue": _sub_band(np.cumsum(rev_mat, axis=1), True),
        "target_service_level": _sub_band(sl_mat, True),
        "available_inventory": _sub_band(inv_mat, True),
        "mean_lead_time": _sub_band(lt_mat, False),
        "fulfillment_on_time": _sub_band(on_t_mat, True),
        "fulfillment_late": _sub_band(late_mat, False),
        "demand_dropped": _sub_band(drop_mat, False),
    }

    daily_timeseries: list[dict[str, Any]] = []
    mean_prof = np.mean(prof_mat, axis=0)
    mean_cost = np.mean(cost_mat, axis=0)
    mean_inv = np.mean(inv_mat, axis=0)
    mean_sl = np.mean(sl_mat, axis=0)
    for d in sample_cols:
        daily_timeseries.extend(
            [
                {"metric_name": "profit", "object_id": "ALL", "day_no": float(d + 1), "value": round(float(mean_prof[d]), 2)},
                {"metric_name": "total_cost", "object_id": "ALL", "day_no": float(d + 1), "value": round(float(mean_cost[d]), 2)},
                {"metric_name": "available_inventory", "object_id": "ALL", "day_no": float(d + 1), "value": round(float(mean_inv[d]), 2)},
                {"metric_name": "target_service_level", "object_id": "ALL", "day_no": float(d + 1), "value": round(float(mean_sl[d]), 4)},
            ]
        )

    # 守恒汇总（所有复制全部通过才算通过）
    all_passed = all(r.conservation_audit.passed for r in reps)
    max_err = max(r.conservation_audit.max_abs_error for r in reps)
    min_oh = min(r.conservation_audit.min_on_hand for r in reps)
    all_violations: list[str] = []
    for r in reps:
        for v in r.conservation_audit.violations:
            if len(all_violations) < 20:
                all_violations.append(f"rep#{r.replication}: {v}")

    conservation = ConservationAudit(
        passed=all_passed,
        max_abs_error=round(max_err, 9),
        min_on_hand=round(min_oh, 6),
        checked_pairs=med_rep.conservation_audit.checked_pairs * n_reps,
        violations=all_violations,
    )

    replications_summary = [
        {
            "replication": r.replication,
            "seed": r.seed,
            "total_cost": r.total_cost,
            "profit": r.pnl.get("Profit", 0.0),
            "otif_ratio": r.otif_ratio,
            "product_service_level": r.product_service_level,
            "dropped_qty": r.dropped_qty,
            "available_inventory_mean": r.available_inventory_mean,
            "shipments_count": r.shipments_count,
            "events_triggered_count": r.events_triggered_count,
            "disruption_duration_days": r.disruption_duration_days,
            "operational_ttr_days": r.operational_ttr_days,
            "tts_days": r.tts_days,
            "alx_ttr_days": r.alx_ttr_days,
            "triggered_event_targets": list(r.triggered_event_targets),
        }
        for r in reps
    ]

    # 库存策略生效统计、持有成本拆分与运行快照（P3.2 Slice C3-2）
    carrying_total = float(pnl_mean.get("Inventory Carrying Cost", 0.0))
    carrying_ss = round(float(np.mean([r.carrying_cost_safety_stock for r in reps])), 2)
    carrying_cost_summary = {
        "total": round(carrying_total, 2),
        "safety_stock": carrying_ss,
        "other": round(carrying_total - carrying_ss, 2),
    }
    dos_zero_pairs = sorted({p for r in reps for p in r.dos_zero_demand_pairs})[:200]
    dos_floor_pairs = sorted({p for r in reps for p in r.dos_floor_pairs})[:200]
    clamped_pairs = sorted({p for r in reps for p in r.policy_clamped_pairs})[:200]
    policy_summary: dict[str, Any] = {
        "plan_applied": policy_plan is not None,
        "dos_zero_demand_pairs": dos_zero_pairs,
        "dos_zero_demand_skipped": int(
            round(float(np.mean([r.dos_zero_demand_skipped for r in reps])))
        ),
        "dos_floor_pairs": dos_floor_pairs,
        "dos_floor_orders": int(round(float(np.mean([r.dos_floor_orders for r in reps])))),
        "clamped_pairs": clamped_pairs,
    }
    policy_snapshot: dict[str, Any] | None = None
    if policy_plan is not None:
        policy_snapshot = policy_plan.to_snapshot()
        policy_summary.update(
            {
                "counts": dict(policy_plan.counts),
                "template_versions": dict(policy_plan.template_versions),
                "defaults_enabled": policy_plan.defaults_enabled,
                "run_fallback_enabled": policy_plan.run_fallback_enabled,
                "notes": list(policy_plan.notes),
            }
        )

    return DesExperimentResult(
        run_id=rid,
        scenario_id=bundle.scenario_id,
        config=cfg,
        n_replications=n_reps,
        elapsed_seconds=round(elapsed, 4),
        orders_per_second=orders_per_sec,
        pnl=pnl_mean,
        total_cost=total_cost_mean,
        pnl_balanced=abs(pnl_mean["Revenue"] - total_cost_mean - pnl_mean["Profit"]) < 1.0,
        service_level_summary=service_level_summary,
        inventory_summary=inventory_summary,
        safety_stock_summary=safety_stock_summary,
        lead_time_summary=lead_time_summary,
        fulfillment_summary=fulfillment_summary,
        shipments_summary=shipments_summary,
        orders_summary=orders_summary,
        bullwhip_summary=bullwhip_summary,
        recovery_summary=recovery_summary,
        production_orders_total=int(round(float(np.mean([r.production_orders_total for r in reps])))),
        production_orders_completed=int(round(float(np.mean([r.production_orders_completed for r in reps])))),
        production_orders_pending=int(round(float(np.mean([r.production_orders_pending for r in reps])))),
        total_produced_qty=round(float(np.mean([r.total_produced_qty for r in reps])), 2),
        total_processing_hours=round(float(np.mean([r.total_processing_hours for r in reps])), 2),
        backlog_orders_count=int(round(float(np.mean([r.backlog_orders_count for r in reps])))),
        max_backlog_hours=round(float(np.max([r.max_backlog_hours for r in reps])), 2),
        changeover_total_hours=round(float(np.mean([r.changeover_hours for r in reps])), 2),
        changeover_total_cost=round(float(np.mean([r.changeover_cost for r in reps])), 2),
        line_stats=med_rep.line_stats,
        changeover_matrix_stats=med_rep.changeover_matrix_stats,
        co2_total=round(float(np.mean([r.co2_total for r in reps])), 2),
        events_triggered_count=int(round(float(np.mean([r.events_triggered_count for r in reps])))),
        replication_bands=replication_bands,
        daily_timeseries=daily_timeseries,
        conservation_audit=conservation,
        representative_traces=med_rep.orders_trace,
        representative_flows=med_rep.interplant_flows,
        replications_summary=replications_summary,
        carrying_cost_summary=carrying_cost_summary,
        policy_summary=policy_summary,
        policy_snapshot=policy_snapshot,
    )
