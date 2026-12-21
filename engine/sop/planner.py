"""阶段 S1 模式 B：OR-Tools 18 个月产-仓-运联合 MIP 秒算引擎（零案例硬编码）。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pandas as pd

from engine.adapters._calendar import extract_closed_intervals_by_object, resolve_tz, to_aware_dt
from engine.scenario_loader import CaseBundle, convert_legacy_to_graph_edges
from engine.sop.contracts import (
    PreviousPlanBaseline,
    SopDataPackage,
    SopPeriodBucket,
    SopRunConfig,
    SopStrategyPreset,
    build_sop_data_package,
)
from engine.sop.diagnostics import build_sop_diagnostics, translate_iis_to_chinese
from engine.sop.hooks import SopConstraintHook, SopSolverContext
from engine.sop.solver_backend import (
    ConstraintMeta,
    MipModel,
    SolverOptions,
    SolverPreference,
    resolve_solver_backend,
)

StrategyFlags = dict[str, bool]

STRATEGY_PRESETS: dict[SopStrategyPreset, dict[str, Any]] = {
    "baseline_rigid": {
        "label_zh": "策略 A · 现状刚性边界",
        "allow_extra_shifts": False,
        "allow_overtime": False,
        "allow_subcontract": False,
        "allow_overflow_warehouse": False,
        "allow_spot_transport": False,
    },
    "prebuild_overflow": {
        "label_zh": "策略 B · 淡季预生产 + 外租溢流仓",
        "allow_extra_shifts": False,
        "allow_overtime": False,
        "allow_subcontract": False,
        "allow_overflow_warehouse": True,
        "allow_spot_transport": False,
    },
    "flex_capacity": {
        "label_zh": "策略 C · 旺季增班加班 + 现货外协运力",
        "allow_extra_shifts": True,
        "allow_overtime": True,
        "allow_subcontract": True,
        "allow_overflow_warehouse": False,
        "allow_spot_transport": True,
    },
    "mip_optimal": {
        "label_zh": "策略 D · MIP 联合全局最优",
        "allow_extra_shifts": True,
        "allow_overtime": True,
        "allow_subcontract": True,
        "allow_overflow_warehouse": True,
        "allow_spot_transport": True,
    },
}


@dataclass
class SopPlanResult:
    """单套 S&OP 18 个月产-仓-运联合优化结果包。"""

    case_id: str
    scenario_id: str
    strategy: SopStrategyPreset
    strategy_label_zh: str
    granularity: str
    demand_version: str
    solver_name: str
    solver_status: str
    elapsed_seconds: float
    summary: dict[str, Any]
    cost_breakdown_cny: dict[str, float]
    production_load_df: pd.DataFrame
    warehouse_load_df: pd.DataFrame
    transport_load_df: pd.DataFrame
    monthly_pnl_df: pd.DataFrame
    warnings: list[str] = field(default_factory=list)
    plan_production_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    plan_shipment_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    stability_metrics: dict[str, Any] = field(default_factory=dict)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    iis_report: dict[str, Any] | None = None

    def to_previous_baseline(self, plan_id: str = "locked_baseline") -> PreviousPlanBaseline:
        """抽取当前求解的月度产线与厂际发运量，供下一滚动周期锁定与防抖动比对。"""
        prod_map: dict[str, float] = {}
        if not self.plan_production_df.empty:
            for _, r in self.plan_production_df.iterrows():
                prod_map[f"{r['line_id']}|{r['sku_id']}|{r['period_id']}"] = round(float(r["planned_qty"]), 4)
        ship_map: dict[str, float] = {}
        if not self.plan_shipment_df.empty:
            for _, r in self.plan_shipment_df.iterrows():
                ship_map[f"{r['origin_site_id']}|{r['dest_site_id']}|{r['sku_id']}|{r['period_id']}"] = round(
                    float(r["planned_qty"]), 4
                )
        return PreviousPlanBaseline(
            plan_id=plan_id,
            production_qty=prod_map,
            trunk_shipment_qty=ship_map,
        )

    def to_heatmap_records(self) -> list[dict[str, Any]]:
        """合并产-仓-运三资源负荷表，生成前端 18 个月热力图标准行。"""
        records: list[dict[str, Any]] = []
        for _, r in self.production_load_df.iterrows():
            records.append(
                {
                    "group": "PRODUCTION",
                    "group_label": "生产产线",
                    "entity_id": str(r["line_id"]),
                    "parent_id": str(r["factory_id"]),
                    "period_id": str(r["period_id"]),
                    "utilization_ratio": float(r["utilization_ratio"]),
                    "status_level": str(r["status_level"]),
                    "metric_detail": {
                        "base_cap_hours": float(r["base_cap_hours"]),
                        "used_hours": float(r["used_hours"]),
                        "extra_shifts": float(r["extra_shifts"]),
                        "overtime_hours": float(r["overtime_hours"]),
                        "subcontract_qty": float(r["subcontract_qty"]),
                    },
                }
            )
        for _, r in self.warehouse_load_df.iterrows():
            records.append(
                {
                    "group": "WAREHOUSE",
                    "group_label": "仓储库容",
                    "entity_id": str(r["site_id"]),
                    "parent_id": str(r["site_type"]),
                    "period_id": str(r["period_id"]),
                    "utilization_ratio": float(r["storage_utilization_ratio"]),
                    "status_level": str(r["status_level"]),
                    "metric_detail": {
                        "own_capacity_pallets": float(r["own_capacity_pallets"]),
                        "peak_stored_pallets": float(r["peak_stored_pallets"]),
                        "overflow_rented_pallets": float(r["overflow_rented_pallets"]),
                        "inbound_utilization": float(r["inbound_utilization_ratio"]),
                        "outbound_utilization": float(r["outbound_utilization_ratio"]),
                    },
                }
            )
        for _, r in self.transport_load_df.iterrows():
            records.append(
                {
                    "group": "TRANSPORT",
                    "group_label": "物流运力",
                    "entity_id": str(r["pool_id"]),
                    "parent_id": str(r["scope"]),
                    "period_id": str(r["period_id"]),
                    "utilization_ratio": float(r["utilization_ratio"]),
                    "status_level": str(r["status_level"]),
                    "metric_detail": {
                        "contract_cap_pallets": float(r["contract_cap_pallets"]),
                        "contract_used_pallets": float(r["contract_used_pallets"]),
                        "spot_used_pallets": float(r["spot_used_pallets"]),
                    },
                }
            )
        return records


def _classify_load_level(util_ratio: float, overflow_used: bool = False) -> str:
    if overflow_used or util_ratio > 1.001:
        return "OVERFLOW"
    if util_ratio >= 0.90:
        return "CRITICAL"
    if util_ratio >= 0.75:
        return "WARN"
    return "OK"


def _build_planning_buckets(
    pkg: SopDataPackage,
    granularity: str,
) -> list[SopPeriodBucket]:
    months = pkg.periods_monthly
    if granularity != "hybrid_12w_15m" or len(months) <= 3:
        return list(months)

    buckets: list[SopPeriodBucket] = []
    # 前 3 个月各拆 4 个周桶，容量/需求按周等比例分摊并绑定 month_id 供月度归集
    wk_no = 1
    for m in months[:3]:
        total_sec = (m.end_at - m.start_at).total_seconds()
        step_sec = total_sec / 4.0
        for sub_i in range(4):
            s_dt = m.start_at + timedelta(seconds=step_sec * sub_i)
            e_dt = m.start_at + timedelta(seconds=step_sec * (sub_i + 1))
            buckets.append(
                SopPeriodBucket(
                    period_id=f"W{wk_no:02d}",
                    month_id=m.month_id,
                    month_index=m.month_index,
                    start_at=s_dt,
                    end_at=e_dt,
                    days=max(1, round(m.days / 4.0)),
                    capacity_scale=0.25,
                    demand_scale=0.25,
                    is_weekly=True,
                )
            )
            wk_no += 1
    buckets.extend(months[3:])
    return buckets


def _period_availability(
    obj_id: str,
    closed_map: dict[str, list[tuple[Any, Any]]],
    buckets: list[SopPeriodBucket],
) -> list[float]:
    blocks = closed_map.get(obj_id, [])
    factors: list[float] = []
    for b in buckets:
        tot_h = max(1.0, (b.end_at - b.start_at).total_seconds() / 3600.0)
        closed_h = 0.0
        for bs, be in blocks:
            os_dt = max(b.start_at, bs)
            oe_dt = min(b.end_at, be)
            if oe_dt > os_dt:
                closed_h += (oe_dt - os_dt).total_seconds() / 3600.0
        factors.append(max(0.05, min(1.0, 1.0 - closed_h / tot_h)))
    return factors


def _clean_opt_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if pd.notna(f) else None


def solve_sop_plan(
    bundle: CaseBundle,
    config: SopRunConfig | None = None,
    sop_package: SopDataPackage | None = None,
    constraint_hooks: list[SopConstraintHook] | None = None,
) -> SopPlanResult:
    """运行模式 B：OR-Tools 18 个月产-仓-运联合 MIP/LP 优化（严格基于稀疏许可图边）。"""
    t0 = time.monotonic()
    cfg = config or SopRunConfig()
    pkg = sop_package or build_sop_data_package(
        bundle,
        horizon_months=cfg.horizon_months,
        demand_version=cfg.demand_version,
    )
    preset = STRATEGY_PRESETS[cfg.strategy]
    allow_extra_shifts = bool(preset["allow_extra_shifts"])
    allow_overtime = bool(preset["allow_overtime"])
    allow_subcontract = bool(preset["allow_subcontract"])
    allow_overflow_wh = bool(preset["allow_overflow_warehouse"])
    allow_spot = bool(preset["allow_spot_transport"])

    buckets = _build_planning_buckets(pkg, cfg.granularity)
    months = pkg.periods_monthly

    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    closed_map = extract_closed_intervals_by_object(bundle.events, horizon_start, tz)

    sites_df = bundle.sites
    sup_ids = [str(x) for x in sites_df.loc[sites_df["site_type"] == "SUPPLIER", "site_id"].tolist()]
    fac_ids = [str(x) for x in sites_df.loc[sites_df["site_type"] == "FACTORY", "site_id"].tolist()]
    dc_ids = [
        str(x)
        for x in sites_df.loc[sites_df["site_type"].isin(["DC", "CROSS_DOCK"]), "site_id"].tolist()
    ]
    if not dc_ids or (not fac_ids and not sup_ids):
        raise ValueError("S&OP 网络至少需包含 DC/CROSS_DOCK 节点以及上游货源节点（FACTORY 或 SUPPLIER）")

    # 若测试夹具手工构造的 CaseBundle 未带图边，则按旧表严格无兜底转换
    sup_edges_df = bundle.supply_edges
    mfg_edges_df = bundle.manufacturing_edges
    dist_edges_df = bundle.distribution_edges
    if sup_edges_df.empty and mfg_edges_df.empty and dist_edges_df.empty:
        sup_edges_df, mfg_edges_df, dist_edges_df = convert_legacy_to_graph_edges(
            bundle.sites,
            bundle.products,
            bundle.bom,
            bundle.supplier_catalog,
            bundle.production_lines,
            bundle.sourcing_rules,
            bundle.transport_lanes,
        )

    # 物料与 BOM 索引
    sku_val = {str(r["sku_id"]): float(r["unit_value"]) for _, r in bundle.products.iterrows()}
    sku_upp = {
        str(r["sku_id"]): max(1.0, float(r.get("units_per_pallet", 20.0) or 20.0))
        for _, r in bundle.products.iterrows()
    }

    bom_comp: dict[str, list[tuple[str, float]]] = {}
    bom_comp_map: dict[str, dict[str, float]] = {}
    rm_set: set[str] = set()
    if not bundle.bom.empty:
        for _, br in bundle.bom.iterrows():
            fg = str(br["finished_sku_id"])
            rm = str(br["component_sku_id"])
            q = float(br["component_qty"])
            bom_comp.setdefault(fg, []).append((rm, q))
            bom_comp_map.setdefault(fg, {})[rm] = q
            rm_set.add(rm)

    dem_df = pkg.monthly_demand_plan
    fg_skus = sorted(
        set(bom_comp.keys())
        | (set(dem_df["sku_id"].astype(str).tolist()) if not dem_df.empty else set())
        | (set(mfg_edges_df["sku_id"].astype(str).tolist()) if not mfg_edges_df.empty else set())
    )
    if not fg_skus:
        fg_skus = [str(x) for x in bundle.products["sku_id"].tolist()]
    rm_skus = sorted(rm_set | (set(sup_edges_df["raw_sku_id"].astype(str).tolist()) if not sup_edges_df.empty else set()))

    # 1. 制造能力边预索引（Deny by Default：仅按 manufacturing_edges 建立产线×SKU 资质）
    mfg_edge_meta: dict[tuple[str, str], dict[str, Any]] = {}
    line_compat_skus: dict[str, list[str]] = {}
    fac_compat_skus: dict[str, set[str]] = {fid: set() for fid in fac_ids}
    if not mfg_edges_df.empty:
        for _, mr in mfg_edges_df.iterrows():
            fid = str(mr["factory_id"])
            lid = str(mr["line_id"])
            sku = str(mr["sku_id"])
            if fid not in fac_compat_skus:
                continue
            rate = max(1.0, float(mr["rate_units_per_hour"]))
            pcost = float(mr["processing_cost_cny_per_unit"])
            yield_r = max(0.05, min(1.0, float(mr.get("yield_rate", 1.0) or 1.0)))
            role = str(mr.get("role", "PRIMARY"))
            prio = int(mr.get("priority_rank", 1) or 1)
            if (lid, sku) not in mfg_edge_meta:
                line_compat_skus.setdefault(lid, []).append(sku)
            mfg_edge_meta[(lid, sku)] = {
                "factory_id": fid,
                "rate": rate,
                "proc_cost": pcost,
                "yield_rate": yield_r,
                "role": role,
                "priority_rank": prio,
                "pref_tie": (0.01 * prio) if role == "BACKUP" else 0.0,
            }
            fac_compat_skus[fid].add(sku)

    fac_needed_rms: dict[str, set[str]] = {fid: set() for fid in fac_ids}
    for fid, f_skus in fac_compat_skus.items():
        for fg in f_skus:
            for rm, _ in bom_comp.get(fg, []):
                fac_needed_rms[fid].add(rm)

    # 2. 供应边预索引（仅保留该工厂BOM实际耗用的合法供应边）
    supply_edge_meta: dict[tuple[str, str, str], dict[str, Any]] = {}
    supply_edges_by_fac_rm: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}
    supply_edges_by_sup_rm: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}
    min_rm_cost: dict[str, float] = {}
    if not sup_edges_df.empty:
        for _, sr in sup_edges_df.iterrows():
            sup_id = str(sr["supplier_id"])
            fid = str(sr["factory_id"])
            rm = str(sr["raw_sku_id"])
            if fid not in fac_needed_rms or rm not in fac_needed_rms[fid]:
                continue
            uc = float(sr["unit_cost_cny"])
            role = str(sr.get("role", "PRIMARY"))
            prio = int(sr.get("priority_rank", 1) or 1)
            cap_qty = _clean_opt_float(sr.get("max_monthly_capacity_qty"))
            min_sh = _clean_opt_float(sr.get("min_share_pct"))
            max_sh = _clean_opt_float(sr.get("max_share_pct"))
            moq = _clean_opt_float(sr.get("min_order_qty"))
            meta = {
                "edge_id": str(sr.get("edge_id") or f"SE_{sup_id}_{fid}_{rm}"),
                "supplier_id": sup_id,
                "factory_id": fid,
                "raw_sku_id": rm,
                "role": role,
                "priority_rank": prio,
                "unit_cost_cny": uc,
                "pref_tie": (0.01 * prio) if role == "BACKUP" else 0.0,
                "max_monthly_capacity_qty": cap_qty,
                "min_share_pct": min_sh,
                "max_share_pct": max_sh,
                "min_order_qty": moq,
            }
            supply_edge_meta[(sup_id, fid, rm)] = meta
            supply_edges_by_fac_rm.setdefault((fid, rm), []).append((sup_id, meta))
            supply_edges_by_sup_rm.setdefault((sup_id, rm), []).append((fid, meta))
            if rm not in min_rm_cost or uc < min_rm_cost[rm]:
                min_rm_cost[rm] = uc

    # 产线与班次参数：默认行按产线取值，期间专属行按 (产线, 期间) 覆盖有效产能系数
    shift_tiers_df = pkg.production_shift_tiers
    shift_by_line = {}
    for _, r in shift_tiers_df.iterrows():
        lid_k = str(r["line_id"])
        pid_k = str(r.get("period_id", "") or "").strip()
        if lid_k not in shift_by_line or pid_k in ("", "DEFAULT"):
            shift_by_line[lid_k] = r
    eff_ratio_by_line_month: dict[str, dict[str, float]] = {}
    for _, r in shift_tiers_df.iterrows():
        pid_k = str(r.get("period_id", "") or "").strip()
        if pid_k in ("", "DEFAULT"):
            continue
        eff_ratio_by_line_month.setdefault(str(r["line_id"]), {})[pid_k] = float(
            r.get("calibrated_effective_cap_ratio", 0.94) or 0.94
        )
    lines_info: list[dict[str, Any]] = []
    for _, lr in bundle.production_lines.iterrows():
        lid = str(lr["line_id"])
        fid = str(lr["factory_id"])
        rate = max(1.0, float(lr.get("rate_units_per_hour", 100.0) or 100.0))
        pcost = float(lr.get("processing_cost_cny_per_unit", 15.0) or 15.0)
        sh = shift_by_line.get(lid, {})
        base_s = int(sh.get("base_shifts", 2))
        max_s = int(sh.get("max_shifts", 3))
        h_shift = float(sh.get("hours_per_shift_month", 192.0))
        eff_r = float(sh.get("calibrated_effective_cap_ratio", 0.94))
        extra_cost = float(sh.get("extra_shift_fixed_cost_cny_per_month", 28000.0))
        max_ot = float(sh.get("max_overtime_hours_per_month", 60.0))
        ot_cost = float(sh.get("overtime_cost_cny_per_hour", 180.0))
        sub_allowed = bool(sh.get("subcontract_allowed", True))
        sub_max = float(sh.get("subcontract_max_units_per_month", 0.0))
        sub_prem = float(sh.get("subcontract_premium_cny_per_unit", 30.0))
        compat_fg = list(line_compat_skus.get(lid, []))
        lines_info.append(
            {
                "line_id": lid,
                "factory_id": fid,
                "rate": rate,
                "proc_cost": pcost,
                "base_shifts": base_s,
                "max_shifts": max_s,
                "hours_per_shift_month": h_shift,
                "effective_cap_ratio": eff_r,
                "extra_shift_cost": extra_cost,
                "max_overtime_hours": max_ot,
                "overtime_cost": ot_cost,
                "sub_allowed": sub_allowed,
                "sub_max_units": sub_max,
                "sub_premium": sub_prem,
                "compat_fg": compat_fg,
                "avail": _period_availability(lid, closed_map, buckets),
            }
        )

    fac_avail = {fid: _period_availability(fid, closed_map, buckets) for fid in fac_ids}
    sup_avail = {sid: _period_availability(sid, closed_map, buckets) for sid in sup_ids}
    for idx_l, li in enumerate(lines_info):
        fid = li["factory_id"]
        lines_info[idx_l]["avail"] = [
            min(a_l, a_f) for a_l, a_f in zip(li["avail"], fac_avail[fid], strict=True)
        ]
    fac_lines_map: dict[str, list[dict[str, Any]]] = {fid: [] for fid in fac_ids}
    for li in lines_info:
        fac_lines_map.setdefault(li["factory_id"], []).append(li)

    # 仓库与库存策略参数
    wh_by_site = {str(r["site_id"]): r for _, r in pkg.warehouse_capacities.iterrows()}
    inv_pol: dict[tuple[str, str], dict[str, float]] = {}
    for _, ir in bundle.inventory_policies.iterrows():
        inv_pol[(str(ir["facility_id"]), str(ir["sku_id"]))] = {
            "init": float(ir["initial_on_hand"]),
            "ss": float(ir["safety_stock_s"]),
            "hold_month": float(ir["annual_holding_rate"]) * sku_val.get(str(ir["sku_id"]), 100.0) / 12.0,
            "penalty": float(ir["stockout_penalty_cny_per_unit"]),
        }

    # 3. 稀疏干线分销边索引（支持 FACTORY->DC 与 SUPPLIER->DC 直供成品通路）
    fac_set = set(fac_ids)
    sup_set = set(sup_ids)
    dc_set = set(dc_ids)
    direct_sup_ids: list[str] = []
    direct_sup_seen: set[str] = set()
    direct_sup_unit_cost: dict[tuple[str, str], float] = {}
    if not bundle.supplier_catalog.empty:
        for _, scr in bundle.supplier_catalog.iterrows():
            s_id = str(scr["supplier_id"])
            r_sku = str(scr["raw_sku_id"])
            if pd.notna(scr.get("unit_cost_cny")):
                direct_sup_unit_cost[(s_id, r_sku)] = float(scr["unit_cost_cny"])

    fg_set = set(fg_skus)
    non_rm_fg = [s for s in fg_skus if s not in rm_set] or list(fg_skus)

    allowed_trunk_skus: dict[tuple[str, str], set[str]] = {}
    dist_edge_meta: dict[tuple[str, str, str], dict[str, Any]] = {}
    dist_edges_by_dc_sku: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}
    if not dist_edges_df.empty:
        for _, dr in dist_edges_df.iterrows():
            orig = str(dr["origin_site_id"])
            dest = str(dr["dest_site_id"])
            if dest not in dc_set or (orig not in fac_set and orig not in sup_set):
                continue
            raw_sku = str(dr["sku_id"])
            if orig in fac_set:
                expanded_skus = (
                    sorted(fac_compat_skus.get(orig, set()))
                    if raw_sku == "*"
                    else ([raw_sku] if raw_sku in fac_compat_skus.get(orig, set()) else [])
                )
            else:
                expanded_skus = (
                    list(non_rm_fg)
                    if raw_sku == "*"
                    else ([raw_sku] if raw_sku in fg_set else [])
                )
                if expanded_skus and orig not in direct_sup_seen:
                    direct_sup_seen.add(orig)
                    direct_sup_ids.append(orig)
            role = str(dr.get("role", "PRIMARY"))
            prio = int(dr.get("priority_rank", 1) or 1)
            pol = str(dr.get("sourcing_policy", "PRIORITY"))
            split_r = _clean_opt_float(dr.get("split_ratio"))
            min_sh = _clean_opt_float(dr.get("min_share_pct"))
            max_sh = _clean_opt_float(dr.get("max_share_pct"))
            if pol == "SPLIT_RATIO" and split_r is not None:
                if min_sh is None:
                    min_sh = split_r
                if max_sh is None:
                    max_sh = split_r
            for sku in expanded_skus:
                allowed_trunk_skus.setdefault((orig, dest), set()).add(sku)
                dmeta = {
                    "role": role,
                    "priority_rank": prio,
                    "pref_tie": (0.01 * prio) if role == "BACKUP" else 0.0,
                    "min_share_pct": min_sh,
                    "max_share_pct": max_sh,
                }
                dist_edge_meta[(orig, dest, sku)] = dmeta
                dist_edges_by_dc_sku.setdefault((dest, sku), []).append((orig, dmeta))
    else:
        for fid in fac_ids:
            for did in dc_ids:
                if fac_compat_skus.get(fid):
                    allowed_trunk_skus[(fid, did)] = set(fac_compat_skus[fid])
        if not fac_ids:
            for sid in sup_ids:
                if sid not in direct_sup_seen:
                    direct_sup_seen.add(sid)
                    direct_sup_ids.append(sid)
                for did in dc_ids:
                    allowed_trunk_skus[(sid, did)] = set(fg_skus)

    trunk_origin_ids = fac_ids + [s for s in direct_sup_ids if s not in fac_set]

    # 运力池索引（仅挂载合法 (fid, did) 通路）
    trunk_pools: dict[tuple[str, str], dict[str, Any]] = {}
    lm_pools: dict[str, dict[str, Any]] = {}
    for _, tr in pkg.transport_capacity_pools.iterrows():
        sc = str(tr["scope"])
        o = str(tr["origin_site_id"])
        d = str(tr["dest_site_or_region"])
        rec = {
            "pool_id": str(tr["pool_id"]),
            "scope": sc,
            "origin_site_id": o,
            "dest_site_or_region": d,
            "contract_cap": float(tr["contract_capacity_pallets_per_month"]),
            "contract_cost": float(tr["contract_cost_cny_per_pallet"]),
            "spot_max": float(tr["spot_overflow_max_pallets_per_month"]),
            "spot_cost": float(tr["spot_overflow_cost_cny_per_pallet"]),
            "util": float(tr["avg_pallet_utilization"]),
        }
        if sc == "INTERPLANT_TRUNK" and (o, d) in allowed_trunk_skus:
            trunk_pools[(o, d)] = rec
        elif sc != "INTERPLANT_TRUNK":
            lm_pools[o] = rec

    for fid, did in allowed_trunk_skus:
        if (fid, did) not in trunk_pools:
            trunk_pools[(fid, did)] = {
                "pool_id": f"POOL_TRUNK_{fid}_{did}",
                "scope": "INTERPLANT_TRUNK",
                "origin_site_id": fid,
                "dest_site_or_region": did,
                "contract_cap": 1000.0,
                "contract_cost": 180.0,
                "spot_max": 1000.0,
                "spot_cost": 260.0,
                "util": 0.85,
            }
    for did in dc_ids:
        if did not in lm_pools:
            lm_pools[did] = {
                "pool_id": f"POOL_LM_{did}",
                "scope": "LASTMILE_REGION",
                "origin_site_id": did,
                "dest_site_or_region": "*",
                "contract_cap": 1000.0,
                "contract_cost": 120.0,
                "spot_max": 1000.0,
                "spot_cost": 180.0,
                "util": 0.85,
            }

    # 按 (period_idx, dc_id, sku_id) 聚合需求量与单价
    month_id_to_buckets: dict[str, list[int]] = {}
    for t_idx, b in enumerate(buckets):
        month_id_to_buckets.setdefault(b.month_id, []).append(t_idx)

    dc_sku_dem: dict[tuple[int, str, str], float] = {}
    sku_price: dict[str, float] = {sku: sku_val.get(sku, 100.0) * 1.45 for sku in fg_skus}
    if not dem_df.empty:
        for _, dr in dem_df.iterrows():
            mid = str(dr["period_id"])
            did = str(dr.get("dc_id") or dc_ids[0])
            if did not in dc_ids:
                did = dc_ids[0]
            sku = str(dr["sku_id"])
            fq = float(dr["forecast_qty"])
            price = float(dr.get("unit_selling_price_cny", sku_price.get(sku, 100.0)))
            sku_price[sku] = price
            for t_idx in month_id_to_buckets.get(mid, []):
                part_q = fq * buckets[t_idx].demand_scale
                dc_sku_dem[(t_idx, did, sku)] = dc_sku_dem.get((t_idx, did, sku), 0.0) + part_q

    # --- 构造统一数学规划模型（支持 Gurobi / OR-Tools HiGHS·CBC·SCIP·GLOP）---
    hooks_list = list(constraint_hooks or [])
    hook_needs_mip = any(bool(getattr(h, "requires_mip", False)) for h in hooks_list)
    need_mip = (allow_extra_shifts and not cfg.allow_relax_integer_shifts) or hook_needs_mip
    solver_name, is_mip, solver_warnings = resolve_solver_backend(
        cfg.solver_preference,
        require_mip=need_mip,
    )
    solver = MipModel(
        backend_name=solver_name,
        is_mip=is_mip,
        options=SolverOptions(
            mip_gap=cfg.mip_gap,
            time_limit_seconds=cfg.time_limit_seconds,
            threads=cfg.solver_threads,
        ),
    )
    inf = solver.infinity()
    obj = solver.Objective()
    obj.SetMinimization()

    prod_var: dict[tuple[str, str, int], Any] = {}
    ot_var: dict[tuple[str, int], Any] = {}
    sub_var: dict[tuple[str, str, int], Any] = {}
    extra_shift_var: dict[tuple[str, str], Any] = {}  # (line_id, month_id)

    buy_var: dict[tuple[str, str, str, int], Any] = {}
    inv_rm_var: dict[tuple[str, str, int], Any] = {}
    inv_fg_fac_var: dict[tuple[str, str, int], Any] = {}
    inv_dc_var: dict[tuple[str, str, int], Any] = {}

    ship_trunk_var: dict[tuple[str, str, str, int], Any] = {}
    trunk_contract_var: dict[tuple[str, str, int], Any] = {}
    trunk_spot_var: dict[tuple[str, str, int], Any] = {}

    deliver_var: dict[tuple[str, str, int], Any] = {}
    short_var: dict[tuple[str, str, int], Any] = {}
    ss_gap_var: dict[tuple[str, str, int], Any] = {}
    lm_contract_var: dict[tuple[str, int], Any] = {}
    lm_spot_var: dict[tuple[str, int], Any] = {}

    rent_var: dict[tuple[str, int], Any] = {}
    wh_slack_var: dict[tuple[str, int], Any] = {}
    cap_slack_var: dict[tuple[str, int], Any] = {}
    firm_slack_var: dict[tuple[str, str, int], Any] = {}
    freeze_prod_slacks: dict[tuple[str, str, str], tuple[Any, Any]] = {}
    freeze_ship_slacks: dict[tuple[str, str, str, str], tuple[Any, Any]] = {}
    churn_prod_vars: dict[tuple[str, str, str], tuple[Any, Any, float]] = {}
    churn_ship_vars: dict[tuple[str, str, str, str], tuple[Any, Any, float]] = {}

    # 1. 班次（按月×产线，便于跨周桶共享当月开班决策）
    for li in lines_info:
        lid = li["line_id"]
        max_add = max(0, int(li["max_shifts"]) - int(li["base_shifts"])) if allow_extra_shifts else 0
        for m in months:
            if max_add > 0:
                if is_mip and not cfg.allow_relax_integer_shifts:
                    ev = solver.IntVar(0, max_add, f"ES_{lid}_{m.month_id}")
                else:
                    ev = solver.NumVar(0.0, float(max_add), f"ES_{lid}_{m.month_id}")
                obj.SetCoefficient(ev, li["extra_shift_cost"])
            else:
                ev = solver.NumVar(0.0, 0.0, f"ES0_{lid}_{m.month_id}")
            extra_shift_var[(lid, m.month_id)] = ev
            solver.register_var_meta(
                ConstraintMeta(
                    name=ev.name,
                    category="STRATEGY_BOUND",
                    period_id=m.month_id,
                    entity_id=lid,
                    description_zh=(
                        f"{m.month_id} 期产线 {lid} 未开放增开班次"
                        if max_add == 0
                        else f"{m.month_id} 期产线 {lid} 增开班次上限 {max_add} 班"
                    ),
                    suggested_action_zh="启用增开班次策略（flex_capacity / mip_optimal）或提高产线 max_shifts。",
                )
            )

    sub_unit_cost: dict[tuple[str, str], float] = {}
    for fid in fac_ids:
        fac_lines = [x for x in lines_info if x["factory_id"] == fid]
        avg_proc = sum(x["proc_cost"] for x in fac_lines) / max(1, len(fac_lines)) if fac_lines else 15.0
        avg_prem = sum(x["sub_premium"] for x in fac_lines) / max(1, len(fac_lines)) if fac_lines else 30.0
        wh_in_fac = float(wh_by_site.get(fid, {}).get("inbound_handling_cost_cny_per_pallet", 12.0))
        for sku in fg_skus:
            rm_c = 0.0
            for rm, q in bom_comp.get(sku, []):
                base_rm = min_rm_cost.get(rm, sku_val.get(rm, 30.0))
                rm_c += (base_rm + 1.5 + wh_in_fac / sku_upp.get(rm, 50.0)) * q
            if rm_c <= 0.0:
                rm_c = sku_val.get(sku, 100.0) * 0.4
            sub_unit_cost[(fid, sku)] = round(avg_proc + avg_prem + rm_c, 4)

    # 2. 按期决策变量
    for t_idx, b in enumerate(buckets):
        sc = b.capacity_scale
        for li in lines_info:
            lid = li["line_id"]
            fid = li["factory_id"]
            ot_ub = li["max_overtime_hours"] * sc if allow_overtime else 0.0
            otv = solver.NumVar(0.0, ot_ub, f"OT_{lid}_{t_idx}")
            obj.SetCoefficient(otv, li["overtime_cost"])
            ot_var[(lid, t_idx)] = otv
            solver.register_var_meta(
                ConstraintMeta(
                    name=otv.name,
                    category="STRATEGY_BOUND",
                    period_id=b.period_id,
                    entity_id=lid,
                    description_zh=(
                        f"{b.period_id} 期产线 {lid} 禁止加班"
                        if not allow_overtime
                        else f"{b.period_id} 期产线 {lid} 加班工时上限 {ot_ub:.1f} 小时"
                    ),
                    suggested_action_zh="开放产线加班或提高 max_overtime_hours_per_month。",
                )
            )

            for sku in li["compat_fg"]:
                meta_m = mfg_edge_meta[(lid, sku)]
                pv = solver.NumVar(0.0, inf, f"P_{lid}_{sku}_{t_idx}")
                obj.SetCoefficient(pv, meta_m["proc_cost"] + meta_m["pref_tie"])
                prod_var[(lid, sku, t_idx)] = pv

        for fid in fac_ids:
            fac_lines = fac_lines_map.get(fid, [])
            sub_cap_f = sum(x["sub_max_units"] for x in fac_lines if x["sub_allowed"]) * sc
            compat_set = fac_compat_skus.get(fid, set())
            for sku in fg_skus:
                sub_ub = sub_cap_f if (allow_subcontract and sub_cap_f > 0 and sku in compat_set) else 0.0
                sv = solver.NumVar(0.0, sub_ub, f"SUB_{fid}_{sku}_{t_idx}")
                obj.SetCoefficient(sv, sub_unit_cost[(fid, sku)])
                sub_var[(fid, sku, t_idx)] = sv

                inv_f = solver.NumVar(0.0, inf, f"IFG_{fid}_{sku}_{t_idx}")
                h_f = inv_pol.get((fid, sku), {}).get("hold_month", 2.0)
                obj.SetCoefficient(inv_f, max(0.2, h_f) * sc)
                inv_fg_fac_var[(fid, sku, t_idx)] = inv_f

            for rm in rm_skus:
                inv_r = solver.NumVar(0.0, inf, f"IRM_{fid}_{rm}_{t_idx}")
                h_r = inv_pol.get((fid, rm), {}).get("hold_month", 0.5)
                obj.SetCoefficient(inv_r, max(0.08, h_r) * sc)
                inv_rm_var[(fid, rm, t_idx)] = inv_r

        # 稀疏采购变量：严格只从合法 supply_edges 创建
        for (sup_id, fid, rm), smeta in supply_edge_meta.items():
            sup_av = sup_avail.get(sup_id, [1.0] * len(buckets))[t_idx]
            cap_val = smeta["max_monthly_capacity_qty"]
            if sup_av <= 0.05:
                buy_ub = 0.0
            elif cap_val is not None:
                buy_ub = float(cap_val) * sc * sup_av
            else:
                buy_ub = inf
            bv = solver.NumVar(0.0, buy_ub, f"BUY_{sup_id}_{fid}_{rm}_{t_idx}")
            obj.SetCoefficient(bv, float(smeta["unit_cost_cny"]) + 1.5 + float(smeta["pref_tie"]))
            buy_var[(sup_id, fid, rm, t_idx)] = bv
            if buy_ub < inf * 0.5:
                solver.register_var_meta(
                    ConstraintMeta(
                        name=bv.name,
                        category="SUPPLIER_CAPACITY",
                        period_id=b.period_id,
                        entity_id=f"{sup_id}->{fid}",
                        sku_id=rm,
                        description_zh=f"{b.period_id} 期供应商 {sup_id} 向工厂 {fid} 供应原料 {rm} 的采购上限",
                        suggested_action_zh="核查供应边 max_monthly_capacity_qty 或供应商停供事件，启用备选供应商。",
                    )
                )

        for (fid, did), tp in trunk_pools.items():
            tcv = solver.NumVar(0.0, tp["contract_cap"] * sc, f"TC_{fid}_{did}_{t_idx}")
            tsv = solver.NumVar(0.0, (tp["spot_max"] * sc) if allow_spot else 0.0, f"TS_{fid}_{did}_{t_idx}")
            obj.SetCoefficient(tcv, tp["contract_cost"])
            obj.SetCoefficient(tsv, tp["spot_cost"])
            trunk_contract_var[(fid, did, t_idx)] = tcv
            trunk_spot_var[(fid, did, t_idx)] = tsv
            solver.register_var_meta(
                ConstraintMeta(
                    name=tcv.name,
                    category="TRANSPORT_POOL",
                    period_id=b.period_id,
                    entity_id=f"{fid}->{did}",
                    description_zh=f"{b.period_id} 期干线 {fid}->{did} 长协运力池上限",
                    suggested_action_zh="提高干线长协运力配额或启用现货外协运力。",
                )
            )
            solver.register_var_meta(
                ConstraintMeta(
                    name=tsv.name,
                    category="TRANSPORT_POOL",
                    period_id=b.period_id,
                    entity_id=f"{fid}->{did}",
                    description_zh=f"{b.period_id} 期干线 {fid}->{did} 现货外协运力开关/上限",
                    suggested_action_zh="开启旺季现货外协运力策略（flex_capacity / mip_optimal）或调高配额。",
                )
            )
            sup_av = sup_avail.get(fid, [1.0] * len(buckets))[t_idx] if fid in sup_set else 1.0
            for sku in sorted(allowed_trunk_skus.get((fid, did), set())):
                st_ub = 0.0 if (fid in sup_set and sup_av <= 0.05) else inf
                st_v = solver.NumVar(0.0, st_ub, f"SHP_{fid}_{did}_{sku}_{t_idx}")
                dmeta = dist_edge_meta.get((fid, did, sku))
                coef_st = dmeta["pref_tie"] if (dmeta and dmeta["pref_tie"] > 0.0) else 0.0
                if fid in sup_set:
                    coef_st += direct_sup_unit_cost.get((fid, sku), sku_val.get(sku, 100.0))
                    if st_ub <= 0.0:
                        solver.register_var_meta(
                            ConstraintMeta(
                                name=st_v.name,
                                category="SUPPLIER_CAPACITY",
                                period_id=b.period_id,
                                entity_id=f"{fid}->{did}",
                                sku_id=sku,
                                description_zh=f"{b.period_id} 期外部货源 {fid} 处于停供事件窗口（不可向 {did} 供应 {sku}）",
                                suggested_action_zh="核查外部货源停供事件窗口，或启用备选直供货源分摊。",
                            )
                        )
                if coef_st > 0.0:
                    obj.SetCoefficient(st_v, coef_st)
                ship_trunk_var[(fid, did, sku, t_idx)] = st_v

        for did in dc_ids:
            lp = lm_pools[did]
            lcv = solver.NumVar(0.0, lp["contract_cap"] * sc, f"LC_{did}_{t_idx}")
            lsv = solver.NumVar(0.0, (lp["spot_max"] * sc) if allow_spot else 0.0, f"LS_{did}_{t_idx}")
            obj.SetCoefficient(lcv, lp["contract_cost"])
            obj.SetCoefficient(lsv, lp["spot_cost"])
            lm_contract_var[(did, t_idx)] = lcv
            lm_spot_var[(did, t_idx)] = lsv
            solver.register_var_meta(
                ConstraintMeta(
                    name=lcv.name,
                    category="TRANSPORT_POOL",
                    period_id=b.period_id,
                    entity_id=did,
                    description_zh=f"{b.period_id} 期 {did} 末端城配长协运力上限",
                    suggested_action_zh="提高末端长协运力配额或启用现货外协运力。",
                )
            )
            solver.register_var_meta(
                ConstraintMeta(
                    name=lsv.name,
                    category="TRANSPORT_POOL",
                    period_id=b.period_id,
                    entity_id=did,
                    description_zh=f"{b.period_id} 期 {did} 末端城配现货外协运力开关/上限",
                    suggested_action_zh="启用旺季现货外协运力策略或上调城配上限。",
                )
            )

            for sku in fg_skus:
                idcv = solver.NumVar(0.0, inf, f"IDC_{did}_{sku}_{t_idx}")
                h_d = inv_pol.get((did, sku), {}).get("hold_month", 2.5)
                obj.SetCoefficient(idcv, max(0.3, h_d) * sc)
                inv_dc_var[(did, sku, t_idx)] = idcv

                dem_q = dc_sku_dem.get((t_idx, did, sku), 0.0)
                dv = solver.NumVar(0.0, dem_q, f"DEL_{did}_{sku}_{t_idx}")
                sh_ub = 0.0 if cfg.require_full_demand_fulfillment else dem_q
                shv = solver.NumVar(0.0, sh_ub, f"SHO_{did}_{sku}_{t_idx}")
                if cfg.require_full_demand_fulfillment and dem_q > 0:
                    solver.register_var_meta(
                        ConstraintMeta(
                            name=shv.name,
                            category="DEMAND_FULFILLMENT",
                            period_id=b.period_id,
                            entity_id=did,
                            sku_id=sku,
                            description_zh=f"强制 100% 履约要求：禁止 {b.period_id} 期 {did} 物料 {sku} 发生缺货（需求 {dem_q:,.0f} 件）",
                            suggested_action_zh="允许适度缺货权衡，或启用增班/加班/外协/溢流仓释放瓶颈产能。",
                        )
                    )
                pen = inv_pol.get((did, sku), {}).get("penalty", 0.0)
                sh_cost = max(
                    pen,
                    sku_price.get(sku, 150.0) * cfg.shortage_penalty_multiplier,
                    sku_val.get(sku, 100.0) * 2.0,
                )
                obj.SetCoefficient(shv, sh_cost)
                deliver_var[(did, sku, t_idx)] = dv
                short_var[(did, sku, t_idx)] = shv

                sgv = solver.NumVar(0.0, inf, f"SSG_{did}_{sku}_{t_idx}")
                obj.SetCoefficient(sgv, 15.0 * sc)
                ss_gap_var[(did, sku, t_idx)] = sgv

        for wid in fac_ids + dc_ids:
            wh = wh_by_site.get(wid, {})
            rent_max = float(wh.get("overflow_rental_max_pallets", 0.0))
            rent_cost = float(wh.get("overflow_rental_cost_cny_per_pallet_month", 45.0))
            rv = solver.NumVar(0.0, rent_max if allow_overflow_wh else 0.0, f"RNT_{wid}_{t_idx}")
            obj.SetCoefficient(rv, rent_cost * sc)
            rent_var[(wid, t_idx)] = rv
            solver.register_var_meta(
                ConstraintMeta(
                    name=rv.name,
                    category="WAREHOUSE_CAPACITY",
                    period_id=b.period_id,
                    entity_id=wid,
                    description_zh=f"{b.period_id} 期仓库 {wid} 外租溢流仓配额限制",
                    suggested_action_zh="启用外租溢流仓策略（prebuild_overflow / mip_optimal）或调高配额。",
                )
            )

            wsv = solver.NumVar(0.0, 0.0 if cfg.strict_hard_constraints else inf, f"WSLK_{wid}_{t_idx}")
            obj.SetCoefficient(wsv, 120000.0)
            wh_slack_var[(wid, t_idx)] = wsv

    # --- 添加约束 ---
    for t_idx, b in enumerate(buckets):
        sc = b.capacity_scale
        mid = b.month_id

        # A. 产线工时平衡（按制造边实际节拍，含诊断用高罚极限工时松弛，正常可行下恒为 0）
        for li in lines_info:
            lid = li["line_id"]
            av = li["avail"][t_idx]
            eff_t = eff_ratio_by_line_month.get(lid, {}).get(mid, li["effective_cap_ratio"])
            h_base = li["base_shifts"] * sc * li["hours_per_shift_month"] * eff_t * av
            es_coef = sc * li["hours_per_shift_month"] * eff_t * av
            cslk = solver.NumVar(0.0, 0.0 if cfg.strict_hard_constraints else inf, f"CSLK_{lid}_{t_idx}")
            obj.SetCoefficient(cslk, 1_000_000.0)
            cap_slack_var[(lid, t_idx)] = cslk
            ct = solver.Constraint(-inf, h_base, f"CAP_{lid}_{t_idx}")
            for sku in li["compat_fg"]:
                rate_m = mfg_edge_meta[(lid, sku)]["rate"]
                ct.SetCoefficient(prod_var[(lid, sku, t_idx)], 1.0 / rate_m)
            ct.SetCoefficient(extra_shift_var[(lid, mid)], -es_coef)
            ct.SetCoefficient(ot_var[(lid, t_idx)], -av)
            ct.SetCoefficient(cslk, -1.0)
            solver.register_constraint_meta(
                ConstraintMeta(
                    name=ct.name,
                    category="LINE_CAPACITY",
                    period_id=b.period_id,
                    entity_id=lid,
                    description_zh=f"{b.period_id} 期产线 {lid} 基础有效工时上限 {h_base:.1f} 小时",
                    suggested_action_zh="启用增开班次、加班或委外加工，或将部分排产切流至同厂/跨厂备选产线。",
                )
            )

        # B. 工厂委外总上限（仅限该厂有制造资质的 SKU）
        if allow_subcontract:
            for fid in fac_ids:
                sub_cap = sum(
                    x["sub_max_units"] for x in fac_lines_map.get(fid, []) if x["sub_allowed"]
                ) * sc
                if sub_cap > 0:
                    ct_sub = solver.Constraint(0.0, sub_cap, f"SUBCAP_{fid}_{t_idx}")
                    for sku in fac_compat_skus.get(fid, set()):
                        ct_sub.SetCoefficient(sub_var[(fid, sku, t_idx)], 1.0)
                    solver.register_constraint_meta(
                        ConstraintMeta(
                            name=ct_sub.name,
                            category="SUBCONTRACT_CAPACITY",
                            period_id=b.period_id,
                            entity_id=fid,
                            description_zh=f"{b.period_id} 期工厂 {fid} 委外加工总量上限 {sub_cap:,.0f} 件",
                            suggested_action_zh="上调委外月度配额或释放自制产线班次。",
                        )
                    )

        # C. 供应商供料上限 + 线性采购份额上下限
        for (sup_id, rm), fac_metas in supply_edges_by_sup_rm.items():
            caps = [float(m["max_monthly_capacity_qty"]) for _, m in fac_metas if m["max_monthly_capacity_qty"] is not None]
            if caps:
                # 若供应商跨多厂共享供货，以各边最大声明上限作为该供应商该料总量上界（或单边已限流）
                sup_av = sup_avail.get(sup_id, [1.0] * len(buckets))[t_idx]
                sup_tot_cap = max(caps) * sc * (0.0 if sup_av <= 0.05 else sup_av)
                bvs = [buy_var[(sup_id, fid, rm, t_idx)] for fid, _ in fac_metas if (sup_id, fid, rm, t_idx) in buy_var]
                if len(bvs) > 1:
                    ct_sup = solver.Constraint(0.0, sup_tot_cap, f"SUPTOT_{sup_id}_{rm}_{t_idx}")
                    for bv in bvs:
                        ct_sup.SetCoefficient(bv, 1.0)
                    solver.register_constraint_meta(
                        ConstraintMeta(
                            name=ct_sup.name,
                            category="SUPPLIER_CAPACITY",
                            period_id=b.period_id,
                            entity_id=sup_id,
                            sku_id=rm,
                            description_zh=f"{b.period_id} 期供应商 {sup_id} 供应 {rm} 跨厂总配额上限 {sup_tot_cap:,.0f} 件",
                            suggested_action_zh="增加备选供应商分摊或提高该供应边月供料上限。",
                        )
                    )

        for (fid, rm), sup_metas in supply_edges_by_fac_rm.items():
            if len(sup_metas) <= 1:
                continue
            group_bvs = [(sid, m, buy_var[(sid, fid, rm, t_idx)]) for sid, m in sup_metas if (sid, fid, rm, t_idx) in buy_var]
            if len(group_bvs) <= 1:
                continue
            for sid, m, bv_i in group_bvs:
                min_s = m.get("min_share_pct")
                max_s = m.get("max_share_pct")
                if min_s is not None and float(min_s) > 0.0:
                    ms = float(min_s)
                    ct_smin = solver.Constraint(0.0, inf, f"SSHRMIN_{sid}_{fid}_{rm}_{t_idx}")
                    for _, _, bv_j in group_bvs:
                        ct_smin.SetCoefficient(bv_j, (1.0 - ms) if bv_j is bv_i else -ms)
                    solver.register_constraint_meta(
                        ConstraintMeta(
                            name=ct_smin.name,
                            category="SUPPLIER_SHARE",
                            period_id=b.period_id,
                            entity_id=f"{sid}->{fid}",
                            sku_id=rm,
                            description_zh=f"{b.period_id} 期工厂 {fid} 物料 {rm} 要求供应商 {sid} 采购份额不低于 {ms * 100:.1f}%",
                            suggested_action_zh="核查同组供应商 min_share_pct 之和是否大于 100% 或与单家供料上限冲突。",
                        )
                    )
                if max_s is not None and float(max_s) < 1.0:
                    xs = float(max_s)
                    ct_smax = solver.Constraint(-inf, 0.0, f"SSHRMAX_{sid}_{fid}_{rm}_{t_idx}")
                    for _, _, bv_j in group_bvs:
                        ct_smax.SetCoefficient(bv_j, (1.0 - xs) if bv_j is bv_i else -xs)
                    solver.register_constraint_meta(
                        ConstraintMeta(
                            name=ct_smax.name,
                            category="SUPPLIER_SHARE",
                            period_id=b.period_id,
                            entity_id=f"{sid}->{fid}",
                            sku_id=rm,
                            description_zh=f"{b.period_id} 期工厂 {fid} 物料 {rm} 限制供应商 {sid} 采购份额不超过 {xs * 100:.1f}%",
                            suggested_action_zh="核查 max_share_pct 总和是否不足 100% 或与备选供应商停供冲突。",
                        )
                    )

        # D. 工厂原料平衡（含制造边良率折算）+ 成品平衡（仅允许合法干线出库）
        for fid in fac_ids:
            fac_lines = fac_lines_map.get(fid, [])
            for rm in rm_skus:
                init_rm = inv_pol.get((fid, rm), {}).get("init", 0.0) if t_idx == 0 else 0.0
                ct_rm = solver.Constraint(init_rm, init_rm, f"BRM_{fid}_{rm}_{t_idx}")
                ct_rm.SetCoefficient(inv_rm_var[(fid, rm, t_idx)], 1.0)
                if t_idx > 0:
                    ct_rm.SetCoefficient(inv_rm_var[(fid, rm, t_idx - 1)], -1.0)
                for sup_id, _ in supply_edges_by_fac_rm.get((fid, rm), []):
                    if (sup_id, fid, rm, t_idx) in buy_var:
                        ct_rm.SetCoefficient(buy_var[(sup_id, fid, rm, t_idx)], -1.0)
                for sku in fac_compat_skus.get(fid, set()):
                    b_qty = bom_comp_map.get(sku, {}).get(rm, 0.0)
                    if b_qty > 0:
                        for li in fac_lines:
                            if (li["line_id"], sku, t_idx) in prod_var:
                                y_rate = mfg_edge_meta[(li["line_id"], sku)]["yield_rate"]
                                ct_rm.SetCoefficient(prod_var[(li["line_id"], sku, t_idx)], b_qty / y_rate)

            for sku in fg_skus:
                init_fg = inv_pol.get((fid, sku), {}).get("init", 0.0) if t_idx == 0 else 0.0
                ct_fg = solver.Constraint(init_fg, init_fg, f"BFG_{fid}_{sku}_{t_idx}")
                ct_fg.SetCoefficient(inv_fg_fac_var[(fid, sku, t_idx)], 1.0)
                if t_idx > 0:
                    ct_fg.SetCoefficient(inv_fg_fac_var[(fid, sku, t_idx - 1)], -1.0)
                for li in fac_lines:
                    if (li["line_id"], sku, t_idx) in prod_var:
                        ct_fg.SetCoefficient(prod_var[(li["line_id"], sku, t_idx)], -1.0)
                ct_fg.SetCoefficient(sub_var[(fid, sku, t_idx)], -1.0)
                for did in dc_ids:
                    if (fid, did, sku, t_idx) in ship_trunk_var:
                        ct_fg.SetCoefficient(ship_trunk_var[(fid, did, sku, t_idx)], 1.0)

        # E. DC 成品平衡 + 线性分销份额约束 + 需求交付 + 安全库存软约束
        for did in dc_ids:
            for sku in fg_skus:
                init_d = inv_pol.get((did, sku), {}).get("init", 0.0) if t_idx == 0 else 0.0
                ct_d = solver.Constraint(init_d, init_d, f"BDC_{did}_{sku}_{t_idx}")
                ct_d.SetCoefficient(inv_dc_var[(did, sku, t_idx)], 1.0)
                if t_idx > 0:
                    ct_d.SetCoefficient(inv_dc_var[(did, sku, t_idx - 1)], -1.0)
                for orig in trunk_origin_ids:
                    if (orig, did, sku, t_idx) in ship_trunk_var:
                        ct_d.SetCoefficient(ship_trunk_var[(orig, did, sku, t_idx)], -1.0)
                ct_d.SetCoefficient(deliver_var[(did, sku, t_idx)], 1.0)

                dist_group = [
                    (orig, dm, ship_trunk_var[(orig, did, sku, t_idx)])
                    for orig, dm in dist_edges_by_dc_sku.get((did, sku), [])
                    if (orig, did, sku, t_idx) in ship_trunk_var
                ]
                if len(dist_group) > 1:
                    for fid, dm, sv_i in dist_group:
                        d_min = dm.get("min_share_pct")
                        d_max = dm.get("max_share_pct")
                        if d_min is not None and float(d_min) > 0.0:
                            dms = float(d_min)
                            ct_dmin = solver.Constraint(0.0, inf, f"DSHRMIN_{fid}_{did}_{sku}_{t_idx}")
                            for _, _, sv_j in dist_group:
                                ct_dmin.SetCoefficient(sv_j, (1.0 - dms) if sv_j is sv_i else -dms)
                            solver.register_constraint_meta(
                                ConstraintMeta(
                                    name=ct_dmin.name,
                                    category="DIST_SHARE",
                                    period_id=b.period_id,
                                    entity_id=f"{fid}->{did}",
                                    sku_id=sku,
                                    description_zh=f"{b.period_id} 期 {did} 成品 {sku} 要求工厂 {fid} 供货占比不低于 {dms * 100:.1f}%",
                                    suggested_action_zh="核查各供应工厂 min_share_pct 总和是否超 100% 或与单厂产能/单源开关冲突。",
                                )
                            )
                        if d_max is not None and float(d_max) < 1.0:
                            dxs = float(d_max)
                            ct_dmax = solver.Constraint(-inf, 0.0, f"DSHRMAX_{fid}_{did}_{sku}_{t_idx}")
                            for _, _, sv_j in dist_group:
                                ct_dmax.SetCoefficient(sv_j, (1.0 - dxs) if sv_j is sv_i else -dxs)
                            solver.register_constraint_meta(
                                ConstraintMeta(
                                    name=ct_dmax.name,
                                    category="DIST_SHARE",
                                    period_id=b.period_id,
                                    entity_id=f"{fid}->{did}",
                                    sku_id=sku,
                                    description_zh=f"{b.period_id} 期 {did} 成品 {sku} 限制工厂 {fid} 供货占比不超过 {dxs * 100:.1f}%",
                                    suggested_action_zh="核查各供应工厂 max_share_pct 上限或放宽比例约束。",
                                )
                            )

                dem_q = dc_sku_dem.get((t_idx, did, sku), 0.0)
                ct_dem = solver.Constraint(dem_q, dem_q, f"DEM_{did}_{sku}_{t_idx}")
                ct_dem.SetCoefficient(deliver_var[(did, sku, t_idx)], 1.0)
                ct_dem.SetCoefficient(short_var[(did, sku, t_idx)], 1.0)
                if dem_q > 0:
                    solver.register_constraint_meta(
                        ConstraintMeta(
                            name=ct_dem.name,
                            category="DEMAND_FULFILLMENT",
                            period_id=b.period_id,
                            entity_id=did,
                            sku_id=sku,
                            description_zh=f"{b.period_id} 期仓库 {did} 对物料 {sku} 需履约需求 {dem_q:,.0f} 件",
                            suggested_action_zh="核查当期可用供应是否满足需求，或取消全额履约强约束。",
                        )
                    )

                ss = inv_pol.get((did, sku), {}).get("ss", 0.0)
                if ss > 0:
                    ct_ss = solver.Constraint(ss, inf, f"SS_{did}_{sku}_{t_idx}")
                    ct_ss.SetCoefficient(inv_dc_var[(did, sku, t_idx)], 1.0)
                    ct_ss.SetCoefficient(ss_gap_var[(did, sku, t_idx)], 1.0)

        # F. 仓储库容峰值约束 + 出入库月度吞吐约束
        for wid in fac_ids + dc_ids:
            wh = wh_by_site.get(wid, {})
            own_cap = float(wh.get("max_storage_pallets", 2000.0))
            peak_f = float(wh.get("intra_month_peak_factor", 1.15))
            in_cap = float(wh.get("max_monthly_inbound_pallets", 3000.0)) * sc
            out_cap = float(wh.get("max_monthly_outbound_pallets", 3000.0)) * sc
            in_cost = float(wh.get("inbound_handling_cost_cny_per_pallet", 12.0))
            out_cost = float(wh.get("outbound_handling_cost_cny_per_pallet", 15.0))

            ct_sto = solver.Constraint(-inf, own_cap, f"STO_{wid}_{t_idx}")
            ct_sto.SetCoefficient(rent_var[(wid, t_idx)], -1.0)
            ct_sto.SetCoefficient(wh_slack_var[(wid, t_idx)], -1.0)
            solver.register_constraint_meta(
                ConstraintMeta(
                    name=ct_sto.name,
                    category="WAREHOUSE_CAPACITY",
                    period_id=b.period_id,
                    entity_id=wid,
                    description_zh=f"{b.period_id} 期仓库 {wid} 自有存储库容上限 {own_cap:,.0f} 托",
                    suggested_action_zh="启用外租溢流仓配额（allow_overflow_warehouse）或调高库容。",
                )
            )
            if wid in fac_ids:
                for rm in rm_skus:
                    ct_sto.SetCoefficient(inv_rm_var[(wid, rm, t_idx)], peak_f / sku_upp.get(rm, 50.0))
                for sku in fg_skus:
                    ct_sto.SetCoefficient(inv_fg_fac_var[(wid, sku, t_idx)], peak_f / sku_upp.get(sku, 20.0))
            else:
                for sku in fg_skus:
                    ct_sto.SetCoefficient(inv_dc_var[(wid, sku, t_idx)], peak_f / sku_upp.get(sku, 20.0))

            # 入库 / 出库吞吐 + 装卸成本绑定
            ct_in = solver.Constraint(-inf, in_cap, f"INCAP_{wid}_{t_idx}")
            ct_in.SetCoefficient(wh_slack_var[(wid, t_idx)], -1.0)
            ct_out = solver.Constraint(-inf, out_cap, f"OUTCAP_{wid}_{t_idx}")
            ct_out.SetCoefficient(wh_slack_var[(wid, t_idx)], -1.0)
            solver.register_constraint_meta(
                ConstraintMeta(
                    name=ct_in.name,
                    category="WAREHOUSE_CAPACITY",
                    period_id=b.period_id,
                    entity_id=wid,
                    description_zh=f"{b.period_id} 期仓库 {wid} 月入库吞吐上限 {in_cap:,.0f} 托",
                    suggested_action_zh="分流至其他仓库或提升月台收货吞吐上限。",
                )
            )
            solver.register_constraint_meta(
                ConstraintMeta(
                    name=ct_out.name,
                    category="WAREHOUSE_CAPACITY",
                    period_id=b.period_id,
                    entity_id=wid,
                    description_zh=f"{b.period_id} 期仓库 {wid} 月出库吞吐上限 {out_cap:,.0f} 托",
                    suggested_action_zh="缓解仓库月台出库瓶颈或切分部分直发路线。",
                )
            )
            if wid in fac_ids:
                for rm in rm_skus:
                    pal_r = 1.0 / sku_upp.get(rm, 50.0)
                    for sup_id, _ in supply_edges_by_fac_rm.get((wid, rm), []):
                        if (sup_id, wid, rm, t_idx) in buy_var:
                            bv = buy_var[(sup_id, wid, rm, t_idx)]
                            ct_in.SetCoefficient(bv, pal_r)
                            obj.SetCoefficient(bv, obj.GetCoefficient(bv) + in_cost * pal_r)
                for did in dc_ids:
                    for sku in allowed_trunk_skus.get((wid, did), ()):
                        st_v = ship_trunk_var.get((wid, did, sku, t_idx))
                        if st_v is not None:
                            ct_out.SetCoefficient(st_v, 1.0 / sku_upp.get(sku, 20.0))
            else:
                for orig in trunk_origin_ids:
                    for sku in allowed_trunk_skus.get((orig, wid), ()):
                        st_v = ship_trunk_var.get((orig, wid, sku, t_idx))
                        if st_v is not None:
                            pal_k = 1.0 / sku_upp.get(sku, 20.0)
                            ct_in.SetCoefficient(st_v, pal_k)
                            obj.SetCoefficient(st_v, obj.GetCoefficient(st_v) + in_cost * pal_k)
                for sku in fg_skus:
                    dv = deliver_var[(wid, sku, t_idx)]
                    pal_k = 1.0 / sku_upp.get(sku, 20.0)
                    ct_out.SetCoefficient(dv, pal_k)
                    obj.SetCoefficient(dv, obj.GetCoefficient(dv) + out_cost * pal_k)

        # G. 干线与区域城配运力池平衡
        for (fid, did), tp in trunk_pools.items():
            ct_tp = solver.Constraint(0.0, 0.0, f"TPOOL_{fid}_{did}_{t_idx}")
            util_f = max(0.2, float(tp["util"]))
            for sku in allowed_trunk_skus.get((fid, did), ()):
                st_v = ship_trunk_var.get((fid, did, sku, t_idx))
                if st_v is not None:
                    ct_tp.SetCoefficient(st_v, 1.0 / (sku_upp.get(sku, 20.0) * util_f))
            ct_tp.SetCoefficient(trunk_contract_var[(fid, did, t_idx)], -1.0)
            ct_tp.SetCoefficient(trunk_spot_var[(fid, did, t_idx)], -1.0)

        for did in dc_ids:
            lp = lm_pools[did]
            ct_lm = solver.Constraint(0.0, 0.0, f"LPOOL_{did}_{t_idx}")
            util_f = max(0.2, float(lp["util"]))
            for sku in fg_skus:
                ct_lm.SetCoefficient(deliver_var[(did, sku, t_idx)], 1.0 / (sku_upp.get(sku, 20.0) * util_f))
            ct_lm.SetCoefficient(lm_contract_var[(did, t_idx)], -1.0)
            ct_lm.SetCoefficient(lm_spot_var[(did, t_idx)], -1.0)

    # H. 已锁定工单强制履约约束（按月桶或周桶 capacity_scale 分摊）
    firm_qty_by_key: dict[tuple[str, str, str], float] = {}
    firm_hard_by_key: dict[tuple[str, str, str], bool] = {}
    for fw in cfg.firm_work_orders:
        fk = (fw.line_id, fw.sku_id, fw.period_id)
        firm_qty_by_key[fk] = firm_qty_by_key.get(fk, 0.0) + float(fw.firm_qty)
        firm_hard_by_key[fk] = firm_hard_by_key.get(fk, False) or bool(fw.hard_lock)
    for (lid, sku, mid), f_qty in firm_qty_by_key.items():
        if f_qty <= 0.0:
            continue
        is_hard_lock = firm_hard_by_key.get((lid, sku, mid), True)
        for t_idx in month_id_to_buckets.get(mid, []):
            if (lid, sku, t_idx) not in prod_var:
                continue
            target_q = f_qty * buckets[t_idx].capacity_scale
            fslk = solver.NumVar(
                0.0,
                0.0 if (cfg.strict_hard_constraints and is_hard_lock) else inf,
                f"FSLK_{lid}_{sku}_{t_idx}",
            )
            obj.SetCoefficient(fslk, 25_000.0)
            firm_slack_var[(lid, sku, t_idx)] = fslk
            ct_fw = solver.Constraint(target_q, inf, f"FIRM_{lid}_{sku}_{t_idx}")
            ct_fw.SetCoefficient(prod_var[(lid, sku, t_idx)], 1.0)
            ct_fw.SetCoefficient(fslk, 1.0)
            solver.register_constraint_meta(
                ConstraintMeta(
                    name=ct_fw.name,
                    category="FIRM_WORK_ORDER",
                    period_id=buckets[t_idx].period_id,
                    entity_id=lid,
                    sku_id=sku,
                    description_zh=f"{buckets[t_idx].period_id} 期产线 {lid} 已锁定工单要求生产 {sku} 不少于 {target_q:,.0f} 件",
                    suggested_action_zh="调剂工单至同厂其他兼容产线、增加产线班次/加班，或在 ERP 释放非紧急锁单。",
                )
            )

    # I. 时间栅栏冻结区（frozen_months）与防计划抖动 L1 惩罚（slushy_months + free）
    prev_base = cfg.previous_plan_baseline
    if prev_base is not None and (cfg.frozen_months > 0 or cfg.churn_penalty_cny_per_unit > 0.0):
        for m in months:
            t_list = month_id_to_buckets[m.month_id]
            is_frozen_m = m.month_index < cfg.frozen_months
            is_slushy_m = cfg.frozen_months <= m.month_index < (cfg.frozen_months + cfg.slushy_months)
            churn_w = (
                cfg.churn_penalty_cny_per_unit * (1.0 if is_slushy_m else 0.3)
                if (not is_frozen_m and cfg.churn_penalty_cny_per_unit > 0.0)
                else 0.0
            )
            for li in lines_info:
                lid = li["line_id"]
                for sku in li["compat_fg"]:
                    prev_q = float(prev_base.production_qty.get(f"{lid}|{sku}|{m.month_id}", 0.0))
                    if is_frozen_m:
                        frz_ub = 0.0 if cfg.strict_hard_constraints else inf
                        fup = solver.NumVar(0.0, frz_ub, f"FRZUP_{lid}_{sku}_{m.month_id}")
                        fdn = solver.NumVar(0.0, frz_ub, f"FRZDN_{lid}_{sku}_{m.month_id}")
                        obj.SetCoefficient(fup, 4_000.0)
                        obj.SetCoefficient(fdn, 4_000.0)
                        freeze_prod_slacks[(lid, sku, m.month_id)] = (fup, fdn)
                        ct_frz = solver.Constraint(prev_q, prev_q, f"FRZP_{lid}_{sku}_{m.month_id}")
                        for t_idx in t_list:
                            ct_frz.SetCoefficient(prod_var[(lid, sku, t_idx)], 1.0)
                        ct_frz.SetCoefficient(fup, -1.0)
                        ct_frz.SetCoefficient(fdn, 1.0)
                        solver.register_constraint_meta(
                            ConstraintMeta(
                                name=ct_frz.name,
                                category="FROZEN_ZONE",
                                period_id=m.month_id,
                                entity_id=lid,
                                sku_id=sku,
                                description_zh=f"冻结区 {m.month_id} 锁定产线 {lid} 生产 {sku} 严格等于上期计划 {prev_q:,.0f} 件",
                                suggested_action_zh="缩短冻结期月数或特批调整上期冻结生产锁定量。",
                            )
                        )
                    elif churn_w > 0.0:
                        cp = solver.NumVar(0.0, inf, f"CHNP_{lid}_{sku}_{m.month_id}")
                        cn = solver.NumVar(0.0, inf, f"CHNN_{lid}_{sku}_{m.month_id}")
                        obj.SetCoefficient(cp, churn_w)
                        obj.SetCoefficient(cn, churn_w)
                        churn_prod_vars[(lid, sku, m.month_id)] = (cp, cn, churn_w)
                        ct_ch = solver.Constraint(prev_q, prev_q, f"CHNP_{lid}_{sku}_{m.month_id}")
                        for t_idx in t_list:
                            ct_ch.SetCoefficient(prod_var[(lid, sku, t_idx)], 1.0)
                        ct_ch.SetCoefficient(cp, -1.0)
                        ct_ch.SetCoefficient(cn, 1.0)

            for fid, did in trunk_pools:
                for sku in sorted(allowed_trunk_skus.get((fid, did), ())):
                    if not all((fid, did, sku, t_idx) in ship_trunk_var for t_idx in t_list):
                        continue
                    prev_sq = float(prev_base.trunk_shipment_qty.get(f"{fid}|{did}|{sku}|{m.month_id}", 0.0))
                    if is_frozen_m:
                        frz_ub = 0.0 if cfg.strict_hard_constraints else inf
                        sup = solver.NumVar(0.0, frz_ub, f"SFRZUP_{fid}_{did}_{sku}_{m.month_id}")
                        sdn = solver.NumVar(0.0, frz_ub, f"SFRZDN_{fid}_{did}_{sku}_{m.month_id}")
                        obj.SetCoefficient(sup, 4_000.0)
                        obj.SetCoefficient(sdn, 4_000.0)
                        freeze_ship_slacks[(fid, did, sku, m.month_id)] = (sup, sdn)
                        ct_sfrz = solver.Constraint(prev_sq, prev_sq, f"SFRZ_{fid}_{did}_{sku}_{m.month_id}")
                        for t_idx in t_list:
                            ct_sfrz.SetCoefficient(ship_trunk_var[(fid, did, sku, t_idx)], 1.0)
                        ct_sfrz.SetCoefficient(sup, -1.0)
                        ct_sfrz.SetCoefficient(sdn, 1.0)
                        solver.register_constraint_meta(
                            ConstraintMeta(
                                name=ct_sfrz.name,
                                category="FROZEN_ZONE",
                                period_id=m.month_id,
                                entity_id=f"{fid}->{did}",
                                sku_id=sku,
                                description_zh=f"冻结区 {m.month_id} 锁定干线 {fid}->{did} 调拨 {sku} 等于上期计划 {prev_sq:,.0f} 件",
                                suggested_action_zh="放宽冻结区干线调拨锁或启用现货外协运力。",
                            )
                        )
                    elif churn_w > 0.0:
                        scp = solver.NumVar(0.0, inf, f"SCHNP_{fid}_{did}_{sku}_{m.month_id}")
                        scn = solver.NumVar(0.0, inf, f"SCHNN_{fid}_{did}_{sku}_{m.month_id}")
                        ship_w = churn_w * 0.5
                        obj.SetCoefficient(scp, ship_w)
                        obj.SetCoefficient(scn, ship_w)
                        churn_ship_vars[(fid, did, sku, m.month_id)] = (scp, scn, ship_w)
                        ct_sch = solver.Constraint(prev_sq, prev_sq, f"SCHN_{fid}_{did}_{sku}_{m.month_id}")
                        for t_idx in t_list:
                            ct_sch.SetCoefficient(ship_trunk_var[(fid, did, sku, t_idx)], 1.0)
                        ct_sch.SetCoefficient(scp, -1.0)
                        ct_sch.SetCoefficient(scn, 1.0)

    # J. 外挂商业规则约束钩子注入
    applied_hooks: list[dict[str, Any]] = []
    if hooks_list:
        hook_ctx = SopSolverContext(
            solver=solver,
            objective=obj,
            bundle=bundle,
            sop_package=pkg,
            buckets=buckets,
            months=months,
            is_mip=is_mip,
            vars={
                "prod_var": prod_var,
                "ot_var": ot_var,
                "sub_var": sub_var,
                "extra_shift_var": extra_shift_var,
                "buy_var": buy_var,
                "ship_trunk_var": ship_trunk_var,
                "deliver_var": deliver_var,
                "short_var": short_var,
            },
            metadata={
                "supply_edge_meta": supply_edge_meta,
                "mfg_edge_meta": mfg_edge_meta,
                "dist_edge_meta": dist_edge_meta,
                "allowed_trunk_skus": allowed_trunk_skus,
            },
        )
        for hk in hooks_list:
            hk_res = hk.apply(hook_ctx) or {}
            applied_hooks.append({"name": getattr(hk, "name", type(hk).__name__), **hk_res})

    try:
        solver_status = solver.Solve()
        if solver_status == "INFEASIBLE":
            iis_raw = solver.compute_iis()
            iis_report, iis_diags = translate_iis_to_chinese(
                iis_raw,
                solver.constraint_meta,
                solver.var_meta,
                bundle=bundle,
            )
            elapsed = round(time.monotonic() - t0, 3)
            tot_dem_infeas = round(sum(dc_sku_dem.values()), 2)
            zero_costs = {
                "procurement_cost_cny": 0.0,
                "manufacturing_cost_cny": 0.0,
                "extra_shift_and_overtime_cny": 0.0,
                "subcontract_cost_cny": 0.0,
                "holding_and_handling_cny": 0.0,
                "overflow_warehouse_rent_cny": 0.0,
                "contract_transport_cny": 0.0,
                "spot_transport_cny": 0.0,
            }
            empty_stability = {
                "has_previous_baseline": prev_base is not None,
                "previous_plan_id": prev_base.plan_id if prev_base else None,
                "frozen_months": cfg.frozen_months,
                "slushy_months": cfg.slushy_months,
                "churn_penalty_cny_per_unit": cfg.churn_penalty_cny_per_unit,
                "firm_work_orders_count": len(cfg.firm_work_orders),
                "prod_churn_qty": 0.0,
                "prod_churn_pct": 0.0,
                "shipment_churn_qty": 0.0,
                "shipment_churn_pct": 0.0,
                "churn_penalty_cost_cny": 0.0,
                "frozen_lock_adherence_pct": 0.0,
            }
            infeas_summary = {
                "strategy": cfg.strategy,
                "strategy_label_zh": str(preset["label_zh"]),
                "granularity": cfg.granularity,
                "demand_version": pkg.demand_version,
                "horizon_months": pkg.horizon_months,
                "solver_name": solver_name,
                "solver_status": "INFEASIBLE",
                "solver_mip_gap": None,
                "elapsed_seconds": elapsed,
                "total_demand_qty": tot_dem_infeas,
                "total_delivered_qty": 0.0,
                "total_shortage_qty": tot_dem_infeas,
                "fill_rate": 0.0,
                "revenue_cny": 0.0,
                "total_cost_cny": 0.0,
                "gross_margin_cny": 0.0,
                "gross_margin_ratio": 0.0,
                "peak_working_capital_cny": 0.0,
                "prod_overflow_months": 0,
                "wh_overflow_months": 0,
                "transport_overflow_months": 0,
                "derived_tables": pkg.derived_tables,
                "has_hard_conflicts": True,
                "has_iis": True,
                "iis_member_count": iis_report["member_count"],
                "iis_method": iis_report["method"],
                "diagnostics_count": len(iis_diags),
                "prod_churn_pct": 0.0,
                "applied_hooks": applied_hooks,
                "graph_stats": {
                    "supply_edges": len(supply_edge_meta),
                    "manufacturing_edges": len(mfg_edge_meta),
                    "trunk_distribution_edges": len(dist_edge_meta),
                },
            }
            return SopPlanResult(
                case_id=bundle.manifest.case_id,
                scenario_id=bundle.scenario_id,
                strategy=cfg.strategy,
                strategy_label_zh=str(preset["label_zh"]),
                granularity=cfg.granularity,
                demand_version=pkg.demand_version,
                solver_name=solver_name,
                solver_status="INFEASIBLE",
                elapsed_seconds=elapsed,
                summary=infeas_summary,
                cost_breakdown_cny=zero_costs,
                production_load_df=pd.DataFrame(),
                warehouse_load_df=pd.DataFrame(),
                transport_load_df=pd.DataFrame(),
                monthly_pnl_df=pd.DataFrame(),
                warnings=solver_warnings,
                stability_metrics=empty_stability,
                diagnostics=iis_diags,
                iis_report=iis_report,
            )
        if solver_status not in ("OPTIMAL", "FEASIBLE"):
            raise RuntimeError(f"S&OP 18 个月优化未找到可行解: {solver_status}")
        solver_mip_gap = solver.mip_gap()
    finally:
        solver.close()

    # --- 归集至 M01..M18 会议视角台账 ---
    prod_rows: list[dict[str, Any]] = []
    for li in lines_info:
        lid = li["line_id"]
        fid = li["factory_id"]
        for m in months:
            t_list = month_id_to_buckets[m.month_id]
            base_cap_h = 0.0
            used_h = 0.0
            ot_h = 0.0
            sub_q = 0.0
            for t_idx in t_list:
                sc = buckets[t_idx].capacity_scale
                av = li["avail"][t_idx]
                eff_m = eff_ratio_by_line_month.get(li["line_id"], {}).get(
                    m.month_id, li["effective_cap_ratio"]
                )
                base_cap_h += li["base_shifts"] * sc * li["hours_per_shift_month"] * eff_m * av
                ot_h += ot_var[(lid, t_idx)].solution_value()
                for sku in li["compat_fg"]:
                    used_h += prod_var[(lid, sku, t_idx)].solution_value() / mfg_edge_meta[(lid, sku)]["rate"]
                for sku in fg_skus:
                    sub_q += sub_var[(fid, sku, t_idx)].solution_value() / max(1, len([x for x in lines_info if x["factory_id"] == fid]))
            es_val = extra_shift_var[(lid, m.month_id)].solution_value()
            eff_cap_total = base_cap_h + es_val * li["hours_per_shift_month"] * eff_ratio_by_line_month.get(
                li["line_id"], {}
            ).get(m.month_id, li["effective_cap_ratio"])
            util = round((used_h / max(1e-6, base_cap_h)), 4)
            lvl = _classify_load_level(util, overflow_used=(es_val > 0.01 or ot_h > 0.1 or sub_q > 0.1))
            prod_rows.append(
                {
                    "factory_id": fid,
                    "line_id": lid,
                    "period_id": m.month_id,
                    "base_cap_hours": round(base_cap_h, 2),
                    "effective_total_cap_hours": round(eff_cap_total + ot_h, 2),
                    "used_hours": round(used_h, 2),
                    "extra_shifts": round(es_val, 2),
                    "overtime_hours": round(ot_h, 2),
                    "subcontract_qty": round(sub_q, 2),
                    "utilization_ratio": util,
                    "status_level": lvl,
                }
            )
    production_load_df = pd.DataFrame(prod_rows)

    wh_rows: list[dict[str, Any]] = []
    site_type_map = {str(r["site_id"]): str(r["site_type"]) for _, r in bundle.sites.iterrows()}
    for wid in fac_ids + dc_ids:
        wh = wh_by_site.get(wid, {})
        own_cap = max(1e-6, float(wh.get("max_storage_pallets", 2000.0)))
        peak_f = float(wh.get("intra_month_peak_factor", 1.15))
        in_cap = max(1e-6, float(wh.get("max_monthly_inbound_pallets", 3000.0)))
        out_cap = max(1e-6, float(wh.get("max_monthly_outbound_pallets", 3000.0)))
        for m in months:
            t_list = month_id_to_buckets[m.month_id]
            peak_sto = 0.0
            max_rent = 0.0
            max_slk = 0.0
            in_pal = 0.0
            out_pal = 0.0
            for t_idx in t_list:
                if wid in fac_ids:
                    cur_sto = sum(inv_rm_var[(wid, rm, t_idx)].solution_value() / sku_upp.get(rm, 50.0) for rm in rm_skus)
                    cur_sto += sum(inv_fg_fac_var[(wid, sku, t_idx)].solution_value() / sku_upp.get(sku, 20.0) for sku in fg_skus)
                    for rm in rm_skus:
                        for sup_id, _ in supply_edges_by_fac_rm.get((wid, rm), []):
                            if (sup_id, wid, rm, t_idx) in buy_var:
                                in_pal += buy_var[(sup_id, wid, rm, t_idx)].solution_value() / sku_upp.get(rm, 50.0)
                    for did in dc_ids:
                        for sku in allowed_trunk_skus.get((wid, did), ()):
                            if (wid, did, sku, t_idx) in ship_trunk_var:
                                out_pal += ship_trunk_var[(wid, did, sku, t_idx)].solution_value() / sku_upp.get(sku, 20.0)
                else:
                    cur_sto = sum(inv_dc_var[(wid, sku, t_idx)].solution_value() / sku_upp.get(sku, 20.0) for sku in fg_skus)
                    for orig in trunk_origin_ids:
                        for sku in allowed_trunk_skus.get((orig, wid), ()):
                            if (orig, wid, sku, t_idx) in ship_trunk_var:
                                in_pal += ship_trunk_var[(orig, wid, sku, t_idx)].solution_value() / sku_upp.get(sku, 20.0)
                    for sku in fg_skus:
                        out_pal += deliver_var[(wid, sku, t_idx)].solution_value() / sku_upp.get(sku, 20.0)

                peak_sto = max(peak_sto, cur_sto * peak_f)
                max_rent = max(max_rent, rent_var[(wid, t_idx)].solution_value())
                max_slk = max(max_slk, wh_slack_var[(wid, t_idx)].solution_value())

            sto_util = round(peak_sto / own_cap, 4)
            in_util = round(in_pal / in_cap, 4)
            out_util = round(out_pal / out_cap, 4)
            max_u = max(sto_util, in_util, out_util)
            lvl = _classify_load_level(max_u, overflow_used=(max_rent > 0.1 or max_slk > 0.1))
            wh_rows.append(
                {
                    "site_id": wid,
                    "site_type": site_type_map.get(wid, "DC"),
                    "period_id": m.month_id,
                    "own_capacity_pallets": round(own_cap, 1),
                    "peak_stored_pallets": round(peak_sto, 2),
                    "overflow_rented_pallets": round(max_rent, 2),
                    "storage_utilization_ratio": sto_util,
                    "inbound_pallets": round(in_pal, 2),
                    "outbound_pallets": round(out_pal, 2),
                    "inbound_utilization_ratio": in_util,
                    "outbound_utilization_ratio": out_util,
                    "status_level": lvl,
                }
            )
    warehouse_load_df = pd.DataFrame(wh_rows)

    tr_rows: list[dict[str, Any]] = []
    for (fid, did), tp in trunk_pools.items():
        cap = max(1e-6, tp["contract_cap"])
        for m in months:
            c_u = sum(trunk_contract_var[(fid, did, t_idx)].solution_value() for t_idx in month_id_to_buckets[m.month_id])
            s_u = sum(trunk_spot_var[(fid, did, t_idx)].solution_value() for t_idx in month_id_to_buckets[m.month_id])
            util = round((c_u + s_u) / cap, 4)
            tr_rows.append(
                {
                    "pool_id": tp["pool_id"],
                    "scope": tp["scope"],
                    "origin_site_id": fid,
                    "dest_site_or_region": did,
                    "period_id": m.month_id,
                    "contract_cap_pallets": round(cap, 1),
                    "contract_used_pallets": round(c_u, 2),
                    "spot_used_pallets": round(s_u, 2),
                    "utilization_ratio": util,
                    "status_level": _classify_load_level(util, overflow_used=(s_u > 0.1)),
                }
            )
    for did, lp in lm_pools.items():
        cap = max(1e-6, lp["contract_cap"])
        for m in months:
            c_u = sum(lm_contract_var[(did, t_idx)].solution_value() for t_idx in month_id_to_buckets[m.month_id])
            s_u = sum(lm_spot_var[(did, t_idx)].solution_value() for t_idx in month_id_to_buckets[m.month_id])
            util = round((c_u + s_u) / cap, 4)
            tr_rows.append(
                {
                    "pool_id": lp["pool_id"],
                    "scope": lp["scope"],
                    "origin_site_id": did,
                    "dest_site_or_region": "*",
                    "period_id": m.month_id,
                    "contract_cap_pallets": round(cap, 1),
                    "contract_used_pallets": round(c_u, 2),
                    "spot_used_pallets": round(s_u, 2),
                    "utilization_ratio": util,
                    "status_level": _classify_load_level(util, overflow_used=(s_u > 0.1)),
                }
            )
    transport_load_df = pd.DataFrame(tr_rows)

    # 月度 P&L 与营运资本统计
    pnl_rows: list[dict[str, Any]] = []
    tot_cost_parts: dict[str, float] = {
        "procurement_cost_cny": 0.0,
        "manufacturing_cost_cny": 0.0,
        "extra_shift_and_overtime_cny": 0.0,
        "subcontract_cost_cny": 0.0,
        "holding_and_handling_cny": 0.0,
        "overflow_warehouse_rent_cny": 0.0,
        "contract_transport_cny": 0.0,
        "spot_transport_cny": 0.0,
    }
    total_dem = 0.0
    total_deliv = 0.0
    total_short = 0.0
    total_rev = 0.0
    peak_wc_cny = 0.0

    for m in months:
        t_list = month_id_to_buckets[m.month_id]
        m_rev = 0.0
        m_dem = 0.0
        m_del = 0.0
        m_sho = 0.0
        m_proc = 0.0
        m_mfg = 0.0
        m_flex_mfg = 0.0
        m_sub = 0.0
        m_hold = 0.0
        m_rent = 0.0
        m_tr_con = 0.0
        m_tr_spot = 0.0
        m_end_inv_val = 0.0

        for li in lines_info:
            lid = li["line_id"]
            es_v = extra_shift_var[(lid, m.month_id)].solution_value()
            m_flex_mfg += es_v * li["extra_shift_cost"]
            for t_idx in t_list:
                m_flex_mfg += ot_var[(lid, t_idx)].solution_value() * li["overtime_cost"]
                for sku in li["compat_fg"]:
                    m_mfg += prod_var[(lid, sku, t_idx)].solution_value() * mfg_edge_meta[(lid, sku)]["proc_cost"]

        for t_idx in t_list:
            sc = buckets[t_idx].capacity_scale
            for fid in fac_ids:
                for sku in fg_skus:
                    sq = sub_var[(fid, sku, t_idx)].solution_value()
                    if sq > 0:
                        m_sub += sq * sub_unit_cost[(fid, sku)]
                    m_hold += inv_fg_fac_var[(fid, sku, t_idx)].solution_value() * max(0.2, inv_pol.get((fid, sku), {}).get("hold_month", 2.0)) * sc
                for rm in rm_skus:
                    m_hold += inv_rm_var[(fid, rm, t_idx)].solution_value() * max(0.08, inv_pol.get((fid, rm), {}).get("hold_month", 0.5)) * sc
                    for sup_id, smeta in supply_edges_by_fac_rm.get((fid, rm), []):
                        if (sup_id, fid, rm, t_idx) in buy_var:
                            bq = buy_var[(sup_id, fid, rm, t_idx)].solution_value()
                            m_proc += bq * (float(smeta["unit_cost_cny"]) + 1.5)
                            wh_in = float(wh_by_site.get(fid, {}).get("inbound_handling_cost_cny_per_pallet", 12.0))
                            m_hold += (bq / sku_upp.get(rm, 50.0)) * wh_in

            for (fid, did), tp in trunk_pools.items():
                m_tr_con += trunk_contract_var[(fid, did, t_idx)].solution_value() * tp["contract_cost"]
                m_tr_spot += trunk_spot_var[(fid, did, t_idx)].solution_value() * tp["spot_cost"]
                wh_in = float(wh_by_site.get(did, {}).get("inbound_handling_cost_cny_per_pallet", 12.0))
                for sku in allowed_trunk_skus.get((fid, did), ()):
                    if (fid, did, sku, t_idx) in ship_trunk_var:
                        qty_st = ship_trunk_var[(fid, did, sku, t_idx)].solution_value()
                        m_hold += (qty_st / sku_upp.get(sku, 20.0)) * wh_in
                        if fid in sup_set:
                            m_proc += qty_st * direct_sup_unit_cost.get((fid, sku), sku_val.get(sku, 100.0))

            for did in dc_ids:
                lp = lm_pools[did]
                m_tr_con += lm_contract_var[(did, t_idx)].solution_value() * lp["contract_cost"]
                m_tr_spot += lm_spot_var[(did, t_idx)].solution_value() * lp["spot_cost"]
                wh_out = float(wh_by_site.get(did, {}).get("outbound_handling_cost_cny_per_pallet", 15.0))
                for sku in fg_skus:
                    dq = deliver_var[(did, sku, t_idx)].solution_value()
                    shq = short_var[(did, sku, t_idx)].solution_value()
                    m_dem += dq + shq
                    m_del += dq
                    m_sho += shq
                    m_rev += dq * sku_price.get(sku, 150.0)
                    m_hold += inv_dc_var[(did, sku, t_idx)].solution_value() * max(0.3, inv_pol.get((did, sku), {}).get("hold_month", 2.5)) * sc
                    m_hold += (dq / sku_upp.get(sku, 20.0)) * wh_out

            for wid in fac_ids + dc_ids:
                rent_c = float(wh_by_site.get(wid, {}).get("overflow_rental_cost_cny_per_pallet_month", 45.0))
                m_rent += rent_var[(wid, t_idx)].solution_value() * rent_c * sc

        # 月末库存占用资金（取该月最后一个桶）
        last_t = t_list[-1]
        for fid in fac_ids:
            for rm in rm_skus:
                m_end_inv_val += inv_rm_var[(fid, rm, last_t)].solution_value() * sku_val.get(rm, 20.0)
            for sku in fg_skus:
                m_end_inv_val += inv_fg_fac_var[(fid, sku, last_t)].solution_value() * sku_val.get(sku, 100.0)
        for did in dc_ids:
            for sku in fg_skus:
                m_end_inv_val += inv_dc_var[(did, sku, last_t)].solution_value() * sku_val.get(sku, 100.0)
        peak_wc_cny = max(peak_wc_cny, m_end_inv_val)

        m_tot_cost = m_proc + m_mfg + m_flex_mfg + m_sub + m_hold + m_rent + m_tr_con + m_tr_spot
        pnl_rows.append(
            {
                "period_id": m.month_id,
                "demand_qty": round(m_dem, 2),
                "delivered_qty": round(m_del, 2),
                "shortage_qty": round(m_sho, 2),
                "fill_rate": round(m_del / max(1e-6, m_dem), 4),
                "revenue_cny": round(m_rev, 2),
                "total_cost_cny": round(m_tot_cost, 2),
                "gross_margin_cny": round(m_rev - m_tot_cost, 2),
                "working_capital_cny": round(m_end_inv_val, 2),
                "overflow_rent_cny": round(m_rent, 2),
                "flex_mfg_cny": round(m_flex_mfg + m_sub, 2),
                "spot_transport_cny": round(m_tr_spot, 2),
            }
        )
        total_dem += m_dem
        total_deliv += m_del
        total_short += m_sho
        total_rev += m_rev
        tot_cost_parts["procurement_cost_cny"] += m_proc
        tot_cost_parts["manufacturing_cost_cny"] += m_mfg
        tot_cost_parts["extra_shift_and_overtime_cny"] += m_flex_mfg
        tot_cost_parts["subcontract_cost_cny"] += m_sub
        tot_cost_parts["holding_and_handling_cny"] += m_hold
        tot_cost_parts["overflow_warehouse_rent_cny"] += m_rent
        tot_cost_parts["contract_transport_cny"] += m_tr_con
        tot_cost_parts["spot_transport_cny"] += m_tr_spot

    cost_breakdown = {k: round(v, 2) for k, v in tot_cost_parts.items()}
    total_cost = round(sum(cost_breakdown.values()), 2)
    gross_margin = round(total_rev - total_cost, 2)
    elapsed = round(time.monotonic() - t0, 3)

    # 月度明细分产线×SKU 产量台账 & 厂际调拨台账 & 稳定性核算
    plan_prod_rows: list[dict[str, Any]] = []
    prod_churn_qty = 0.0
    prev_prod_total = 0.0
    frozen_target_total = 0.0
    frozen_dev_total = 0.0
    for li in lines_info:
        lid = li["line_id"]
        fid = li["factory_id"]
        for m in months:
            t_list = month_id_to_buckets[m.month_id]
            is_frz = bool(prev_base is not None and m.month_index < cfg.frozen_months)
            for sku in li["compat_fg"]:
                qty = sum(prod_var[(lid, sku, t_idx)].solution_value() for t_idx in t_list)
                prev_q = float(prev_base.production_qty.get(f"{lid}|{sku}|{m.month_id}", 0.0)) if prev_base else 0.0
                firm_q = firm_qty_by_key.get((lid, sku, m.month_id), 0.0)
                delta = qty - prev_q if prev_base else 0.0
                if prev_base:
                    prev_prod_total += prev_q
                    if is_frz:
                        frozen_target_total += prev_q
                        frozen_dev_total += abs(delta)
                    else:
                        prod_churn_qty += abs(delta)
                plan_prod_rows.append(
                    {
                        "period_id": m.month_id,
                        "factory_id": fid,
                        "line_id": lid,
                        "sku_id": sku,
                        "planned_qty": round(qty, 2),
                        "prev_planned_qty": round(prev_q, 2),
                        "firm_locked_qty": round(firm_q, 2),
                        "is_frozen": is_frz,
                        "delta_vs_prev": round(delta, 2),
                    }
                )
    plan_production_df = pd.DataFrame(plan_prod_rows)

    plan_ship_rows: list[dict[str, Any]] = []
    ship_churn_qty = 0.0
    prev_ship_total = 0.0
    for fid, did in trunk_pools:
        for m in months:
            t_list = month_id_to_buckets[m.month_id]
            is_frz = bool(prev_base is not None and m.month_index < cfg.frozen_months)
            for sku in sorted(allowed_trunk_skus.get((fid, did), ())):
                if not any((fid, did, sku, t_idx) in ship_trunk_var for t_idx in t_list):
                    continue
                sq = sum(ship_trunk_var[(fid, did, sku, t_idx)].solution_value() for t_idx in t_list)
                prev_sq = (
                    float(prev_base.trunk_shipment_qty.get(f"{fid}|{did}|{sku}|{m.month_id}", 0.0))
                    if prev_base
                    else 0.0
                )
                delta_s = sq - prev_sq if prev_base else 0.0
                if prev_base:
                    prev_ship_total += prev_sq
                    if not is_frz:
                        ship_churn_qty += abs(delta_s)
                    else:
                        frozen_target_total += prev_sq
                        frozen_dev_total += abs(delta_s)
                plan_ship_rows.append(
                    {
                        "period_id": m.month_id,
                        "origin_site_id": fid,
                        "dest_site_id": did,
                        "sku_id": sku,
                        "planned_qty": round(sq, 2),
                        "prev_planned_qty": round(prev_sq, 2),
                        "is_frozen": is_frz,
                        "delta_vs_prev": round(delta_s, 2),
                    }
                )
    plan_shipment_df = pd.DataFrame(plan_ship_rows)

    churn_cost_cny = sum(
        (cp.solution_value() + cn.solution_value()) * w for cp, cn, w in churn_prod_vars.values()
    ) + sum((scp.solution_value() + scn.solution_value()) * w for scp, scn, w in churn_ship_vars.values())

    prod_churn_pct = round((prod_churn_qty / max(1e-6, prev_prod_total)) * 100.0, 2) if prev_prod_total > 0 else 0.0
    ship_churn_pct = round((ship_churn_qty / max(1e-6, prev_ship_total)) * 100.0, 2) if prev_ship_total > 0 else 0.0
    adherence_pct = (
        round(max(0.0, 1.0 - frozen_dev_total / max(1e-6, frozen_target_total)) * 100.0, 2)
        if frozen_target_total > 0
        else 100.0
    )
    stability_metrics = {
        "has_previous_baseline": prev_base is not None,
        "previous_plan_id": prev_base.plan_id if prev_base else None,
        "frozen_months": cfg.frozen_months,
        "slushy_months": cfg.slushy_months,
        "churn_penalty_cny_per_unit": cfg.churn_penalty_cny_per_unit,
        "firm_work_orders_count": len(cfg.firm_work_orders),
        "prod_churn_qty": round(prod_churn_qty, 2),
        "prod_churn_pct": prod_churn_pct,
        "shipment_churn_qty": round(ship_churn_qty, 2),
        "shipment_churn_pct": ship_churn_pct,
        "churn_penalty_cost_cny": round(churn_cost_cny, 2),
        "frozen_lock_adherence_pct": adherence_pct,
    }

    # 汇总诊断条目（高罚能力冲突 / 破锁 + 缺货与运力超限预警）
    cap_slk_recs: list[dict[str, Any]] = []
    for li in lines_info:
        lid = li["line_id"]
        for m in months:
            sh = sum(cap_slack_var[(lid, t_idx)].solution_value() for t_idx in month_id_to_buckets[m.month_id])
            if sh > 0.05:
                cap_slk_recs.append({"line_id": lid, "period_id": m.month_id, "slack_hours": sh})

    firm_slk_recs: list[dict[str, Any]] = []
    for (lid, sku, mid) in firm_qty_by_key:
        sq = sum(
            firm_slack_var[(lid, sku, t_idx)].solution_value()
            for t_idx in month_id_to_buckets.get(mid, [])
            if (lid, sku, t_idx) in firm_slack_var
        )
        if sq > 0.5:
            firm_slk_recs.append({"line_id": lid, "sku_id": sku, "period_id": mid, "slack_qty": sq})

    freeze_slk_recs: list[dict[str, Any]] = []
    for (lid, sku, mid), (fup, fdn) in freeze_prod_slacks.items():
        sq = fup.solution_value() + fdn.solution_value()
        if sq > 0.5:
            freeze_slk_recs.append({"entity_id": f"{lid}|{sku}", "period_id": mid, "slack_qty": sq})
    for (fid, did, sku, mid), (sup, sdn) in freeze_ship_slacks.items():
        sq = sup.solution_value() + sdn.solution_value()
        if sq > 0.5:
            freeze_slk_recs.append({"entity_id": f"{fid}->{did}|{sku}", "period_id": mid, "slack_qty": sq})

    wh_slk_recs: list[dict[str, Any]] = []
    for wid in fac_ids + dc_ids:
        for m in months:
            sp = max((wh_slack_var[(wid, t_idx)].solution_value() for t_idx in month_id_to_buckets[m.month_id]), default=0.0)
            if sp > 0.5:
                wh_slk_recs.append({"site_id": wid, "period_id": m.month_id, "slack_pallets": sp})

    pnl_df = pd.DataFrame(pnl_rows)
    diagnostics = build_sop_diagnostics(
        cap_slack_records=cap_slk_recs,
        firm_slack_records=firm_slk_recs,
        freeze_slack_records=freeze_slk_recs,
        wh_slack_records=wh_slk_recs,
        pnl_df=pnl_df,
        transport_load_df=transport_load_df,
        bundle=bundle,
    )
    has_hard_conflicts = any(d["severity"] == "CRITICAL" for d in diagnostics)

    summary = {
        "strategy": cfg.strategy,
        "strategy_label_zh": str(preset["label_zh"]),
        "granularity": cfg.granularity,
        "demand_version": pkg.demand_version,
        "horizon_months": pkg.horizon_months,
        "solver_name": solver_name,
        "solver_status": solver_status,
        "solver_mip_gap": round(solver_mip_gap, 6) if solver_mip_gap is not None else None,
        "elapsed_seconds": elapsed,
        "total_demand_qty": round(total_dem, 2),
        "total_delivered_qty": round(total_deliv, 2),
        "total_shortage_qty": round(total_short, 2),
        "fill_rate": round(total_deliv / max(1e-6, total_dem), 4),
        "revenue_cny": round(total_rev, 2),
        "total_cost_cny": total_cost,
        "gross_margin_cny": gross_margin,
        "gross_margin_ratio": round(gross_margin / max(1e-6, total_rev), 4),
        "peak_working_capital_cny": round(peak_wc_cny, 2),
        "prod_overflow_months": int((production_load_df["status_level"] == "OVERFLOW").sum()) if not production_load_df.empty else 0,
        "wh_overflow_months": int((warehouse_load_df["status_level"] == "OVERFLOW").sum()) if not warehouse_load_df.empty else 0,
        "transport_overflow_months": int((transport_load_df["status_level"] == "OVERFLOW").sum()) if not transport_load_df.empty else 0,
        "derived_tables": pkg.derived_tables,
        "has_hard_conflicts": has_hard_conflicts,
        "has_iis": False,
        "iis_member_count": 0,
        "diagnostics_count": len(diagnostics),
        "prod_churn_pct": prod_churn_pct,
        "applied_hooks": applied_hooks,
        "graph_stats": {
            "supply_edges": len(supply_edge_meta),
            "manufacturing_edges": len(mfg_edge_meta),
            "trunk_distribution_edges": len(dist_edge_meta),
        },
    }

    return SopPlanResult(
        case_id=bundle.manifest.case_id,
        scenario_id=bundle.scenario_id,
        strategy=cfg.strategy,
        strategy_label_zh=str(preset["label_zh"]),
        granularity=cfg.granularity,
        demand_version=pkg.demand_version,
        solver_name=solver_name,
        solver_status=solver_status,
        elapsed_seconds=elapsed,
        summary=summary,
        cost_breakdown_cny=cost_breakdown,
        production_load_df=production_load_df,
        warehouse_load_df=warehouse_load_df,
        transport_load_df=transport_load_df,
        monthly_pnl_df=pnl_df,
        warnings=solver_warnings,
        plan_production_df=plan_production_df,
        plan_shipment_df=plan_shipment_df,
        stability_metrics=stability_metrics,
        diagnostics=diagnostics,
        iis_report=None,
    )


def diagnose_sop_infeasibility(
    bundle: CaseBundle,
    config: SopRunConfig | None = None,
    sop_package: SopDataPackage | None = None,
    constraint_hooks: list[SopConstraintHook] | None = None,
) -> dict[str, Any]:
    """以严格硬约束模式执行不可行冲突核（IIS / Conflict Refiner）溯源诊断。"""
    base_cfg = config or SopRunConfig()
    strict_cfg = base_cfg.model_copy(update={"strict_hard_constraints": True})
    res = solve_sop_plan(
        bundle=bundle,
        config=strict_cfg,
        sop_package=sop_package,
        constraint_hooks=constraint_hooks,
    )
    is_feas = res.solver_status in ("OPTIMAL", "FEASIBLE")
    return {
        "feasible": is_feas,
        "solver_name": res.solver_name,
        "solver_status": res.solver_status,
        "elapsed_seconds": res.elapsed_seconds,
        "iis_report": res.iis_report,
        "diagnostics": res.diagnostics,
        "summary": res.summary,
    }


def compare_sop_strategies(
    bundle: CaseBundle,
    horizon_months: int = 18,
    granularity: str = "monthly_18",
    demand_version: str = "CONSENSUS",
    strategies: list[SopStrategyPreset] | None = None,
    sop_package: SopDataPackage | None = None,
    frozen_months: int = 0,
    slushy_months: int = 0,
    churn_penalty_cny_per_unit: float = 0.0,
    firm_work_orders: list[Any] | None = None,
    previous_plan_baseline: PreviousPlanBaseline | None = None,
    constraint_hooks: list[SopConstraintHook] | None = None,
    solver_preference: SolverPreference = "AUTO",
    mip_gap: float = 0.005,
    time_limit_seconds: float = 120.0,
    strict_hard_constraints: bool = False,
    require_full_demand_fulfillment: bool = False,
) -> tuple[pd.DataFrame, dict[SopStrategyPreset, SopPlanResult]]:
    """一键运行多套 S&OP 平衡策略，输出并排财务与资源瓶颈对比矩阵。"""
    pkg = sop_package or build_sop_data_package(
        bundle,
        horizon_months=horizon_months,
        demand_version=demand_version,
    )
    chosen = strategies or ["baseline_rigid", "prebuild_overflow", "flex_capacity", "mip_optimal"]
    results: dict[SopStrategyPreset, SopPlanResult] = {}
    rows: list[dict[str, Any]] = []
    for st in chosen:
        res = solve_sop_plan(
            bundle=bundle,
            config=SopRunConfig(
                horizon_months=horizon_months,
                granularity=granularity,  # type: ignore[arg-type]
                demand_version=demand_version,
                strategy=st,
                solver_preference=solver_preference,
                mip_gap=mip_gap,
                time_limit_seconds=time_limit_seconds,
                strict_hard_constraints=strict_hard_constraints,
                require_full_demand_fulfillment=require_full_demand_fulfillment,
                frozen_months=frozen_months,
                slushy_months=slushy_months,
                churn_penalty_cny_per_unit=churn_penalty_cny_per_unit,
                firm_work_orders=list(firm_work_orders or []),
                previous_plan_baseline=previous_plan_baseline,
            ),
            sop_package=pkg,
            constraint_hooks=constraint_hooks,
        )
        results[st] = res
        rows.append(
            {
                **res.summary,
                "overflow_warehouse_rent_cny": res.cost_breakdown_cny["overflow_warehouse_rent_cny"],
                "extra_shift_and_overtime_cny": res.cost_breakdown_cny["extra_shift_and_overtime_cny"],
                "subcontract_cost_cny": res.cost_breakdown_cny["subcontract_cost_cny"],
                "spot_transport_cny": res.cost_breakdown_cny["spot_transport_cny"],
            }
        )
    return pd.DataFrame(rows), results
