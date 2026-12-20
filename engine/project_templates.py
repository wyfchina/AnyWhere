"""零案例硬编码的通用工程起手模板生成器（空白 / 纯分销物流 / 单厂多仓 / 多厂制造）。"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from engine.scenario_loader import (
    DISTRIBUTION_EDGE_COLS,
    MANUFACTURING_EDGE_COLS,
    SUPPLY_EDGE_COLS,
    CaseManifest,
    ScenarioOverlay,
)

_PROJECT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_RESERVED_PROJECT_IDS = {"examples", "benchmarks", "templates"}

_TABLE_HEADERS: dict[str, list[str]] = {
    "sites.csv": [
        "site_id",
        "site_name",
        "site_type",
        "latitude",
        "longitude",
        "timezone",
        "open_hours_json",
        "dock_gates_count",
        "city",
        "region",
        "country",
    ],
    "products.csv": [
        "sku_id",
        "sku_name",
        "product_family",
        "base_unit",
        "unit_weight_kg",
        "unit_volume_m3",
        "units_per_pallet",
        "unit_value",
    ],
    "bom.csv": ["bom_id", "finished_sku_id", "component_sku_id", "component_qty"],
    "production_lines.csv": [
        "line_id",
        "factory_id",
        "line_name",
        "supported_families",
        "daily_shift_hours",
        "rate_units_per_hour",
        "processing_cost_cny_per_unit",
    ],
    "changeover_matrix.csv": ["from_sku_id", "to_sku_id", "changeover_minutes", "changeover_cost_cny"],
    "transport_lanes_and_rates.csv": [
        "lane_id",
        "origin_site_id",
        "dest_site_id",
        "transport_mode",
        "vehicle_type",
        "rate_type",
        "distance_km",
        "capacity_weight_kg",
        "capacity_volume_m3",
        "capacity_pallets",
        "min_charge_cny",
        "fixed_trip_cost_cny",
        "rate_per_km_cny",
        "rate_per_kg_cny",
        "transit_hours",
        "cutoff_time_hhmm",
    ],
    "fleets.csv": ["facility_id", "vehicle_type", "quantity", "fixed_cost_cny", "cost_time_unit"],
    "inventory_policies.csv": [
        "facility_id",
        "sku_id",
        "initial_on_hand",
        "safety_stock_s",
        "target_max_S",
        "annual_holding_rate",
        "stockout_penalty_cny_per_unit",
    ],
    "facility_expenses.csv": [
        "facility_id",
        "expense_type",
        "value_cny",
        "time_unit",
        "product_unit",
        "time_period",
    ],
    "customer_demand_orders.csv": [
        "trace_id",
        "customer_id",
        "sku_id",
        "order_qty",
        "order_created_at",
        "customer_due_at",
        "demand_wave",
    ],
    "events.csv": [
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
    ],
    "supply_edges.csv": list(SUPPLY_EDGE_COLS),
    "manufacturing_edges.csv": list(MANUFACTURING_EDGE_COLS),
    "distribution_edges.csv": list(DISTRIBUTION_EDGE_COLS),
}

PROJECT_TEMPLATE_CATALOG: list[dict[str, Any]] = [
    {
        "template_id": "blank",
        "name": "空白规划工程",
        "badge": "自定义建表",
        "description": "仅生成全套标准空表结构，适合通过数据工坊在线录表或外部导入真实客户数据。",
        "has_manufacturing": False,
        "recommended_for": "从零导入自有 ERP / Excel 主数据",
        "preview_counts": {"sites": 0, "factories": 0, "dcs": 0, "customers": 0, "skus": 0},
    },
    {
        "template_id": "distribution_only",
        "name": "纯分销物流网络（无工厂）",
        "badge": "3PL / 商贸零售",
        "description": "1 货源供应地 → 2 区域分拨仓 → 4 客户，2 个流通成品，含车队与配送通道，可直接跑仿真、绿地选址与末端派车。",
        "has_manufacturing": False,
        "recommended_for": "第三方物流、仓网选址与多级分销补货",
        "preview_counts": {"sites": 7, "factories": 0, "dcs": 2, "customers": 4, "skus": 2},
    },
    {
        "template_id": "single_factory_multi_dc",
        "name": "单厂多仓产销网络",
        "badge": "标准制造企业",
        "description": "1 原料供应商 → 1 加工厂（含混流产线与换型矩阵）→ 2 区域仓 → 4 客户，适合 S&OP 产销平衡与安全库存优化。",
        "has_manufacturing": True,
        "recommended_for": "单工厂统筹全国分仓与产线排产协调",
        "preview_counts": {"sites": 8, "factories": 1, "dcs": 2, "customers": 4, "skus": 3},
    },
    {
        "template_id": "multi_factory_bom",
        "name": "多厂多级 BOM 制造网络",
        "badge": "集团多基地",
        "description": "2 供应商（主/备双源）→ 2 工厂 → 2 区域仓 → 4 客户，含双料 BOM 与断供切换冗余，适合复杂产能分工与风险推演。",
        "has_manufacturing": True,
        "recommended_for": "多工厂产能调配、独家/双源风险分析",
        "preview_counts": {"sites": 10, "factories": 2, "dcs": 2, "customers": 4, "skus": 4},
    },
]

_VALID_TEMPLATE_IDS = {t["template_id"] for t in PROJECT_TEMPLATE_CATALOG}


def list_project_templates() -> list[dict[str, Any]]:
    """返回可用的标准化工程起手模板清单。"""
    return [dict(item) for item in PROJECT_TEMPLATE_CATALOG]


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(2.0 * r * math.asin(math.sqrt(a)), 2)


def _site(
    site_id: str,
    site_name: str,
    site_type: str,
    lat: float,
    lon: float,
    city: str,
    region: str,
    country: str,
) -> dict[str, Any]:
    return {
        "site_id": site_id,
        "site_name": site_name,
        "site_type": site_type,
        "latitude": lat,
        "longitude": lon,
        "timezone": "Asia/Shanghai",
        "open_hours_json": '{"shipping": "07:00-21:00", "receiving": "07:00-21:00"}',
        "dock_gates_count": 4 if site_type in ("FACTORY", "DC") else 2,
        "city": city,
        "region": region,
        "country": country,
    }


def _lane(
    lane_id: str,
    orig: dict[str, Any],
    dest: dict[str, Any],
    mode: str = "LTL",
    vehicle: str = "TRUCK_5T_LTL",
    speed_kmh: float = 55.0,
    rate_per_kg: float = 0.04,
) -> dict[str, Any]:
    dkm = max(12.0, round(_haversine_km(orig["latitude"], orig["longitude"], dest["latitude"], dest["longitude"]) * 1.2, 2))
    cap_w = 12000.0 if mode == "FTL" else (1800.0 if mode == "VAN" else 5000.0)
    cap_p = 20.0 if mode == "FTL" else (4.0 if mode == "VAN" else 10.0)
    return {
        "lane_id": lane_id,
        "origin_site_id": orig["site_id"],
        "dest_site_id": dest["site_id"],
        "transport_mode": mode,
        "vehicle_type": vehicle,
        "rate_type": "PER_KG_WITH_MIN",
        "distance_km": dkm,
        "capacity_weight_kg": cap_w,
        "capacity_volume_m3": round(cap_w / 250.0, 1),
        "capacity_pallets": cap_p,
        "min_charge_cny": 120.0 if mode == "VAN" else 260.0,
        "fixed_trip_cost_cny": 0.0,
        "rate_per_km_cny": 0.0,
        "rate_per_kg_cny": rate_per_kg,
        "transit_hours": max(1.0, round(dkm / speed_kmh, 2)),
        "cutoff_time_hhmm": "17:00",
    }


def _build_template_tables(
    template_id: str,
    start_dt: datetime,
    horizon_weeks: int,
    country: str,
) -> dict[str, list[dict[str, Any]]]:
    tables: dict[str, list[dict[str, Any]]] = {fname: [] for fname in _TABLE_HEADERS}
    if template_id == "blank":
        return tables

    dcs = [
        _site("DC_EAST", "华东分拨仓", "DC", 31.23, 121.47, "上海", "华东", country),
        _site("DC_NORTH", "华北分拨仓", "DC", 39.90, 116.40, "北京", "华北", country),
    ]
    customers = [
        _site("CUST_E1", "上海核心客户", "CUSTOMER", 31.18, 121.42, "上海", "华东", country),
        _site("CUST_E2", "杭州区域客户", "CUSTOMER", 30.27, 120.15, "杭州", "华东", country),
        _site("CUST_N1", "北京核心客户", "CUSTOMER", 39.85, 116.32, "北京", "华北", country),
        _site("CUST_N2", "天津区域客户", "CUSTOMER", 39.13, 117.20, "天津", "华北", country),
    ]

    products = [
        {
            "sku_id": "SKU_FG_1",
            "sku_name": "标准主力品 A",
            "product_family": "FAM_MAIN",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 20.0,
            "unit_value": 180.0,
        },
        {
            "sku_id": "SKU_FG_2",
            "sku_name": "高附加值品 B",
            "product_family": "FAM_MAIN",
            "base_unit": "pcs",
            "unit_weight_kg": 12.0,
            "unit_volume_m3": 0.06,
            "units_per_pallet": 16.0,
            "unit_value": 240.0,
        },
    ]

    cust_dc_map = [
        ("CUST_E1", "DC_EAST"),
        ("CUST_E2", "DC_EAST"),
        ("CUST_N1", "DC_NORTH"),
        ("CUST_N2", "DC_NORTH"),
    ]
    dc_map = {d["site_id"]: d for d in dcs}
    cust_map = {c["site_id"]: c for c in customers}

    lanes: list[dict[str, Any]] = []
    dist_edges: list[dict[str, Any]] = []
    fleets: list[dict[str, Any]] = []
    inv_policies: list[dict[str, Any]] = []
    expenses: list[dict[str, Any]] = []

    for did in ("DC_EAST", "DC_NORTH"):
        fleets.append(
            {
                "facility_id": did,
                "vehicle_type": "VAN_CITY",
                "quantity": 4,
                "fixed_cost_cny": 360.0,
                "cost_time_unit": "day",
            }
        )
        expenses.extend(
            [
                {"facility_id": did, "expense_type": "otherCost", "value_cny": 600.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
                {"facility_id": did, "expense_type": "carryingCost", "value_cny": 0.35, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
                {"facility_id": did, "expense_type": "facilityCost", "value_cny": 0.50, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            ]
        )
        for sku in ("SKU_FG_1", "SKU_FG_2"):
            inv_policies.append(
                {
                    "facility_id": did,
                    "sku_id": sku,
                    "initial_on_hand": 320.0,
                    "safety_stock_s": 160.0,
                    "target_max_S": 420.0,
                    "annual_holding_rate": 0.18,
                    "stockout_penalty_cny_per_unit": 60.0,
                }
            )

    for cid, did in cust_dc_map:
        lid = f"LANE_{did}_{cid}"
        lanes.append(_lane(lid, dc_map[did], cust_map[cid], mode="VAN", vehicle="VAN_CITY", speed_kmh=42.0, rate_per_kg=0.06))
        dist_edges.append(
            {
                "edge_id": f"DE_{did}_{cid}",
                "origin_site_id": did,
                "dest_site_id": cid,
                "sku_id": "*",
                "role": "EXCLUSIVE",
                "priority_rank": 1,
                "sourcing_policy": "SINGLE",
                "split_ratio": None,
                "min_share_pct": None,
                "max_share_pct": None,
                "lane_id": lid,
            }
        )

    orders: list[dict[str, Any]] = []
    seq = 0
    for wk in range(horizon_weeks):
        c_dt = start_dt + timedelta(days=wk * 7)
        d_dt = c_dt + timedelta(days=3)
        for cid, _ in cust_dc_map:
            for sku, base_q in (("SKU_FG_1", 70.0), ("SKU_FG_2", 50.0)):
                seq += 1
                orders.append(
                    {
                        "trace_id": f"ORD-{seq:04d}",
                        "customer_id": cid,
                        "sku_id": sku,
                        "order_qty": base_q,
                        "order_created_at": c_dt.isoformat(),
                        "customer_due_at": d_dt.isoformat(),
                        "demand_wave": "TEMPLATE_BASE",
                    }
                )

    if template_id == "distribution_only":
        suppliers = [_site("SUP_SRC_01", "外部成品货源仓", "SUPPLIER", 31.82, 117.23, "合肥", "华东", country)]
        sup_0 = suppliers[0]
        for did in ("DC_EAST", "DC_NORTH"):
            lid = f"LANE_SUP_{did}"
            lanes.append(_lane(lid, sup_0, dc_map[did], mode="FTL", vehicle="TRUCK_10T_FTL", speed_kmh=60.0, rate_per_kg=0.03))
            dist_edges.append(
                {
                    "edge_id": f"DE_SUP_{did}",
                    "origin_site_id": "SUP_SRC_01",
                    "dest_site_id": did,
                    "sku_id": "*",
                    "role": "EXCLUSIVE",
                    "priority_rank": 1,
                    "sourcing_policy": "SINGLE",
                    "split_ratio": None,
                    "min_share_pct": None,
                    "max_share_pct": None,
                    "lane_id": lid,
                }
            )
        tables["sites.csv"] = [*suppliers, *dcs, *customers]
        tables["products.csv"] = products
        tables["transport_lanes_and_rates.csv"] = lanes
        tables["distribution_edges.csv"] = dist_edges
        tables["fleets.csv"] = fleets
        tables["inventory_policies.csv"] = inv_policies
        tables["facility_expenses.csv"] = expenses
        tables["customer_demand_orders.csv"] = orders
        return tables

    # 单厂或多厂制造模板
    products.append(
        {
            "sku_id": "RM_BASE",
            "sku_name": "通用主原料",
            "product_family": "RAW_MAT",
            "base_unit": "pcs",
            "unit_weight_kg": 8.0,
            "unit_volume_m3": 0.04,
            "units_per_pallet": 25.0,
            "unit_value": 55.0,
        }
    )
    bom = [
        {"bom_id": "BOM_FG1", "finished_sku_id": "SKU_FG_1", "component_sku_id": "RM_BASE", "component_qty": 1.0},
        {"bom_id": "BOM_FG2", "finished_sku_id": "SKU_FG_2", "component_sku_id": "RM_BASE", "component_qty": 1.0},
    ]

    if template_id == "single_factory_multi_dc":
        suppliers = [_site("SUP_MAT_A", "核心原料供应商", "SUPPLIER", 31.57, 120.30, "无锡", "华东", country)]
        factories = [_site("PLT_MAIN", "主力生产基地", "FACTORY", 31.30, 120.60, "苏州", "华东", country)]
        sup_list = [("SUP_MAT_A", suppliers[0], "SOLE", 1, 55.0)]
    else:
        suppliers = [
            _site("SUP_MAT_A", "主原料供应商", "SUPPLIER", 31.57, 120.30, "无锡", "华东", country),
            _site("SUP_MAT_B", "备份原料供应商", "SUPPLIER", 36.65, 117.12, "济南", "华北", country),
        ]
        factories = [
            _site("PLT_EAST", "华东制造厂", "FACTORY", 31.30, 120.60, "苏州", "华东", country),
            _site("PLT_NORTH", "华北制造厂", "FACTORY", 39.12, 117.20, "天津", "华北", country),
        ]
        products.append(
            {
                "sku_id": "RM_KEY",
                "sku_name": "关键辅料件",
                "product_family": "RAW_MAT",
                "base_unit": "pcs",
                "unit_weight_kg": 4.0,
                "unit_volume_m3": 0.02,
                "units_per_pallet": 40.0,
                "unit_value": 30.0,
            }
        )
        bom.append({"bom_id": "BOM_FG2", "finished_sku_id": "SKU_FG_2", "component_sku_id": "RM_KEY", "component_qty": 1.0})
        sup_list = [
            ("SUP_MAT_A", suppliers[0], "PRIMARY", 1, 55.0),
            ("SUP_MAT_B", suppliers[1], "BACKUP", 2, 58.0),
        ]

    lines: list[dict[str, Any]] = []
    mfg_edges: list[dict[str, Any]] = []
    supply_edges: list[dict[str, Any]] = []
    rm_skus = [p["sku_id"] for p in products if p["product_family"] == "RAW_MAT"]

    for f_idx, fac in enumerate(factories, 1):
        fid = fac["site_id"]
        lid = f"LINE_{fid}_1"
        lines.append(
            {
                "line_id": lid,
                "factory_id": fid,
                "line_name": f"{fac['site_name']}混流线",
                "supported_families": "FAM_MAIN",
                "daily_shift_hours": 16.0,
                "rate_units_per_hour": 30.0,
                "processing_cost_cny_per_unit": 24.0 + (f_idx - 1) * 2.0,
            }
        )
        expenses.extend(
            [
                {"facility_id": fid, "expense_type": "otherCost", "value_cny": 1200.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
                {"facility_id": fid, "expense_type": "carryingCost", "value_cny": 0.25, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            ]
        )
        for sku, bom_id in (("SKU_FG_1", "BOM_FG1"), ("SKU_FG_2", "BOM_FG2")):
            mfg_edges.append(
                {
                    "edge_id": f"ME_{fid}_{sku}",
                    "factory_id": fid,
                    "line_id": lid,
                    "sku_id": sku,
                    "bom_id": bom_id,
                    "role": "EXCLUSIVE" if len(factories) == 1 else ("PRIMARY" if f_idx == 1 else "BACKUP"),
                    "priority_rank": 1 if f_idx == 1 else 2,
                    "rate_units_per_hour": 30.0,
                    "processing_cost_cny_per_unit": 24.0 + (f_idx - 1) * 2.0,
                    "yield_rate": 1.0,
                }
            )
        for rm in rm_skus:
            inv_policies.append(
                {
                    "facility_id": fid,
                    "sku_id": rm,
                    "initial_on_hand": 600.0,
                    "safety_stock_s": 250.0,
                    "target_max_S": 800.0,
                    "annual_holding_rate": 0.18,
                    "stockout_penalty_cny_per_unit": 30.0,
                }
            )
        for sup_id, sup_obj, role, rank, ucost in sup_list:
            sup_lane = f"LANE_{sup_id}_{fid}"
            lanes.append(_lane(sup_lane, sup_obj, fac, mode="LTL", vehicle="TRUCK_5T_LTL", speed_kmh=55.0, rate_per_kg=0.03))
            for rm in rm_skus:
                eff_role = "SOLE" if (rm == "RM_KEY" and sup_id == "SUP_MAT_A") else role
                if rm == "RM_KEY" and sup_id != "SUP_MAT_A":
                    continue
                supply_edges.append(
                    {
                        "edge_id": f"SE_{sup_id}_{fid}_{rm}",
                        "supplier_id": sup_id,
                        "factory_id": fid,
                        "raw_sku_id": rm,
                        "role": eff_role,
                        "priority_rank": rank,
                        "unit_cost_cny": 30.0 if rm == "RM_KEY" else ucost,
                        "lead_time_hours": 12.0 if rank == 1 else 24.0,
                        "reliability_pct": 99.0 if rank == 1 else 96.0,
                        "max_monthly_capacity_qty": None,
                        "min_share_pct": None,
                        "max_share_pct": None,
                        "min_order_qty": None,
                    }
                )
        for did in ("DC_EAST", "DC_NORTH"):
            lane_id = f"LANE_{fid}_{did}"
            lanes.append(_lane(lane_id, fac, dc_map[did], mode="FTL", vehicle="TRUCK_10T_FTL", speed_kmh=60.0, rate_per_kg=0.035))
            for sku in ("SKU_FG_1", "SKU_FG_2"):
                is_primary = len(factories) == 1 or (fid == "PLT_EAST" and did == "DC_EAST") or (fid == "PLT_NORTH" and did == "DC_NORTH")
                dist_edges.append(
                    {
                        "edge_id": f"DE_{fid}_{did}_{sku}",
                        "origin_site_id": fid,
                        "dest_site_id": did,
                        "sku_id": sku,
                        "role": "EXCLUSIVE" if len(factories) == 1 else ("PRIMARY" if is_primary else "BACKUP"),
                        "priority_rank": 1 if is_primary else 2,
                        "sourcing_policy": "SINGLE" if len(factories) == 1 else "PRIORITY",
                        "split_ratio": None,
                        "min_share_pct": None,
                        "max_share_pct": None,
                        "lane_id": lane_id,
                    }
                )

    changeover = [
        {"from_sku_id": "SKU_FG_1", "to_sku_id": "SKU_FG_1", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0},
        {"from_sku_id": "SKU_FG_1", "to_sku_id": "SKU_FG_2", "changeover_minutes": 45.0, "changeover_cost_cny": 450.0},
        {"from_sku_id": "SKU_FG_2", "to_sku_id": "SKU_FG_1", "changeover_minutes": 45.0, "changeover_cost_cny": 450.0},
        {"from_sku_id": "SKU_FG_2", "to_sku_id": "SKU_FG_2", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0},
    ]

    tables["sites.csv"] = [*suppliers, *factories, *dcs, *customers]
    tables["products.csv"] = products
    tables["bom.csv"] = bom
    tables["production_lines.csv"] = lines
    tables["changeover_matrix.csv"] = changeover
    tables["transport_lanes_and_rates.csv"] = lanes
    tables["fleets.csv"] = fleets
    tables["inventory_policies.csv"] = inv_policies
    tables["facility_expenses.csv"] = expenses
    tables["customer_demand_orders.csv"] = orders
    tables["supply_edges.csv"] = supply_edges
    tables["manufacturing_edges.csv"] = mfg_edges
    tables["distribution_edges.csv"] = dist_edges
    return tables


def create_project_from_template(
    cases_dir: Path,
    project_id: str,
    template_id: str = "distribution_only",
    description: str = "",
    horizon_start: datetime | None = None,
    horizon_weeks: int = 12,
    currency: str = "CNY",
    alx_export_currency: str = "USD",
    cny_per_usd: float = 7.2,
    default_country: str = "China",
    baseline_scenario_id: str | None = None,
) -> Path:
    """按指定行业起手模板在 ``cases_dir/<project_id>/`` 生成标准声明式工程目录。"""
    pid = project_id.strip()
    if not _PROJECT_ID_PATTERN.fullmatch(pid):
        raise ValueError("工程 ID 仅支持 2–64 位字母、数字、下划线或连字符，且须以字母或数字开头")
    if pid.lower() in _RESERVED_PROJECT_IDS:
        raise ValueError(f"工程 ID '{pid}' 为系统保留名称，请更换其他名称")
    if template_id not in _VALID_TEMPLATE_IDS:
        raise ValueError(f"未知工程模板 '{template_id}'，可选: {', '.join(sorted(_VALID_TEMPLATE_IDS))}")

    case_dir = cases_dir / pid
    if case_dir.exists():
        raise FileExistsError(f"工作区中已存在工程目录: {pid}")

    start_dt = horizon_start or datetime(2027, 1, 4, 0, 0, 0)
    tpl_meta = next(t for t in PROJECT_TEMPLATE_CATALOG if t["template_id"] == template_id)
    desc_text = description.strip() or f"{tpl_meta['name']}（{pid}）"

    manifest = CaseManifest(
        case_id=pid,
        description=desc_text,
        scenario_version="3.4.3",
        scenario_type="SIM",
        horizon_start=start_dt,
        horizon_weeks=int(horizon_weeks),
        timezone="Asia/Shanghai",
        currency=currency,
        alx_export_currency=alx_export_currency,
        cny_per_usd=float(cny_per_usd),
        default_country=default_country.strip() or "China",
        strict_graph_mode=True,
    )

    base_sc_id = (baseline_scenario_id or f"{pid}_Baseline").strip()
    overlay = ScenarioOverlay(
        scenario_id=base_sc_id,
        description=f"{desc_text} - 基线方案",
        path_co2_per_unit={"TRUCK_10T_FTL": 0.00018, "TRUCK_5T_LTL": 0.00024, "VAN_CITY": 0.00032},
    )

    tables = _build_template_tables(template_id, start_dt, int(horizon_weeks), manifest.default_country)
    base_dir = case_dir / "base"
    scen_dir = case_dir / "scenarios"
    base_dir.mkdir(parents=True, exist_ok=False)
    scen_dir.mkdir(parents=True, exist_ok=False)

    manifest_payload = manifest.model_dump(mode="json")
    (case_dir / "case.yaml").write_text(
        yaml.safe_dump(manifest_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    (scen_dir / "baseline.yaml").write_text(
        yaml.safe_dump(overlay.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    for fname, cols in _TABLE_HEADERS.items():
        rows = tables.get(fname, [])
        df = pd.DataFrame(rows, columns=cols) if rows else pd.DataFrame(columns=cols)
        df.to_csv(base_dir / fname, index=False, encoding="utf-8-sig")

    return case_dir
