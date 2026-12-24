"""OR-Tools 多周期厂际网络快循环代理求解器与信息延迟/牛鞭效应计算（自 engine/solvers/interplant_fast.py 迁入）。

Phase 1 迁移说明：旧模块路径 ``engine/solvers/interplant_fast.py`` 已删除；本模块保留求解链以支撑
标定与蒙特卡洛。产能调整阻尼计价与 5 天工作制产线周产能核算规则已抽至
``engine.no.modules.capacity_damping``，本模块只做装配与求解。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import numpy as np
import pandas as pd
from ortools.linear_solver import pywraplp

from engine.adapters._calendar import (
    extract_closed_intervals_by_object,
    resolve_tz,
    to_aware_dt,
)
from engine.no.modules.capacity_damping import (
    capacity_adjust_penalty_cny_per_unit,
    line_week_capacity_hours,
)
from engine.scenario_loader import CaseBundle


@dataclass
class InterplantFastResult:
    """厂际多周期快循环代理输出包。"""

    run_id: str
    solver_status: str
    objective_value: float
    cost_breakdown: dict[str, float]
    orders_trace_df: pd.DataFrame
    plant_orders_df: pd.DataFrame
    factory_allocations: dict[tuple[str, str, str], list[tuple[str, float]]]
    customer_dc_map: dict[str, str]
    stockout_keys: set[tuple[str, str, str]]
    bullwhip_by_sku: dict[str, float]
    bullwhip_mean: float
    weekly_series: list[dict[str, Any]] = field(default_factory=list)
    line_production_plan: dict[tuple[str, str, str, int], float] = field(default_factory=dict)


def _approx_geo_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return math.hypot((lat1 - lat2) * 111.0, (lon1 - lon2) * 95.0) * 1.2


def _build_lane_unit_cost_map(
    bundle: CaseBundle,
    routing_service: Any | None = None,
    routing_mode: str = "auto",
) -> tuple[dict[tuple[str, str], float], dict[tuple[str, str], dict[str, Any]]]:
    """按起讫节点提取最优运输单价与主用线路参数。"""
    avg_weight = float(bundle.products["unit_weight_kg"].mean()) if not bundle.products.empty else 10.0
    avg_upp = float(bundle.products["units_per_pallet"].mean()) if not bundle.products.empty else 30.0

    cost_map: dict[tuple[str, str], float] = {}
    lane_meta: dict[tuple[str, str], dict[str, Any]] = {}
    coords = {
        str(r["site_id"]): (float(r["latitude"]), float(r["longitude"]))
        for _, r in bundle.sites.iterrows()
    }
    for _, lr in bundle.transport_lanes.iterrows():
        key = (str(lr["origin_site_id"]), str(lr["dest_site_id"]))
        dist = float(lr["distance_km"])
        transit_hours = float(lr["transit_hours"])
        route_provider = "lane_input"
        route_profile = None
        if routing_service is not None:
            if key[0] not in coords or key[1] not in coords:
                raise ValueError(f"运输通道缺少端点坐标: {key[0]} -> {key[1]}")
            route = routing_service.get_route(
                coords[key[0]], coords[key[1]], profile="truck", mode=routing_mode, include_geometry=False
            )
            dist = float(route.distance_km)
            transit_hours = float(route.duration_hours)
            route_provider = str(route.provider)
            route_profile = str(getattr(route, "actual_profile", None) or route.profile)
        cap_pal = max(1.0, float(lr["capacity_pallets"]))
        cap_pcs = max(20.0, cap_pal * avg_upp)
        unit_cost = (
            float(lr["fixed_trip_cost_cny"]) / cap_pcs
            + float(lr["rate_per_km_cny"]) * dist / cap_pcs
            + float(lr["rate_per_kg_cny"]) * avg_weight
        )
        unit_cost = max(0.2, unit_cost)
        if key not in cost_map or unit_cost < cost_map[key]:
            cost_map[key] = unit_cost
            lane_meta[key] = {
                "transport_mode": str(lr["transport_mode"]).upper(),
                "transit_hours": transit_hours,
                "vehicle_type": str(lr["vehicle_type"]),
                "distance_km": dist,
                "routing_provider": route_provider,
                "routing_profile": route_profile,
            }
    return cost_map, lane_meta


def _weekly_availability_factor(
    obj_id: str,
    closed_map: dict[str, list[tuple[Any, Any]]],
    horizon_start: Any,
    horizon_weeks: int,
) -> list[float]:
    blocks = closed_map.get(obj_id, [])
    factors: list[float] = []
    for wk in range(horizon_weeks):
        w_s = horizon_start + timedelta(days=wk * 7)
        w_e = w_s + timedelta(days=7)
        closed_h = 0.0
        for b_s, b_e in blocks:
            os_dt = max(w_s, b_s)
            oe_dt = min(w_e, b_e)
            if oe_dt > os_dt:
                closed_h += (oe_dt - os_dt).total_seconds() / 3600.0
        factors.append(max(0.05, min(1.0, 1.0 - closed_h / 168.0)))
    return factors


def _compute_bullwhip_series(
    fg_skus: list[str],
    weekly_dem_by_sku: dict[str, list[float]],
    horizon_weeks: int,
    info_delay_weeks: int,
) -> tuple[dict[str, float], float, list[dict[str, Any]]]:
    """基于信息传递滞后与指数平滑预测，量化按 SKU 与按周牛鞭效应指数。"""
    delay = max(0, int(info_delay_weeks))
    ratios: dict[str, float] = {}
    weekly_rows: list[dict[str, Any]] = []
    alpha = 0.35

    for sku in fg_skus:
        dem = weekly_dem_by_sku.get(sku, [0.0] * horizon_weeks)
        orders: list[float] = []
        forecast = dem[0] if dem else 0.0
        backlog_adj = 0.0
        for t in range(horizon_weeks):
            obs_idx = max(0, t - delay)
            obs_d = dem[obs_idx]
            forecast = alpha * obs_d + (1.0 - alpha) * forecast
            # 阶跃感知偏差放大 + 周期补货修正
            err = obs_d - forecast
            ord_q = max(0.0, forecast + (1.0 + 0.45 * delay) * err + 0.25 * backlog_adj)
            backlog_adj = dem[t] - ord_q
            orders.append(ord_q)
            weekly_rows.append(
                {
                    "period_id": f"W{t + 1:02d}",
                    "sku_id": sku,
                    "terminal_demand": round(dem[t], 2),
                    "upstream_order": round(ord_q, 2),
                }
            )
        var_d = float(np.var(dem)) if len(dem) > 1 else 0.0
        var_o = float(np.var(orders)) if len(orders) > 1 else 0.0
        ratio = round(var_o / var_d, 4) if var_d > 1e-6 else 1.0
        ratios[sku] = ratio

    mean_ratio = round(sum(ratios.values()) / max(1, len(ratios)), 4)
    return ratios, mean_ratio, weekly_rows


def solve_interplant_fast(
    bundle: CaseBundle,
    run_id: str,
    capacity_feedback: pd.DataFrame | None = None,
    iteration_round: int = 0,
    info_delay_weeks: int = 1,
    lead_time_feedback_hours: dict[str, float] | None = None,
    seed: int = 42,
    routing_service: Any | None = None,
    routing_mode: str = "auto",
    prev_line_plan: dict[tuple[str, str, str, int], float] | None = None,
    capacity_adjust_penalty_cny_per_hour: float = 0.0,
    workdays_per_week: float | None = None,
) -> InterplantFastResult:
    """使用 OR-Tools GLOP 求解多周期厂际产销存快循环模型，并桥接订单级契约表。

    产能约束按“产线 × 周”建立（不再按工厂汇总），直接消费车间回流的 line 级
    ``effective_cap_ratio``；当传入上一轮产线级排产计划 ``prev_line_plan`` 时，
    目标函数追加“产能调整惩罚”：对每条产线每周相对上一轮的负荷变动按产能小时计价，
    用于抑制多轮迭代之间的产能在工厂/产线之间来回搬运（振荡）。
    """
    del seed  # GLOP 确定性线性规划，保留统一签名便于后续随机化扩展
    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    horizon_weeks = int(bundle.manifest.horizon_weeks)
    lt_feedback = lead_time_feedback_hours or {}

    sites_df = bundle.sites
    sup_ids = [str(x) for x in sites_df.loc[sites_df["site_type"] == "SUPPLIER", "site_id"].tolist()]
    fac_ids = [str(x) for x in sites_df.loc[sites_df["site_type"] == "FACTORY", "site_id"].tolist()]
    dc_ids = [
        str(x)
        for x in sites_df.loc[sites_df["site_type"].isin(["DC", "CROSS_DOCK"]), "site_id"].tolist()
    ]
    cust_ids = [str(x) for x in sites_df.loc[sites_df["site_type"] == "CUSTOMER", "site_id"].tolist()]
    if not dc_ids or not cust_ids or (not fac_ids and not sup_ids):
        raise ValueError("网络拓扑至少需包含 DC/CROSS_DOCK、CUSTOMER 以及上游货源节点（FACTORY 或 SUPPLIER）")

    site_coords = {
        str(r["site_id"]): (float(r["latitude"]), float(r["longitude"]))
        for _, r in sites_df.iterrows()
    }

    products_df = bundle.products
    fg_df = products_df[products_df["product_family"].astype(str) != "RAW_MAT"]
    if fg_df.empty:
        fg_df = products_df
    fg_skus = [str(x) for x in fg_df["sku_id"].tolist()]
    rm_skus = [
        str(x) for x in products_df.loc[products_df["product_family"].astype(str) == "RAW_MAT", "sku_id"].tolist()
    ]
    sku_family = {str(r["sku_id"]): str(r["product_family"]) for _, r in products_df.iterrows()}
    sku_value = {
        str(r["sku_id"]): float(r["unit_value"]) if pd.notna(r.get("unit_value")) else 100.0
        for _, r in products_df.iterrows()
    }

    # BOM 系数
    bom_coef: dict[tuple[str, str], float] = {}
    for _, br in bundle.bom.iterrows():
        bom_coef[(str(br["finished_sku_id"]), str(br["component_sku_id"]))] = float(br["component_qty"])

    # 供应链边索引（优先读取纯图边表，Deny by Default：无兜底全连接）
    sup_edges_df = bundle.supply_edges
    mfg_edges_df = bundle.manufacturing_edges
    dist_edges_df = bundle.distribution_edges

    sup_fac_rm_cost: dict[tuple[str, str, str], float] = {}
    if not sup_edges_df.empty:
        for _, sr in sup_edges_df.iterrows():
            sup_fac_rm_cost[(str(sr["supplier_id"]), str(sr["factory_id"]), str(sr["raw_sku_id"]))] = float(
                sr["unit_cost_cny"]
            )
    else:
        for _, sr in bundle.supplier_catalog.iterrows():
            for fid in fac_ids:
                sup_fac_rm_cost[(str(sr["supplier_id"]), fid, str(sr["raw_sku_id"]))] = float(sr["unit_cost_cny"])

    # 产线与车间反馈有效产能上限
    cap_ratio_lookup: dict[tuple[str, str, str], float] = {}
    if capacity_feedback is not None and not capacity_feedback.empty:
        for _, cr in capacity_feedback.iterrows():
            cap_ratio_lookup[
                (str(cr["factory_id"]), str(cr["period_id"]), str(cr["line_or_family_id"]))
            ] = float(cr["effective_cap_ratio"])

    closed_map = extract_closed_intervals_by_object(bundle.events, horizon_start, tz)
    fac_avail = {f: _weekly_availability_factor(f, closed_map, horizon_start, horizon_weeks) for f in fac_ids}
    sup_avail = {s: _weekly_availability_factor(s, closed_map, horizon_start, horizon_weeks) for s in sup_ids}

    lines_records = bundle.production_lines.to_dict("records")
    line_shift_hours: dict[tuple[str, str], float] = {}
    for lr in lines_records:
        line_shift_hours[(str(lr["factory_id"]), str(lr["line_id"]))] = max(
            1.0, float(lr.get("daily_shift_hours", 8.0) or 8.0)
        )

    # 产线 × SKU 级加工能力（小时/件 与 单件加工成本）
    line_sku_hours: dict[tuple[str, str, str], float] = {}
    line_sku_cost: dict[tuple[str, str, str], float] = {}
    if not mfg_edges_df.empty:
        for _, mr in mfg_edges_df.iterrows():
            fid = str(mr["factory_id"])
            lid = str(mr["line_id"])
            sku = str(mr["sku_id"])
            h_per_u = 1.0 / max(1.0, float(mr["rate_units_per_hour"]))
            pc = float(mr.get("processing_cost_cny_per_unit", 0.0))
            key = (fid, lid, sku)
            if key not in line_sku_hours or h_per_u < line_sku_hours[key]:
                line_sku_hours[key] = h_per_u
                line_sku_cost[key] = pc
    else:
        for fid in fac_ids:
            flines = [lr for lr in lines_records if str(lr["factory_id"]) == fid]
            for sku in fg_skus:
                fam = sku_family.get(sku, "")
                for lr in flines:
                    fams = {x.strip() for x in str(lr.get("supported_families", "")).split(";") if x.strip()}
                    if not fams or fam not in fams:
                        continue
                    lid = str(lr["line_id"])
                    line_sku_hours[(fid, lid, sku)] = 1.0 / max(1.0, float(lr["rate_units_per_hour"]))
                    line_sku_cost[(fid, lid, sku)] = float(lr.get("processing_cost_cny_per_unit", 0.0))

    # 工厂 × SKU 聚合口径（取该厂最快产线），仅用于能力判定与路由资质
    fac_sku_hours_per_unit: dict[tuple[str, str], float] = {}
    fac_sku_proc_cost: dict[tuple[str, str], float] = {}
    for (fid, lid, sku), h_per_u in line_sku_hours.items():
        if (fid, sku) not in fac_sku_hours_per_unit or h_per_u < fac_sku_hours_per_unit[(fid, sku)]:
            fac_sku_hours_per_unit[(fid, sku)] = h_per_u
            fac_sku_proc_cost[(fid, sku)] = line_sku_cost[(fid, lid, sku)]

    line_keys_by_fac_sku: dict[tuple[str, str], list[str]] = {}
    for _fid, _lid, _sku in sorted(line_sku_hours):
        line_keys_by_fac_sku.setdefault((_fid, _sku), []).append(_lid)

    fac_set = set(fac_ids)
    sup_set = set(sup_ids)
    direct_sup_fg_cost: dict[tuple[str, str], float] = {}
    if not bundle.supplier_catalog.empty:
        for _, scr in bundle.supplier_catalog.iterrows():
            s_id = str(scr["supplier_id"])
            r_sku = str(scr["raw_sku_id"])
            if pd.notna(scr.get("unit_cost_cny")):
                direct_sup_fg_cost[(s_id, r_sku)] = float(scr["unit_cost_cny"])

    allowed_trunk_pairs: set[tuple[str, str, str]] = set()
    direct_sup_ids: list[str] = []
    direct_sup_seen: set[str] = set()
    if not dist_edges_df.empty:
        for _, dr in dist_edges_df.iterrows():
            orig = str(dr["origin_site_id"])
            dest = str(dr["dest_site_id"])
            if dest in dc_ids and orig in fac_set:
                raw_sku = str(dr["sku_id"])
                if raw_sku == "*":
                    for s_fg in fg_skus:
                        if (orig, s_fg) in fac_sku_hours_per_unit:
                            allowed_trunk_pairs.add((orig, dest, s_fg))
                elif (orig, raw_sku) in fac_sku_hours_per_unit:
                    allowed_trunk_pairs.add((orig, dest, raw_sku))
            elif dest in dc_ids and orig in sup_set:
                raw_sku = str(dr["sku_id"])
                expanded = list(fg_skus) if raw_sku == "*" else ([raw_sku] if raw_sku in fg_skus else [])
                for s_fg in expanded:
                    allowed_trunk_pairs.add((orig, dest, s_fg))
                if expanded and orig not in direct_sup_seen:
                    direct_sup_seen.add(orig)
                    direct_sup_ids.append(orig)
    else:
        for (fid, sku) in fac_sku_hours_per_unit:
            for did in dc_ids:
                allowed_trunk_pairs.add((fid, did, sku))
        if not fac_ids:
            for sid in sup_ids:
                if sid not in direct_sup_seen:
                    direct_sup_seen.add(sid)
                    direct_sup_ids.append(sid)
                for did in dc_ids:
                    for s_fg in fg_skus:
                        allowed_trunk_pairs.add((sid, did, s_fg))

    trunk_origin_ids = fac_ids + [s for s in direct_sup_ids if s not in fac_set]

    # 客户 -> DC 默认归属（优先读取 sourcing_rules，否则取地理最近 DC）
    customer_dc_map: dict[str, str] = {}
    if not bundle.sourcing_rules.empty:
        for _, sr in bundle.sourcing_rules.iterrows():
            dest = str(sr["destination_id"])
            if dest in cust_ids:
                srcs = [x.strip() for x in str(sr["source_ids"]).split(";") if x.strip() in dc_ids]
                if srcs:
                    customer_dc_map[dest] = srcs[0]
    for cid in cust_ids:
        if cid not in customer_dc_map:
            clat, clon = site_coords[cid]
            customer_dc_map[cid] = min(dc_ids, key=lambda d: _approx_geo_km(clat, clon, *site_coords[d]))

    # 按周与客户/DC 聚合需求
    dem_df = bundle.demand_orders.copy()
    dem_df["_created_dt"] = dem_df["order_created_at"].apply(lambda v: to_aware_dt(v, tz))
    dem_df["_due_dt"] = dem_df["customer_due_at"].apply(lambda v: to_aware_dt(v, tz))

    dc_sku_week_demand: dict[tuple[str, str, int], float] = {}
    weekly_dem_by_sku: dict[str, list[float]] = {sku: [0.0] * horizon_weeks for sku in fg_skus}
    for _, dr in dem_df.iterrows():
        cid = str(dr["customer_id"])
        sku = str(dr["sku_id"])
        qty = float(dr["order_qty"])
        wk_idx = min(horizon_weeks - 1, max(0, int((dr["_created_dt"] - horizon_start).days // 7)))
        pid = f"W{wk_idx + 1:02d}"
        mult = float(bundle.period_demand_multipliers.get(pid, 1.0))
        scaled_qty = qty * mult
        dc_id = customer_dc_map[cid]
        dc_sku_week_demand[(dc_id, sku, wk_idx)] = dc_sku_week_demand.get((dc_id, sku, wk_idx), 0.0) + scaled_qty
        if sku in weekly_dem_by_sku:
            weekly_dem_by_sku[sku][wk_idx] += scaled_qty

    lane_cost_map, lane_meta = _build_lane_unit_cost_map(bundle, routing_service, routing_mode)
    inv_lookup: dict[tuple[str, str], dict[str, float]] = {}
    for _, ir in bundle.inventory_policies.iterrows():
        inv_lookup[(str(ir["facility_id"]), str(ir["sku_id"]))] = {
            "init": float(ir["initial_on_hand"]),
            "ss": float(ir["safety_stock_s"]),
            "hold_week": float(ir["annual_holding_rate"]) * sku_value.get(str(ir["sku_id"]), 100.0) / 52.0,
            "penalty": float(ir["stockout_penalty_cny_per_unit"]),
        }

    # --- 构造 OR-Tools GLOP 线性规划模型 ---
    solver = pywraplp.Solver.CreateSolver("GLOP")
    if solver is None:
        raise RuntimeError("无法初始化 OR-Tools GLOP 求解器")
    inf = solver.infinity()

    prod_var: dict[tuple[str, str, int], Any] = {}
    prod_line_var: dict[tuple[str, str, str, int], Any] = {}
    churn_pos: dict[tuple[str, str, str, int], Any] = {}
    churn_neg: dict[tuple[str, str, str, int], Any] = {}
    buy_var: dict[tuple[str, str, str, int], Any] = {}
    ship_var: dict[tuple[str, str, str, int], Any] = {}
    inv_dc_var: dict[tuple[str, str, int], Any] = {}
    inv_rm_var: dict[tuple[str, str, int], Any] = {}
    short_var: dict[tuple[str, str, int], Any] = {}
    ss_gap_var: dict[tuple[str, str, int], Any] = {}

    obj = solver.Objective()
    obj.SetMinimization()

    for t in range(horizon_weeks):
        for fid in fac_ids:
            for sku in fg_skus:
                if (fid, sku) not in fac_sku_hours_per_unit:
                    continue
                v = solver.NumVar(0.0, inf, f"P_{fid}_{sku}_{t}")
                prod_var[(fid, sku, t)] = v
                obj.SetCoefficient(v, 0.0)  # 加工成本下沉到产线级变量，避免重复计价
                lids = line_keys_by_fac_sku.get((fid, sku), [])
                if not lids:
                    continue
                tie = solver.Constraint(0.0, 0.0, f"PL_TIE_{fid}_{sku}_{t}")
                tie.SetCoefficient(v, -1.0)
                for lid in lids:
                    lv = solver.NumVar(0.0, inf, f"PL_{fid}_{lid}_{sku}_{t}")
                    prod_line_var[(fid, lid, sku, t)] = lv
                    tie.SetCoefficient(lv, 1.0)
                    obj.SetCoefficient(lv, line_sku_cost[(fid, lid, sku)])
                    if capacity_adjust_penalty_cny_per_hour > 0.0 and prev_line_plan is not None:
                        prev_q = float(prev_line_plan.get((fid, lid, sku, t), 0.0))
                        vp = solver.NumVar(0.0, inf, f"CADJ_P_{fid}_{lid}_{sku}_{t}")
                        vn = solver.NumVar(0.0, inf, f"CADJ_N_{fid}_{lid}_{sku}_{t}")
                        churn_pos[(fid, lid, sku, t)] = vp
                        churn_neg[(fid, lid, sku, t)] = vn
                        dev = solver.Constraint(prev_q, prev_q, f"CADJ_{fid}_{lid}_{sku}_{t}")
                        dev.SetCoefficient(lv, 1.0)
                        dev.SetCoefficient(vp, -1.0)
                        dev.SetCoefficient(vn, 1.0)
                        pen = capacity_adjust_penalty_cny_per_unit(
                            capacity_adjust_penalty_cny_per_hour, line_sku_hours[(fid, lid, sku)]
                        )
                        obj.SetCoefficient(vp, pen)
                        obj.SetCoefficient(vn, pen)
            for rm in rm_skus:
                v_inv = solver.NumVar(0.0, inf, f"IRM_{fid}_{rm}_{t}")
                inv_rm_var[(fid, rm, t)] = v_inv
                h_c = inv_lookup.get((fid, rm), {}).get("hold_week", 0.3)
                obj.SetCoefficient(v_inv, max(0.05, h_c))
                for sup_id in sup_ids:
                    if (sup_id, fid, rm) in sup_fac_rm_cost:
                        vb = solver.NumVar(0.0, inf, f"B_{sup_id}_{fid}_{rm}_{t}")
                        buy_var[(sup_id, fid, rm, t)] = vb
                        f_cost = lane_cost_map.get((sup_id, fid), 1.5)
                        obj.SetCoefficient(vb, sup_fac_rm_cost[(sup_id, fid, rm)] + f_cost)

        for did in dc_ids:
            for sku in fg_skus:
                vi = solver.NumVar(0.0, inf, f"IDC_{did}_{sku}_{t}")
                inv_dc_var[(did, sku, t)] = vi
                h_dc = inv_lookup.get((did, sku), {}).get("hold_week", 1.2)
                obj.SetCoefficient(vi, max(0.1, h_dc))

                vs = solver.NumVar(0.0, inf, f"SH_{did}_{sku}_{t}")
                short_var[(did, sku, t)] = vs
                pen = inv_lookup.get((did, sku), {}).get("penalty", 0.0)
                short_cost = max(300.0, float(pen), sku_value.get(sku, 100.0) * 2.0)
                obj.SetCoefficient(vs, short_cost)

                vg = solver.NumVar(0.0, inf, f"SSG_{did}_{sku}_{t}")
                ss_gap_var[(did, sku, t)] = vg
                obj.SetCoefficient(vg, 8.0)

                for orig in trunk_origin_ids:
                    if (orig, did, sku) in allowed_trunk_pairs:
                        if orig in sup_set:
                            avail_s = sup_avail.get(orig, [1.0] * horizon_weeks)[t]
                            ub_s = 200000.0 * avail_s if avail_s > 0.05 else 0.0
                            vx = solver.NumVar(0.0, ub_s, f"X_{orig}_{did}_{sku}_{t}")
                            sup_c = direct_sup_fg_cost.get((orig, sku), sku_value.get(sku, 100.0))
                            tx_c = lane_cost_map.get((orig, did), 5.0)
                            obj.SetCoefficient(vx, sup_c + tx_c)
                        else:
                            vx = solver.NumVar(0.0, inf, f"X_{orig}_{did}_{sku}_{t}")
                            tx_c = lane_cost_map.get((orig, did), 5.0)
                            obj.SetCoefficient(vx, tx_c)
                        ship_var[(orig, did, sku, t)] = vx

    # 约束 1：产线 × 周有效产能（直接吃进车间回流的 line 级 effective_cap_ratio，不再按工厂汇总）
    for t in range(horizon_weeks):
        pid = f"W{t + 1:02d}"
        for fid in fac_ids:
            avail = fac_avail[fid][t]
            lids = sorted({k[1] for k in line_sku_hours if k[0] == fid})
            for lid in lids:
                cap_hours = line_week_capacity_hours(
                    line_shift_hours.get((fid, lid), 8.0),
                    workdays_per_week,
                    cap_ratio_lookup.get((fid, pid, lid), 0.96),
                    avail,
                )
                ct = solver.Constraint(0.0, cap_hours, f"CAP_{fid}_{lid}_{t}")
                for sku in fg_skus:
                    key = (fid, lid, sku, t)
                    if key in prod_line_var:
                        ct.SetCoefficient(prod_line_var[key], line_sku_hours[(fid, lid, sku)])

    # 约束 2：供应商周期供料上限（受停供事件折减）
    for t in range(horizon_weeks):
        for sup_id in sup_ids:
            avail_r = sup_avail[sup_id][t]
            for rm in rm_skus:
                vars_sup = [buy_var[(sup_id, fid, rm, t)] for fid in fac_ids if (sup_id, fid, rm, t) in buy_var]
                if vars_sup:
                    ub = 200000.0 * avail_r
                    ct = solver.Constraint(0.0, ub, f"SUP_{sup_id}_{rm}_{t}")
                    for v in vars_sup:
                        ct.SetCoefficient(v, 1.0)

    # 约束 3：工厂原材料 BOM 平衡
    for t in range(horizon_weeks):
        for fid in fac_ids:
            for rm in rm_skus:
                prev_init = inv_lookup.get((fid, rm), {}).get("init", 0.0) if t == 0 else 0.0
                ct = solver.Constraint(-prev_init, -prev_init, f"RM_BAL_{fid}_{rm}_{t}")
                if t > 0:
                    ct.SetCoefficient(inv_rm_var[(fid, rm, t - 1)], 1.0)
                ct.SetCoefficient(inv_rm_var[(fid, rm, t)], -1.0)
                for sup_id in sup_ids:
                    if (sup_id, fid, rm, t) in buy_var:
                        ct.SetCoefficient(buy_var[(sup_id, fid, rm, t)], 1.0)
                for sku in fg_skus:
                    coef = bom_coef.get((sku, rm), 0.0)
                    if coef > 0 and (fid, sku, t) in prod_var:
                        ct.SetCoefficient(prod_var[(fid, sku, t)], -coef)

    # 约束 4：工厂成品出库平衡（当周产出 >= 发往各 DC 总量）
    for t in range(horizon_weeks):
        for fid in fac_ids:
            for sku in fg_skus:
                if (fid, sku, t) not in prod_var:
                    continue
                ct = solver.Constraint(0.0, inf, f"FG_OUT_{fid}_{sku}_{t}")
                ct.SetCoefficient(prod_var[(fid, sku, t)], 1.0)
                for did in dc_ids:
                    if (fid, did, sku, t) in ship_var:
                        ct.SetCoefficient(ship_var[(fid, did, sku, t)], -1.0)

    # 约束 5：DC 库存守恒与 (s, S) 安全库存软惩罚
    for t in range(horizon_weeks):
        for did in dc_ids:
            for sku in fg_skus:
                dem_val = dc_sku_week_demand.get((did, sku, t), 0.0)
                prev_init = inv_lookup.get((did, sku), {}).get("init", 0.0) if t == 0 else 0.0
                rhs = dem_val - prev_init
                ct = solver.Constraint(rhs, rhs, f"DC_BAL_{did}_{sku}_{t}")
                if t > 0:
                    ct.SetCoefficient(inv_dc_var[(did, sku, t - 1)], 1.0)
                ct.SetCoefficient(inv_dc_var[(did, sku, t)], -1.0)
                for orig in trunk_origin_ids:
                    if (orig, did, sku, t) in ship_var:
                        ct.SetCoefficient(ship_var[(orig, did, sku, t)], 1.0)
                ct.SetCoefficient(short_var[(did, sku, t)], 1.0)

                ss_target = inv_lookup.get((did, sku), {}).get("ss", 0.0)
                if ss_target > 0:
                    ct_ss = solver.Constraint(ss_target, inf, f"DC_SS_{did}_{sku}_{t}")
                    ct_ss.SetCoefficient(inv_dc_var[(did, sku, t)], 1.0)
                    ct_ss.SetCoefficient(ss_gap_var[(did, sku, t)], 1.0)

    status_code = solver.Solve()
    status_name = {
        pywraplp.Solver.OPTIMAL: "OPTIMAL",
        pywraplp.Solver.FEASIBLE: "FEASIBLE",
        pywraplp.Solver.INFEASIBLE: "INFEASIBLE",
        pywraplp.Solver.UNBOUNDED: "UNBOUNDED",
    }.get(status_code, f"STATUS_{status_code}")

    # 汇总分项成本、工厂分配权重与 DC 缺货标记
    cost_proc = sum(
        float(v.solution_value()) * line_sku_cost[(f, lid, s)]
        for (f, lid, s, _), v in prod_line_var.items()
    )
    cost_cap_adjust = 0.0
    for key, vp in churn_pos.items():
        f, lid, s, _t = key
        pen = capacity_adjust_penalty_cny_per_unit(capacity_adjust_penalty_cny_per_hour, line_sku_hours[(f, lid, s)])
        cost_cap_adjust += (float(vp.solution_value()) + float(churn_neg[key].solution_value())) * pen
    cost_rm = sum(
        v.solution_value() * sup_fac_rm_cost[(sup, f, rm)]
        for (sup, f, rm, _), v in buy_var.items()
    ) + sum(
        v.solution_value() * direct_sup_fg_cost.get((orig, s), sku_value.get(s, 100.0))
        for (orig, _, s, _), v in ship_var.items()
        if orig in sup_set
    )
    cost_tx = sum(v.solution_value() * lane_cost_map.get((f, d), 5.0) for (f, d, _, _), v in ship_var.items()) + sum(
        v.solution_value() * lane_cost_map.get((sup, f), 1.5) for (sup, f, _, _), v in buy_var.items()
    )
    cost_hold = sum(
        v.solution_value() * max(0.1, inv_lookup.get((d, s), {}).get("hold_week", 1.2))
        for (d, s, _), v in inv_dc_var.items()
    )
    cost_short = sum(
        v.solution_value()
        * max(300.0, float(inv_lookup.get((d, s), {}).get("penalty", 0.0)), sku_value.get(s, 100.0) * 2.0)
        for (d, s, _), v in short_var.items()
    )

    alloc: dict[tuple[str, str, str], list[tuple[str, float]]] = {}
    stockout_keys: set[tuple[str, str, str]] = set()
    fallback_origin = trunk_origin_ids[0] if trunk_origin_ids else (sup_ids[0] if sup_ids else "")
    for t in range(horizon_weeks):
        pid = f"W{t + 1:02d}"
        for did in dc_ids:
            for sku in fg_skus:
                flows_f = [
                    (orig, float(ship_var[(orig, did, sku, t)].solution_value()))
                    for orig in trunk_origin_ids
                    if (orig, did, sku, t) in ship_var
                ]
                tot_f = sum(q for _, q in flows_f)
                if tot_f > 1e-6:
                    alloc[(pid, did, sku)] = [(orig, q / tot_f) for orig, q in flows_f if q > 1e-6]
                else:
                    compat_o = [
                        orig for orig in trunk_origin_ids if (orig, did, sku) in allowed_trunk_pairs
                    ] or ([fallback_origin] if fallback_origin else [])
                    alloc[(pid, did, sku)] = [(compat_o[0], 1.0)] if compat_o else []

                if (
                    short_var[(did, sku, t)].solution_value() > 1e-3
                    or ss_gap_var[(did, sku, t)].solution_value() > 1e-3
                ):
                    stockout_keys.add((did, sku, pid))

    bw_by_sku, bw_mean, weekly_series = _compute_bullwhip_series(
        fg_skus, weekly_dem_by_sku, horizon_weeks, info_delay_weeks
    )

    # 桥接订单级契约表：orders_trace & plant_production_orders
    trace_rows: list[dict[str, Any]] = []
    ppo_rows: list[dict[str, Any]] = []
    for idx, (_, dr) in enumerate(dem_df.iterrows(), 1):
        tid = str(dr["trace_id"])
        cid = str(dr["customer_id"])
        sku = str(dr["sku_id"])
        qty = float(dr["order_qty"])
        created_dt = dr["_created_dt"]
        due_dt = max(created_dt, dr["_due_dt"])

        wk_idx = min(horizon_weeks - 1, max(0, int((created_dt - horizon_start).days // 7)))
        pid = f"W{wk_idx + 1:02d}"
        dc_id = customer_dc_map[cid]
        shares = alloc.get((pid, dc_id, sku), [(fallback_origin, 1.0)] if fallback_origin else [])
        chosen_orig = max(shares, key=lambda x: x[1])[0]

        est_start = max(created_dt, horizon_start)
        fb_h = float(lt_feedback.get(dc_id, 0.0))
        tr_h = lane_meta.get((chosen_orig, dc_id), {}).get("transit_hours", 8.0)
        # 下游末端时间窗及月台等待反推至车间内部交期
        sf_due = due_dt - timedelta(hours=min(max(1.0, tr_h + 2.0 + fb_h), 36.0))
        if sf_due < est_start + timedelta(hours=1):
            sf_due = est_start + timedelta(hours=1)
        slack_h = max(0.0, (sf_due - est_start).total_seconds() / 3600.0)
        prio = max(1, min(100, int(round(100.0 / max(1.0, slack_h + 1.0)))))

        trace_rows.append(
            {
                "trace_id": tid,
                "customer_id": cid,
                "sku_id": sku,
                "order_qty": qty,
                "order_created_at": created_dt.isoformat(),
                "customer_due_at": due_dt.isoformat(),
                "scenario_id": bundle.scenario_id,
            }
        )
        if chosen_orig in fac_set:
            ppo_rows.append(
                {
                    "run_id": run_id,
                    "wo_id": f"WO_{iteration_round}_{idx:04d}",
                    "trace_id": tid,
                    "factory_id": chosen_orig,
                    "sku_id": sku,
                    "planned_qty": qty,
                    "earliest_start_at": est_start.isoformat(),
                    "shopfloor_due_at": sf_due.isoformat(),
                    "priority": prio,
                    "iteration_round": iteration_round,
                }
            )

    orders_trace_df = pd.DataFrame(
        trace_rows,
        columns=["trace_id", "customer_id", "sku_id", "order_qty", "order_created_at", "customer_due_at", "scenario_id"],
    )
    plant_orders_df = pd.DataFrame(
        ppo_rows,
        columns=[
            "run_id",
            "wo_id",
            "trace_id",
            "factory_id",
            "sku_id",
            "planned_qty",
            "earliest_start_at",
            "shopfloor_due_at",
            "priority",
            "iteration_round",
        ],
    )

    line_plan: dict[tuple[str, str, str, int], float] = {}
    for (f, lid, s, t), v in prod_line_var.items():
        q = float(v.solution_value())
        if q > 1e-6:
            line_plan[(f, lid, s, t)] = round(q, 4)

    return InterplantFastResult(
        run_id=run_id,
        solver_status=status_name,
        objective_value=round(float(obj.Value()), 2),
        cost_breakdown={
            "procurement_cost_cny": round(cost_rm, 2),
            "production_cost_cny": round(cost_proc, 2),
            "transport_cost_cny": round(cost_tx, 2),
            "holding_cost_cny": round(cost_hold, 2),
            "stockout_penalty_cny": round(cost_short, 2),
            "capacity_adjust_penalty_cny": round(cost_cap_adjust, 2),
        },
        orders_trace_df=orders_trace_df,
        plant_orders_df=plant_orders_df,
        factory_allocations=alloc,
        customer_dc_map=customer_dc_map,
        stockout_keys=stockout_keys,
        bullwhip_by_sku=bw_by_sku,
        bullwhip_mean=bw_mean,
        weekly_series=weekly_series,
        line_production_plan=line_plan,
    )


def materialize_interplant_flows(
    bundle: CaseBundle,
    run_id: str,
    orders_trace_df: pd.DataFrame,
    wo_feedback_df: pd.DataFrame,
    fast_result: InterplantFastResult,
    routing_service: Any | None = None,
    routing_mode: str = "auto",
) -> pd.DataFrame:
    """结合车间工单完工实绩与厂际调拨线路，生成契约表 3 ``interplant_and_dc_flows``。"""
    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    horizon_weeks = int(bundle.manifest.horizon_weeks)

    _, lane_meta = _build_lane_unit_cost_map(bundle, routing_service, routing_mode)
    site_coords = {
        str(r["site_id"]): (float(r["latitude"]), float(r["longitude"]))
        for _, r in bundle.sites.iterrows()
    }

    sup_ids = [
        str(x) for x in bundle.sites.loc[bundle.sites["site_type"] == "SUPPLIER", "site_id"].tolist()
    ]
    ppo_fac_map = (
        dict(
            zip(
                fast_result.plant_orders_df["trace_id"].astype(str),
                fast_result.plant_orders_df["factory_id"].astype(str),
            )
        )
        if not fast_result.plant_orders_df.empty
        else {}
    )
    wo_by_trace = (
        {str(r["trace_id"]): r for r in wo_feedback_df.to_dict("records")}
        if not wo_feedback_df.empty
        else {}
    )

    rows: list[dict[str, Any]] = []
    for idx, tr in enumerate(orders_trace_df.to_dict("records"), 1):
        tid = str(tr["trace_id"])
        cid = str(tr["customer_id"])
        sku = str(tr["sku_id"])
        qty = float(tr["order_qty"])
        created_dt = to_aware_dt(tr["order_created_at"], tz)
        dc_id = fast_result.customer_dc_map[cid]

        wo = wo_by_trace.get(tid)
        if wo is not None and tid in ppo_fac_map:
            origin_id = ppo_fac_map[tid]
            depart_base_dt = to_aware_dt(wo["actual_finish_at"], tz)
            shipped_qty = (
                round(float(wo["completed_qty"]), 4)
                if abs(float(wo["completed_qty"]) - qty) < 1e-6
                else qty
            )
        else:
            wk_idx = min(horizon_weeks, max(1, int((created_dt - horizon_start).days // 7) + 1))
            pid = f"W{wk_idx:02d}"
            shares = fast_result.factory_allocations.get((pid, dc_id, sku), [])
            origin_id = max(shares, key=lambda x: x[1])[0] if shares else (sup_ids[0] if sup_ids else dc_id)
            depart_base_dt = max(created_dt, horizon_start)
            shipped_qty = round(qty, 4)

        meta = lane_meta.get((origin_id, dc_id))
        if meta is None:
            if routing_service is not None:
                route = routing_service.get_route(
                    site_coords[origin_id], site_coords[dc_id], profile="truck", mode=routing_mode, include_geometry=False
                )
                transit_h = float(route.duration_hours)
            else:
                dist = _approx_geo_km(*site_coords[origin_id], *site_coords[dc_id])
                transit_h = max(2.0, round(dist / 60.0, 2))
            tmode = "FTL"
        else:
            transit_h = float(meta["transit_hours"])
            tmode = str(meta["transport_mode"])
            if tmode not in {"FTL", "LTL", "PARCEL", "RAIL"}:
                tmode = "LTL"

        depart_at = depart_base_dt + timedelta(minutes=30)
        arrive_at = depart_at + timedelta(hours=transit_h)

        wk_idx = min(horizon_weeks, max(1, int((created_dt - horizon_start).days // 7) + 1))
        pid = f"W{wk_idx:02d}"
        is_stockout = (dc_id, sku, pid) in fast_result.stockout_keys
        dwell_h = 6.0 if is_stockout else 1.5
        dc_ready_at = arrive_at + timedelta(hours=dwell_h)

        rows.append(
            {
                "run_id": run_id,
                "flow_id": f"FL_{idx:04d}",
                "trace_id": tid,
                "origin_site_id": origin_id,
                "dest_site_id": dc_id,
                "sku_id": sku,
                "shipped_qty": shipped_qty,
                "transport_mode": tmode,
                "depart_at": depart_at.isoformat(),
                "arrive_at": arrive_at.isoformat(),
                "dc_ready_at": dc_ready_at.isoformat(),
                "stockout_flag": is_stockout,
            }
        )

    return pd.DataFrame(
        rows,
        columns=[
            "run_id",
            "flow_id",
            "trace_id",
            "origin_site_id",
            "dest_site_id",
            "sku_id",
            "shipped_qty",
            "transport_mode",
            "depart_at",
            "arrive_at",
            "dc_ready_at",
            "stockout_flag",
        ],
    )
