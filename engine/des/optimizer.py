"""基于共同随机数（CRN）的 DES 安全库存与补货参数自动寻优器（补齐 ALX OptQuest 空白）。"""

from __future__ import annotations

import time
from typing import Any

from engine.des.compiler import compile_case_to_des_network
from engine.des.contracts import (
    DesOptimizationConfig,
    DesOptimizationResult,
)
from engine.des.runner import run_des_experiment
from engine.scenario_loader import CaseBundle


def _clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def optimize_des_parameters(
    bundle: CaseBundle,
    opt_config: DesOptimizationConfig | None = None,
) -> DesOptimizationResult:
    """使用确定性拉丁探索 + 自适应坐标轮换在目标 OTIF 约束下最小化总成本。"""
    oc = opt_config or DesOptimizationConfig()
    t0 = time.perf_counter()

    # 一次性编译网络结构并在全部评估间共享
    net = compile_case_to_des_network(bundle)
    dc_ids = [net.site_ids[i] for i in net.dc_indices]
    if not dc_ids:
        dc_ids = [net.site_ids[i] for i in net.factory_indices] or ["*"]

    if oc.scope == "per_dc" and len(dc_ids) >= 1:
        dim_names = [f"{did}" for did in dc_ids]
    else:
        dim_names = ["safety_stock_mult", "target_max_mult"]

    n_dims = len(dim_names)
    lo = float(oc.min_multiplier)
    hi = float(oc.max_multiplier)
    base_vec = [1.0] * n_dims

    eval_cache: dict[tuple[float, ...], dict[str, Any]] = {}
    history: list[dict[str, Any]] = []
    best_obj = float("inf")
    best_vec = list(base_vec)

    def _build_multipliers(vec: list[float]) -> tuple[dict[str, float], dict[str, float]]:
        if oc.scope == "per_dc":
            ss_m = {dim_names[i]: vec[i] for i in range(n_dims)}
            tm_m = {dim_names[i]: vec[i] for i in range(n_dims)}
            return ss_m, tm_m
        # global_dc: vec[0] = s_mult, vec[1] = S_mult (>= s_mult)
        s_m = vec[0]
        S_m = max(s_m, vec[1]) if n_dims > 1 else s_m
        return {"*": s_m}, {"*": S_m}

    def _evaluate(raw_vec: list[float]) -> dict[str, Any]:
        nonlocal best_obj, best_vec
        if oc.scope == "global_dc" and len(raw_vec) >= 2:
            vec = [round(_clip(raw_vec[0], lo, hi), 3), round(_clip(max(raw_vec[0], raw_vec[1]), lo, hi), 3)]
        else:
            vec = [round(_clip(x, lo, hi), 3) for x in raw_vec]
        key = tuple(vec)
        if key in eval_cache:
            return eval_cache[key]

        ss_m, tm_m = _build_multipliers(vec)
        eval_cfg = oc.base_des_config.model_copy(
            update={
                "n_replications": oc.replications_per_eval,
                "safety_stock_multipliers": ss_m,
                "target_max_multipliers": tm_m,
                "record_traces": False,
                "parallel_mode": "serial",
            }
        )
        res = run_des_experiment(bundle, config=eval_cfg, network=net)
        otif = float(res.service_level_summary["orders_end_mean"])
        cost = float(res.total_cost)
        sp_cny = float(res.fulfillment_summary.get("stockout_penalty_cny", 0.0))
        eff_cost = cost if oc.base_des_config.include_stockout_penalty_in_pnl else (cost + sp_cny)
        sla_gap = max(0.0, float(oc.target_otif) - otif)
        # 惩罚未达标 SLA 的复合目标（同时计入显式缺货罚金与目标 OTIF 缺口惩罚）
        penalty_term = eff_cost * oc.sla_penalty_weight * sla_gap
        objective = round(eff_cost + penalty_term, 2)
        feasible = otif >= oc.target_otif - 1e-4

        is_best = False
        if objective < best_obj - 1e-6:
            best_obj = objective
            best_vec = list(vec)
            is_best = True

        rec = {
            "eval_no": len(history) + 1,
            "vec": list(vec),
            "params": {dim_names[i]: vec[i] for i in range(n_dims)},
            "total_cost_cny": round(cost, 2),
            "otif": round(otif, 4),
            "carrying_cost_cny": round(res.pnl.get("Inventory Carrying Cost", 0.0), 2),
            "stockout_penalty_cny": round(sp_cny, 2),
            "avg_inventory": round(res.inventory_summary["mean"], 2),
            "feasible": feasible,
            "objective": objective,
            "is_best": is_best,
        }
        eval_cache[key] = rec
        history.append(rec)
        return rec

    # 阶段 1：基线与低差异探索点
    n_explore = max(3, min(oc.max_evals // 2, 6))
    candidates: list[list[float]] = [base_vec]
    grid_vals = [lo, _clip(0.75, lo, hi), _clip(1.3, lo, hi), _clip(1.65, lo, hi), hi]
    for g_idx, g in enumerate(grid_vals):
        if len(candidates) >= n_explore:
            break
        if oc.scope == "global_dc":
            candidates.append([g, _clip(g + 0.1 * ((g_idx % 2) * 2 - 1), lo, hi)])
        else:
            vec = [
                _clip(g + 0.12 * (((i + g_idx) % 3) - 1), lo, hi)
                for i in range(n_dims)
            ]
            candidates.append(vec)

    for cvec in candidates:
        if len(history) >= oc.max_evals:
            break
        _evaluate(cvec)

    baseline_rec = history[0]

    # 阶段 2：从当前最优点出发执行自适应坐标轮换搜索
    cur_vec = list(best_vec)
    cur_obj = best_obj
    step = max(0.08, (hi - lo) * 0.18)
    while len(history) < oc.max_evals and step >= 0.04:
        improved = False
        for d in range(n_dims):
            for direction in (-1.0, 1.0):
                if len(history) >= oc.max_evals:
                    break
                trial = list(cur_vec)
                trial[d] = _clip(trial[d] + direction * step, lo, hi)
                rec = _evaluate(trial)
                if rec["objective"] < cur_obj - 1e-6:
                    cur_vec = list(rec["vec"])
                    cur_obj = rec["objective"]
                    improved = True
                    break
            if len(history) >= oc.max_evals:
                break
        if not improved:
            step *= 0.5

    # 阶段 3：用 confirm_replications + record_traces=True 对基线和最优配置做同种子精确确认
    best_ss_m, best_tm_m = _build_multipliers(best_vec)
    confirm_cfg = oc.base_des_config.model_copy(
        update={
            "n_replications": oc.confirm_replications,
            "safety_stock_multipliers": best_ss_m,
            "target_max_multipliers": best_tm_m,
            "record_traces": True,
        }
    )
    best_result = run_des_experiment(bundle, config=confirm_cfg, network=net)

    # 构造推荐后的 inventory_policies 逐行表
    rec_policies: list[dict[str, Any]] = []
    if not bundle.inventory_policies.empty:
        for _, row in bundle.inventory_policies.iterrows():
            fid = str(row["facility_id"])
            kid = str(row["sku_id"])
            old_s = float(row["safety_stock_s"])
            old_S = float(row["target_max_S"])
            ms = float(best_ss_m.get(fid, best_ss_m.get("*", 1.0)))
            mt = float(best_tm_m.get(fid, best_tm_m.get("*", ms)))
            # 仅对目标范围站点（DC 或全部）展示调整
            st = net.site_types[net.site_to_idx[fid]] if fid in net.site_to_idx else ""
            if oc.scope == "per_dc" and fid not in best_ss_m:
                ms, mt = 1.0, 1.0
            elif oc.scope == "global_dc" and st not in {"DC", "CROSS_DOCK"} and net.dc_indices:
                ms, mt = 1.0, 1.0
            new_s = round(old_s * ms, 2)
            new_S = max(new_s, round(old_S * mt, 2))
            rec_policies.append(
                {
                    "facility_id": fid,
                    "sku_id": kid,
                    "initial_on_hand": float(row["initial_on_hand"]),
                    "old_s": old_s,
                    "new_s": new_s,
                    "old_S": old_S,
                    "new_S": new_S,
                    "delta_s_pct": round((new_s - old_s) / max(1e-6, old_s) * 100.0, 2) if old_s > 0 else 0.0,
                    "annual_holding_rate": float(row["annual_holding_rate"]),
                    "stockout_penalty_cny_per_unit": float(row["stockout_penalty_cny_per_unit"]),
                }
            )

    best_summary = {
        "total_cost_cny": best_result.total_cost,
        "profit_cny": best_result.pnl["Profit"],
        "otif": best_result.service_level_summary["orders_end_mean"],
        "product_service_level": best_result.service_level_summary["mean"],
        "carrying_cost_cny": best_result.pnl["Inventory Carrying Cost"],
        "stockout_penalty_cny": best_result.fulfillment_summary.get("stockout_penalty_cny", 0.0),
        "avg_inventory": best_result.inventory_summary["mean"],
        "feasible": best_result.service_level_summary["orders_end_mean"] >= oc.target_otif - 1e-4,
        "cost_delta_pct": round(
            (best_result.total_cost - baseline_rec["total_cost_cny"])
            / max(1.0, baseline_rec["total_cost_cny"])
            * 100.0,
            2,
        ),
    }

    return DesOptimizationResult(
        scenario_id=bundle.scenario_id,
        opt_config=oc,
        dimension_names=dim_names,
        best_params={dim_names[i]: best_vec[i] for i in range(n_dims)},
        baseline_summary=baseline_rec,
        best_summary=best_summary,
        best_result=best_result,
        history=history,
        recommended_policies=rec_policies,
        elapsed_seconds=round(time.perf_counter() - t0, 3),
    )
