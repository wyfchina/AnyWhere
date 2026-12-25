"""阶段 S1 18 个月月度 S&OP 产-仓-运增量契约定义与向后兼容构建器（零案例硬编码）。"""

from __future__ import annotations

import calendar
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field, model_validator

# 运营级时点快照契约已迁入 engine/no/contracts.py（NO-L1 拍板）；此处保留同名再导出，
# 旧求解链与 API 的导入路径不变。
from engine.adapters._calendar import resolve_tz, to_aware_dt
from engine.no.contracts import InTransitShipmentRecord as InTransitShipmentRecord
from engine.no.contracts import InventorySnapshotRecord as InventorySnapshotRecord
from engine.no.contracts import OperationalSnapshot as OperationalSnapshot
from engine.no.contracts import RollingDemandOrderRecord as RollingDemandOrderRecord
from engine.no.contracts import WipOrderRecord as WipOrderRecord
from engine.scenario_loader import CaseBundle
from engine.sop.solver_backend import SolverPreference

TimeGranularity = Literal["monthly_18", "hybrid_12w_15m"]
SopStrategyPreset = Literal[
    "baseline_rigid",
    "prebuild_overflow",
    "flex_capacity",
    "mip_optimal",
]

DEFAULT_SEASONAL_12M: tuple[float, ...] = (
    0.84,
    0.82,
    0.90,
    0.96,
    1.02,
    1.08,
    1.18,
    1.28,
    1.24,
    1.12,
    0.88,
    0.68,
)


class WarehouseCapacityRecord(BaseModel):
    """仓库静态托盘库容、月度吞吐上限与外租溢流仓契约。"""

    site_id: str = Field(min_length=1)
    effective_from_period: str = "M01"
    max_storage_pallets: float = Field(ge=0.0)
    intra_month_peak_factor: float = Field(default=1.15, ge=1.0, le=3.0)
    max_monthly_inbound_pallets: float = Field(ge=0.0)
    max_monthly_outbound_pallets: float = Field(ge=0.0)
    inbound_handling_cost_cny_per_pallet: float = Field(default=12.0, ge=0.0)
    outbound_handling_cost_cny_per_pallet: float = Field(default=15.0, ge=0.0)
    overflow_rental_max_pallets: float = Field(default=0.0, ge=0.0)
    overflow_rental_cost_cny_per_pallet_month: float = Field(default=45.0, ge=0.0)


class ProductionShiftTierRecord(BaseModel):
    """产线班次阶梯、代表周标定有效产能系数、加班与委外契约（可按期间登记）。

    ``period_id`` 留空或为 ``DEFAULT`` 时表示产线默认行；某期间没有专属行时回退到默认行。
    """

    line_id: str = Field(min_length=1)
    period_id: str = Field(default="DEFAULT", min_length=1)
    season_code: Literal["PEAK", "NORMAL", "LOW", "NEW_PRODUCT"] | None = None
    base_shifts: int = Field(default=2, ge=1, le=3)
    max_shifts: int = Field(default=3, ge=1, le=3)
    hours_per_shift_month: float = Field(default=192.0, gt=0.0)
    calibrated_effective_cap_ratio: float = Field(default=0.94, gt=0.0, le=1.0)
    calibration_source: Literal["MEASURED", "BLENDED", "DEFAULT"] | None = None
    representative_weeks: int | None = Field(default=None, ge=0)
    extra_shift_fixed_cost_cny_per_month: float = Field(default=28000.0, ge=0.0)
    max_overtime_hours_per_month: float = Field(default=60.0, ge=0.0)
    overtime_cost_cny_per_hour: float = Field(default=180.0, ge=0.0)
    subcontract_allowed: bool = True
    subcontract_max_units_per_month: float = Field(default=0.0, ge=0.0)
    subcontract_premium_cny_per_unit: float = Field(default=30.0, ge=0.0)

    @model_validator(mode="after")
    def _check_shift_bounds(self) -> ProductionShiftTierRecord:
        if self.max_shifts < self.base_shifts:
            raise ValueError(f"产线 {self.line_id} max_shifts 不得小于 base_shifts")
        return self


class TransportCapacityPoolRecord(BaseModel):
    """干线与区域城配月度运力池（长协固定运力 vs 旺季现货外协）。"""

    pool_id: str = Field(min_length=1)
    scope: Literal["INTERPLANT_TRUNK", "LASTMILE_REGION"]
    origin_site_id: str = Field(min_length=1)
    dest_site_or_region: str = Field(min_length=1)
    contract_capacity_pallets_per_month: float = Field(ge=0.0)
    contract_cost_cny_per_pallet: float = Field(ge=0.0)
    spot_overflow_max_pallets_per_month: float = Field(default=0.0, ge=0.0)
    spot_overflow_cost_cny_per_pallet: float = Field(default=0.0, ge=0.0)
    avg_pallet_utilization: float = Field(default=0.85, gt=0.0, le=1.0)


class MonthlyDemandRecord(BaseModel):
    """18 个月多版本滚动需求预测明细。"""

    demand_version: str = Field(default="CONSENSUS", min_length=1)
    period_id: str = Field(min_length=1)
    customer_or_region_id: str = Field(min_length=1)
    dc_id: str | None = None
    sku_id: str = Field(min_length=1)
    forecast_qty: float = Field(ge=0.0)
    locked_qty: float = Field(default=0.0, ge=0.0)
    unit_selling_price_cny: float = Field(default=100.0, ge=0.0)

    @model_validator(mode="after")
    def _check_locked(self) -> MonthlyDemandRecord:
        if self.locked_qty > self.forecast_qty + 1e-6:
            raise ValueError(
                f"{self.period_id}/{self.customer_or_region_id}/{self.sku_id} "
                f"locked_qty({self.locked_qty}) 不得大于 forecast_qty({self.forecast_qty})"
            )
        return self


class FirmWorkOrderLock(BaseModel):
    """已下达/已锁定的生产工单约束（冻结或强制优先履约）。"""

    line_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    period_id: str = Field(min_length=1)
    firm_qty: float = Field(ge=0.0)
    hard_lock: bool = True


class PreviousPlanBaseline(BaseModel):
    """上期已批准/冻结的 S&OP 计划基线（用于下期滚动冻结与防抖动计算）。"""

    plan_id: str = Field(default="prev_approved", min_length=1)
    production_qty: dict[str, float] = Field(default_factory=dict)
    trunk_shipment_qty: dict[str, float] = Field(default_factory=dict)


class SopRunConfig(BaseModel):
    """单次 S&OP 18 个月优化运行参数配置。"""

    horizon_months: int = Field(default=18, ge=1, le=36)
    granularity: TimeGranularity = "monthly_18"
    demand_version: str = "CONSENSUS"
    strategy: SopStrategyPreset = "mip_optimal"
    allow_relax_integer_shifts: bool = False
    solver_preference: SolverPreference = "AUTO"
    mip_gap: float = Field(default=0.005, ge=0.0, le=0.5)
    time_limit_seconds: float = Field(default=120.0, gt=0.0, le=3600.0)
    solver_threads: int = Field(default=0, ge=0, le=128)
    strict_hard_constraints: bool = False
    require_full_demand_fulfillment: bool = False
    shortage_penalty_multiplier: float = Field(default=2.2, gt=0.0)
    frozen_months: int = Field(default=0, ge=0, le=12)
    slushy_months: int = Field(default=0, ge=0, le=12)
    churn_penalty_cny_per_unit: float = Field(default=0.0, ge=0.0)
    firm_work_orders: list[FirmWorkOrderLock] = Field(default_factory=list)
    previous_plan_baseline: PreviousPlanBaseline | None = None


@dataclass
class SopPeriodBucket:
    """S&OP 规划时间桶（支持月桶与前 3 月周桶统一归并至 M01..M18）。"""

    period_id: str
    month_id: str
    month_index: int
    start_at: datetime
    end_at: datetime
    days: int
    capacity_scale: float
    demand_scale: float
    is_weekly: bool = False


@dataclass
class SopDataPackage:
    """校验完毕并可直接喂给模式 B（OR-Tools）与模式 A（ALX NO/GFA）的 S&OP 数据包。"""

    bundle: CaseBundle
    horizon_months: int
    demand_version: str
    periods_monthly: list[SopPeriodBucket]
    warehouse_capacities: pd.DataFrame
    production_shift_tiers: pd.DataFrame
    transport_capacity_pools: pd.DataFrame
    monthly_demand_plan: pd.DataFrame
    available_demand_versions: list[str]
    derived_tables: list[str]


def _approx_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return math.hypot((lat1 - lat2) * 111.0, (lon1 - lon2) * 95.0) * 1.2


def build_month_buckets(horizon_start: datetime, horizon_months: int = 18) -> list[SopPeriodBucket]:
    """从起始日期生成连续 ``horizon_months`` 个自然月时间桶（``M01..M18``）。"""
    base_year = horizon_start.year
    base_month = horizon_start.month
    buckets: list[SopPeriodBucket] = []
    for idx in range(horizon_months):
        total_m = (base_month - 1) + idx
        yr = base_year + total_m // 12
        mo = (total_m % 12) + 1
        last_day = calendar.monthrange(yr, mo)[1]
        s_dt = datetime(yr, mo, 1, 0, 0, 0, tzinfo=horizon_start.tzinfo)
        e_dt = datetime(yr, mo, last_day, 23, 59, 59, tzinfo=horizon_start.tzinfo)
        mid = f"M{idx + 1:02d}"
        buckets.append(
            SopPeriodBucket(
                period_id=mid,
                month_id=mid,
                month_index=idx,
                start_at=s_dt,
                end_at=e_dt,
                days=last_day,
                capacity_scale=1.0,
                demand_scale=1.0,
                is_weekly=False,
            )
        )
    return buckets


def _derive_monthly_demand_from_bundle(
    bundle: CaseBundle,
    months: list[SopPeriodBucket],
    seasonal_profile: list[float] | None,
) -> pd.DataFrame:
    """将案例周/日级需求订单按运行速率平滑延展为 18 个月滚动需求基准（``CONSENSUS`` + 情景版本）。"""
    sites_df = bundle.sites
    dc_ids = [
        str(x)
        for x in sites_df.loc[sites_df["site_type"].isin(["DC", "CROSS_DOCK"]), "site_id"].tolist()
    ]
    coords = {
        str(r["site_id"]): (float(r["latitude"]), float(r["longitude"]))
        for _, r in sites_df.iterrows()
    }
    cust_dc: dict[str, str] = {}
    if not bundle.sourcing_rules.empty:
        for _, sr in bundle.sourcing_rules.iterrows():
            dest = str(sr.get("destination_id") or sr.get("dest_site_id") or "")
            raw_srcs = str(sr.get("source_ids") or sr.get("source_site_id") or "")
            srcs = [x.strip() for x in raw_srcs.split(";") if x.strip()]
            first_dc = next((s for s in srcs if s in dc_ids), "")
            if dest in coords and first_dc and dest not in cust_dc:
                cust_dc[dest] = first_dc
    for cid in sites_df.loc[sites_df["site_type"] == "CUSTOMER", "site_id"].astype(str).tolist():
        if cid not in cust_dc and dc_ids:
            clat, clon = coords[cid]
            cust_dc[cid] = min(dc_ids, key=lambda d: _approx_km(clat, clon, *coords[d]))

    sku_val = {str(r["sku_id"]): float(r["unit_value"]) for _, r in bundle.products.iterrows()}
    dem_df = bundle.demand_orders
    if dem_df.empty:
        return pd.DataFrame(
            columns=[
                "demand_version",
                "period_id",
                "customer_or_region_id",
                "dc_id",
                "sku_id",
                "forecast_qty",
                "locked_qty",
                "unit_selling_price_cny",
            ]
        )

    case_weeks = max(1.0, float(bundle.manifest.horizon_weeks))
    # 将案例窗口内的总订单折算为单月基线需求，再叠加季节性曲线
    agg = (
        dem_df.groupby(["customer_id", "sku_id"], as_index=False)["order_qty"]
        .sum()
    )
    prof = seasonal_profile or list(DEFAULT_SEASONAL_12M)
    rows: list[dict[str, object]] = []
    for m_idx, mb in enumerate(months):
        seas = float(prof[m_idx % len(prof)])
        p_mult = float(bundle.period_demand_multipliers.get(mb.period_id, 1.0))
        factor = seas * p_mult
        for _, ar in agg.iterrows():
            cid = str(ar["customer_id"])
            sku = str(ar["sku_id"])
            base_month_qty = float(ar["order_qty"]) / case_weeks * (30.4 / 7.0)
            q = round(max(1.0, base_month_qty * factor), 2)
            locked = round(q * (0.85 if m_idx == 0 else (0.5 if m_idx == 1 else 0.0)), 2)
            price = round(max(10.0, sku_val.get(sku, 100.0) * 1.45), 2)
            rows.append(
                {
                    "demand_version": "CONSENSUS",
                    "period_id": mb.period_id,
                    "customer_or_region_id": cid,
                    "dc_id": cust_dc.get(cid, dc_ids[0] if dc_ids else ""),
                    "sku_id": sku,
                    "forecast_qty": q,
                    "locked_qty": locked,
                    "unit_selling_price_cny": price,
                }
            )
    return pd.DataFrame(rows)


def _derive_warehouse_capacities(
    bundle: CaseBundle,
    demand_df: pd.DataFrame,
) -> pd.DataFrame:
    sites_df = bundle.sites
    upp = {
        str(r["sku_id"]): max(1.0, float(r.get("units_per_pallet", 20.0) or 20.0))
        for _, r in bundle.products.iterrows()
    }
    avg_upp = sum(upp.values()) / max(1, len(upp))

    dc_peak_pallets: dict[str, float] = {}
    if not demand_df.empty:
        con = demand_df[demand_df["demand_version"] == demand_df["demand_version"].iloc[0]].copy()
        con["_pallets"] = con.apply(
            lambda r: float(r["forecast_qty"]) / upp.get(str(r["sku_id"]), avg_upp),
            axis=1,
        )
        grp = con.groupby(["dc_id", "period_id"], as_index=False)["_pallets"].sum()
        for did, g in grp.groupby("dc_id"):
            dc_peak_pallets[str(did)] = float(g["_pallets"].mean())

    pol_pallets: dict[str, float] = {}
    for _, ir in bundle.inventory_policies.iterrows():
        fid = str(ir["facility_id"])
        sku = str(ir["sku_id"])
        pal = float(ir.get("target_max_S", 0.0) or 0.0) / upp.get(sku, avg_upp)
        pol_pallets[fid] = pol_pallets.get(fid, 0.0) + pal

    rows: list[dict[str, object]] = []
    for _, sr in sites_df.iterrows():
        stype = str(sr["site_type"])
        if stype not in ("FACTORY", "DC", "CROSS_DOCK"):
            continue
        sid = str(sr["site_id"])
        base_pol = pol_pallets.get(sid, 0.0)
        flow_pal = dc_peak_pallets.get(sid, 0.0)
        # 设为温和偏紧的默认库容，既保证基线正常周转，又能在旺季/Pre-build 体现仓储瓶颈与外租权衡
        if stype == "FACTORY":
            max_cap = round(max(base_pol * 1.15, 240.0), 1)
            throughput = round(max(max_cap * 2.2, 500.0), 1)
        else:
            max_cap = round(max(base_pol * 1.05, flow_pal * 0.65, 180.0), 1)
            throughput = round(max(flow_pal * 1.15, max_cap * 1.6, 360.0), 1)

        rows.append(
            {
                "site_id": sid,
                "effective_from_period": "M01",
                "max_storage_pallets": max_cap,
                "intra_month_peak_factor": 1.15,
                "max_monthly_inbound_pallets": throughput,
                "max_monthly_outbound_pallets": throughput,
                "inbound_handling_cost_cny_per_pallet": 12.0,
                "outbound_handling_cost_cny_per_pallet": 15.0,
                "overflow_rental_max_pallets": round(max_cap * 0.75, 1),
                "overflow_rental_cost_cny_per_pallet_month": 45.0,
            }
        )
    return pd.DataFrame(rows)


def _derive_production_shift_tiers(bundle: CaseBundle) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for _, lr in bundle.production_lines.iterrows():
        lid = str(lr["line_id"])
        daily_h = float(lr.get("daily_shift_hours", 16.0) or 16.0)
        base_shifts = 2 if daily_h >= 14.0 else 1
        max_shifts = 3
        h_per_shift_m = round((daily_h / base_shifts) * 24.0, 2)
        rate = max(1.0, float(lr.get("rate_units_per_hour", 50.0) or 50.0))
        pcost = float(lr.get("processing_cost_cny_per_unit", 15.0) or 15.0)
        rows.append(
            {
                "line_id": lid,
                "period_id": "DEFAULT",
                "season_code": None,
                "base_shifts": base_shifts,
                "max_shifts": max_shifts,
                "hours_per_shift_month": h_per_shift_m,
                "calibrated_effective_cap_ratio": 0.94,
                "calibration_source": "DEFAULT",
                "representative_weeks": 0,
                "extra_shift_fixed_cost_cny_per_month": 28000.0,
                "max_overtime_hours_per_month": round(h_per_shift_m * 0.35, 1),
                "overtime_cost_cny_per_hour": 180.0,
                "subcontract_allowed": True,
                "subcontract_max_units_per_month": round(rate * h_per_shift_m * 0.5, 1),
                "subcontract_premium_cny_per_unit": round(pcost * 0.55 + 8.0, 2),
            }
        )
    return pd.DataFrame(rows)


def _derive_transport_capacity_pools(
    bundle: CaseBundle,
    demand_df: pd.DataFrame,
) -> pd.DataFrame:
    sites_df = bundle.sites
    site_type = {str(r["site_id"]): str(r["site_type"]) for _, r in sites_df.iterrows()}
    upp = {
        str(r["sku_id"]): max(1.0, float(r.get("units_per_pallet", 20.0) or 20.0))
        for _, r in bundle.products.iterrows()
    }
    avg_upp = sum(upp.values()) / max(1, len(upp))
    avg_w = float(bundle.products["unit_weight_kg"].mean()) if not bundle.products.empty else 10.0

    dc_avg_pal: dict[str, float] = {}
    if not demand_df.empty:
        con = demand_df[demand_df["demand_version"] == demand_df["demand_version"].iloc[0]].copy()
        con["_pal"] = con.apply(
            lambda r: float(r["forecast_qty"]) / upp.get(str(r["sku_id"]), avg_upp),
            axis=1,
        )
        grp = con.groupby(["dc_id", "period_id"], as_index=False)["_pal"].sum()
        for did, g in grp.groupby("dc_id"):
            dc_avg_pal[str(did)] = float(g["_pal"].mean())

    best_lane: dict[tuple[str, str], dict[str, float]] = {}
    for _, lr in bundle.transport_lanes.iterrows():
        o = str(lr["origin_site_id"])
        d = str(lr["dest_site_id"])
        dist = float(lr.get("distance_km", 100.0) or 100.0)
        cap_pal = max(1.0, float(lr.get("capacity_pallets", 20.0) or 20.0))
        per_pal_cost = (
            float(lr.get("fixed_trip_cost_cny", 800.0) or 800.0) / cap_pal
            + float(lr.get("rate_per_km_cny", 5.0) or 5.0) * dist / cap_pal
            + float(lr.get("rate_per_kg_cny", 0.1) or 0.1) * avg_w * avg_upp
        )
        per_pal_cost = round(max(15.0, per_pal_cost), 2)
        if (o, d) not in best_lane or per_pal_cost < best_lane[(o, d)]["cost_pal"]:
            best_lane[(o, d)] = {"cost_pal": per_pal_cost, "cap_pal": cap_pal}

    rows: list[dict[str, object]] = []
    fac_ids = [sid for sid, st in site_type.items() if st == "FACTORY"]
    sup_ids = [sid for sid, st in site_type.items() if st == "SUPPLIER"]
    dc_ids = [sid for sid, st in site_type.items() if st in ("DC", "CROSS_DOCK")]
    dc_set = set(dc_ids)
    sup_set = set(sup_ids)

    direct_sup_pairs: list[tuple[str, str]] = []
    if not bundle.distribution_edges.empty:
        seen_sup_pairs: set[tuple[str, str]] = set()
        for _, dr in bundle.distribution_edges.iterrows():
            orig = str(dr["origin_site_id"])
            dest = str(dr["dest_site_id"])
            if orig in sup_set and dest in dc_set and (orig, dest) not in seen_sup_pairs:
                seen_sup_pairs.add((orig, dest))
                direct_sup_pairs.append((orig, dest))
    elif not fac_ids:
        seen_sup_pairs = set()
        for _, lr in bundle.transport_lanes.iterrows():
            orig = str(lr["origin_site_id"])
            dest = str(lr["dest_site_id"])
            if orig in sup_set and dest in dc_set and (orig, dest) not in seen_sup_pairs:
                seen_sup_pairs.add((orig, dest))
                direct_sup_pairs.append((orig, dest))
        if not direct_sup_pairs:
            for sid in sup_ids:
                for did in dc_ids:
                    direct_sup_pairs.append((sid, did))

    # 每个 DC 的上游干线起运节点计数（兼容工厂与直供供应商分摊配额）
    dc_upstream_counts: dict[str, int] = {did: len(fac_ids) for did in dc_ids}
    for _, did in direct_sup_pairs:
        dc_upstream_counts[did] = dc_upstream_counts.get(did, 0) + 1

    trunk_pairs: list[tuple[str, str]] = [(fid, did) for fid in fac_ids for did in dc_ids]
    trunk_pairs.extend(direct_sup_pairs)

    for orig, did in trunk_pairs:
        info = best_lane.get((orig, did), {"cost_pal": 180.0, "cap_pal": 20.0})
        n_up = max(1, dc_upstream_counts.get(did, 1))
        est_pal = max(120.0, dc_avg_pal.get(did, 150.0) / n_up * 1.15)
        rows.append(
            {
                "pool_id": f"POOL_TRUNK_{orig}_{did}",
                "scope": "INTERPLANT_TRUNK",
                "origin_site_id": orig,
                "dest_site_or_region": did,
                "contract_capacity_pallets_per_month": round(est_pal, 1),
                "contract_cost_cny_per_pallet": info["cost_pal"],
                "spot_overflow_max_pallets_per_month": round(est_pal * 0.8, 1),
                "spot_overflow_cost_cny_per_pallet": round(info["cost_pal"] * 1.45, 2),
                "avg_pallet_utilization": 0.88,
            }
        )

    for did in dc_ids:
        lm_costs = [
            v["cost_pal"]
            for (o, d), v in best_lane.items()
            if o == did and site_type.get(d) == "CUSTOMER"
        ]
        avg_lm_cost = round(sum(lm_costs) / max(1, len(lm_costs)), 2) if lm_costs else 120.0
        est_pal = max(150.0, dc_avg_pal.get(did, 180.0) * 1.05)
        rows.append(
            {
                "pool_id": f"POOL_LM_{did}",
                "scope": "LASTMILE_REGION",
                "origin_site_id": did,
                "dest_site_or_region": "*",
                "contract_capacity_pallets_per_month": round(est_pal, 1),
                "contract_cost_cny_per_pallet": avg_lm_cost,
                "spot_overflow_max_pallets_per_month": round(est_pal * 0.75, 1),
                "spot_overflow_cost_cny_per_pallet": round(avg_lm_cost * 1.5, 2),
                "avg_pallet_utilization": 0.82,
            }
        )
    return pd.DataFrame(rows)


def _select_or_derive_demand_version(
    dem_df: pd.DataFrame,
    requested_version: str,
) -> tuple[pd.DataFrame, list[str]]:
    versions = sorted({str(x) for x in dem_df["demand_version"].dropna().tolist()}) if not dem_df.empty else []
    if requested_version in versions:
        sub = dem_df[dem_df["demand_version"].astype(str) == requested_version].copy()
        return sub, sorted(set(versions) | {"CONSENSUS", "UPSIDE_15", "DOWNSIDE_10"})

    base_ver = "CONSENSUS" if "CONSENSUS" in versions else (versions[0] if versions else "CONSENSUS")
    base_df = dem_df[dem_df["demand_version"].astype(str) == base_ver].copy()
    scale = 1.0
    if requested_version == "UPSIDE_15":
        scale = 1.15
    elif requested_version == "DOWNSIDE_10":
        scale = 0.90
    if not base_df.empty and abs(scale - 1.0) > 1e-9:
        base_df["demand_version"] = requested_version
        base_df["forecast_qty"] = (base_df["forecast_qty"].astype(float) * scale).round(2)
        base_df["locked_qty"] = base_df[["locked_qty", "forecast_qty"]].min(axis=1).round(2)
    return base_df, sorted(set(versions) | {"CONSENSUS", "UPSIDE_15", "DOWNSIDE_10"})


def build_sop_data_package(
    bundle: CaseBundle,
    horizon_months: int = 18,
    demand_version: str = "CONSENSUS",
    seasonal_profile: list[float] | None = None,
) -> SopDataPackage:
    """加载并校验 S&OP 四表契约；若未显式提供 CSV，则零硬编码自动推导默认 18 个月契约包。"""
    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    months = build_month_buckets(horizon_start, horizon_months=horizon_months)
    derived_tables: list[str] = []

    if bundle.monthly_demand_plan is not None and not bundle.monthly_demand_plan.empty:
        raw_dem = bundle.monthly_demand_plan.copy()
        validated_dem = [MonthlyDemandRecord.model_validate(r).model_dump() for r in raw_dem.to_dict("records")]
        all_dem_df = pd.DataFrame(validated_dem)
    else:
        all_dem_df = _derive_monthly_demand_from_bundle(bundle, months, seasonal_profile)
        derived_tables.append("monthly_demand_plan")

    selected_dem_df, available_versions = _select_or_derive_demand_version(all_dem_df, demand_version)

    if bundle.warehouse_capacities is not None and not bundle.warehouse_capacities.empty:
        val_wh = [
            WarehouseCapacityRecord.model_validate(r).model_dump()
            for r in bundle.warehouse_capacities.to_dict("records")
        ]
        wh_df = pd.DataFrame(val_wh)
    else:
        wh_df = _derive_warehouse_capacities(bundle, all_dem_df)
        derived_tables.append("warehouse_capacities")

    if bundle.production_shift_tiers is not None and not bundle.production_shift_tiers.empty:
        val_sh = [
            ProductionShiftTierRecord.model_validate(r).model_dump()
            for r in bundle.production_shift_tiers.to_dict("records")
        ]
        sh_df = pd.DataFrame(val_sh)
    else:
        sh_df = _derive_production_shift_tiers(bundle)
        derived_tables.append("production_shift_tiers")

    if bundle.transport_capacity_pools is not None and not bundle.transport_capacity_pools.empty:
        val_tr = [
            TransportCapacityPoolRecord.model_validate(r).model_dump()
            for r in bundle.transport_capacity_pools.to_dict("records")
        ]
        tr_df = pd.DataFrame(val_tr)
    else:
        tr_df = _derive_transport_capacity_pools(bundle, all_dem_df)
        derived_tables.append("transport_capacity_pools")

    return SopDataPackage(
        bundle=bundle,
        horizon_months=horizon_months,
        demand_version=demand_version,
        periods_monthly=months,
        warehouse_capacities=wh_df,
        production_shift_tiers=sh_df,
        transport_capacity_pools=tr_df,
        monthly_demand_plan=selected_dem_df,
        available_demand_versions=available_versions,
        derived_tables=derived_tables,
    )


def shift_tier_default_rows(shift_df: pd.DataFrame) -> dict[str, dict[str, object]]:
    """按产线取班次阶梯默认行（``period_id`` 为空或 ``DEFAULT``），缺失时退回该产线首行。

    供只按产线取值的消费方使用，避免在存在期间专属行时误取到某个期间的系数。
    """
    out: dict[str, dict[str, object]] = {}
    first: dict[str, dict[str, object]] = {}
    for _, r in shift_df.iterrows():
        rec = dict(r)
        lid = str(rec.get("line_id", ""))
        first.setdefault(lid, rec)
        pid = str(rec.get("period_id", "") or "").strip()
        if pid in ("", "DEFAULT"):
            out.setdefault(lid, rec)
    for lid, rec in first.items():
        out.setdefault(lid, rec)
    return out


def shift_tier_row_for_period(
    shift_df: pd.DataFrame,
    line_id: str,
    period_id: str | None,
) -> dict[str, object]:
    """按 (产线, 期间) 取班次阶梯行；该期间没有专属行时回退到产线默认行。"""
    if period_id:
        for _, r in shift_df.iterrows():
            rec = dict(r)
            if (
                str(rec.get("line_id", "")) == line_id
                and str(rec.get("period_id", "") or "").strip() == str(period_id)
            ):
                return rec
    return shift_tier_default_rows(shift_df).get(line_id, {})


# 运营级时点快照契约（InventorySnapshotRecord / InTransitShipmentRecord / WipOrderRecord /
# RollingDemandOrderRecord / OperationalSnapshot）已迁入 engine/no/contracts.py，
# 本模块在文件顶部保留同名再导出，旧导入路径不变。


# ---------------------------------------------------------------------------
# 策略预设与结果包（2.5c 拍板⑧：自 engine/sop/planner.py 迁入本共享模块）
# ---------------------------------------------------------------------------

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
