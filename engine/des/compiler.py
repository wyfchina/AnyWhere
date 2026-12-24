"""将 CaseBundle 主数据一次性编译为零 DataFrame 紧凑数组网络结构（供 DES 热循环消费）。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pandas as pd

from engine.scenario_loader import CaseBundle


def _approx_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat = (lat1 - lat2) * 111.0
    dlon = (lon1 - lon2) * 95.0
    return max(10.0, math.hypot(dlat, dlon) * 1.18)


def _safe_float(v: Any, default: float = 0.0) -> float:
    if v is None:
        return default
    try:
        fv = float(v)
        return default if math.isnan(fv) else fv
    except (TypeError, ValueError):
        return default


def _parse_iso_hours(val: Any, start_dt: datetime) -> float:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return 0.0
    ts = pd.to_datetime(val, utc=False)
    if ts.tzinfo is not None and start_dt.tzinfo is None:
        ts = ts.tz_localize(None)
    elif ts.tzinfo is None and start_dt.tzinfo is not None:
        ts = ts.tz_localize(start_dt.tzinfo)
    return float((ts.to_pydatetime() - start_dt).total_seconds() / 3600.0)


@dataclass(frozen=True)
class LaneSpec:
    """编译后的运输通道物理与计费规格。"""

    lane_idx: int
    lane_id: str
    origin_idx: int
    dest_idx: int
    transport_mode: str
    vehicle_type: str
    rate_type: str
    distance_km: float
    capacity_weight_kg: float
    capacity_volume_m3: float
    capacity_pallets: float
    min_charge_cny: float
    fixed_trip_cost_cny: float
    rate_per_km_cny: float
    rate_per_kg_cny: float
    transit_hours: float
    co2_kg_per_ton_km: float


@dataclass(frozen=True)
class SourcingOption:
    """预编译的下游->上游寻源候选边。"""

    origin_idx: int
    lane_idx: int
    priority_rank: int
    unit_cost_cny: float
    transit_hours: float
    distance_km: float
    split_ratio: float
    reliability_pct: float
    min_order_qty: float
    approx_unit_freight_cny: float


@dataclass(frozen=True)
class LineSpec:
    """编译后的车间产线规格。"""

    line_idx: int
    line_id: str
    factory_idx: int
    daily_shift_hours: float
    rate_units_per_hour: float
    processing_cost_cny_per_unit: float
    supported_skus: tuple[bool, ...]


@dataclass(frozen=True)
class CompiledEvent:
    """编译后的动态风险事件窗口。"""

    event_id: str
    name: str
    event_type: str  # FacilityStateChange | DemandCoefficient | PathStateChange
    target_kind: str
    target_site_idx: int  # -1 if path/global
    target_lane_idx: int  # -1 if site/global
    start_h: float
    end_h: float  # >= horizon_hours if permanent
    coefficient: float
    probability: float
    new_state: str
    occurrence_type: str = "Date"
    duration_hours: float = 0.0


@dataclass(frozen=True)
class CompiledDesNetwork:
    """全不可变紧凑数组网络快照（支持多进程跨边界直接 pickle）。"""

    scenario_id: str
    horizon_weeks: int
    horizon_days: int
    horizon_hours: float
    horizon_start_iso: str

    n_sites: int
    n_skus: int
    site_ids: tuple[str, ...]
    site_types: tuple[str, ...]  # SUPPLIER / FACTORY / DC / CUSTOMER
    site_to_idx: dict[str, int]
    factory_indices: tuple[int, ...]
    dc_indices: tuple[int, ...]
    supplier_indices: tuple[int, ...]

    sku_ids: tuple[str, ...]
    sku_to_idx: dict[str, int]
    sku_unit_weight_kg: tuple[float, ...]
    sku_unit_volume_m3: tuple[float, ...]
    sku_units_per_pallet: tuple[float, ...]
    sku_unit_value: tuple[float, ...]
    sku_is_finished: tuple[bool, ...]

    # 扁平数组（长度 n_sites * n_skus, 下标 s * n_skus + k）
    init_on_hand: tuple[float, ...]
    safety_stock_s: tuple[float, ...]
    target_max_S: tuple[float, ...]
    annual_holding_rate: tuple[float, ...]
    stockout_penalty: tuple[float, ...]
    has_policy: tuple[bool, ...]
    avg_daily_demand: tuple[float, ...]  # (dc/factory, sku) 日均下游历史需求估计

    # BOM: finished sku_idx -> ((rm_sku_idx, comp_qty), ...)
    bom_by_sku: tuple[tuple[tuple[int, float], ...], ...]

    lanes: tuple[LaneSpec, ...]
    pair_to_lane_idx: dict[tuple[int, int], int]

    # 成品寻源与原料采购候选表: (dest_idx * n_skus + sku_idx) -> tuple[SourcingOption, ...]
    sourcing_table: tuple[tuple[SourcingOption, ...], ...]

    # 产线与 (factory, sku) 制造能力覆写
    lines: tuple[LineSpec, ...]
    factory_lines: tuple[tuple[int, ...], ...]  # site_idx -> line_idx tuple
    mfg_rate_override: dict[tuple[int, int], float]  # (factory_idx, sku_idx) -> units/hr
    mfg_cost_override: dict[tuple[int, int], float]  # (factory_idx, sku_idx) -> cny/unit
    mfg_allowed_skus: dict[int, tuple[bool, ...]]  # factory_idx -> allowed mask

    # 扁平 n_skus * n_skus 换型时间(小时)与换型成本
    changeover_hours: tuple[float, ...]
    changeover_cost: tuple[float, ...]

    # 站点费用分桶（对齐 ALX P&L 固定场地/其他费用与按件每日持有/库位费）
    fac_fixed_facility_daily: tuple[float, ...]
    fac_fixed_other_daily: tuple[float, ...]
    fac_unit_carrying_daily: tuple[float, ...]
    fac_unit_facility_daily: tuple[float, ...]
    fac_has_explicit_carrying: tuple[bool, ...]

    # 按 created_h 排序的紧凑订单数组
    order_trace_ids: tuple[str, ...]
    order_created_h: tuple[float, ...]
    order_due_h: tuple[float, ...]
    order_cust_idx: tuple[int, ...]
    order_sku_idx: tuple[int, ...]
    order_qty: tuple[float, ...]
    order_unit_price: tuple[float, ...]

    events: tuple[CompiledEvent, ...]


def compute_lane_freight(lane: LaneSpec | None, qty: float, sku_wt_kg: float) -> float:
    """按运输通道计费模式计算单次发运运费（CNY）。"""
    if lane is None or qty <= 0.0:
        return 0.0
    wt = max(0.0, qty * sku_wt_kg)
    cap_wt = max(1.0, lane.capacity_weight_kg)
    trips = max(1.0, math.ceil(wt / cap_wt - 1e-9)) if lane.rate_type in {
        "FIXED_PER_TRIP",
        "DISTANCE_AND_FIXED",
    } else 1.0
    if lane.rate_type == "FIXED_PER_TRIP":
        return max(lane.min_charge_cny, trips * lane.fixed_trip_cost_cny)
    if lane.rate_type == "DISTANCE_AND_FIXED":
        trip_fee = lane.fixed_trip_cost_cny + lane.distance_km * lane.rate_per_km_cny
        return max(lane.min_charge_cny, trips * trip_fee)
    # PER_KG_WITH_MIN 或默认重量计费
    var_fee = wt * lane.rate_per_kg_cny + lane.fixed_trip_cost_cny
    return max(lane.min_charge_cny, var_fee)


#: BOM 消耗折算的最大递归深度（多级 BOM / 半成品展开的环保护上限）
_BOM_EXPLODE_MAX_DEPTH = 16


def compile_case_to_des_network(bundle: CaseBundle) -> CompiledDesNetwork:
    """将 CaseBundle 一次性编译为 DES 只读紧凑数组网络。"""
    m = bundle.manifest
    start_dt = m.horizon_start
    if start_dt.tzinfo is not None:
        start_naive = start_dt.replace(tzinfo=None)
    else:
        start_naive = start_dt

    horizon_weeks = int(m.horizon_weeks)
    horizon_days = horizon_weeks * 7
    horizon_hours = float(horizon_days * 24)

    # 1. Sites & SKUs
    site_ids_list: list[str] = []
    site_types_list: list[str] = []
    site_coords: dict[int, tuple[float, float]] = {}
    site_to_idx: dict[str, int] = {}

    for _, row in bundle.sites.iterrows():
        sid = str(row["site_id"])
        if sid in site_to_idx:
            continue
        idx = len(site_ids_list)
        site_to_idx[sid] = idx
        site_ids_list.append(sid)
        site_types_list.append(str(row["site_type"]).upper())
        site_coords[idx] = (_safe_float(row.get("latitude"), 31.2), _safe_float(row.get("longitude"), 121.4))

    n_sites = len(site_ids_list)
    factory_indices = tuple(i for i, st in enumerate(site_types_list) if st == "FACTORY")
    dc_indices = tuple(i for i, st in enumerate(site_types_list) if st in {"DC", "CROSS_DOCK"})
    supplier_indices = tuple(i for i, st in enumerate(site_types_list) if st == "SUPPLIER")

    sku_ids_list: list[str] = []
    sku_to_idx: dict[str, int] = {}
    sku_families: list[str] = []
    sku_wt: list[float] = []
    sku_vol: list[float] = []
    sku_upp: list[float] = []
    sku_val: list[float] = []

    for _, row in bundle.products.iterrows():
        kid = str(row["sku_id"])
        if kid in sku_to_idx:
            continue
        idx = len(sku_ids_list)
        sku_to_idx[kid] = idx
        sku_ids_list.append(kid)
        sku_families.append(str(row.get("product_family", "")))
        sku_wt.append(max(0.01, _safe_float(row.get("unit_weight_kg"), 1.0)))
        sku_vol.append(max(0.0001, _safe_float(row.get("unit_volume_m3"), 0.01)))
        sku_upp.append(max(1.0, _safe_float(row.get("units_per_pallet"), 20.0)))
        sku_val.append(max(1.0, _safe_float(row.get("unit_value"), 100.0)))

    n_skus = len(sku_ids_list)

    # 2. BOM & finished mask
    bom_lists: list[list[tuple[int, float]]] = [[] for _ in range(n_skus)]
    finished_set: set[int] = set()
    if not bundle.bom.empty:
        for _, row in bundle.bom.iterrows():
            fk = sku_to_idx.get(str(row["finished_sku_id"]))
            ck = sku_to_idx.get(str(row["component_sku_id"]))
            cq = _safe_float(row.get("component_qty"), 0.0)
            if fk is not None and ck is not None and cq > 0:
                bom_lists[fk].append((ck, cq))
                finished_set.add(fk)

    if not bundle.demand_orders.empty:
        for kid in bundle.demand_orders["sku_id"].astype(str).unique():
            if kid in sku_to_idx:
                finished_set.add(sku_to_idx[kid])

    sku_is_finished = tuple(i in finished_set for i in range(n_skus))
    bom_by_sku = tuple(tuple(x) for x in bom_lists)

    # 3. Inventory policies flat array
    total_pairs = n_sites * n_skus
    init_oh = [0.0] * total_pairs
    ss_s = [0.0] * total_pairs
    tmax_S = [0.0] * total_pairs
    hold_rate = [0.18] * total_pairs
    penalty = [50.0] * total_pairs
    has_pol = [False] * total_pairs

    if not bundle.inventory_policies.empty:
        for _, row in bundle.inventory_policies.iterrows():
            si = site_to_idx.get(str(row["facility_id"]))
            ki = sku_to_idx.get(str(row["sku_id"]))
            if si is None or ki is None:
                continue
            pidx = si * n_skus + ki
            init_oh[pidx] = max(0.0, _safe_float(row.get("initial_on_hand"), 0.0))
            ss_s[pidx] = max(0.0, _safe_float(row.get("safety_stock_s"), 0.0))
            tmax_S[pidx] = max(ss_s[pidx], _safe_float(row.get("target_max_S"), ss_s[pidx]))
            hold_rate[pidx] = max(0.0, _safe_float(row.get("annual_holding_rate"), 0.18))
            penalty[pidx] = max(0.0, _safe_float(row.get("stockout_penalty_cny_per_unit"), 50.0))
            has_pol[pidx] = True

    # 4. Transport lanes
    default_co2_by_mode = {"FTL": 0.00018, "LTL": 0.00024, "VAN": 0.00032}
    lanes_list: list[LaneSpec] = []
    pair_to_lane_idx: dict[tuple[int, int], int] = {}

    if not bundle.transport_lanes.empty:
        for _, row in bundle.transport_lanes.iterrows():
            oi = site_to_idx.get(str(row["origin_site_id"]))
            di = site_to_idx.get(str(row["dest_site_id"]))
            if oi is None or di is None or (oi, di) in pair_to_lane_idx:
                continue
            vtype = str(row.get("vehicle_type", "TRUCK"))
            tmode = str(row.get("transport_mode", "LTL")).upper()
            co2_val = _safe_float(bundle.path_co2_per_unit.get(vtype), 0.0)
            if co2_val <= 0.0:
                co2_val = _safe_float(bundle.path_co2_per_unit.get(tmode), 0.0)
            if co2_val <= 0.0:
                co2_val = default_co2_by_mode.get(tmode, 0.00022)

            dist_km = _safe_float(row.get("distance_km"), 0.0)
            if dist_km <= 0.0:
                dist_km = _approx_km(*site_coords[oi], *site_coords[di])
            th_hrs = max(0.25, _safe_float(row.get("transit_hours"), dist_km / 55.0))

            lidx = len(lanes_list)
            pair_to_lane_idx[(oi, di)] = lidx
            lanes_list.append(
                LaneSpec(
                    lane_idx=lidx,
                    lane_id=str(row.get("lane_id", f"LANE_{oi}_{di}")),
                    origin_idx=oi,
                    dest_idx=di,
                    transport_mode=tmode,
                    vehicle_type=vtype,
                    rate_type=str(row.get("rate_type", "PER_KG_WITH_MIN")).upper(),
                    distance_km=dist_km,
                    capacity_weight_kg=max(100.0, _safe_float(row.get("capacity_weight_kg"), 5000.0)),
                    capacity_volume_m3=max(1.0, _safe_float(row.get("capacity_volume_m3"), 20.0)),
                    capacity_pallets=max(1.0, _safe_float(row.get("capacity_pallets"), 10.0)),
                    min_charge_cny=max(0.0, _safe_float(row.get("min_charge_cny"), 0.0)),
                    fixed_trip_cost_cny=max(0.0, _safe_float(row.get("fixed_trip_cost_cny"), 0.0)),
                    rate_per_km_cny=max(0.0, _safe_float(row.get("rate_per_km_cny"), 0.0)),
                    rate_per_kg_cny=max(0.0, _safe_float(row.get("rate_per_kg_cny"), 0.0)),
                    transit_hours=th_hrs,
                    co2_kg_per_ton_km=co2_val,
                )
            )

    def _get_or_synthetic_lane(oi: int, di: int) -> tuple[int, LaneSpec | None]:
        lidx = pair_to_lane_idx.get((oi, di))
        if lidx is not None:
            return lidx, lanes_list[lidx]
        # 仅当缺省 lane 且图边指定了路径时生成轻量兜底通道（距离按坐标估算）
        dkm = _approx_km(*site_coords[oi], *site_coords[di])
        lidx = len(lanes_list)
        pair_to_lane_idx[(oi, di)] = lidx
        spec = LaneSpec(
            lane_idx=lidx,
            lane_id=f"SYN_LANE_{oi}_{di}",
            origin_idx=oi,
            dest_idx=di,
            transport_mode="LTL",
            vehicle_type="TRUCK_5T_LTL",
            rate_type="PER_KG_WITH_MIN",
            distance_km=dkm,
            capacity_weight_kg=5000.0,
            capacity_volume_m3=24.0,
            capacity_pallets=10.0,
            min_charge_cny=180.0,
            fixed_trip_cost_cny=120.0,
            rate_per_km_cny=2.5,
            rate_per_kg_cny=0.35,
            transit_hours=max(0.5, dkm / 55.0),
            co2_kg_per_ton_km=0.00024,
        )
        lanes_list.append(spec)
        return lidx, spec

    # 5. Sourcing options table (Deny-by-Default graph edges when present)
    sourcing_lists: list[list[SourcingOption]] = [[] for _ in range(total_pairs)]
    seen_sourcing_triplets: set[tuple[int, int, int]] = set()
    finished_target_skus = tuple(sorted(finished_set)) if finished_set else tuple(range(n_skus))
    all_target_skus = tuple(range(n_skus))

    def _expand_sourcing_skus(sku_token: str, dest_site_idx: int) -> tuple[int, ...]:
        tok = sku_token.strip()
        if tok in {"*", "(All products)"}:
            if site_types_list[dest_site_idx] in {"CUSTOMER", "DC", "CROSS_DOCK"}:
                return finished_target_skus
            return all_target_skus
        ki_single = sku_to_idx.get(tok)
        return (ki_single,) if ki_single is not None else ()

    # 5A. Distribution edges (or sourcing_rules fallback)
    # 显式 SKU 边优先，通配符 `*` / `(All products)` 边在第二遍补齐且不重复添加同一 (di, ki, oi)
    if not bundle.distribution_edges.empty:
        for wildcard_pass in (False, True):
            for _, row in bundle.distribution_edges.iterrows():
                sku_raw = str(row["sku_id"]).strip()
                is_wild = sku_raw in {"*", "(All products)"}
                if is_wild != wildcard_pass:
                    continue
                oi = site_to_idx.get(str(row["origin_site_id"]))
                di = site_to_idx.get(str(row["dest_site_id"]))
                if oi is None or di is None:
                    continue
                target_skus = _expand_sourcing_skus(sku_raw, di)
                if not target_skus:
                    continue
                lidx, lspec = _get_or_synthetic_lane(oi, di)
                role = str(row.get("role", "PRIMARY")).upper()
                pr = int(_safe_float(row.get("priority_rank"), 1 if role == "PRIMARY" else 2))
                sr = _safe_float(row.get("split_ratio"), 0.0)
                if sr <= 0.0:
                    sr = 1.0 if role == "PRIMARY" else 0.5
                dkm = lspec.distance_km if lspec else _approx_km(*site_coords[oi], *site_coords[di])
                th = lspec.transit_hours if lspec else max(1.0, dkm / 55.0)
                for ki in target_skus:
                    triplet = (di, ki, oi)
                    if triplet in seen_sourcing_triplets:
                        continue
                    seen_sourcing_triplets.add(triplet)
                    approx_u_fr = compute_lane_freight(lspec, 100.0, sku_wt[ki]) / 100.0
                    ucost = sku_val[ki] if site_types_list[oi] == "SUPPLIER" else 0.0
                    sourcing_lists[di * n_skus + ki].append(
                        SourcingOption(
                            origin_idx=oi,
                            lane_idx=lidx,
                            priority_rank=pr,
                            unit_cost_cny=ucost,
                            transit_hours=th,
                            distance_km=dkm,
                            split_ratio=sr,
                            reliability_pct=1.0,
                            min_order_qty=0.0,
                            approx_unit_freight_cny=approx_u_fr,
                        )
                    )
    elif not bundle.sourcing_rules.empty:
        for wildcard_pass in (False, True):
            for _, row in bundle.sourcing_rules.iterrows():
                sku_raw = str(row["sku_id"]).strip()
                is_wild = sku_raw in {"*", "(All products)"}
                if is_wild != wildcard_pass:
                    continue
                di = site_to_idx.get(str(row["destination_id"]))
                if di is None:
                    continue
                target_skus = _expand_sourcing_skus(sku_raw, di)
                if not target_skus:
                    continue
                src_tokens = [s.strip() for s in str(row.get("source_ids", "")).split(";") if s.strip()]
                for rank_idx, src_id in enumerate(src_tokens, start=1):
                    oi = site_to_idx.get(src_id)
                    if oi is None:
                        continue
                    lidx, lspec = _get_or_synthetic_lane(oi, di)
                    dkm = lspec.distance_km if lspec else _approx_km(*site_coords[oi], *site_coords[di])
                    th = lspec.transit_hours if lspec else max(1.0, dkm / 55.0)
                    for ki in target_skus:
                        triplet = (di, ki, oi)
                        if triplet in seen_sourcing_triplets:
                            continue
                        seen_sourcing_triplets.add(triplet)
                        approx_u_fr = compute_lane_freight(lspec, 100.0, sku_wt[ki]) / 100.0
                        sourcing_lists[di * n_skus + ki].append(
                            SourcingOption(
                                origin_idx=oi,
                                lane_idx=lidx,
                                priority_rank=rank_idx,
                                unit_cost_cny=0.0,
                                transit_hours=th,
                                distance_km=dkm,
                                split_ratio=1.0 / max(1, len(src_tokens)),
                                reliability_pct=1.0,
                                min_order_qty=0.0,
                                approx_unit_freight_cny=approx_u_fr,
                            )
                        )

    # 5B. Supply edges (or supplier_catalog fallback)
    if not bundle.supply_edges.empty:
        for _, row in bundle.supply_edges.iterrows():
            oi = site_to_idx.get(str(row["supplier_id"]))
            di = site_to_idx.get(str(row["factory_id"]))
            ki = sku_to_idx.get(str(row["raw_sku_id"]))
            if oi is None or di is None or ki is None:
                continue
            lidx, lspec = _get_or_synthetic_lane(oi, di)
            role = str(row.get("role", "PRIMARY")).upper()
            pr = int(_safe_float(row.get("priority_rank"), 1 if role == "PRIMARY" else 2))
            ucost = max(0.0, _safe_float(row.get("unit_cost_cny"), sku_val[ki]))
            lth = max(1.0, _safe_float(row.get("lead_time_hours"), lspec.transit_hours if lspec else 12.0))
            rel = min(1.0, max(0.0, _safe_float(row.get("reliability_pct"), 1.0)))
            moq = max(0.0, _safe_float(row.get("min_order_qty"), 0.0))
            dkm = lspec.distance_km if lspec else _approx_km(*site_coords[oi], *site_coords[di])
            approx_u_fr = compute_lane_freight(lspec, 200.0, sku_wt[ki]) / 200.0
            sourcing_lists[di * n_skus + ki].append(
                SourcingOption(
                    origin_idx=oi,
                    lane_idx=lidx,
                    priority_rank=pr,
                    unit_cost_cny=ucost,
                    transit_hours=lth,
                    distance_km=dkm,
                    split_ratio=1.0 if role == "PRIMARY" else 0.5,
                    reliability_pct=rel,
                    min_order_qty=moq,
                    approx_unit_freight_cny=approx_u_fr,
                )
            )
    elif not bundle.supplier_catalog.empty and factory_indices:
        # 从 supplier_catalog + transport_lanes 构建供应商 -> 工厂路线
        sup_rows_by_sku: dict[int, list[Any]] = {}
        for _, row in bundle.supplier_catalog.iterrows():
            oi = site_to_idx.get(str(row["supplier_id"]))
            ki = sku_to_idx.get(str(row["raw_sku_id"]))
            if oi is not None and ki is not None:
                sup_rows_by_sku.setdefault(ki, []).append((oi, row))
        for di in factory_indices:
            for ki, entries in sup_rows_by_sku.items():
                for oi, row in entries:
                    if (oi, di) not in pair_to_lane_idx and len(factory_indices) > 1 and bundle.transport_lanes is not None and not bundle.transport_lanes.empty:
                        continue
                    lidx, lspec = _get_or_synthetic_lane(oi, di)
                    role = str(row.get("supply_role", "PRIMARY")).upper()
                    pr = 1 if role == "PRIMARY" else 2
                    ucost = max(0.0, _safe_float(row.get("unit_cost_cny"), sku_val[ki]))
                    lth = max(1.0, _safe_float(row.get("lead_time_hours"), lspec.transit_hours if lspec else 12.0))
                    rel = min(1.0, max(0.0, _safe_float(row.get("reliability_pct"), 1.0)))
                    dkm = lspec.distance_km if lspec else _approx_km(*site_coords[oi], *site_coords[di])
                    approx_u_fr = compute_lane_freight(lspec, 200.0, sku_wt[ki]) / 200.0
                    sourcing_lists[di * n_skus + ki].append(
                        SourcingOption(
                            origin_idx=oi,
                            lane_idx=lidx,
                            priority_rank=pr,
                            unit_cost_cny=ucost,
                            transit_hours=lth,
                            distance_km=dkm,
                            split_ratio=1.0 if role == "PRIMARY" else 0.5,
                            reliability_pct=rel,
                            min_order_qty=0.0,
                            approx_unit_freight_cny=approx_u_fr,
                        )
                    )

    # Sort each sourcing list by priority_rank
    sourcing_table = tuple(
        tuple(sorted(lst, key=lambda o: (o.priority_rank, o.distance_km, o.origin_idx)))
        for lst in sourcing_lists
    )

    # 6. Production lines & manufacturing edges
    lines_list: list[LineSpec] = []
    factory_lines_map: dict[int, list[int]] = {fi: [] for fi in factory_indices}
    mfg_rate_override: dict[tuple[int, int], float] = {}
    mfg_cost_override: dict[tuple[int, int], float] = {}
    factory_allowed_sets: dict[int, set[int]] = {fi: set() for fi in factory_indices}
    line_allowed_sets: dict[str, set[int]] = {}

    if not bundle.manufacturing_edges.empty:
        for _, row in bundle.manufacturing_edges.iterrows():
            fi = site_to_idx.get(str(row["factory_id"]))
            ki = sku_to_idx.get(str(row["sku_id"]))
            lid = str(row["line_id"])
            if fi is None or ki is None:
                continue
            factory_allowed_sets.setdefault(fi, set()).add(ki)
            line_allowed_sets.setdefault(lid, set()).add(ki)
            rate_val = _safe_float(row.get("rate_units_per_hour"), 0.0)
            cost_val = _safe_float(row.get("processing_cost_cny_per_unit"), -1.0)
            if rate_val > 0.0:
                mfg_rate_override[(fi, ki)] = rate_val
            if cost_val >= 0.0:
                mfg_cost_override[(fi, ki)] = cost_val

    if not bundle.production_lines.empty:
        for _, row in bundle.production_lines.iterrows():
            fi = site_to_idx.get(str(row["factory_id"]))
            if fi is None:
                continue
            lid = str(row["line_id"])
            fams = {f.strip() for f in str(row.get("supported_families", "")).split(";") if f.strip()}
            l_allowed = line_allowed_sets.get(lid)
            mask = []
            for ki in range(n_skus):
                if not sku_is_finished[ki]:
                    mask.append(False)
                elif l_allowed is not None:
                    mask.append(ki in l_allowed)
                elif fams:
                    mask.append(sku_families[ki] in fams)
                else:
                    mask.append(True)
            lidx = len(lines_list)
            lines_list.append(
                LineSpec(
                    line_idx=lidx,
                    line_id=lid,
                    factory_idx=fi,
                    daily_shift_hours=max(1.0, min(24.0, _safe_float(row.get("daily_shift_hours"), 16.0))),
                    rate_units_per_hour=max(1.0, _safe_float(row.get("rate_units_per_hour"), 100.0)),
                    processing_cost_cny_per_unit=max(
                        0.0, _safe_float(row.get("processing_cost_cny_per_unit"), 15.0)
                    ),
                    supported_skus=tuple(mask),
                )
            )
            factory_lines_map.setdefault(fi, []).append(lidx)

    mfg_allowed_skus: dict[int, tuple[bool, ...]] = {}
    for fi in factory_indices:
        if not bundle.manufacturing_edges.empty and factory_allowed_sets.get(fi):
            aset = factory_allowed_sets[fi]
            mfg_allowed_skus[fi] = tuple(ki in aset for ki in range(n_skus))
        else:
            f_lidxs = factory_lines_map.get(fi, [])
            mfg_allowed_skus[fi] = tuple(
                any(lines_list[li].supported_skus[ki] for li in f_lidxs) for ki in range(n_skus)
            )

    factory_lines = tuple(tuple(factory_lines_map.get(si, [])) for si in range(n_sites))

    # 7. Changeover matrix (n_skus * n_skus)
    co_hours = [0.0] * (n_skus * n_skus)
    co_cost = [0.0] * (n_skus * n_skus)
    if not bundle.changeover_matrix.empty:
        for _, row in bundle.changeover_matrix.iterrows():
            fk = sku_to_idx.get(str(row["from_sku_id"]))
            tk = sku_to_idx.get(str(row["to_sku_id"]))
            if fk is None or tk is None:
                continue
            cidx = fk * n_skus + tk
            co_hours[cidx] = max(0.0, _safe_float(row.get("changeover_minutes"), 0.0) / 60.0)
            co_cost[cidx] = max(0.0, _safe_float(row.get("changeover_cost_cny"), 0.0))

    # 8. Facility expenses split into fixed vs per-unit-day buckets aligned with ALX
    fac_fixed_facility_daily = [0.0] * n_sites
    fac_fixed_other_daily = [0.0] * n_sites
    fac_unit_carrying_daily = [0.0] * n_sites
    fac_unit_facility_daily = [0.0] * n_sites
    fac_has_explicit_carrying = [False] * n_sites
    if not bundle.facility_expenses.empty:
        for _, row in bundle.facility_expenses.iterrows():
            si = site_to_idx.get(str(row["facility_id"]))
            if si is None:
                continue
            etype = str(row.get("expense_type", "")).strip()
            val = max(0.0, _safe_float(row.get("value_cny"), 0.0))
            tu = str(row.get("time_unit", "day")).lower().strip()
            if tu == "day":
                daily = val
            elif tu == "week":
                daily = val / 7.0
            elif tu == "month":
                daily = val / 30.0
            elif tu == "year":
                daily = val / 365.0
            else:
                daily = val

            raw_punit = row.get("product_unit")
            has_punit = raw_punit is not None and not (isinstance(raw_punit, float) and math.isnan(raw_punit)) and str(raw_punit).strip() != ""
            if has_punit:
                if etype == "carryingCost":
                    fac_unit_carrying_daily[si] += daily
                    fac_has_explicit_carrying[si] = True
                elif etype in {"facilityCost", "FACILITY", "FIXED"}:
                    fac_unit_facility_daily[si] += daily
                elif etype == "otherCost":
                    fac_fixed_other_daily[si] += daily
            else:
                if etype == "otherCost":
                    fac_fixed_other_daily[si] += daily
                elif etype in {"facilityCost", "FACILITY", "FIXED"}:
                    fac_fixed_facility_daily[si] += daily
                elif etype == "carryingCost":
                    fac_unit_carrying_daily[si] += daily
                    fac_has_explicit_carrying[si] = True

    # 9. Demand orders & unit selling price
    price_by_sku: dict[int, float] = {}
    if not bundle.monthly_demand_plan.empty:
        for kid, grp in bundle.monthly_demand_plan.groupby("sku_id"):
            ki = sku_to_idx.get(str(kid))
            if ki is not None and "unit_selling_price_cny" in grp.columns:
                p_mean = float(grp["unit_selling_price_cny"].mean())
                if p_mean > 0:
                    price_by_sku[ki] = p_mean

    dc_avg_penalty: dict[int, float] = {}
    for ki in range(n_skus):
        pens = [penalty[si * n_skus + ki] for si in dc_indices if has_pol[si * n_skus + ki]]
        dc_avg_penalty[ki] = max(pens) if pens else 60.0

    raw_orders: list[tuple[float, float, int, int, float, float, str]] = []
    if not bundle.demand_orders.empty:
        dem_df = bundle.demand_orders
        base_ts = pd.Timestamp(start_naive)
        created_s = pd.to_datetime(dem_df["order_created_at"], errors="coerce")
        if getattr(created_s.dt, "tz", None) is not None:
            created_s = created_s.dt.tz_localize(None)
        due_s = pd.to_datetime(dem_df["customer_due_at"], errors="coerce")
        if getattr(due_s.dt, "tz", None) is not None:
            due_s = due_s.dt.tz_localize(None)

        ch_list = ((created_s - base_ts).dt.total_seconds() / 3600.0).fillna(0.0).tolist()
        dh_list = ((due_s - base_ts).dt.total_seconds() / 3600.0).fillna(24.0).tolist()
        cust_list = dem_df["customer_id"].astype(str).tolist()
        sku_list = dem_df["sku_id"].astype(str).tolist()
        qty_list = pd.to_numeric(dem_df["order_qty"], errors="coerce").fillna(0.0).tolist()
        tid_list = (
            dem_df["trace_id"].astype(str).tolist()
            if "trace_id" in dem_df.columns
            else [f"ORD-{i}" for i in range(len(dem_df))]
        )
        default_prices = [
            price_by_sku.get(
                ki,
                round(sku_val[ki] * 1.25, 4) if sku_val[ki] > 0 else max(dc_avg_penalty.get(ki, 50.0) * 2.2, 60.0),
            )
            for ki in range(n_skus)
        ]

        for cid_s, kid_s, qty_v, ch_v, dh_v, tid_s in zip(
            cust_list, sku_list, qty_list, ch_list, dh_list, tid_list, strict=True
        ):
            ci = site_to_idx.get(cid_s)
            ki = sku_to_idx.get(kid_s)
            if ci is None or ki is None or qty_v <= 0.0:
                continue
            ch = max(0.0, float(ch_v))
            dh = max(ch + 1.0, float(dh_v))
            raw_orders.append((ch, dh, ci, ki, float(qty_v), default_prices[ki], tid_s))

    raw_orders.sort(key=lambda x: (x[0], x[6]))

    # Estimate avg daily demand at customer & propagate to primary DC / factory for DOS policy
    avg_daily = [0.0] * total_pairs
    days_span = max(1.0, float(horizon_days))
    for _, _, ci, ki, qty, _, _ in raw_orders:
        avg_daily[ci * n_skus + ki] += qty / days_span
        opts = sourcing_table[ci * n_skus + ki]
        if opts:
            dci = opts[0].origin_idx
            avg_daily[dci * n_skus + ki] += qty / days_span
            f_opts = sourcing_table[dci * n_skus + ki]
            if f_opts:
                fi = f_opts[0].origin_idx
                avg_daily[fi * n_skus + ki] += qty / days_span

    # ② BOM 消耗折算（P3.2 Slice C3-2b，用户拍板「② 为主」）：
    # 工厂生产成品时按 BOM 消耗原料 / 半成品，原料组合因此具备真实需求依据，
    # DOS 不再因「缺少需求依据」而无法补货。口径：
    # - 只在 FACTORY 站点折算（DC / 客户不发生生产消耗）；
    # - 多级 BOM 递归展开（半成品自身的 BOM 一并折算），按路径做环保护并限制深度；
    # - 只从「订单传播得到的原始需求」出发展开，避免把上一步折算出的组件需求再次当作独立需求重复展开；
    # - 不跨站点传递组件需求（跨厂半成品供给不在本期范围）。
    if bom_by_sku and factory_indices:
        propagated = list(avg_daily)

        def _explode_bom(
            site_i: int, sku_i: int, daily_qty: float, depth: int, seen: frozenset[int]
        ) -> None:
            if depth > _BOM_EXPLODE_MAX_DEPTH or daily_qty <= 0.0:
                return
            for comp_i, comp_qty in bom_by_sku[sku_i]:
                if comp_i in seen:
                    continue  # 环保护：同一条展开路径上不重复展开
                add = daily_qty * comp_qty
                if add <= 0.0:
                    continue
                avg_daily[site_i * n_skus + comp_i] += add
                _explode_bom(site_i, comp_i, add, depth + 1, seen | {comp_i})

        for fi in factory_indices:
            base = fi * n_skus
            for ki in range(n_skus):
                qty = propagated[base + ki]
                if qty > 0.0:
                    _explode_bom(fi, ki, qty, 1, frozenset({ki}))

    # 10. Events compilation (resolving Date / Random + triggered Delay pairs)
    events_list: list[CompiledEvent] = []
    if not bundle.events.empty:
        ev_rows = bundle.events.to_dict("records")
        start_time_by_name: dict[str, float] = {}
        end_time_by_trigger_name: dict[str, float] = {}
        delay_hours_by_trigger_name: dict[str, float] = {}
        for r in ev_rows:
            nm = str(r.get("name", ""))
            otype = str(r.get("occurrence_type", "Date"))
            if otype == "Date" and r.get("occurrence_at") is not None:
                start_time_by_name[nm] = max(0.0, _parse_iso_hours(r.get("occurrence_at"), start_naive))
        for r in ev_rows:
            otype = str(r.get("occurrence_type", "Date"))
            trig = str(r.get("trigger") or "").strip()
            new_st = str(r.get("new_state") or "").lower()
            if otype == "Delay" and trig and "open" in new_st:
                ddays = max(0.0, _safe_float(r.get("delay_days"), 1.0))
                delay_hours_by_trigger_name[trig] = ddays * 24.0
                if trig in start_time_by_name:
                    end_time_by_trigger_name[trig] = start_time_by_name[trig] + ddays * 24.0

        for r in ev_rows:
            otype = str(r.get("occurrence_type", "Date"))
            new_st = str(r.get("new_state") or "")
            # Recovery event already folded into parent event's end_h / duration_hours
            if otype == "Delay" and "open" in new_st.lower():
                continue
            nm = str(r.get("name", ""))
            etype = str(r.get("event_type", "FacilityStateChange"))
            tkind = str(r.get("target_kind", "Object"))
            tobj = str(r.get("target_object", ""))
            dur_h = 0.0
            if otype == "Random":
                sh = (
                    max(0.0, _parse_iso_hours(r.get("occurrence_at"), start_naive))
                    if r.get("occurrence_at") is not None
                    else 0.0
                )
                has_end = r.get("end_at") is not None and not (
                    isinstance(r.get("end_at"), float) and math.isnan(r.get("end_at"))
                )
                eh = max(sh, _parse_iso_hours(r.get("end_at"), start_naive)) if has_end else horizon_hours
                dur_h = delay_hours_by_trigger_name.get(nm, 0.0)
            else:
                if otype == "Date" and r.get("occurrence_at") is not None:
                    sh = max(0.0, _parse_iso_hours(r.get("occurrence_at"), start_naive))
                elif nm in start_time_by_name:
                    sh = start_time_by_name[nm]
                else:
                    sh = max(0.0, _safe_float(r.get("delay_days"), 0.0) * 24.0)

                eh = horizon_hours + 24.0
                if r.get("end_at") is not None and not (isinstance(r.get("end_at"), float) and math.isnan(r.get("end_at"))):
                    eh = max(sh, _parse_iso_hours(r.get("end_at"), start_naive))
                elif nm in end_time_by_trigger_name:
                    eh = end_time_by_trigger_name[nm]

            si = site_to_idx.get(tobj, -1)
            li = -1
            if si < 0:
                for lspec in lanes_list:
                    if lspec.lane_id == tobj:
                        li = lspec.lane_idx
                        break

            events_list.append(
                CompiledEvent(
                    event_id=str(r.get("event_id", f"EVT_{len(events_list)}")),
                    name=nm,
                    event_type=etype,
                    target_kind=tkind,
                    target_site_idx=si,
                    target_lane_idx=li,
                    start_h=sh,
                    end_h=eh,
                    coefficient=_safe_float(r.get("coefficient"), 1.0),
                    probability=min(1.0, max(0.0, _safe_float(r.get("probability"), 1.0))),
                    new_state=new_st,
                    occurrence_type=otype,
                    duration_hours=dur_h,
                )
            )

    return CompiledDesNetwork(
        scenario_id=bundle.scenario_id,
        horizon_weeks=horizon_weeks,
        horizon_days=horizon_days,
        horizon_hours=horizon_hours,
        horizon_start_iso=start_naive.isoformat(),
        n_sites=n_sites,
        n_skus=n_skus,
        site_ids=tuple(site_ids_list),
        site_types=tuple(site_types_list),
        site_to_idx=site_to_idx,
        factory_indices=factory_indices,
        dc_indices=dc_indices,
        supplier_indices=supplier_indices,
        sku_ids=tuple(sku_ids_list),
        sku_to_idx=sku_to_idx,
        sku_unit_weight_kg=tuple(sku_wt),
        sku_unit_volume_m3=tuple(sku_vol),
        sku_units_per_pallet=tuple(sku_upp),
        sku_unit_value=tuple(sku_val),
        sku_is_finished=sku_is_finished,
        init_on_hand=tuple(init_oh),
        safety_stock_s=tuple(ss_s),
        target_max_S=tuple(tmax_S),
        annual_holding_rate=tuple(hold_rate),
        stockout_penalty=tuple(penalty),
        has_policy=tuple(has_pol),
        avg_daily_demand=tuple(avg_daily),
        bom_by_sku=bom_by_sku,
        lanes=tuple(lanes_list),
        pair_to_lane_idx=pair_to_lane_idx,
        sourcing_table=sourcing_table,
        lines=tuple(lines_list),
        factory_lines=factory_lines,
        mfg_rate_override=mfg_rate_override,
        mfg_cost_override=mfg_cost_override,
        mfg_allowed_skus=mfg_allowed_skus,
        changeover_hours=tuple(co_hours),
        changeover_cost=tuple(co_cost),
        fac_fixed_facility_daily=tuple(fac_fixed_facility_daily),
        fac_fixed_other_daily=tuple(fac_fixed_other_daily),
        fac_unit_carrying_daily=tuple(fac_unit_carrying_daily),
        fac_unit_facility_daily=tuple(fac_unit_facility_daily),
        fac_has_explicit_carrying=tuple(fac_has_explicit_carrying),
        order_trace_ids=tuple(o[6] for o in raw_orders),
        order_created_h=tuple(o[0] for o in raw_orders),
        order_due_h=tuple(o[1] for o in raw_orders),
        order_cust_idx=tuple(o[2] for o in raw_orders),
        order_sku_idx=tuple(o[3] for o in raw_orders),
        order_qty=tuple(o[4] for o in raw_orders),
        order_unit_price=tuple(o[5] for o in raw_orders),
        events=tuple(events_list),
    )
