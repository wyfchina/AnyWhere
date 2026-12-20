"""生成 T1–T3 自主 DES vs anyLogistix 同边界严格对标基准案例与导入工作簿。

用法:
    python scripts/build_des_benchmarks.py
"""

from __future__ import annotations

import math
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.exporters.alx_excel import export_case_to_alx_excel  # noqa: E402
from engine.scenario_loader import load_case_scenario  # noqa: E402

HORIZON_START = datetime(2027, 1, 4, 0, 0, 0)
HORIZON_WEEKS = 12
HORIZON_DAYS = HORIZON_WEEKS * 7  # 84 天
CNY_PER_USD = 7.2
TPL_PATH = ROOT_DIR / "data" / "alx_export_template" / "sim" / "带产线切换的太阳能板生产.xlsx"


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(2.0 * r * math.asin(math.sqrt(a)), 2)


def _lane_row(
    lane_id: str,
    orig: dict[str, Any],
    dest: dict[str, Any],
    vehicle_type: str = "TRUCK_5T_LTL",
    speed_kmh: float = 50.0,
    rate_cny_per_unit_km: float = 0.036,
    unit_weight_kg: float = 10.0,
    transport_mode: str = "LTL",
    capacity_weight_kg: float = 10000.0,
    capacity_pallets: float = 20.0,
) -> dict[str, Any]:
    dkm = max(10.0, _haversine_km(orig["latitude"], orig["longitude"], dest["latitude"], dest["longitude"]))
    th = round(dkm / speed_kmh, 4)
    rate_per_kg = round((rate_cny_per_unit_km * dkm) / max(0.01, unit_weight_kg), 6)
    return {
        "lane_id": lane_id,
        "origin_site_id": orig["site_id"],
        "dest_site_id": dest["site_id"],
        "transport_mode": transport_mode,
        "vehicle_type": vehicle_type,
        "rate_type": "PER_KG_WITH_MIN",
        "distance_km": dkm,
        "capacity_weight_kg": capacity_weight_kg,
        "capacity_volume_m3": 40.0,
        "capacity_pallets": capacity_pallets,
        "min_charge_cny": 0.0,
        "fixed_trip_cost_cny": 0.0,
        "rate_per_km_cny": 0.0,
        "rate_per_kg_cny": rate_per_kg,
        "transit_hours": th,
        "cutoff_time_hhmm": "23:59",
    }


def _make_site(
    sid: str,
    name: str,
    stype: str,
    lat: float,
    lon: float,
    city: str,
    region: str,
) -> dict[str, Any]:
    return {
        "site_id": sid,
        "site_name": name,
        "site_type": stype,
        "latitude": lat,
        "longitude": lon,
        "timezone": "Asia/Shanghai",
        "open_hours_json": '{"shipping": "00:00-23:59"}',
        "dock_gates_count": 2,
        "city": city,
        "region": region,
        "country": "China",
    }


def _write_case_package(
    case_dir: Path,
    case_id: str,
    description: str,
    tables: dict[str, list[dict[str, Any]]],
    scenario_payload: dict[str, Any],
    manifest_overrides: dict[str, Any] | None = None,
) -> Path:
    base_dir = case_dir / "base"
    scen_dir = case_dir / "scenarios"
    base_dir.mkdir(parents=True, exist_ok=True)
    scen_dir.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {
        "case_id": case_id,
        "description": description,
        "scenario_version": "3.4.3",
        "scenario_type": "SIM",
        "horizon_start": HORIZON_START.isoformat(),
        "horizon_weeks": HORIZON_WEEKS,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": CNY_PER_USD,
        "default_country": "China",
        "alx_template_path": "data/alx_export_template/sim/带产线切换的太阳能板生产.xlsx",
    }
    if manifest_overrides:
        manifest.update(manifest_overrides)
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (scen_dir / "baseline.yaml").write_text(
        yaml.safe_dump(scenario_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    for fname, rows in tables.items():
        pd.DataFrame(rows).to_csv(base_dir / fname, index=False, encoding="utf-8-sig")

    return case_dir


def _build_t1_single_chain(cases_root: Path) -> Path:
    sites = [
        _make_site("SUP_01", "基准供应商01", "SUPPLIER", 31.40, 120.95, "昆山", "华东"),
        _make_site("PLT_01", "基准工厂01", "FACTORY", 31.30, 120.60, "苏州", "华东"),
        _make_site("DC_01", "基准分拨中心01", "DC", 31.23, 121.47, "上海", "华东"),
        _make_site("CUST_01", "基准客户01", "CUSTOMER", 31.18, 121.42, "上海", "华东"),
    ]
    smap = {s["site_id"]: s for s in sites}

    products = [
        {
            "sku_id": "FG_A",
            "sku_name": "标准成品A",
            "product_family": "FAM_A",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 20.0,
            "unit_value": 200.0,
        },
        {
            "sku_id": "RM_01",
            "sku_name": "标准原料01",
            "product_family": "RAW_MAT",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 20.0,
            "unit_value": 50.0,
        },
    ]
    bom = [{"bom_id": "BOM_FG_A", "finished_sku_id": "FG_A", "component_sku_id": "RM_01", "component_qty": 1.0}]
    supply_edges = [
        {
            "edge_id": "SE_1",
            "supplier_id": "SUP_01",
            "factory_id": "PLT_01",
            "raw_sku_id": "RM_01",
            "role": "PRIMARY",
            "priority_rank": 1,
            "unit_cost_cny": 50.0,
            "lead_time_hours": 1.0,
            "reliability_pct": 100.0,
        }
    ]
    production_lines = [
        {
            "line_id": "L1",
            "factory_id": "PLT_01",
            "line_name": "基准单线L1",
            "supported_families": "FAM_A",
            "daily_shift_hours": 24.0,
            "rate_units_per_hour": 25.0,
            "processing_cost_cny_per_unit": 20.0,
        }
    ]
    manufacturing_edges = [
        {
            "edge_id": "ME_1",
            "factory_id": "PLT_01",
            "line_id": "L1",
            "sku_id": "FG_A",
            "bom_id": "BOM_FG_A",
            "role": "PRIMARY",
            "priority_rank": 1,
            "rate_units_per_hour": 25.0,
            "processing_cost_cny_per_unit": 20.0,
            "yield_rate": 1.0,
        }
    ]
    changeover = [{"from_sku_id": "FG_A", "to_sku_id": "FG_A", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}]
    lanes = [
        _lane_row("LANE_SUP_PLT", smap["SUP_01"], smap["PLT_01"]),
        _lane_row("LANE_PLT_DC", smap["PLT_01"], smap["DC_01"]),
        _lane_row("LANE_DC_CUST", smap["DC_01"], smap["CUST_01"]),
    ]
    dist_edges = [
        {
            "edge_id": "DE_1",
            "origin_site_id": "PLT_01",
            "dest_site_id": "DC_01",
            "sku_id": "FG_A",
            "role": "PRIMARY",
            "priority_rank": 1,
            "sourcing_policy": "SINGLE",
            "lane_id": "LANE_PLT_DC",
        },
        {
            "edge_id": "DE_2",
            "origin_site_id": "DC_01",
            "dest_site_id": "CUST_01",
            "sku_id": "*",
            "role": "EXCLUSIVE",
            "priority_rank": 1,
            "sourcing_policy": "SINGLE",
            "lane_id": "LANE_DC_CUST",
        },
    ]
    inv_policies = [
        {
            "facility_id": "DC_01",
            "sku_id": "FG_A",
            "initial_on_hand": 220.0,
            "safety_stock_s": 120.0,
            "target_max_S": 320.0,
            "annual_holding_rate": 0.18,
            "stockout_penalty_cny_per_unit": 50.0,
        },
        {
            "facility_id": "PLT_01",
            "sku_id": "RM_01",
            "initial_on_hand": 400.0,
            "safety_stock_s": 200.0,
            "target_max_S": 600.0,
            "annual_holding_rate": 0.18,
            "stockout_penalty_cny_per_unit": 20.0,
        },
    ]
    expenses = [
        {"facility_id": "PLT_01", "expense_type": "otherCost", "value_cny": 720.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "PLT_01", "expense_type": "carryingCost", "value_cny": 0.36, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "otherCost", "value_cny": 360.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "carryingCost", "value_cny": 0.54, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "facilityCost", "value_cny": 0.72, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
    ]
    orders = []
    for wk in range(HORIZON_WEEKS):
        c_dt = HORIZON_START + timedelta(days=wk * 7)
        d_dt = c_dt + timedelta(days=3)
        orders.append(
            {
                "trace_id": f"T1-ORD-{wk+1:03d}",
                "customer_id": "CUST_01",
                "sku_id": "FG_A",
                "order_qty": 100.0,
                "order_created_at": c_dt.isoformat(),
                "customer_due_at": d_dt.isoformat(),
                "demand_wave": "BENCHMARK",
            }
        )

    return _write_case_package(
        cases_root / "bm_t1_single_chain",
        "bm_t1_single_chain",
        "T1 极简单链确定性对标基准（1厂1仓1客1SKU，12周）",
        {
            "sites.csv": sites,
            "products.csv": products,
            "bom.csv": bom,
            "supply_edges.csv": supply_edges,
            "production_lines.csv": production_lines,
            "manufacturing_edges.csv": manufacturing_edges,
            "changeover_matrix.csv": changeover,
            "transport_lanes_and_rates.csv": lanes,
            "distribution_edges.csv": dist_edges,
            "inventory_policies.csv": inv_policies,
            "facility_expenses.csv": expenses,
            "customer_demand_orders.csv": orders,
        },
        {
            "scenario_id": "BM_T1_Baseline",
            "description": "T1 极简单链全确定性基准（用于验证基础时钟、库存与账务守恒）",
            "path_co2_per_unit": {"TRUCK_5T_LTL": 0.00024},
        },
    )


def _build_t2_multi_route_failover(cases_root: Path) -> Path:
    sites = [
        _make_site("SUP_EAST", "华东供应商", "SUPPLIER", 31.38, 120.98, "昆山", "华东"),
        _make_site("SUP_NORTH", "华北供应商", "SUPPLIER", 39.10, 117.20, "天津", "华北"),
        _make_site("PLT_EAST", "华东工厂", "FACTORY", 31.30, 120.60, "苏州", "华东"),
        _make_site("PLT_NORTH", "华北工厂", "FACTORY", 39.40, 116.80, "廊坊", "华北"),
        _make_site("DC_EAST", "华东分拨仓", "DC", 31.23, 121.47, "上海", "华东"),
        _make_site("DC_NORTH", "华北分拨仓", "DC", 39.90, 116.40, "北京", "华北"),
        _make_site("DC_CENTRAL", "华中分拨仓", "DC", 32.06, 118.79, "南京", "华中"),
        _make_site("CUST_E1", "华东客户1", "CUSTOMER", 31.12, 121.38, "上海", "华东"),
        _make_site("CUST_E2", "华东客户2", "CUSTOMER", 31.35, 121.58, "上海", "华东"),
        _make_site("CUST_N1", "华北客户1", "CUSTOMER", 39.82, 116.32, "北京", "华北"),
        _make_site("CUST_N2", "华北客户2", "CUSTOMER", 40.02, 116.52, "北京", "华北"),
        _make_site("CUST_C1", "华中客户1", "CUSTOMER", 32.00, 118.90, "南京", "华中"),
    ]
    smap = {s["site_id"]: s for s in sites}

    products = [
        {
            "sku_id": "FG_A",
            "sku_name": "通用成品A",
            "product_family": "FAM_A",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 20.0,
            "unit_value": 180.0,
        },
        {
            "sku_id": "FG_B",
            "sku_name": "通用成品B",
            "product_family": "FAM_A",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 20.0,
            "unit_value": 220.0,
        },
        {
            "sku_id": "RM_01",
            "sku_name": "通用核心料",
            "product_family": "RAW_MAT",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 20.0,
            "unit_value": 45.0,
        },
    ]
    bom = [
        {"bom_id": "BOM_A", "finished_sku_id": "FG_A", "component_sku_id": "RM_01", "component_qty": 1.0},
        {"bom_id": "BOM_B", "finished_sku_id": "FG_B", "component_sku_id": "RM_01", "component_qty": 1.0},
    ]
    supply_edges = [
        {"edge_id": "SE_EE", "supplier_id": "SUP_EAST", "factory_id": "PLT_EAST", "raw_sku_id": "RM_01", "role": "PRIMARY", "priority_rank": 1, "unit_cost_cny": 45.0, "lead_time_hours": 2.0, "reliability_pct": 100.0},
        {"edge_id": "SE_NE", "supplier_id": "SUP_NORTH", "factory_id": "PLT_EAST", "raw_sku_id": "RM_01", "role": "BACKUP", "priority_rank": 2, "unit_cost_cny": 45.0, "lead_time_hours": 20.0, "reliability_pct": 100.0},
        {"edge_id": "SE_NN", "supplier_id": "SUP_NORTH", "factory_id": "PLT_NORTH", "raw_sku_id": "RM_01", "role": "PRIMARY", "priority_rank": 1, "unit_cost_cny": 45.0, "lead_time_hours": 2.0, "reliability_pct": 100.0},
        {"edge_id": "SE_EN", "supplier_id": "SUP_EAST", "factory_id": "PLT_NORTH", "raw_sku_id": "RM_01", "role": "BACKUP", "priority_rank": 2, "unit_cost_cny": 45.0, "lead_time_hours": 20.0, "reliability_pct": 100.0},
    ]
    production_lines = [
        {"line_id": "LINE_E", "factory_id": "PLT_EAST", "line_name": "华东产线", "supported_families": "FAM_A", "daily_shift_hours": 24.0, "rate_units_per_hour": 40.0, "processing_cost_cny_per_unit": 18.0},
        {"line_id": "LINE_N", "factory_id": "PLT_NORTH", "line_name": "华北产线", "supported_families": "FAM_A", "daily_shift_hours": 24.0, "rate_units_per_hour": 40.0, "processing_cost_cny_per_unit": 18.0},
    ]
    mfg_edges = []
    for fid, lid in (("PLT_EAST", "LINE_E"), ("PLT_NORTH", "LINE_N")):
        for sku, bid in (("FG_A", "BOM_A"), ("FG_B", "BOM_B")):
            mfg_edges.append(
                {
                    "edge_id": f"ME_{fid}_{sku}",
                    "factory_id": fid,
                    "line_id": lid,
                    "sku_id": sku,
                    "bom_id": bid,
                    "role": "PRIMARY",
                    "priority_rank": 1,
                    "rate_units_per_hour": 40.0,
                    "processing_cost_cny_per_unit": 18.0,
                    "yield_rate": 1.0,
                }
            )
    changeover = [
        {"from_sku_id": s1, "to_sku_id": s2, "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}
        for s1 in ("FG_A", "FG_B")
        for s2 in ("FG_A", "FG_B")
    ]
    lanes = []
    for sup_id in ("SUP_EAST", "SUP_NORTH"):
        for fac_id in ("PLT_EAST", "PLT_NORTH"):
            lanes.append(_lane_row(f"LANE_{sup_id}_{fac_id}", smap[sup_id], smap[fac_id]))
    for fac_id in ("PLT_EAST", "PLT_NORTH"):
        for dc_id in ("DC_EAST", "DC_NORTH", "DC_CENTRAL"):
            lanes.append(_lane_row(f"LANE_{fac_id}_{dc_id}", smap[fac_id], smap[dc_id]))
    cust_map = [
        ("DC_EAST", "CUST_E1"),
        ("DC_EAST", "CUST_E2"),
        ("DC_NORTH", "CUST_N1"),
        ("DC_NORTH", "CUST_N2"),
        ("DC_CENTRAL", "CUST_C1"),
    ]
    for dc_id, cust_id in cust_map:
        lanes.append(_lane_row(f"LANE_{dc_id}_{cust_id}", smap[dc_id], smap[cust_id]))

    dist_edges = []
    idx = 0
    for dc_id, primary_fac, backup_fac in (
        ("DC_EAST", "PLT_EAST", "PLT_NORTH"),
        ("DC_NORTH", "PLT_NORTH", "PLT_EAST"),
        ("DC_CENTRAL", "PLT_EAST", "PLT_NORTH"),
    ):
        for sku in ("FG_A", "FG_B"):
            idx += 1
            dist_edges.append(
                {
                    "edge_id": f"DE_{idx}",
                    "origin_site_id": primary_fac,
                    "dest_site_id": dc_id,
                    "sku_id": sku,
                    "role": "PRIMARY",
                    "priority_rank": 1,
                    "sourcing_policy": "CLOSEST",
                    "lane_id": f"LANE_{primary_fac}_{dc_id}",
                }
            )
            idx += 1
            dist_edges.append(
                {
                    "edge_id": f"DE_{idx}",
                    "origin_site_id": backup_fac,
                    "dest_site_id": dc_id,
                    "sku_id": sku,
                    "role": "BACKUP",
                    "priority_rank": 2,
                    "sourcing_policy": "CLOSEST",
                    "lane_id": f"LANE_{backup_fac}_{dc_id}",
                }
            )
    for dc_id, cust_id in cust_map:
        idx += 1
        dist_edges.append(
            {
                "edge_id": f"DE_{idx}",
                "origin_site_id": dc_id,
                "dest_site_id": cust_id,
                "sku_id": "*",
                "role": "EXCLUSIVE",
                "priority_rank": 1,
                "sourcing_policy": "SINGLE",
                "lane_id": f"LANE_{dc_id}_{cust_id}",
            }
        )

    inv_policies = []
    for dc_id in ("DC_EAST", "DC_NORTH", "DC_CENTRAL"):
        for sku in ("FG_A", "FG_B"):
            inv_policies.append(
                {
                    "facility_id": dc_id,
                    "sku_id": sku,
                    "initial_on_hand": 220.0,
                    "safety_stock_s": 120.0,
                    "target_max_S": 320.0,
                    "annual_holding_rate": 0.18,
                    "stockout_penalty_cny_per_unit": 50.0,
                }
            )
    for fac_id in ("PLT_EAST", "PLT_NORTH"):
        inv_policies.append(
            {
                "facility_id": fac_id,
                "sku_id": "RM_01",
                "initial_on_hand": 1200.0,
                "safety_stock_s": 600.0,
                "target_max_S": 1600.0,
                "annual_holding_rate": 0.18,
                "stockout_penalty_cny_per_unit": 20.0,
            }
        )

    expenses = [
        {"facility_id": "PLT_EAST", "expense_type": "otherCost", "value_cny": 1080.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "PLT_EAST", "expense_type": "carryingCost", "value_cny": 0.36, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "PLT_NORTH", "expense_type": "otherCost", "value_cny": 1080.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "PLT_NORTH", "expense_type": "carryingCost", "value_cny": 0.36, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
    ]
    for dc_id in ("DC_EAST", "DC_NORTH", "DC_CENTRAL"):
        expenses.extend(
            [
                {"facility_id": dc_id, "expense_type": "otherCost", "value_cny": 540.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
                {"facility_id": dc_id, "expense_type": "carryingCost", "value_cny": 0.54, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
                {"facility_id": dc_id, "expense_type": "facilityCost", "value_cny": 0.72, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            ]
        )

    orders = []
    ord_seq = 0
    for wk in range(HORIZON_WEEKS):
        c_dt = HORIZON_START + timedelta(days=wk * 7)
        d_dt = c_dt + timedelta(days=3)
        for _, cust_id in cust_map:
            for sku in ("FG_A", "FG_B"):
                ord_seq += 1
                orders.append(
                    {
                        "trace_id": f"T2-ORD-{ord_seq:04d}",
                        "customer_id": cust_id,
                        "sku_id": sku,
                        "order_qty": 80.0,
                        "order_created_at": c_dt.isoformat(),
                        "customer_due_at": d_dt.isoformat(),
                        "demand_wave": "BENCHMARK",
                    }
                )

    scenario_payload = {
        "scenario_id": "BM_T2_Baseline",
        "description": "T2 多厂多仓就近路由与第5-6周华东厂14天停机切换基准",
        "path_co2_per_unit": {"TRUCK_5T_LTL": 0.00024},
        "events": [
            {
                "event_id": "EVT_T2_PLT_EAST_STOP",
                "name": "华东厂第5周计划停机",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "PLT_EAST",
                "new_state": "Temporarily closed",
                "occurrence_type": "Date",
                "occurrence_at": (HORIZON_START + timedelta(days=28)).isoformat(),
                "probability": 1.0,
            },
            {
                "event_id": "EVT_T2_PLT_EAST_OPEN",
                "name": "华东厂停机14天后恢复",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "PLT_EAST",
                "new_state": "Open",
                "occurrence_type": "Delay",
                "delay_days": 14.0,
                "trigger": "华东厂第5周计划停机",
                "probability": 1.0,
            },
        ],
    }

    return _write_case_package(
        cases_root / "bm_t2_multi_route_failover",
        "bm_t2_multi_route_failover",
        "T2 多厂多仓就近路由与断供切换对标基准（2厂3仓5客，含14天停机事件）",
        {
            "sites.csv": sites,
            "products.csv": products,
            "bom.csv": bom,
            "supply_edges.csv": supply_edges,
            "production_lines.csv": production_lines,
            "manufacturing_edges.csv": mfg_edges,
            "changeover_matrix.csv": changeover,
            "transport_lanes_and_rates.csv": lanes,
            "distribution_edges.csv": dist_edges,
            "inventory_policies.csv": inv_policies,
            "facility_expenses.csv": expenses,
            "customer_demand_orders.csv": orders,
        },
        scenario_payload,
    )


def _build_t3_changeover_bottleneck(cases_root: Path) -> Path:
    sites = [
        _make_site("SUP_01", "瓶颈基准供应商", "SUPPLIER", 31.40, 120.95, "昆山", "华东"),
        _make_site("PLT_01", "瓶颈单线工厂", "FACTORY", 31.30, 120.60, "苏州", "华东"),
        _make_site("DC_01", "瓶颈基准仓", "DC", 31.23, 121.47, "上海", "华东"),
        _make_site("CUST_01", "瓶颈基准客户", "CUSTOMER", 31.18, 121.42, "上海", "华东"),
    ]
    smap = {s["site_id"]: s for s in sites}

    products = [
        {"sku_id": "FG_A", "sku_name": "高频品A", "product_family": "FAM_BOTTLENECK", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 180.0},
        {"sku_id": "FG_B", "sku_name": "中频品B", "product_family": "FAM_BOTTLENECK", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 210.0},
        {"sku_id": "FG_C", "sku_name": "重换型品C", "product_family": "FAM_BOTTLENECK", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 240.0},
        {"sku_id": "RM_01", "sku_name": "通用基材", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 45.0},
    ]
    bom = [
        {"bom_id": f"BOM_{sku}", "finished_sku_id": sku, "component_sku_id": "RM_01", "component_qty": 1.0}
        for sku in ("FG_A", "FG_B", "FG_C")
    ]
    supply_edges = [
        {"edge_id": "SE_1", "supplier_id": "SUP_01", "factory_id": "PLT_01", "raw_sku_id": "RM_01", "role": "PRIMARY", "priority_rank": 1, "unit_cost_cny": 45.0, "lead_time_hours": 2.0, "reliability_pct": 100.0}
    ]
    production_lines = [
        {
            "line_id": "LINE_BN",
            "factory_id": "PLT_01",
            "line_name": "单一瓶颈混流线",
            "supported_families": "FAM_BOTTLENECK",
            "daily_shift_hours": 24.0,
            "rate_units_per_hour": 6.0,
            "processing_cost_cny_per_unit": 22.0,
        }
    ]
    mfg_edges = [
        {
            "edge_id": f"ME_{sku}",
            "factory_id": "PLT_01",
            "line_id": "LINE_BN",
            "sku_id": sku,
            "bom_id": f"BOM_{sku}",
            "role": "PRIMARY",
            "priority_rank": 1,
            "rate_units_per_hour": 6.0,
            "processing_cost_cny_per_unit": 22.0,
            "yield_rate": 1.0,
        }
        for sku in ("FG_A", "FG_B", "FG_C")
    ]
    # 强非对称 3x3 换型矩阵
    co_defs = {
        ("FG_A", "FG_A"): (0.0, 0.0),
        ("FG_A", "FG_B"): (180.0, 540.0),
        ("FG_A", "FG_C"): (240.0, 720.0),
        ("FG_B", "FG_A"): (150.0, 450.0),
        ("FG_B", "FG_B"): (0.0, 0.0),
        ("FG_B", "FG_C"): (240.0, 720.0),
        ("FG_C", "FG_A"): (360.0, 1080.0),
        ("FG_C", "FG_B"): (300.0, 900.0),
        ("FG_C", "FG_C"): (0.0, 0.0),
    }
    changeover = [
        {"from_sku_id": s1, "to_sku_id": s2, "changeover_minutes": mins, "changeover_cost_cny": cost}
        for (s1, s2), (mins, cost) in co_defs.items()
    ]
    lanes = [
        _lane_row("LANE_SUP_PLT", smap["SUP_01"], smap["PLT_01"]),
        _lane_row("LANE_PLT_DC", smap["PLT_01"], smap["DC_01"]),
        _lane_row("LANE_DC_CUST", smap["DC_01"], smap["CUST_01"]),
    ]
    dist_edges = [
        {
            "edge_id": f"DE_{i}",
            "origin_site_id": "PLT_01",
            "dest_site_id": "DC_01",
            "sku_id": sku,
            "role": "PRIMARY",
            "priority_rank": 1,
            "sourcing_policy": "SINGLE",
            "lane_id": "LANE_PLT_DC",
        }
        for i, sku in enumerate(("FG_A", "FG_B", "FG_C"), 1)
    ]
    dist_edges.append(
        {
            "edge_id": "DE_4",
            "origin_site_id": "DC_01",
            "dest_site_id": "CUST_01",
            "sku_id": "*",
            "role": "EXCLUSIVE",
            "priority_rank": 1,
            "sourcing_policy": "SINGLE",
            "lane_id": "LANE_DC_CUST",
        }
    )
    # 错峰期初库存确保首次补货严格落在第 5/7/9 天，避开 Day 0 同时刻工单平局打平
    inv_policies = [
        {"facility_id": "DC_01", "sku_id": "FG_A", "initial_on_hand": 560.0, "safety_stock_s": 240.0, "target_max_S": 560.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 50.0},
        {"facility_id": "DC_01", "sku_id": "FG_B", "initial_on_hand": 530.0, "safety_stock_s": 260.0, "target_max_S": 580.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 55.0},
        {"facility_id": "DC_01", "sku_id": "FG_C", "initial_on_hand": 640.0, "safety_stock_s": 280.0, "target_max_S": 620.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 60.0},
        {"facility_id": "PLT_01", "sku_id": "RM_01", "initial_on_hand": 3500.0, "safety_stock_s": 1500.0, "target_max_S": 4500.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 20.0},
    ]
    expenses = [
        {"facility_id": "PLT_01", "expense_type": "otherCost", "value_cny": 1440.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "PLT_01", "expense_type": "carryingCost", "value_cny": 0.36, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "otherCost", "value_cny": 540.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "carryingCost", "value_cny": 0.54, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "facilityCost", "value_cny": 0.72, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
    ]
    orders = []
    ord_seq = 0
    for sku, period_d, qty in (("FG_A", 5, 240.0), ("FG_B", 7, 260.0), ("FG_C", 9, 280.0)):
        day = 0
        while day < HORIZON_DAYS:
            ord_seq += 1
            c_dt = HORIZON_START + timedelta(days=day)
            d_dt = c_dt + timedelta(days=3)
            orders.append(
                {
                    "trace_id": f"T3-ORD-{ord_seq:04d}",
                    "customer_id": "CUST_01",
                    "sku_id": sku,
                    "order_qty": qty,
                    "order_created_at": c_dt.isoformat(),
                    "customer_due_at": d_dt.isoformat(),
                    "demand_wave": "BENCHMARK",
                }
            )
            day += period_d

    return _write_case_package(
        cases_root / "bm_t3_changeover_bottleneck",
        "bm_t3_changeover_bottleneck",
        "T3 单线瓶颈与强非对称换型矩阵对标基准（互质周期错峰下单，负荷约85%-92%）",
        {
            "sites.csv": sites,
            "products.csv": products,
            "bom.csv": bom,
            "supply_edges.csv": supply_edges,
            "production_lines.csv": production_lines,
            "manufacturing_edges.csv": mfg_edges,
            "changeover_matrix.csv": changeover,
            "transport_lanes_and_rates.csv": lanes,
            "distribution_edges.csv": dist_edges,
            "inventory_policies.csv": inv_policies,
            "facility_expenses.csv": expenses,
            "customer_demand_orders.csv": orders,
        },
        {
            "scenario_id": "BM_T3_Baseline",
            "description": "T3 单线瓶颈与序列换型基准（验证排队、换型耗时/费用与交期传导）",
            "path_co2_per_unit": {"TRUCK_5T_LTL": 0.00024},
        },
    )


def _build_t4_bom_shortage(cases_root: Path) -> Path:
    sites = [
        _make_site("SUP_FAST", "近地快料供应商", "SUPPLIER", 31.38, 120.98, "昆山", "华东"),
        _make_site("SUP_SLOW", "远距长周期供应商", "SUPPLIER", 39.47, 75.99, "喀什", "西北"),
        _make_site("PLT_01", "齐套基准工厂", "FACTORY", 31.30, 120.60, "苏州", "华东"),
        _make_site("DC_01", "齐套基准仓", "DC", 31.23, 121.47, "上海", "华东"),
        _make_site("CUST_01", "齐套基准客户", "CUSTOMER", 31.18, 121.42, "上海", "华东"),
    ]
    smap = {s["site_id"]: s for s in sites}

    products = [
        {"sku_id": "FG_A", "sku_name": "双料装配成品A", "product_family": "FAM_A", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 240.0},
        {"sku_id": "RM_FAST", "sku_name": "本地通用件", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 30.0},
        {"sku_id": "RM_SLOW", "sku_name": "长交期关键件", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 60.0},
    ]
    bom = [
        {"bom_id": "BOM_FG_A", "finished_sku_id": "FG_A", "component_sku_id": "RM_FAST", "component_qty": 2.0},
        {"bom_id": "BOM_FG_A", "finished_sku_id": "FG_A", "component_sku_id": "RM_SLOW", "component_qty": 1.0},
    ]
    lane_fast = _lane_row("LANE_SUP_FAST_PLT", smap["SUP_FAST"], smap["PLT_01"], vehicle_type="TRUCK_5T_LTL", speed_kmh=50.0)
    lane_slow = _lane_row("LANE_SUP_SLOW_PLT", smap["SUP_SLOW"], smap["PLT_01"], vehicle_type="TRUCK_SLOW", speed_kmh=30.0, rate_cny_per_unit_km=0.0036)
    lane_plt_dc = _lane_row("LANE_PLT_DC", smap["PLT_01"], smap["DC_01"])
    lane_dc_cust = _lane_row("LANE_DC_CUST", smap["DC_01"], smap["CUST_01"])
    lanes = [lane_fast, lane_slow, lane_plt_dc, lane_dc_cust]

    supply_edges = [
        {"edge_id": "SE_FAST", "supplier_id": "SUP_FAST", "factory_id": "PLT_01", "raw_sku_id": "RM_FAST", "role": "PRIMARY", "priority_rank": 1, "unit_cost_cny": 30.0, "lead_time_hours": lane_fast["transit_hours"], "reliability_pct": 100.0},
        {"edge_id": "SE_SLOW", "supplier_id": "SUP_SLOW", "factory_id": "PLT_01", "raw_sku_id": "RM_SLOW", "role": "PRIMARY", "priority_rank": 1, "unit_cost_cny": 60.0, "lead_time_hours": lane_slow["transit_hours"], "reliability_pct": 100.0},
    ]
    production_lines = [
        {"line_id": "L1", "factory_id": "PLT_01", "line_name": "装配线L1", "supported_families": "FAM_A", "daily_shift_hours": 24.0, "rate_units_per_hour": 20.0, "processing_cost_cny_per_unit": 20.0},
    ]
    mfg_edges = [
        {"edge_id": "ME_1", "factory_id": "PLT_01", "line_id": "L1", "sku_id": "FG_A", "bom_id": "BOM_FG_A", "role": "PRIMARY", "priority_rank": 1, "rate_units_per_hour": 20.0, "processing_cost_cny_per_unit": 20.0, "yield_rate": 1.0},
    ]
    changeover = [{"from_sku_id": "FG_A", "to_sku_id": "FG_A", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}]
    dist_edges = [
        {"edge_id": "DE_1", "origin_site_id": "PLT_01", "dest_site_id": "DC_01", "sku_id": "FG_A", "role": "PRIMARY", "priority_rank": 1, "sourcing_policy": "SINGLE", "lane_id": "LANE_PLT_DC"},
        {"edge_id": "DE_2", "origin_site_id": "DC_01", "dest_site_id": "CUST_01", "sku_id": "*", "role": "EXCLUSIVE", "priority_rank": 1, "sourcing_policy": "SINGLE", "lane_id": "LANE_DC_CUST"},
    ]
    # RM_SLOW 期初 320 刚好覆盖首单 300 后跌破 s=260 触发 135h 长周期补货，第 4 天再单时必触发缺料阻塞
    inv_policies = [
        {"facility_id": "DC_01", "sku_id": "FG_A", "initial_on_hand": 320.0, "safety_stock_s": 280.0, "target_max_S": 440.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 50.0},
        {"facility_id": "PLT_01", "sku_id": "RM_FAST", "initial_on_hand": 1200.0, "safety_stock_s": 600.0, "target_max_S": 1600.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 15.0},
        {"facility_id": "PLT_01", "sku_id": "RM_SLOW", "initial_on_hand": 320.0, "safety_stock_s": 260.0, "target_max_S": 450.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 30.0},
    ]
    expenses = [
        {"facility_id": "PLT_01", "expense_type": "otherCost", "value_cny": 720.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "PLT_01", "expense_type": "carryingCost", "value_cny": 0.36, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "otherCost", "value_cny": 360.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "carryingCost", "value_cny": 0.54, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "facilityCost", "value_cny": 0.72, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
    ]
    orders = []
    day = 0
    seq = 0
    while day < HORIZON_DAYS:
        seq += 1
        c_dt = HORIZON_START + timedelta(days=day)
        orders.append(
            {
                "trace_id": f"T4-ORD-{seq:03d}",
                "customer_id": "CUST_01",
                "sku_id": "FG_A",
                "order_qty": 180.0,
                "order_created_at": c_dt.isoformat(),
                "customer_due_at": (c_dt + timedelta(days=3)).isoformat(),
                "demand_wave": "BENCHMARK",
            }
        )
        day += 4

    return _write_case_package(
        cases_root / "bm_t4_bom_shortage",
        "bm_t4_bom_shortage",
        "T4 双原料 BOM 齐套与长提前期关键件缺料阻塞基准",
        {
            "sites.csv": sites,
            "products.csv": products,
            "bom.csv": bom,
            "supply_edges.csv": supply_edges,
            "production_lines.csv": production_lines,
            "manufacturing_edges.csv": mfg_edges,
            "changeover_matrix.csv": changeover,
            "transport_lanes_and_rates.csv": lanes,
            "distribution_edges.csv": dist_edges,
            "inventory_policies.csv": inv_policies,
            "facility_expenses.csv": expenses,
            "customer_demand_orders.csv": orders,
        },
        {
            "scenario_id": "BM_T4_Baseline",
            "description": "T4 BOM 齐套与单料缺料阻塞基准",
            "path_co2_per_unit": {"TRUCK_5T_LTL": 0.00024, "TRUCK_SLOW": 0.0003},
        },
    )


def _build_t5a_lost_sales(cases_root: Path) -> Path:
    sites = [
        _make_site("SUP_01", "供应商01", "SUPPLIER", 31.40, 120.95, "昆山", "华东"),
        _make_site("PLT_01", "产能受限厂01", "FACTORY", 31.30, 120.60, "苏州", "华东"),
        _make_site("DC_01", "丢单基准仓01", "DC", 31.23, 121.47, "上海", "华东"),
        _make_site("CUST_01", "丢单基准客01", "CUSTOMER", 31.18, 121.42, "上海", "华东"),
    ]
    smap = {s["site_id"]: s for s in sites}

    products = [
        {"sku_id": "FG_A", "sku_name": "标准成品A", "product_family": "FAM_A", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 200.0},
        {"sku_id": "RM_01", "sku_name": "标准原料01", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 50.0},
    ]
    bom = [{"bom_id": "BOM_FG_A", "finished_sku_id": "FG_A", "component_sku_id": "RM_01", "component_qty": 1.0}]
    supply_edges = [{"edge_id": "SE_1", "supplier_id": "SUP_01", "factory_id": "PLT_01", "raw_sku_id": "RM_01", "role": "PRIMARY", "priority_rank": 1, "unit_cost_cny": 50.0, "lead_time_hours": 1.0, "reliability_pct": 100.0}]
    # 2.0 pcs/h = 48 pcs/day < 53.3 pcs/day 需求，确保现货不足时整单丢单
    production_lines = [{"line_id": "L1", "factory_id": "PLT_01", "line_name": "低速产线L1", "supported_families": "FAM_A", "daily_shift_hours": 24.0, "rate_units_per_hour": 2.0, "processing_cost_cny_per_unit": 20.0}]
    mfg_edges = [{"edge_id": "ME_1", "factory_id": "PLT_01", "line_id": "L1", "sku_id": "FG_A", "bom_id": "BOM_FG_A", "role": "PRIMARY", "priority_rank": 1, "rate_units_per_hour": 2.0, "processing_cost_cny_per_unit": 20.0, "yield_rate": 1.0}]
    changeover = [{"from_sku_id": "FG_A", "to_sku_id": "FG_A", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}]
    lanes = [
        _lane_row("LANE_SUP_PLT", smap["SUP_01"], smap["PLT_01"]),
        _lane_row("LANE_PLT_DC", smap["PLT_01"], smap["DC_01"]),
        _lane_row("LANE_DC_CUST", smap["DC_01"], smap["CUST_01"]),
    ]
    dist_edges = [
        {"edge_id": "DE_1", "origin_site_id": "PLT_01", "dest_site_id": "DC_01", "sku_id": "FG_A", "role": "PRIMARY", "priority_rank": 1, "sourcing_policy": "SINGLE", "lane_id": "LANE_PLT_DC"},
        {"edge_id": "DE_2", "origin_site_id": "DC_01", "dest_site_id": "CUST_01", "sku_id": "*", "role": "EXCLUSIVE", "priority_rank": 1, "sourcing_policy": "SINGLE", "lane_id": "LANE_DC_CUST"},
    ]
    inv_policies = [
        {"facility_id": "DC_01", "sku_id": "FG_A", "initial_on_hand": 160.0, "safety_stock_s": 140.0, "target_max_S": 320.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 50.0},
        {"facility_id": "PLT_01", "sku_id": "RM_01", "initial_on_hand": 1200.0, "safety_stock_s": 600.0, "target_max_S": 1800.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 20.0},
    ]
    expenses = [
        {"facility_id": "PLT_01", "expense_type": "otherCost", "value_cny": 720.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "PLT_01", "expense_type": "carryingCost", "value_cny": 0.36, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "otherCost", "value_cny": 360.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "carryingCost", "value_cny": 0.54, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "facilityCost", "value_cny": 0.72, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
    ]
    orders = []
    day = 0
    seq = 0
    while day < HORIZON_DAYS:
        seq += 1
        c_dt = HORIZON_START + timedelta(days=day)
        orders.append(
            {
                "trace_id": f"T5A-ORD-{seq:03d}",
                "customer_id": "CUST_01",
                "sku_id": "FG_A",
                "order_qty": 160.0,
                "order_created_at": c_dt.isoformat(),
                "customer_due_at": (c_dt + timedelta(days=2)).isoformat(),
                "demand_wave": "BENCHMARK",
            }
        )
        day += 3

    return _write_case_package(
        cases_root / "bm_t5a_lost_sales",
        "bm_t5a_lost_sales",
        "T5a 丢单模式 (NotAllowed / lost_sales) 与营收损失基准",
        {
            "sites.csv": sites,
            "products.csv": products,
            "bom.csv": bom,
            "supply_edges.csv": supply_edges,
            "production_lines.csv": production_lines,
            "manufacturing_edges.csv": mfg_edges,
            "changeover_matrix.csv": changeover,
            "transport_lanes_and_rates.csv": lanes,
            "distribution_edges.csv": dist_edges,
            "inventory_policies.csv": inv_policies,
            "facility_expenses.csv": expenses,
            "customer_demand_orders.csv": orders,
        },
        {
            "scenario_id": "BM_T5A_Baseline",
            "description": "T5a 丢单模式与营收损失基准",
            "path_co2_per_unit": {"TRUCK_5T_LTL": 0.00024},
        },
    )


def _build_t5b_ftl_consolidation(cases_root: Path) -> Path:
    sites = [
        _make_site("SUP_01", "合运基准供应商", "SUPPLIER", 31.40, 120.95, "昆山", "华东"),
        _make_site("PLT_01", "合运基准工厂", "FACTORY", 31.30, 120.60, "苏州", "华东"),
        _make_site("DC_01", "合运基准仓", "DC", 31.23, 121.47, "上海", "华东"),
        _make_site("CUST_01", "合运基准客户", "CUSTOMER", 31.18, 121.42, "上海", "华东"),
    ]
    smap = {s["site_id"]: s for s in sites}

    products = [
        {"sku_id": "FG_A", "sku_name": "合运成品A", "product_family": "FAM_A", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 180.0},
        {"sku_id": "FG_B", "sku_name": "合运成品B", "product_family": "FAM_A", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 220.0},
        {"sku_id": "RM_01", "sku_name": "通用原料01", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 45.0},
    ]
    bom = [
        {"bom_id": "BOM_A", "finished_sku_id": "FG_A", "component_sku_id": "RM_01", "component_qty": 1.0},
        {"bom_id": "BOM_B", "finished_sku_id": "FG_B", "component_sku_id": "RM_01", "component_qty": 1.0},
    ]
    supply_edges = [{"edge_id": "SE_1", "supplier_id": "SUP_01", "factory_id": "PLT_01", "raw_sku_id": "RM_01", "role": "PRIMARY", "priority_rank": 1, "unit_cost_cny": 45.0, "lead_time_hours": 1.0, "reliability_pct": 100.0}]
    production_lines = [{"line_id": "L1", "factory_id": "PLT_01", "line_name": "标准产线L1", "supported_families": "FAM_A", "daily_shift_hours": 24.0, "rate_units_per_hour": 25.0, "processing_cost_cny_per_unit": 18.0}]
    mfg_edges = [
        {"edge_id": f"ME_{sku}", "factory_id": "PLT_01", "line_id": "L1", "sku_id": sku, "bom_id": f"BOM_{sku[-1]}", "role": "PRIMARY", "priority_rank": 1, "rate_units_per_hour": 25.0, "processing_cost_cny_per_unit": 18.0, "yield_rate": 1.0}
        for sku in ("FG_A", "FG_B")
    ]
    changeover = [
        {"from_sku_id": s1, "to_sku_id": s2, "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}
        for s1 in ("FG_A", "FG_B")
        for s2 in ("FG_A", "FG_B")
    ]
    # PLT_01 -> DC_01 采用 FTL（单车额定 4000kg=400pcs，70% 门槛=280pcs）；单品补货 ~160-200pcs 须合车凑整
    lanes = [
        _lane_row("LANE_SUP_PLT", smap["SUP_01"], smap["PLT_01"], vehicle_type="TRUCK_5T_LTL", transport_mode="LTL"),
        _lane_row("LANE_PLT_DC", smap["PLT_01"], smap["DC_01"], vehicle_type="TRUCK_FTL", transport_mode="FTL", capacity_weight_kg=4000.0, capacity_pallets=20.0),
        _lane_row("LANE_DC_CUST", smap["DC_01"], smap["CUST_01"], vehicle_type="TRUCK_5T_LTL", transport_mode="LTL"),
    ]
    dist_edges = [
        {"edge_id": "DE_1", "origin_site_id": "PLT_01", "dest_site_id": "DC_01", "sku_id": "FG_A", "role": "PRIMARY", "priority_rank": 1, "sourcing_policy": "SINGLE", "lane_id": "LANE_PLT_DC"},
        {"edge_id": "DE_2", "origin_site_id": "PLT_01", "dest_site_id": "DC_01", "sku_id": "FG_B", "role": "PRIMARY", "priority_rank": 1, "sourcing_policy": "SINGLE", "lane_id": "LANE_PLT_DC"},
        {"edge_id": "DE_3", "origin_site_id": "DC_01", "dest_site_id": "CUST_01", "sku_id": "*", "role": "EXCLUSIVE", "priority_rank": 1, "sourcing_policy": "SINGLE", "lane_id": "LANE_DC_CUST"},
    ]
    inv_policies = [
        {"facility_id": "DC_01", "sku_id": "FG_A", "initial_on_hand": 220.0, "safety_stock_s": 120.0, "target_max_S": 260.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 50.0},
        {"facility_id": "DC_01", "sku_id": "FG_B", "initial_on_hand": 220.0, "safety_stock_s": 120.0, "target_max_S": 260.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 50.0},
        {"facility_id": "PLT_01", "sku_id": "RM_01", "initial_on_hand": 1500.0, "safety_stock_s": 800.0, "target_max_S": 2200.0, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 20.0},
    ]
    expenses = [
        {"facility_id": "PLT_01", "expense_type": "otherCost", "value_cny": 720.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "PLT_01", "expense_type": "carryingCost", "value_cny": 0.36, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "otherCost", "value_cny": 360.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "carryingCost", "value_cny": 0.54, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "facilityCost", "value_cny": 0.72, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
    ]
    orders = []
    seq = 0
    for sku, period_d in (("FG_A", 4), ("FG_B", 5)):
        day = 0
        while day < HORIZON_DAYS:
            seq += 1
            c_dt = HORIZON_START + timedelta(days=day)
            orders.append(
                {
                    "trace_id": f"T5B-ORD-{seq:03d}",
                    "customer_id": "CUST_01",
                    "sku_id": sku,
                    "order_qty": 100.0,
                    "order_created_at": c_dt.isoformat(),
                    "customer_due_at": (c_dt + timedelta(days=4)).isoformat(),
                    "demand_wave": "BENCHMARK",
                }
            )
            day += period_d

    return _write_case_package(
        cases_root / "bm_t5b_ftl_consolidation",
        "bm_t5b_ftl_consolidation",
        "T5b 干线 FTL 凑整车合运与工厂待发成品滞留基准",
        {
            "sites.csv": sites,
            "products.csv": products,
            "bom.csv": bom,
            "supply_edges.csv": supply_edges,
            "production_lines.csv": production_lines,
            "manufacturing_edges.csv": mfg_edges,
            "changeover_matrix.csv": changeover,
            "transport_lanes_and_rates.csv": lanes,
            "distribution_edges.csv": dist_edges,
            "inventory_policies.csv": inv_policies,
            "facility_expenses.csv": expenses,
            "customer_demand_orders.csv": orders,
        },
        {
            "scenario_id": "BM_T5B_Baseline",
            "description": "T5b 干线 FTL 凑整车合运基准",
            "path_co2_per_unit": {"TRUCK_5T_LTL": 0.00024, "TRUCK_FTL": 0.00018},
        },
    )


def _build_t7_lmo_vrp(cases_root: Path) -> Path:
    """T7: 1 枢纽仓 + 3 地理聚类共 12 家客户 + 6 辆 150 件厢货（收敛为 3 条 4 点串点环线）。"""
    hub = _make_site("DC_HUB", "末端基准中心仓", "DC", 31.2300, 121.4700, "上海", "华东")
    hub["dock_gates_count"] = 3
    hub["open_hours_json"] = '{"shipping": "06:00-22:00"}'

    sup = _make_site("SUP_01", "LMO基准供应商", "SUPPLIER", 31.3800, 120.9800, "昆山", "华东")
    fac = _make_site("PLT_01", "LMO基准工厂", "FACTORY", 31.3000, 120.6000, "苏州", "华东")

    # 3 个明显地理聚类（东向浦东、北向宝山嘉定、西南闵行松江），每组 4 个点，共 12 点
    cluster_coords = [
        ("CUST_E1", "东区客户1", 31.2400, 121.6200),
        ("CUST_E2", "东区客户2", 31.2600, 121.6600),
        ("CUST_E3", "东区客户3", 31.2100, 121.6900),
        ("CUST_E4", "东区客户4", 31.1900, 121.6400),
        ("CUST_N1", "北区客户1", 31.3700, 121.4400),
        ("CUST_N2", "北区客户2", 31.4100, 121.4800),
        ("CUST_N3", "北区客户3", 31.4200, 121.4100),
        ("CUST_N4", "北区客户4", 31.3800, 121.3700),
        ("CUST_S1", "南区客户1", 31.1200, 121.3600),
        ("CUST_S2", "南区客户2", 31.0800, 121.3200),
        ("CUST_S3", "南区客户3", 31.0500, 121.3800),
        ("CUST_S4", "南区客户4", 31.1000, 121.4200),
    ]
    cust_sites: list[dict[str, Any]] = []
    for cid, cname, clat, clon in cluster_coords:
        cs = _make_site(cid, cname, "CUSTOMER", clat, clon, "上海", "华东")
        cs["dock_gates_count"] = 1
        cs["open_hours_json"] = '{"receiving": "08:00-20:00"}'
        cust_sites.append(cs)

    sites = [sup, fac, hub, *cust_sites]
    products = [
        {
            "sku_id": "FG_LMO",
            "sku_name": "末端配送标准件",
            "product_family": "FAM_LMO",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 20.0,
            "unit_value": 200.0,
        },
        {
            "sku_id": "RM_LMO",
            "sku_name": "标准原料",
            "product_family": "RAW_MAT",
            "base_unit": "pcs",
            "unit_weight_kg": 5.0,
            "unit_volume_m3": 0.02,
            "units_per_pallet": 20.0,
            "unit_value": 40.0,
        },
    ]
    bom = [
        {"bom_id": "BOM_LMO", "finished_sku_id": "FG_LMO", "component_sku_id": "RM_LMO", "component_qty": 1.0}
    ]
    supply_edges = [
        {
            "edge_id": "SE_LMO",
            "supplier_id": "SUP_01",
            "factory_id": "PLT_01",
            "raw_sku_id": "RM_LMO",
            "role": "PRIMARY",
            "priority_rank": 1,
            "unit_cost_cny": 40.0,
            "lead_time_hours": 2.0,
            "reliability_pct": 100.0,
        }
    ]
    lines = [
        {
            "line_id": "L_LMO",
            "factory_id": "PLT_01",
            "line_name": "LMO装配线",
            "daily_shift_hours": 24.0,
            "rate_units_per_hour": 100.0,
            "processing_cost_cny_per_unit": 20.0,
            "supported_families": "FAM_LMO",
        }
    ]
    mfg_edges = [
        {
            "edge_id": "ME_LMO",
            "factory_id": "PLT_01",
            "line_id": "L_LMO",
            "sku_id": "FG_LMO",
            "bom_id": "BOM_LMO",
            "rate_units_per_hour": 100.0,
            "processing_cost_cny_per_unit": 20.0,
            "role": "PRIMARY",
            "priority_rank": 1,
        }
    ]
    changeover = [
        {
            "from_sku_id": "FG_LMO",
            "to_sku_id": "FG_LMO",
            "changeover_minutes": 0.0,
            "changeover_cost_cny": 0.0,
        }
    ]

    lanes = [
        _lane_row("LANE_SUP_PLT", sup, fac, vehicle_type="VAN_LMO", speed_kmh=40.0, capacity_pallets=7.5),
        _lane_row("LANE_PLT_HUB", fac, hub, vehicle_type="VAN_LMO", speed_kmh=40.0, capacity_pallets=7.5),
    ]
    dist_edges = [
        {
            "edge_id": "DE_PLT_HUB",
            "origin_site_id": "PLT_01",
            "dest_site_id": "DC_HUB",
            "sku_id": "FG_LMO",
            "role": "PRIMARY",
            "priority_rank": 1,
            "sourcing_policy": "SINGLE",
            "lane_id": "LANE_PLT_HUB",
        }
    ]
    for idx, cs in enumerate(cust_sites, 1):
        lr = _lane_row(
            f"LANE_HUB_{cs['site_id']}",
            hub,
            cs,
            vehicle_type="VAN_LMO",
            speed_kmh=40.0,
            capacity_pallets=7.5,  # 7.5 * 20 = 150 pcs/车
        )
        lr["cutoff_time_hhmm"] = "08:00"
        lanes.append(lr)
        dist_edges.append(
            {
                "edge_id": f"DE_CUST_{idx:02d}",
                "origin_site_id": "DC_HUB",
                "dest_site_id": cs["site_id"],
                "sku_id": "*",
                "role": "EXCLUSIVE",
                "priority_rank": 1,
                "sourcing_policy": "SINGLE",
                "lane_id": lr["lane_id"],
            }
        )

    inv_policies = [
        {
            "facility_id": "DC_HUB",
            "sku_id": "FG_LMO",
            "initial_on_hand": 1000.0,
            "safety_stock_s": 200.0,
            "target_max_S": 1000.0,
            "annual_holding_rate": 0.18,
            "stockout_penalty_cny_per_unit": 50.0,
        },
        {
            "facility_id": "PLT_01",
            "sku_id": "RM_LMO",
            "initial_on_hand": 1000.0,
            "safety_stock_s": 200.0,
            "target_max_S": 1000.0,
            "annual_holding_rate": 0.18,
            "stockout_penalty_cny_per_unit": 20.0,
        },
    ]
    expenses = [
        {"facility_id": "DC_HUB", "expense_type": "otherCost", "value_cny": 360.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
    ]
    fleets = [
        {
            "fleet_id": "FLT_HUB_VAN",
            "facility_id": "DC_HUB",
            "vehicle_type": "VAN_LMO",
            "quantity": 6,
            "fixed_cost_cny": 0.0,
            "cost_time_unit": "day",
        }
    ]

    c_dt = HORIZON_START + timedelta(hours=8)
    d_dt = HORIZON_START + timedelta(hours=20)
    orders = [
        {
            "trace_id": f"T7-ORD-{idx:04d}",
            "customer_id": cs["site_id"],
            "sku_id": "FG_LMO",
            "order_qty": 35.0,
            "order_created_at": c_dt.isoformat(),
            "customer_due_at": d_dt.isoformat(),
            "demand_wave": "LMO_DAY1",
        }
        for idx, cs in enumerate(cust_sites, 1)
    ]

    return _write_case_package(
        cases_root / "bm_t7_lmo_vrp",
        "bm_t7_lmo_vrp",
        "T7 最后一公里路径优化同边界基准（1仓12客3聚类，6车×150件）",
        {
            "sites.csv": sites,
            "products.csv": products,
            "bom.csv": bom,
            "supply_edges.csv": supply_edges,
            "production_lines.csv": lines,
            "manufacturing_edges.csv": mfg_edges,
            "changeover_matrix.csv": changeover,
            "transport_lanes_and_rates.csv": lanes,
            "distribution_edges.csv": dist_edges,
            "inventory_policies.csv": inv_policies,
            "facility_expenses.csv": expenses,
            "fleets.csv": fleets,
            "customer_demand_orders.csv": orders,
        },
        {
            "scenario_id": "BM_T7_LMO_Baseline",
            "description": "T7 最后一公里 CVRPTW 3 聚类 4 点串点基准",
            "path_co2_per_unit": {"VAN_LMO": 0.00024},
        },
        manifest_overrides={
            "horizon_weeks": 1,
            "lmo_window_days": 1,
        },
    )


def _build_t8_risk_analysis(cases_root: Path) -> Path:
    """构建 T8-Risk 随机断供概率与恢复分布严格对标基准（12周日需求 + 双独立随机停机）。"""
    sites = [
        _make_site("SUP_01", "风险基准供应商", "SUPPLIER", 31.40, 120.95, "昆山", "华东"),
        _make_site("PLT_01", "风险基准工厂", "FACTORY", 31.30, 120.60, "苏州", "华东"),
        _make_site("DC_01", "风险基准仓", "DC", 31.23, 121.47, "上海", "华东"),
        _make_site("CUST_01", "风险基准客户", "CUSTOMER", 31.18, 121.42, "上海", "华东"),
    ]
    smap = {s["site_id"]: s for s in sites}

    products = [
        {
            "sku_id": "FG_A",
            "sku_name": "风险基准成品A",
            "product_family": "FAM_A",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 20.0,
            "unit_value": 200.0,
        },
        {
            "sku_id": "RM_01",
            "sku_name": "风险基准原料01",
            "product_family": "RAW_MAT",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 20.0,
            "unit_value": 50.0,
        },
    ]
    bom = [{"bom_id": "BOM_FG_A", "finished_sku_id": "FG_A", "component_sku_id": "RM_01", "component_qty": 1.0}]
    supply_edges = [
        {
            "edge_id": "SE_1",
            "supplier_id": "SUP_01",
            "factory_id": "PLT_01",
            "raw_sku_id": "RM_01",
            "role": "PRIMARY",
            "priority_rank": 1,
            "unit_cost_cny": 50.0,
            "lead_time_hours": 1.0,
            "reliability_pct": 100.0,
        }
    ]
    production_lines = [
        {
            "line_id": "L1",
            "factory_id": "PLT_01",
            "line_name": "风险单线L1",
            "supported_families": "FAM_A",
            "daily_shift_hours": 24.0,
            "rate_units_per_hour": 5.0,
            "processing_cost_cny_per_unit": 20.0,
        }
    ]
    mfg_edges = [
        {
            "edge_id": "ME_1",
            "factory_id": "PLT_01",
            "line_id": "L1",
            "sku_id": "FG_A",
            "bom_id": "BOM_FG_A",
            "role": "PRIMARY",
            "priority_rank": 1,
            "rate_units_per_hour": 5.0,
            "processing_cost_cny_per_unit": 20.0,
            "yield_rate": 1.0,
        }
    ]
    changeover = [{"from_sku_id": "FG_A", "to_sku_id": "FG_A", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}]
    lanes = [
        _lane_row("LANE_SUP_PLT", smap["SUP_01"], smap["PLT_01"]),
        _lane_row("LANE_PLT_DC", smap["PLT_01"], smap["DC_01"]),
        _lane_row("LANE_DC_CUST", smap["DC_01"], smap["CUST_01"]),
    ]
    dist_edges = [
        {
            "edge_id": "DE_1",
            "origin_site_id": "PLT_01",
            "dest_site_id": "DC_01",
            "sku_id": "FG_A",
            "role": "PRIMARY",
            "priority_rank": 1,
            "sourcing_policy": "SINGLE",
            "lane_id": "LANE_PLT_DC",
        },
        {
            "edge_id": "DE_2",
            "origin_site_id": "DC_01",
            "dest_site_id": "CUST_01",
            "sku_id": "*",
            "role": "EXCLUSIVE",
            "priority_rank": 1,
            "sourcing_policy": "SINGLE",
            "lane_id": "LANE_DC_CUST",
        },
    ]
    inv_policies = [
        {
            "facility_id": "DC_01",
            "sku_id": "FG_A",
            "initial_on_hand": 200.0,
            "safety_stock_s": 120.0,
            "target_max_S": 200.0,
            "annual_holding_rate": 0.18,
            "stockout_penalty_cny_per_unit": 50.0,
        },
        {
            "facility_id": "PLT_01",
            "sku_id": "RM_01",
            "initial_on_hand": 160.0,
            "safety_stock_s": 80.0,
            "target_max_S": 160.0,
            "annual_holding_rate": 0.18,
            "stockout_penalty_cny_per_unit": 20.0,
        },
    ]
    expenses = [
        {"facility_id": "PLT_01", "expense_type": "otherCost", "value_cny": 720.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "PLT_01", "expense_type": "carryingCost", "value_cny": 0.36, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "otherCost", "value_cny": 360.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "carryingCost", "value_cny": 0.54, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        {"facility_id": "DC_01", "expense_type": "facilityCost", "value_cny": 0.72, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
    ]
    orders = []
    for day in range(HORIZON_DAYS):
        c_dt = HORIZON_START + timedelta(days=day)
        orders.append(
            {
                "trace_id": f"T8-ORD-{day + 1:03d}",
                "customer_id": "CUST_01",
                "sku_id": "FG_A",
                "order_qty": 40.0,
                "order_created_at": c_dt.isoformat(),
                "customer_due_at": (c_dt + timedelta(days=1)).isoformat(),
                "demand_wave": "BENCHMARK_RISK",
            }
        )

    scenario_payload = {
        "scenario_id": "BM_T8_Risk_Baseline",
        "description": "T8 风险分析4态概率断供对标基准（早停8天p=0.50 + 晚停12天p=0.50）",
        "path_co2_per_unit": {"TRUCK_5T_LTL": 0.00024},
        "events": [
            {
                "event_id": "EVT_T8_EARLY_STOP",
                "name": "T8_Early_Outage",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "PLT_01",
                "new_state": "Temporarily closed",
                "occurrence_type": "Date",
                "occurrence_at": (HORIZON_START + timedelta(days=20)).isoformat(),
                "probability": 0.50,
            },
            {
                "event_id": "EVT_T8_EARLY_OPEN",
                "name": "T8_Early_Recover",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "PLT_01",
                "new_state": "Open",
                "occurrence_type": "Delay",
                "delay_days": 8.0,
                "trigger": "T8_Early_Outage",
                "probability": 1.0,
            },
            {
                "event_id": "EVT_T8_LATE_STOP",
                "name": "T8_Late_Outage",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "PLT_01",
                "new_state": "Temporarily closed",
                "occurrence_type": "Date",
                "occurrence_at": (HORIZON_START + timedelta(days=48)).isoformat(),
                "probability": 0.50,
            },
            {
                "event_id": "EVT_T8_LATE_OPEN",
                "name": "T8_Late_Recover",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "PLT_01",
                "new_state": "Open",
                "occurrence_type": "Delay",
                "delay_days": 12.0,
                "trigger": "T8_Late_Outage",
                "probability": 1.0,
            },
        ],
    }

    return _write_case_package(
        cases_root / "bm_t8_risk_analysis",
        "bm_t8_risk_analysis",
        "T8 风险分析分布与双阈值恢复时间对标基准（30次复制，p=0.50×2 四态断供）",
        {
            "sites.csv": sites,
            "products.csv": products,
            "bom.csv": bom,
            "supply_edges.csv": supply_edges,
            "production_lines.csv": production_lines,
            "manufacturing_edges.csv": mfg_edges,
            "changeover_matrix.csv": changeover,
            "transport_lanes_and_rates.csv": lanes,
            "distribution_edges.csv": dist_edges,
            "inventory_policies.csv": inv_policies,
            "facility_expenses.csv": expenses,
            "customer_demand_orders.csv": orders,
        },
        scenario_payload,
    )


def build_all_benchmarks(root_dir: Path = ROOT_DIR) -> dict[str, dict[str, Path]]:
    """构建 T1–T5b 及 T7-LMO 全部基准案例包并导出严格同边界 ALX 输入工作簿。"""
    cases_root = root_dir / "cases" / "benchmarks"
    alx_root = root_dir / "output" / "alx" / "benchmarks"

    builders: tuple[tuple[str, Any, dict[str, Any], str], ...] = (
        ("bm_t1_single_chain", _build_t1_single_chain, {}, "bm_t1_single_chain_ALX_SIM.xlsx"),
        ("bm_t2_multi_route_failover", _build_t2_multi_route_failover, {}, "bm_t2_multi_route_failover_ALX_SIM.xlsx"),
        ("bm_t3_changeover_bottleneck", _build_t3_changeover_bottleneck, {}, "bm_t3_changeover_bottleneck_ALX_SIM.xlsx"),
        ("bm_t4_bom_shortage", _build_t4_bom_shortage, {}, "bm_t4_bom_shortage_ALX_SIM.xlsx"),
        ("bm_t5a_lost_sales", _build_t5a_lost_sales, {"benchmark_backorder_policy": "NotAllowed"}, "bm_t5a_lost_sales_ALX_SIM.xlsx"),
        ("bm_t5b_ftl_consolidation", _build_t5b_ftl_consolidation, {"benchmark_ftl_min_load_ratio": 0.7}, "bm_t5b_ftl_consolidation_ALX_SIM.xlsx"),
        ("bm_t7_lmo_vrp", _build_t7_lmo_vrp, {"benchmark_include_fleets": True}, "bm_t7_lmo_vrp_ALX_LMO.xlsx"),
        (
            "bm_t8_risk_analysis",
            _build_t8_risk_analysis,
            {"benchmark_backorder_policy": "NotAllowed", "benchmark_risk_replications": 30},
            "bm_t8_risk_analysis_ALX_RISK.xlsx",
        ),
    )

    artifacts: dict[str, dict[str, Path]] = {}
    for bm_id, builder_fn, export_kw, xlsx_name in builders:
        case_dir = builder_fn(cases_root)
        bundle = load_case_scenario(case_dir, "baseline")
        alx_in = alx_root / bm_id / "input" / xlsx_name
        alx_out = alx_root / bm_id / "alx_output"
        alx_out.mkdir(parents=True, exist_ok=True)
        tpl_path = root_dir / "data" / "alx_export_template" / "sim" / "带产线切换的太阳能板生产.xlsx"
        if not tpl_path.is_file():
            tpl_path = TPL_PATH
        export_case_to_alx_excel(
            bundle,
            alx_in,
            template_path=tpl_path,
            benchmark_strict=True,
            **export_kw,
        )
        artifacts[bm_id] = {
            "case_dir": case_dir,
            "alx_input": alx_in,
            "alx_output_dir": alx_out,
        }
    return artifacts


def build_all_t1_to_t3_benchmarks(root_dir: Path = ROOT_DIR) -> dict[str, dict[str, Path]]:
    """兼容旧调用：构建基准包并返回 T1–T3 映射。"""
    all_art = build_all_benchmarks(root_dir)
    return {
        k: all_art[k]
        for k in ("bm_t1_single_chain", "bm_t2_multi_route_failover", "bm_t3_changeover_bottleneck")
    }


def main() -> None:
    artifacts = build_all_benchmarks(ROOT_DIR)
    print("=== T1-T5b 基准案例与严格对标 ALX 工作簿生成完成 ===")
    for bm_id, info in artifacts.items():
        print(f"  {bm_id}:")
        print(f"    案例目录: {info['case_dir']}")
        print(f"    ALX导入:  {info['alx_input']}")
        print(f"    结果目录: {info['alx_output_dir']}")


if __name__ == "__main__":
    main()
