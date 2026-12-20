"""声明式案例包与非侵入场景补丁加载器（Base + Scenario Overlay）。

将案例主数据（cases/<case_id>/）与通用引擎逻辑完全解耦，支持通过轻量 YAML 补丁
派生多组对照实验而无需复制底层 CSV。
"""

from __future__ import annotations

import math
import warnings
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import yaml
from pydantic import BaseModel, Field

from engine import schema_registry as _registry
from engine.contracts import validate_graph_edges

# ---------------------------------------------------------------------------
# 情景参数对象的字段约束一律派生自规范字段模型（engine/schema_registry），
# 本模块的 Pydantic 模型只承担 YAML/JSON 交换映射，不再另立业务规则。
# ---------------------------------------------------------------------------
_T_OVL = "scenario_overlay"
_T_ISR = "scenario_overlay.inventory_scale_rule"
_T_EVT = "scenario_overlay.event_spec"
_T_FES = "scenario_overlay.facility_expense_spec"


def _pf(table: str, field_name: str) -> dict[str, Any]:
    """由规范字段模型派生 Pydantic 字段约束参数（映射派生，不新增规则）。"""
    return _registry.pydantic_field_kwargs(table, field_name)


#: 枚举类型别名（值来源：规范字段模型）
EventTypeLiteral = Literal[_registry.enum_values(_T_EVT, "event_type")]
OccurrenceTypeLiteral = Literal[_registry.enum_values(_T_EVT, "occurrence_type")]
ExpenseTypeLiteral = Literal[_registry.enum_values(_T_FES, "expense_type")]
ExpenseModeLiteral = Literal[_registry.enum_values(_T_OVL, "facility_expenses_mode")]


class CaseManifest(BaseModel):
    """案例元数据清单（``case.yaml``）。"""

    case_id: str = Field(min_length=1)
    description: str = ""
    scenario_version: str = "3.4.3"
    scenario_type: Literal["SIM", "NO", "GFA"] = "SIM"
    horizon_start: datetime
    horizon_weeks: int = Field(ge=1)
    timezone: str = "Asia/Shanghai"
    currency: str = "CNY"
    alx_export_currency: str = "USD"
    cny_per_usd: float = Field(default=7.2, gt=0.0)
    default_country: str = "China"
    alx_template_path: str = "data/alx_export_template/sim/带产线切换的太阳能板生产.xlsx"
    alx_no_template_path: str = "data/alx_export_template/no/主规划.xlsx"
    alx_gfa_template_path: str = "data/alx_export_template/gfa/冷链（多梯队）.xlsx"
    lmo_window_days: int = Field(default=7, ge=1)
    strict_graph_mode: bool = True


class InventoryScaleRule(BaseModel):
    """按节点/物料维度缩放库存策略的补丁规则（约束派生自规范字段模型）。"""

    site_type: str | None = Field(**_pf(_T_ISR, "site_type"))
    facility_id: str | None = Field(**_pf(_T_ISR, "facility_id"))
    sku_family: str | None = Field(**_pf(_T_ISR, "sku_family"))
    sku_id: str | None = Field(**_pf(_T_ISR, "sku_id"))
    safety_stock_multiplier: float = Field(**_pf(_T_ISR, "safety_stock_multiplier"))
    target_max_multiplier: float = Field(**_pf(_T_ISR, "target_max_multiplier"))
    initial_on_hand_multiplier: float = Field(**_pf(_T_ISR, "initial_on_hand_multiplier"))


class FacilityExpenseSpec(BaseModel):
    """站点费用定义（映射 anyLogistix ``Facility Expenses``）。"""

    facility_id: str = Field(**_pf(_T_FES, "facility_id"))
    expense_type: ExpenseTypeLiteral  # type: ignore[valid-type]
    value_cny: float = Field(**_pf(_T_FES, "value_cny"))
    time_unit: str = Field(**_pf(_T_FES, "time_unit"))
    product_unit: str | None = Field(**_pf(_T_FES, "product_unit"))
    time_period: str = Field(**_pf(_T_FES, "time_period"))


class EventSpec(BaseModel):
    """动态风险/扰动事件定义（映射 anyLogistix 13 列 ``Events``）。"""

    event_id: str = Field(**_pf(_T_EVT, "event_id"))
    name: str = Field(**_pf(_T_EVT, "name"))
    event_type: EventTypeLiteral  # type: ignore[valid-type]
    target_kind: str = Field(**_pf(_T_EVT, "target_kind"))
    target_object: str = Field(**_pf(_T_EVT, "target_object"))
    new_state: str | None = Field(**_pf(_T_EVT, "new_state"))
    coefficient: float | None = Field(**_pf(_T_EVT, "coefficient"))
    occurrence_type: OccurrenceTypeLiteral = Field(**_pf(_T_EVT, "occurrence_type"))  # type: ignore[valid-type]
    occurrence_at: datetime | None = Field(**_pf(_T_EVT, "occurrence_at"))
    end_at: datetime | None = Field(**_pf(_T_EVT, "end_at"))
    delay_days: float | None = Field(**_pf(_T_EVT, "delay_days"))
    trigger: str | None = Field(**_pf(_T_EVT, "trigger"))
    probability: float = Field(**_pf(_T_EVT, "probability"))


class ScenarioOverlay(BaseModel):
    """轻量场景补丁（``scenarios/<scenario_name>.yaml``）。"""

    scenario_id: str = Field(**_pf(_T_OVL, "scenario_id"))
    description: str = Field(**_pf(_T_OVL, "description"))
    period_demand_multipliers: dict[str, float] = Field(**_pf(_T_OVL, "period_demand_multipliers"))
    inventory_multipliers: list[InventoryScaleRule] = Field(**_pf(_T_OVL, "inventory_multipliers"))
    changeover_time_multiplier: float = Field(**_pf(_T_OVL, "changeover_time_multiplier"))
    facility_expenses_mode: ExpenseModeLiteral = Field(**_pf(_T_OVL, "facility_expenses_mode"))  # type: ignore[valid-type]
    facility_expenses: list[FacilityExpenseSpec] = Field(**_pf(_T_OVL, "facility_expenses"))
    events: list[EventSpec] = Field(**_pf(_T_OVL, "events"))
    path_co2_per_unit: dict[str, float] = Field(**_pf(_T_OVL, "path_co2_per_unit"))


@dataclass
class CaseBundle:
    """加载并合并场景补丁后的完整案例数据包（纯案例无关结构）。"""

    case_dir: Path
    manifest: CaseManifest
    scenario_id: str
    scenario_description: str
    sites: pd.DataFrame
    products: pd.DataFrame
    bom: pd.DataFrame
    supplier_catalog: pd.DataFrame
    production_lines: pd.DataFrame
    changeover_matrix: pd.DataFrame
    transport_lanes: pd.DataFrame
    inventory_policies: pd.DataFrame
    sourcing_rules: pd.DataFrame
    demand_orders: pd.DataFrame
    facility_expenses: pd.DataFrame
    events: pd.DataFrame
    supply_edges: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(
            columns=[
                "edge_id",
                "supplier_id",
                "factory_id",
                "raw_sku_id",
                "role",
                "priority_rank",
                "unit_cost_cny",
                "lead_time_hours",
                "reliability_pct",
                "max_monthly_capacity_qty",
                "min_share_pct",
                "max_share_pct",
                "min_order_qty",
            ]
        )
    )
    manufacturing_edges: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(
            columns=[
                "edge_id",
                "factory_id",
                "line_id",
                "sku_id",
                "bom_id",
                "role",
                "priority_rank",
                "rate_units_per_hour",
                "processing_cost_cny_per_unit",
                "yield_rate",
            ]
        )
    )
    distribution_edges: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(
            columns=[
                "edge_id",
                "origin_site_id",
                "dest_site_id",
                "sku_id",
                "role",
                "priority_rank",
                "sourcing_policy",
                "split_ratio",
                "min_share_pct",
                "max_share_pct",
                "lane_id",
            ]
        )
    )
    period_demand_multipliers: dict[str, float] = field(default_factory=dict)
    path_co2_per_unit: dict[str, float] = field(default_factory=dict)
    fleets: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(
            columns=["facility_id", "vehicle_type", "quantity", "fixed_cost_cny", "cost_time_unit"]
        )
    )
    warehouse_capacities: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(
            columns=[
                "site_id",
                "effective_from_period",
                "max_storage_pallets",
                "intra_month_peak_factor",
                "max_monthly_inbound_pallets",
                "max_monthly_outbound_pallets",
                "inbound_handling_cost_cny_per_pallet",
                "outbound_handling_cost_cny_per_pallet",
                "overflow_rental_max_pallets",
                "overflow_rental_cost_cny_per_pallet_month",
            ]
        )
    )
    production_shift_tiers: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(
            columns=[
                "line_id",
                "base_shifts",
                "max_shifts",
                "hours_per_shift_month",
                "calibrated_effective_cap_ratio",
                "extra_shift_fixed_cost_cny_per_month",
                "max_overtime_hours_per_month",
                "overtime_cost_cny_per_hour",
                "subcontract_allowed",
                "subcontract_max_units_per_month",
                "subcontract_premium_cny_per_unit",
            ]
        )
    )
    transport_capacity_pools: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(
            columns=[
                "pool_id",
                "scope",
                "origin_site_id",
                "dest_site_or_region",
                "contract_capacity_pallets_per_month",
                "contract_cost_cny_per_pallet",
                "spot_overflow_max_pallets_per_month",
                "spot_overflow_cost_cny_per_pallet",
                "avg_pallet_utilization",
            ]
        )
    )
    monthly_demand_plan: pd.DataFrame = field(
        default_factory=lambda: pd.DataFrame(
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
    )


def _read_optional_csv(path: Path, default_cols: list[str]) -> pd.DataFrame:
    if not path.is_file():
        return pd.DataFrame(columns=default_cols)
    return pd.read_csv(path, keep_default_na=True)


def _approx_distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat = (lat1 - lat2) * 111.0
    dlon = (lon1 - lon2) * 95.0
    return math.hypot(dlat, dlon)


def _derive_default_sourcing(
    sites_df: pd.DataFrame,
    products_df: pd.DataFrame,
    bom_df: pd.DataFrame,
    supplier_catalog_df: pd.DataFrame,
) -> pd.DataFrame:
    """当案例未显式提供 ``sourcing_rules.csv`` 时，按拓扑与距离最近原则自动推导默认寻源。"""
    rows: list[dict[str, str]] = []
    factories = sites_df[sites_df["site_type"] == "FACTORY"]
    dcs = sites_df[sites_df["site_type"] == "DC"]
    customers = sites_df[sites_df["site_type"] == "CUSTOMER"]

    finished_skus = products_df[products_df["product_family"] != "RAW_MAT"]["sku_id"].astype(str).tolist()
    if not finished_skus:
        finished_skus = products_df["sku_id"].astype(str).tolist()

    if not supplier_catalog_df.empty and not factories.empty:
        rm_groups = supplier_catalog_df.groupby("raw_sku_id")["supplier_id"].apply(list).to_dict()
        for _, fac in factories.iterrows():
            fid = str(fac["site_id"])
            for rm_id, sup_ids in sorted(rm_groups.items()):
                stype = "SourcingTypeMultipleClosest" if len(sup_ids) > 1 else "SourcingTypeSingleClosest"
                rows.append(
                    {
                        "destination_id": fid,
                        "sku_id": str(rm_id),
                        "sourcing_type": stype,
                        "source_ids": ";".join(str(s) for s in sup_ids),
                    }
                )

    fac_ids = [str(x) for x in factories["site_id"].tolist()]
    if fac_ids and not dcs.empty:
        for _, dc in dcs.iterrows():
            dc_id = str(dc["site_id"])
            for sku in finished_skus:
                rows.append(
                    {
                        "destination_id": dc_id,
                        "sku_id": sku,
                        "sourcing_type": "SourcingTypeSingleClosest",
                        "source_ids": ";".join(fac_ids),
                    }
                )

    upstream_pool = dcs if not dcs.empty else factories
    if not upstream_pool.empty and not customers.empty:
        for _, cust in customers.iterrows():
            cid = str(cust["site_id"])
            clat, clon = float(cust["latitude"]), float(cust["longitude"])
            nearest_id = min(
                (str(u["site_id"]) for _, u in upstream_pool.iterrows()),
                key=lambda uid: _approx_distance_km(
                    clat,
                    clon,
                    float(upstream_pool.loc[upstream_pool["site_id"] == uid, "latitude"].iloc[0]),
                    float(upstream_pool.loc[upstream_pool["site_id"] == uid, "longitude"].iloc[0]),
                ),
            )
            rows.append(
                {
                    "destination_id": cid,
                    "sku_id": "(All products)",
                    "sourcing_type": "SourcingTypeSingleClosest",
                    "source_ids": nearest_id,
                }
            )

    return pd.DataFrame(rows, columns=["destination_id", "sku_id", "sourcing_type", "source_ids"])


SUPPLY_EDGE_COLS = [
    "edge_id",
    "supplier_id",
    "factory_id",
    "raw_sku_id",
    "role",
    "priority_rank",
    "unit_cost_cny",
    "lead_time_hours",
    "reliability_pct",
    "max_monthly_capacity_qty",
    "min_share_pct",
    "max_share_pct",
    "min_order_qty",
]
MANUFACTURING_EDGE_COLS = [
    "edge_id",
    "factory_id",
    "line_id",
    "sku_id",
    "bom_id",
    "role",
    "priority_rank",
    "rate_units_per_hour",
    "processing_cost_cny_per_unit",
    "yield_rate",
]
DISTRIBUTION_EDGE_COLS = [
    "edge_id",
    "origin_site_id",
    "dest_site_id",
    "sku_id",
    "role",
    "priority_rank",
    "sourcing_policy",
    "split_ratio",
    "min_share_pct",
    "max_share_pct",
    "lane_id",
]


def _derive_legacy_views_from_graph_edges(
    supply_edges_df: pd.DataFrame,
    distribution_edges_df: pd.DataFrame,
    production_lines_df: pd.DataFrame,
    manufacturing_edges_df: pd.DataFrame,
    products_df: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """从 3 张正式图边表派生兼容视图（供未迁移模块与旧测试兼容只读）。"""
    # 1. supplier_catalog 兼容视图（按 supplier_id + raw_sku_id 去重）
    if not supply_edges_df.empty:
        sup_rows: list[dict[str, object]] = []
        grouped = supply_edges_df.sort_values("priority_rank").groupby(["supplier_id", "raw_sku_id"], sort=False)
        for (sid, rm), grp in grouped:
            first = grp.iloc[0]
            role_raw = str(first.get("role", "PRIMARY"))
            compat_role = "PRIMARY" if role_raw == "SOLE" else role_raw
            sup_rows.append(
                {
                    "supplier_id": str(sid),
                    "raw_sku_id": str(rm),
                    "supply_role": compat_role,
                    "lead_time_hours": float(first.get("lead_time_hours", 24.0)),
                    "unit_cost_cny": float(first.get("unit_cost_cny", 10.0)),
                    "reliability_pct": float(first.get("reliability_pct", 98.0)),
                }
            )
        sup_cat_df = pd.DataFrame(
            sup_rows,
            columns=["supplier_id", "raw_sku_id", "supply_role", "lead_time_hours", "unit_cost_cny", "reliability_pct"],
        )
    else:
        sup_cat_df = pd.DataFrame(
            columns=["supplier_id", "raw_sku_id", "supply_role", "lead_time_hours", "unit_cost_cny", "reliability_pct"]
        )

    # 2. sourcing_rules 兼容视图（合并 supply_edges 与 distribution_edges）
    src_rows: list[dict[str, str]] = []
    if not supply_edges_df.empty:
        for (fid, rm), grp in supply_edges_df.sort_values("priority_rank").groupby(["factory_id", "raw_sku_id"], sort=False):
            sups = [str(x) for x in grp["supplier_id"].tolist()]
            roles = set(grp["role"].astype(str).tolist())
            stype = "SourcingTypeSingleClosest" if ("SOLE" in roles or len(sups) == 1) else "SourcingTypeMultipleClosest"
            src_rows.append(
                {
                    "destination_id": str(fid),
                    "sku_id": str(rm),
                    "sourcing_type": stype,
                    "source_ids": ";".join(dict.fromkeys(sups)),
                }
            )
    if not distribution_edges_df.empty:
        for (did, sku), grp in distribution_edges_df.sort_values("priority_rank").groupby(["dest_site_id", "sku_id"], sort=False):
            origs = [str(x) for x in grp["origin_site_id"].tolist()]
            pols = set(grp["sourcing_policy"].astype(str).tolist()) if "sourcing_policy" in grp.columns else set()
            if "SINGLE" in pols or len(origs) == 1:
                stype = "SourcingTypeSingleClosest"
            elif "SPLIT_RATIO" in pols:
                stype = "SourcingTypeSplitByRatio"
            else:
                stype = "SourcingTypeMultipleClosest"
            src_rows.append(
                {
                    "destination_id": str(did),
                    "sku_id": "(All products)" if str(sku) == "*" else str(sku),
                    "sourcing_type": stype,
                    "source_ids": ";".join(dict.fromkeys(origs)),
                }
            )
    sourcing_df = pd.DataFrame(src_rows, columns=["destination_id", "sku_id", "sourcing_type", "source_ids"])

    # 3. production_lines 兼容视图（若纯资产表缺少 derived 列则从 manufacturing_edges 补齐）
    lines_out = production_lines_df.copy()
    if not lines_out.empty and not manufacturing_edges_df.empty:
        sku_fam_map = (
            dict(zip(products_df["sku_id"].astype(str), products_df["product_family"].astype(str)))
            if not products_df.empty
            else {}
        )
        m_by_line = manufacturing_edges_df.sort_values("priority_rank").groupby("line_id")
        if "supported_families" not in lines_out.columns:
            lines_out["supported_families"] = ""
        else:
            lines_out["supported_families"] = lines_out["supported_families"].fillna("").astype(str)
        if "rate_units_per_hour" not in lines_out.columns:
            lines_out["rate_units_per_hour"] = 100.0
        if "processing_cost_cny_per_unit" not in lines_out.columns:
            lines_out["processing_cost_cny_per_unit"] = 15.0
        for idx, lr in lines_out.iterrows():
            lid = str(lr["line_id"])
            if lid in m_by_line.groups:
                grp = m_by_line.get_group(lid)
                if not str(lr.get("supported_families") or "").strip() or pd.isna(lr.get("supported_families")):
                    fams = sorted({sku_fam_map.get(str(s), "") for s in grp["sku_id"].tolist() if sku_fam_map.get(str(s), "")})
                    lines_out.at[idx, "supported_families"] = ";".join(fams)
                if pd.isna(lr.get("rate_units_per_hour")) or float(lr.get("rate_units_per_hour") or 0.0) <= 0:
                    lines_out.at[idx, "rate_units_per_hour"] = round(float(grp["rate_units_per_hour"].mean()), 2)
                if pd.isna(lr.get("processing_cost_cny_per_unit")):
                    lines_out.at[idx, "processing_cost_cny_per_unit"] = round(float(grp["processing_cost_cny_per_unit"].mean()), 2)

    return sup_cat_df, sourcing_df, lines_out


def convert_legacy_to_graph_edges(
    sites_df: pd.DataFrame,
    products_df: pd.DataFrame,
    bom_df: pd.DataFrame,
    supplier_catalog_df: pd.DataFrame,
    production_lines_df: pd.DataFrame,
    sourcing_rules_df: pd.DataFrame,
    transport_lanes_df: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """严格将旧格式表转换为 3 张稀疏许可图边表（Deny by Default：零不兼容兜底）。"""
    sku_fam = (
        dict(zip(products_df["sku_id"].astype(str), products_df["product_family"].astype(str)))
        if not products_df.empty
        else {}
    )
    bom_by_fg: dict[str, str] = {}
    fg_rms: dict[str, set[str]] = {}
    if not bom_df.empty:
        for _, br in bom_df.iterrows():
            fg = str(br["finished_sku_id"])
            rm = str(br["component_sku_id"])
            bom_by_fg.setdefault(fg, str(br.get("bom_id") or f"{fg}_BOM"))
            fg_rms.setdefault(fg, set()).add(rm)
    fg_skus = sorted(
        {
            str(r["sku_id"])
            for _, r in products_df.iterrows()
            if str(r.get("product_family", "")) != "RAW_MAT"
        }
    )
    if not fg_skus and not bom_df.empty:
        fg_skus = sorted(bom_by_fg.keys())

    # 1. manufacturing_edges：严格按 supported_skus（若存在）或 supported_families 匹配，绝不兜底！
    mfg_rows: list[dict[str, object]] = []
    sku_to_factories: dict[str, set[str]] = {}
    fac_to_skus: dict[str, set[str]] = {}
    if not production_lines_df.empty:
        for _, lr in production_lines_df.iterrows():
            lid = str(lr["line_id"])
            fid = str(lr["factory_id"])
            rate = max(1.0, float(lr.get("rate_units_per_hour", 100.0) or 100.0))
            pcost = float(lr.get("processing_cost_cny_per_unit", 15.0) or 15.0)
            sku_whitelist = {
                x.strip()
                for x in str(lr.get("supported_skus", "") if pd.notna(lr.get("supported_skus")) else "").split(";")
                if x.strip()
            }
            fam_set = {
                x.strip()
                for x in str(lr.get("supported_families", "") if pd.notna(lr.get("supported_families")) else "").split(";")
                if x.strip()
            }
            for fg in fg_skus:
                if sku_whitelist:
                    matched = fg in sku_whitelist
                elif fam_set:
                    matched = sku_fam.get(fg, "") in fam_set
                else:
                    matched = False
                if not matched:
                    continue
                sku_to_factories.setdefault(fg, set()).add(fid)
                fac_to_skus.setdefault(fid, set()).add(fg)
                mfg_rows.append(
                    {
                        "edge_id": f"ME_{lid}_{fg}",
                        "factory_id": fid,
                        "line_id": lid,
                        "sku_id": fg,
                        "bom_id": bom_by_fg.get(fg),
                        "role": "PRIMARY",
                        "priority_rank": 1,
                        "rate_units_per_hour": rate,
                        "processing_cost_cny_per_unit": pcost,
                        "yield_rate": 1.0,
                    }
                )
    for row in mfg_rows:
        if len(sku_to_factories.get(str(row["sku_id"]), set())) == 1:
            row["role"] = "EXCLUSIVE"
    manufacturing_edges_df = pd.DataFrame(mfg_rows, columns=MANUFACTURING_EDGE_COLS)

    # 2. supply_edges：只对工厂有制造资质的产品所需 BOM 原料建边；若有 sourcing_rules 则按其过滤
    fac_ids = (
        [str(x) for x in sites_df.loc[sites_df["site_type"] == "FACTORY", "site_id"].tolist()]
        if not sites_df.empty
        else sorted(fac_to_skus.keys())
    )
    src_rm_filter: dict[tuple[str, str], list[str]] = {}
    if sourcing_rules_df is not None and not sourcing_rules_df.empty:
        for _, sr in sourcing_rules_df.iterrows():
            dest = str(sr["destination_id"])
            sku = str(sr["sku_id"])
            srcs = [x.strip() for x in str(sr["source_ids"]).split(";") if x.strip()]
            if dest in fac_ids and srcs:
                src_rm_filter[(dest, sku)] = srcs

    sup_rows: list[dict[str, object]] = []
    if supplier_catalog_df is not None and not supplier_catalog_df.empty:
        for fid in fac_ids:
            needed_rms: set[str] = set()
            for fg in fac_to_skus.get(fid, set()):
                needed_rms |= fg_rms.get(fg, set())
            if not needed_rms and not fg_rms:
                needed_rms = {str(x) for x in supplier_catalog_df["raw_sku_id"].tolist()}
            for rm in sorted(needed_rms):
                rm_cats = supplier_catalog_df[supplier_catalog_df["raw_sku_id"].astype(str) == rm]
                allowed_sups = src_rm_filter.get((fid, rm))
                if allowed_sups is not None:
                    rm_cats = rm_cats[rm_cats["supplier_id"].astype(str).isin(allowed_sups)]
                cnt = len(rm_cats)
                for rank_i, (_, sr) in enumerate(rm_cats.iterrows(), start=1):
                    sid = str(sr["supplier_id"])
                    raw_role = str(sr.get("supply_role", "PRIMARY")).upper()
                    role = "SOLE" if cnt == 1 else ("BACKUP" if raw_role == "BACKUP" else "PRIMARY")
                    sup_rows.append(
                        {
                            "edge_id": f"SE_{sid}_{fid}_{rm}",
                            "supplier_id": sid,
                            "factory_id": fid,
                            "raw_sku_id": rm,
                            "role": role,
                            "priority_rank": 1 if role != "BACKUP" else max(2, rank_i),
                            "unit_cost_cny": float(sr["unit_cost_cny"]),
                            "lead_time_hours": float(sr["lead_time_hours"]),
                            "reliability_pct": float(sr["reliability_pct"]),
                            "max_monthly_capacity_qty": None,
                            "min_share_pct": None,
                            "max_share_pct": None,
                            "min_order_qty": None,
                        }
                    )
    supply_edges_df = pd.DataFrame(sup_rows, columns=SUPPLY_EDGE_COLS)

    # 3. distribution_edges：优先按 sourcing_rules，否则按已有 transport_lanes 稀疏派生
    site_type_map = (
        dict(zip(sites_df["site_id"].astype(str), sites_df["site_type"].astype(str)))
        if not sites_df.empty
        else {}
    )
    lane_id_map: dict[tuple[str, str], str] = {}
    if transport_lanes_df is not None and not transport_lanes_df.empty:
        for _, lr in transport_lanes_df.iterrows():
            lane_id_map.setdefault((str(lr["origin_site_id"]), str(lr["dest_site_id"])), str(lr["lane_id"]))

    dist_rows: list[dict[str, object]] = []
    seen_dist: set[tuple[str, str, str]] = set()
    if sourcing_rules_df is not None and not sourcing_rules_df.empty:
        for _, sr in sourcing_rules_df.iterrows():
            dest = str(sr["destination_id"])
            dest_t = site_type_map.get(dest, "")
            if dest_t not in ("DC", "CROSS_DOCK", "CUSTOMER"):
                continue
            raw_sku = str(sr["sku_id"])
            sku_key = "*" if raw_sku == "(All products)" else raw_sku
            stype = str(sr.get("sourcing_type", "SourcingTypeMultipleClosest"))
            pol = "SINGLE" if "Single" in stype else ("SPLIT_RATIO" if "Split" in stype else "PRIORITY")
            srcs = [x.strip() for x in str(sr["source_ids"]).split(";") if x.strip()]
            for r_idx, orig in enumerate(srcs, start=1):
                if orig not in site_type_map:
                    continue
                if dest_t in ("DC", "CROSS_DOCK") and site_type_map.get(orig) == "FACTORY" and sku_key != "*":
                    if sku_key not in fac_to_skus.get(orig, set()):
                        continue
                key = (orig, dest, sku_key)
                if key in seen_dist:
                    continue
                seen_dist.add(key)
                role = "EXCLUSIVE" if len(srcs) == 1 else ("PRIMARY" if r_idx == 1 else "BACKUP")
                dist_rows.append(
                    {
                        "edge_id": f"DE_{len(dist_rows) + 1}",
                        "origin_site_id": orig,
                        "dest_site_id": dest,
                        "sku_id": sku_key,
                        "role": role,
                        "priority_rank": r_idx,
                        "sourcing_policy": pol,
                        "split_ratio": None,
                        "min_share_pct": None,
                        "max_share_pct": None,
                        "lane_id": lane_id_map.get((orig, dest)),
                    }
                )
    elif transport_lanes_df is not None and not transport_lanes_df.empty:
        for _, lr in transport_lanes_df.iterrows():
            orig = str(lr["origin_site_id"])
            dest = str(lr["dest_site_id"])
            ot = site_type_map.get(orig, "")
            dt = site_type_map.get(dest, "")
            if ot == "FACTORY" and dt in ("DC", "CROSS_DOCK"):
                for sku in sorted(fac_to_skus.get(orig, set())):
                    key = (orig, dest, sku)
                    if key not in seen_dist:
                        seen_dist.add(key)
                        dist_rows.append(
                            {
                                "edge_id": f"DE_{len(dist_rows) + 1}",
                                "origin_site_id": orig,
                                "dest_site_id": dest,
                                "sku_id": sku,
                                "role": "PRIMARY",
                                "priority_rank": 1,
                                "sourcing_policy": "PRIORITY",
                                "split_ratio": None,
                                "min_share_pct": None,
                                "max_share_pct": None,
                                "lane_id": str(lr["lane_id"]),
                            }
                        )
            elif ot in ("DC", "CROSS_DOCK") and dt == "CUSTOMER":
                key = (orig, dest, "*")
                if key not in seen_dist:
                    seen_dist.add(key)
                    dist_rows.append(
                        {
                            "edge_id": f"DE_{len(dist_rows) + 1}",
                            "origin_site_id": orig,
                            "dest_site_id": dest,
                            "sku_id": "*",
                            "role": "EXCLUSIVE",
                            "priority_rank": 1,
                            "sourcing_policy": "SINGLE",
                            "split_ratio": None,
                            "min_share_pct": None,
                            "max_share_pct": None,
                            "lane_id": str(lr["lane_id"]),
                        }
                    )

    distribution_edges_df = pd.DataFrame(dist_rows, columns=DISTRIBUTION_EDGE_COLS)
    return supply_edges_df, manufacturing_edges_df, distribution_edges_df


def _derive_default_fleets(
    sites_df: pd.DataFrame,
    transport_lanes_df: pd.DataFrame,
) -> pd.DataFrame:
    """当案例未显式提供 ``fleets.csv`` 时，为服务末端客户的站点派生默认车队配置。"""
    cols = ["facility_id", "vehicle_type", "quantity", "fixed_cost_cny", "cost_time_unit"]
    if sites_df.empty or transport_lanes_df.empty:
        return pd.DataFrame(columns=cols)

    site_type_map = dict(zip(sites_df["site_id"].astype(str), sites_df["site_type"].astype(str)))
    cust_lanes = transport_lanes_df[
        transport_lanes_df["dest_site_id"].astype(str).map(site_type_map) == "CUSTOMER"
    ]
    if cust_lanes.empty:
        return pd.DataFrame(columns=cols)

    pairs = (
        cust_lanes[["origin_site_id", "vehicle_type"]]
        .drop_duplicates()
        .sort_values(["origin_site_id", "vehicle_type"])
    )
    rows = [
        {
            "facility_id": str(r["origin_site_id"]),
            "vehicle_type": str(r["vehicle_type"]),
            "quantity": 4,
            "fixed_cost_cny": 360.0,
            "cost_time_unit": "day",
        }
        for _, r in pairs.iterrows()
    ]
    return pd.DataFrame(rows, columns=cols)


def _apply_inventory_multipliers(
    inv_df: pd.DataFrame,
    sites_df: pd.DataFrame,
    products_df: pd.DataFrame,
    rules: list[InventoryScaleRule],
) -> pd.DataFrame:
    if inv_df.empty or not rules:
        return inv_df
    df = inv_df.copy()
    site_type_map = dict(zip(sites_df["site_id"].astype(str), sites_df["site_type"].astype(str)))
    sku_fam_map = dict(zip(products_df["sku_id"].astype(str), products_df["product_family"].astype(str)))

    for rule in rules:
        mask = pd.Series(True, index=df.index)
        if rule.site_type is not None:
            mask &= df["facility_id"].astype(str).map(site_type_map) == rule.site_type
        if rule.facility_id is not None:
            mask &= df["facility_id"].astype(str) == rule.facility_id
        if rule.sku_family is not None:
            mask &= df["sku_id"].astype(str).map(sku_fam_map) == rule.sku_family
        if rule.sku_id is not None:
            mask &= df["sku_id"].astype(str) == rule.sku_id

        df.loc[mask, "safety_stock_s"] = (df.loc[mask, "safety_stock_s"].astype(float) * rule.safety_stock_multiplier).round(2)
        df.loc[mask, "target_max_S"] = (df.loc[mask, "target_max_S"].astype(float) * rule.target_max_multiplier).round(2)
        df.loc[mask, "initial_on_hand"] = (df.loc[mask, "initial_on_hand"].astype(float) * rule.initial_on_hand_multiplier).round(2)
    return df


def load_case_scenario(case_dir: Path, scenario_name: str = "baseline") -> CaseBundle:
    """加载指定案例目录及其场景补丁，返回统一的 ``CaseBundle`` 对象。"""
    manifest_path = case_dir / "case.yaml"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"缺少案例清单文件: {manifest_path}")

    manifest_raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest = CaseManifest.model_validate(manifest_raw)

    base_dir = case_dir / "base"
    if not base_dir.is_dir():
        raise FileNotFoundError(f"缺少案例基础数据目录: {base_dir}")

    sites = pd.read_csv(base_dir / "sites.csv", dtype={"open_hours_json": str}, keep_default_na=True)
    products = pd.read_csv(base_dir / "products.csv", keep_default_na=True)
    bom = _read_optional_csv(base_dir / "bom.csv", ["bom_id", "finished_sku_id", "component_sku_id", "component_qty"])
    supplier_catalog = _read_optional_csv(
        base_dir / "supplier_catalog.csv",
        ["supplier_id", "raw_sku_id", "supply_role", "lead_time_hours", "unit_cost_cny", "reliability_pct"],
    )
    production_lines = _read_optional_csv(
        base_dir / "production_lines.csv",
        ["line_id", "factory_id", "line_name", "supported_families", "daily_shift_hours", "rate_units_per_hour", "processing_cost_cny_per_unit"],
    )
    changeover_matrix = _read_optional_csv(
        base_dir / "changeover_matrix.csv",
        ["from_sku_id", "to_sku_id", "changeover_minutes", "changeover_cost_cny"],
    )
    transport_lanes = _read_optional_csv(
        base_dir / "transport_lanes_and_rates.csv",
        ["lane_id", "origin_site_id", "dest_site_id", "transport_mode", "vehicle_type", "rate_type", "distance_km", "capacity_weight_kg", "capacity_volume_m3", "capacity_pallets", "min_charge_cny", "fixed_trip_cost_cny", "rate_per_km_cny", "rate_per_kg_cny", "transit_hours", "cutoff_time_hhmm"],
    )
    fleets_path = base_dir / "fleets.csv"
    if fleets_path.is_file():
        fleets = pd.read_csv(fleets_path, keep_default_na=True)
        if fleets.empty:
            fleets = _derive_default_fleets(sites, transport_lanes)
    else:
        fleets = _derive_default_fleets(sites, transport_lanes)
    inventory_policies = _read_optional_csv(
        base_dir / "inventory_policies.csv",
        ["facility_id", "sku_id", "initial_on_hand", "safety_stock_s", "target_max_S", "annual_holding_rate", "stockout_penalty_cny_per_unit"],
    )
    demand_orders = pd.read_csv(base_dir / "customer_demand_orders.csv", keep_default_na=True)

    sourcing_path = base_dir / "sourcing_rules.csv"
    has_legacy_sourcing = sourcing_path.is_file()
    if has_legacy_sourcing:
        sourcing_rules = pd.read_csv(sourcing_path, keep_default_na=True)
    else:
        sourcing_rules = pd.DataFrame(columns=["destination_id", "sku_id", "sourcing_type", "source_ids"])

    supply_edge_path = base_dir / "supply_edges.csv"
    mfg_edge_path = base_dir / "manufacturing_edges.csv"
    dist_edge_path = base_dir / "distribution_edges.csv"
    has_graph_files = supply_edge_path.is_file() or mfg_edge_path.is_file() or dist_edge_path.is_file()

    if has_graph_files:
        supply_edges = _read_optional_csv(supply_edge_path, SUPPLY_EDGE_COLS)
        manufacturing_edges = _read_optional_csv(mfg_edge_path, MANUFACTURING_EDGE_COLS)
        distribution_edges = _read_optional_csv(dist_edge_path, DISTRIBUTION_EDGE_COLS)
        graph_errs = validate_graph_edges(
            sites,
            products,
            production_lines,
            bom,
            supply_edges,
            manufacturing_edges,
            distribution_edges,
        )
        if graph_errs and manifest.strict_graph_mode:
            raise ValueError(f"图边契约校验失败（{len(graph_errs)} 项）：" + "; ".join(graph_errs[:5]))

        derived_sup_cat, derived_sourcing, derived_lines = _derive_legacy_views_from_graph_edges(
            supply_edges,
            distribution_edges,
            production_lines,
            manufacturing_edges,
            products,
        )
        if supplier_catalog.empty and not derived_sup_cat.empty:
            supplier_catalog = derived_sup_cat
        if sourcing_rules.empty and not derived_sourcing.empty:
            sourcing_rules = derived_sourcing
        production_lines = derived_lines
    else:
        warnings.warn(
            f"案例 {case_dir.name} 尚未迁移至纯图边表 (supply_edges.csv / manufacturing_edges.csv / distribution_edges.csv)，"
            "已按旧格式严格无兜底模式在内存中转换为图边（兼容路径将在后续版本移除）。",
            DeprecationWarning,
            stacklevel=2,
        )
        if not has_legacy_sourcing and not transport_lanes.empty:
            # 旧格式无 sourcing_rules 时，仅用于兜底补全未覆盖客户
            sourcing_rules = _derive_default_sourcing(sites, products, bom, supplier_catalog)
        supply_edges, manufacturing_edges, distribution_edges = convert_legacy_to_graph_edges(
            sites,
            products,
            bom,
            supplier_catalog,
            production_lines,
            sourcing_rules,
            transport_lanes,
        )
        if sourcing_rules.empty and not distribution_edges.empty:
            _, derived_sourcing, _ = _derive_legacy_views_from_graph_edges(
                supply_edges, distribution_edges, production_lines, manufacturing_edges, products
            )
            sourcing_rules = derived_sourcing

    facility_expenses = _read_optional_csv(
        base_dir / "facility_expenses.csv",
        ["facility_id", "expense_type", "value_cny", "time_unit", "product_unit", "time_period"],
    )
    event_cols = [
        "event_id",
        "name",
        "event_type",
        "target_kind",
        "target_object",
        "new_state",
        "coefficient",
        "occurrence_type",
        "occurrence_at",
        "end_at",
        "delay_days",
        "trigger",
        "probability",
    ]
    events = _read_optional_csv(base_dir / "events.csv", event_cols)

    warehouse_capacities = _read_optional_csv(
        base_dir / "warehouse_capacities.csv",
        [
            "site_id",
            "effective_from_period",
            "max_storage_pallets",
            "intra_month_peak_factor",
            "max_monthly_inbound_pallets",
            "max_monthly_outbound_pallets",
            "inbound_handling_cost_cny_per_pallet",
            "outbound_handling_cost_cny_per_pallet",
            "overflow_rental_max_pallets",
            "overflow_rental_cost_cny_per_pallet_month",
        ],
    )
    production_shift_tiers = _read_optional_csv(
        base_dir / "production_shift_tiers.csv",
        [
            "line_id",
            "base_shifts",
            "max_shifts",
            "hours_per_shift_month",
            "calibrated_effective_cap_ratio",
            "extra_shift_fixed_cost_cny_per_month",
            "max_overtime_hours_per_month",
            "overtime_cost_cny_per_hour",
            "subcontract_allowed",
            "subcontract_max_units_per_month",
            "subcontract_premium_cny_per_unit",
        ],
    )
    transport_capacity_pools = _read_optional_csv(
        base_dir / "transport_capacity_pools.csv",
        [
            "pool_id",
            "scope",
            "origin_site_id",
            "dest_site_or_region",
            "contract_capacity_pallets_per_month",
            "contract_cost_cny_per_pallet",
            "spot_overflow_max_pallets_per_month",
            "spot_overflow_cost_cny_per_pallet",
            "avg_pallet_utilization",
        ],
    )
    monthly_demand_plan = _read_optional_csv(
        base_dir / "monthly_demand_plan.csv",
        [
            "demand_version",
            "period_id",
            "customer_or_region_id",
            "dc_id",
            "sku_id",
            "forecast_qty",
            "locked_qty",
            "unit_selling_price_cny",
        ],
    )

    scenario_id = f"{manifest.case_id}_{scenario_name}"
    scenario_desc = manifest.description
    period_multipliers: dict[str, float] = {}
    path_co2_per_unit: dict[str, float] = {}

    overlay_path = case_dir / "scenarios" / f"{scenario_name}.yaml"
    if overlay_path.is_file():
        overlay_raw = yaml.safe_load(overlay_path.read_text(encoding="utf-8")) or {}
        overlay = ScenarioOverlay.model_validate(overlay_raw)
        scenario_id = overlay.scenario_id
        if overlay.description:
            scenario_desc = overlay.description
        period_multipliers = dict(overlay.period_demand_multipliers)
        path_co2_per_unit = dict(overlay.path_co2_per_unit)

        inventory_policies = _apply_inventory_multipliers(
            inventory_policies, sites, products, overlay.inventory_multipliers
        )

        if not changeover_matrix.empty and abs(overlay.changeover_time_multiplier - 1.0) > 1e-9:
            changeover_matrix = changeover_matrix.copy()
            changeover_matrix["changeover_minutes"] = (
                changeover_matrix["changeover_minutes"].astype(float) * overlay.changeover_time_multiplier
            ).round(2)

        if overlay.facility_expenses:
            extra_exp = pd.DataFrame([e.model_dump() for e in overlay.facility_expenses])
            if overlay.facility_expenses_mode == "replace" or facility_expenses.empty:
                facility_expenses = extra_exp
            else:
                facility_expenses = pd.concat([facility_expenses, extra_exp], ignore_index=True)

        if overlay.events:
            extra_ev = pd.DataFrame([ev.model_dump() for ev in overlay.events])
            if events.empty:
                events = extra_ev
            else:
                events = pd.concat([events, extra_ev], ignore_index=True)
    elif scenario_name != "baseline":
        raise FileNotFoundError(f"未找到指定场景补丁文件: {overlay_path}")

    return CaseBundle(
        case_dir=case_dir,
        manifest=manifest,
        scenario_id=scenario_id,
        scenario_description=scenario_desc,
        sites=sites,
        products=products,
        bom=bom,
        supplier_catalog=supplier_catalog,
        production_lines=production_lines,
        changeover_matrix=changeover_matrix,
        transport_lanes=transport_lanes,
        inventory_policies=inventory_policies,
        sourcing_rules=sourcing_rules,
        demand_orders=demand_orders,
        facility_expenses=facility_expenses,
        events=events,
        supply_edges=supply_edges,
        manufacturing_edges=manufacturing_edges,
        distribution_edges=distribution_edges,
        period_demand_multipliers=period_multipliers,
        path_co2_per_unit=path_co2_per_unit,
        fleets=fleets,
        warehouse_capacities=warehouse_capacities,
        production_shift_tiers=production_shift_tiers,
        transport_capacity_pools=transport_capacity_pools,
        monthly_demand_plan=monthly_demand_plan,
    )
