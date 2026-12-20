"""生成 Anylo 阶段 1 示例案例数据，并调用通用引擎导出到 cases/ 与 data/。

规模：20 个供应商 × 2 座工厂 × 3 座区域 DC × 5 家客户 × 6 个成品 SKU（+ 10 种原材料）× 24 周
（2027-01-04 至 2027-06-20，共 168 天，360 笔订单）。
本脚本仅负责构建示例数据与声明式案例包 ``cases/examples/sandbox_24w/``，
所有 Excel 导出与场景派生均委托给案例无关的 ``engine.scenario_loader`` 与 ``engine.exporters.alx_excel``。
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.exporters.alx_excel import export_case_to_alx_excel  # noqa: E402
from engine.scenario_loader import convert_legacy_to_graph_edges, load_case_scenario  # noqa: E402

SEED = 202701
TZ_SHANGHAI = timezone(timedelta(hours=8))
RUN_ID = "RUN_BASE_2027W01_W24"
SCENARIO_ID = "SANDBOX_BASE_V2"
HORIZON_WEEKS = 24
CNY_PER_USD = 7.2
BASE_MONDAY = datetime(2027, 1, 4, 8, 0, tzinfo=TZ_SHANGHAI)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _build_sites() -> list[dict]:
    """构建 20 供应商 + 2 工厂 + 3 DC + 5 客户，共 30 个节点。"""
    sites: list[dict] = []
    supplier_hubs = [
        ("昆山精密件", "昆山", "江苏", 31.3856, 120.9807),
        ("无锡电子材", "无锡", "江苏", 31.4912, 120.3119),
        ("常州标准件", "常州", "江苏", 31.8107, 119.9736),
        ("宁波结构件", "宁波", "浙江", 29.8683, 121.5440),
        ("杭州传感件", "杭州", "浙江", 30.2741, 120.1551),
        ("嘉兴包材厂", "嘉兴", "浙江", 30.7522, 120.7509),
        ("南通金属件", "南通", "江苏", 31.9802, 120.8943),
        ("唐山基础件", "唐山", "河北", 39.6309, 118.1802),
        ("廊坊组件厂", "廊坊", "河北", 39.5380, 116.6838),
        ("沧州五金厂", "沧州", "河北", 38.3044, 116.8388),
        ("青岛胶粘剂", "青岛", "山东", 36.0671, 120.3826),
        ("济南动力件", "济南", "山东", 36.6512, 117.1201),
        ("保定轻工材", "保定", "河北", 38.8740, 115.4646),
        ("黄石机电件", "黄石", "湖北", 30.2000, 115.0389),
        ("襄阳铸造件", "襄阳", "湖北", 32.0089, 112.1224),
        ("长沙控制件", "长沙", "湖南", 28.2282, 112.9388),
        ("合肥高分子", "合肥", "安徽", 31.8206, 117.2272),
        ("芜湖线束厂", "芜湖", "安徽", 31.3529, 118.4329),
        ("佛山表面材", "佛山", "广东", 23.0215, 113.1214),
        ("东莞连接器", "东莞", "广东", 23.0205, 113.7518),
    ]
    for idx, (label, city, region, lat, lon) in enumerate(supplier_hubs, 1):
        sites.append(
            {
                "site_id": f"SUP_{idx:02d}",
                "site_name": f"供应商-{idx:02d}-{label}",
                "site_type": "SUPPLIER",
                "latitude": lat,
                "longitude": lon,
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"shipping": "07:00-19:00"}, ensure_ascii=False),
                "dock_gates_count": 2,
                "city": city,
                "region": region,
                "country": "China",
            }
        )

    sites.extend(
        [
            {
                "site_id": "PLT_SZ",
                "site_name": "苏州制造工厂",
                "site_type": "FACTORY",
                "latitude": 31.3041,
                "longitude": 120.5954,
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"production": "06:00-22:00", "loading": "07:00-21:00"}, ensure_ascii=False),
                "dock_gates_count": 4,
                "city": "Suzhou",
                "region": "Jiangsu",
                "country": "China",
            },
            {
                "site_id": "PLT_TJ",
                "site_name": "天津制造工厂",
                "site_type": "FACTORY",
                "latitude": 39.0842,
                "longitude": 117.2010,
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"production": "06:00-22:00", "loading": "07:00-21:00"}, ensure_ascii=False),
                "dock_gates_count": 3,
                "city": "Tianjin",
                "region": "Tianjin",
                "country": "China",
            },
            {
                "site_id": "DC_SH",
                "site_name": "上海华东枢纽仓",
                "site_type": "DC",
                "latitude": 31.2304,
                "longitude": 121.4737,
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"receiving": "06:00-20:00", "shipping": "07:00-18:00"}, ensure_ascii=False),
                "dock_gates_count": 4,
                "city": "Shanghai",
                "region": "Shanghai",
                "country": "China",
            },
            {
                "site_id": "DC_BJ",
                "site_name": "北京华北枢纽仓",
                "site_type": "DC",
                "latitude": 39.9042,
                "longitude": 116.4074,
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"receiving": "06:00-20:00", "shipping": "07:00-18:00"}, ensure_ascii=False),
                "dock_gates_count": 3,
                "city": "Beijing",
                "region": "Beijing",
                "country": "China",
            },
            {
                "site_id": "DC_WH",
                "site_name": "武汉华中分拨仓",
                "site_type": "DC",
                "latitude": 30.5928,
                "longitude": 114.3055,
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"receiving": "06:00-20:00", "shipping": "07:00-18:00"}, ensure_ascii=False),
                "dock_gates_count": 3,
                "city": "Wuhan",
                "region": "Hubei",
                "country": "China",
            },
        ]
    )

    customers_spec = [
        ("CUST_SH_01", "华东重点客户-01", "Shanghai", "Shanghai", 31.1850, 121.4120, "08:00-18:00", 2),
        ("CUST_SH_02", "华东重点客户-02", "Shanghai", "Shanghai", 31.2980, 121.5640, "09:00-16:30", 1),
        ("CUST_BJ_01", "华北重点客户-01", "Beijing", "Beijing", 39.8720, 116.3280, "08:00-18:00", 2),
        ("CUST_BJ_02", "华北重点客户-02", "Beijing", "Beijing", 39.9620, 116.5120, "09:00-16:30", 1),
        ("CUST_WH_01", "华中重点客户-01", "Wuhan", "Hubei", 30.5410, 114.3680, "08:30-17:00", 1),
    ]
    for cid, cname, city, region, lat, lon, window, gates in customers_spec:
        sites.append(
            {
                "site_id": cid,
                "site_name": cname,
                "site_type": "CUSTOMER",
                "latitude": lat,
                "longitude": lon,
                "timezone": "Asia/Shanghai",
                "open_hours_json": json.dumps({"receiving": window}, ensure_ascii=False),
                "dock_gates_count": gates,
                "city": city,
                "region": region,
                "country": "China",
            }
        )
    return sites


def _build_products() -> list[dict]:
    """构建 6 个成品 SKU 与 10 种原材料（共 16 个物料，统一 base_unit='pcs'）。"""
    finished = [
        {"sku_id": "SKU_A1", "sku_name": "标准箱装-A1", "product_family": "FAM_A", "base_unit": "pcs", "unit_weight_kg": 12.0, "unit_volume_m3": 0.045, "units_per_pallet": 40.0, "unit_value": 180.0},
        {"sku_id": "SKU_A2", "sku_name": "标准箱装-A2", "product_family": "FAM_A", "base_unit": "pcs", "unit_weight_kg": 14.0, "unit_volume_m3": 0.050, "units_per_pallet": 36.0, "unit_value": 210.0},
        {"sku_id": "SKU_B1", "sku_name": "重载桶装-B1", "product_family": "FAM_B", "base_unit": "pcs", "unit_weight_kg": 35.0, "unit_volume_m3": 0.065, "units_per_pallet": 20.0, "unit_value": 340.0},
        {"sku_id": "SKU_B2", "sku_name": "重载桶装-B2", "product_family": "FAM_B", "base_unit": "pcs", "unit_weight_kg": 40.0, "unit_volume_m3": 0.072, "units_per_pallet": 18.0, "unit_value": 390.0},
        {"sku_id": "SKU_C1", "sku_name": "定制小批-C1", "product_family": "FAM_C", "base_unit": "pcs", "unit_weight_kg": 8.5, "unit_volume_m3": 0.032, "units_per_pallet": 48.0, "unit_value": 520.0},
        {"sku_id": "SKU_C2", "sku_name": "定制小批-C2", "product_family": "FAM_C", "base_unit": "pcs", "unit_weight_kg": 9.5, "unit_volume_m3": 0.036, "units_per_pallet": 45.0, "unit_value": 580.0},
    ]
    raw_specs = [
        ("RM_01", "基材铝板-RM01", 2.4, 0.008, 120.0, 22.0),
        ("RM_02", "复合外壳-RM02", 1.8, 0.010, 100.0, 18.0),
        ("RM_03", "标准紧固件-RM03", 0.5, 0.002, 400.0, 8.0),
        ("RM_04", "密封垫圈-RM04", 0.6, 0.003, 320.0, 11.0),
        ("RM_05", "承重桶体-RM05", 6.5, 0.020, 48.0, 48.0),
        ("RM_06", "耐压阀门-RM06", 1.2, 0.004, 200.0, 32.0),
        ("RM_07", "防腐内衬-RM07", 2.0, 0.007, 150.0, 29.0),
        ("RM_08", "控制模组-RM08", 0.9, 0.004, 180.0, 95.0),
        ("RM_09", "专用线束-RM09", 0.7, 0.003, 240.0, 38.0),
        ("RM_10", "特种镀膜件-RM10", 1.4, 0.005, 160.0, 64.0),
    ]
    raw_materials = [
        {
            "sku_id": rid,
            "sku_name": rname,
            "product_family": "RAW_MAT",
            "base_unit": "pcs",
            "unit_weight_kg": wt,
            "unit_volume_m3": vol,
            "units_per_pallet": upp,
            "unit_value": val,
        }
        for rid, rname, wt, vol, upp, val in raw_specs
    ]
    return finished + raw_materials


def _build_bom_and_suppliers(products: list[dict]) -> tuple[pd.DataFrame, pd.DataFrame]:
    prod_val = {p["sku_id"]: float(p["unit_value"]) for p in products}
    bom_recipes = {
        "SKU_A1": [("RM_01", 1.0), ("RM_02", 1.0), ("RM_03", 2.0)],
        "SKU_A2": [("RM_01", 1.0), ("RM_02", 1.0), ("RM_04", 2.0)],
        "SKU_B1": [("RM_03", 2.0), ("RM_05", 1.0), ("RM_06", 1.0)],
        "SKU_B2": [("RM_04", 2.0), ("RM_05", 1.0), ("RM_07", 1.0)],
        "SKU_C1": [("RM_06", 1.0), ("RM_08", 1.0), ("RM_09", 2.0)],
        "SKU_C2": [("RM_07", 1.0), ("RM_09", 2.0), ("RM_10", 1.0)],
    }
    bom_rows = [
        {"bom_id": f"{fg_id}_BOM", "finished_sku_id": fg_id, "component_sku_id": comp_id, "component_qty": comp_qty}
        for fg_id, comps in bom_recipes.items()
        for comp_id, comp_qty in comps
    ]

    sup_rows: list[dict] = []
    for k in range(1, 11):
        rm_id = f"RM_{k:02d}"
        base_cost = prod_val[rm_id]
        sup_rows.append(
            {
                "supplier_id": f"SUP_{2 * k - 1:02d}",
                "raw_sku_id": rm_id,
                "supply_role": "PRIMARY",
                "lead_time_hours": 18.0 + (k % 3) * 4.0,
                "unit_cost_cny": base_cost,
                "reliability_pct": 97.5,
            }
        )
        sup_rows.append(
            {
                "supplier_id": f"SUP_{2 * k:02d}",
                "raw_sku_id": rm_id,
                "supply_role": "BACKUP",
                "lead_time_hours": 26.0 + (k % 3) * 4.0,
                "unit_cost_cny": round(base_cost * 1.06, 2),
                "reliability_pct": 98.5,
            }
        )
    return pd.DataFrame(bom_rows), pd.DataFrame(sup_rows)


def _build_raw_tables(sites: list[dict], products: list[dict]) -> dict[str, pd.DataFrame]:
    finished_products = [p for p in products if p["product_family"] != "RAW_MAT"]
    raw_materials = [p for p in products if p["product_family"] == "RAW_MAT"]
    bom_df, supplier_catalog_df = _build_bom_and_suppliers(products)

    production_lines = pd.DataFrame(
        [
            {"line_id": "LINE_SZ_1", "factory_id": "PLT_SZ", "line_name": "苏州一号高速线", "supported_families": "FAM_A;FAM_C", "daily_shift_hours": 16.0, "rate_units_per_hour": 140.0, "processing_cost_cny_per_unit": 14.0},
            {"line_id": "LINE_SZ_2", "factory_id": "PLT_SZ", "line_name": "苏州二号柔性线", "supported_families": "FAM_A;FAM_B;FAM_C", "daily_shift_hours": 16.0, "rate_units_per_hour": 110.0, "processing_cost_cny_per_unit": 16.5},
            {"line_id": "LINE_TJ_1", "factory_id": "PLT_TJ", "line_name": "天津一号标准线", "supported_families": "FAM_A;FAM_B", "daily_shift_hours": 16.0, "rate_units_per_hour": 130.0, "processing_cost_cny_per_unit": 13.5},
            {"line_id": "LINE_TJ_2", "factory_id": "PLT_TJ", "line_name": "天津二号柔性线", "supported_families": "FAM_B;FAM_C", "daily_shift_hours": 16.0, "rate_units_per_hour": 95.0, "processing_cost_cny_per_unit": 17.5},
        ]
    )

    co_rows: list[dict] = []
    for p_from in finished_products:
        for p_to in finished_products:
            if p_from["sku_id"] == p_to["sku_id"]:
                mins, cost = 0.0, 0.0
            elif p_from["product_family"] == p_to["product_family"]:
                mins, cost = 20.0, 450.0
            elif "FAM_C" in (p_from["product_family"], p_to["product_family"]):
                mins, cost = 105.0, 2100.0
            else:
                mins, cost = 65.0, 1300.0
            co_rows.append({"from_sku_id": p_from["sku_id"], "to_sku_id": p_to["sku_id"], "changeover_minutes": mins, "changeover_cost_cny": cost})
    changeover_matrix = pd.DataFrame(co_rows)

    lane_rows: list[dict] = []
    site_map = {s["site_id"]: s for s in sites}
    for s in sites:
        if s["site_type"] != "SUPPLIER":
            continue
        sid = s["site_id"]
        for fid in ("PLT_SZ", "PLT_TJ"):
            fac = site_map[fid]
            dlat = (float(s["latitude"]) - float(fac["latitude"])) * 111.0
            dlon = (float(s["longitude"]) - float(fac["longitude"])) * 95.0
            dist_km = round(max(45.0, (dlat**2 + dlon**2) ** 0.5 * 1.18), 1)
            lane_rows.append(
                {
                    "lane_id": f"LANE_{sid}_{fid}",
                    "origin_site_id": sid,
                    "dest_site_id": fid,
                    "transport_mode": "LTL",
                    "vehicle_type": "TRUCK_5T_LTL",
                    "rate_type": "PER_KG_WITH_MIN",
                    "distance_km": dist_km,
                    "capacity_weight_kg": 5000.0,
                    "capacity_volume_m3": 24.0,
                    "capacity_pallets": 10.0,
                    "min_charge_cny": 360.0,
                    "fixed_trip_cost_cny": 260.0,
                    "rate_per_km_cny": 3.4,
                    "rate_per_kg_cny": 0.42,
                    "transit_hours": round(2.0 + dist_km / 65.0, 2),
                    "cutoff_time_hhmm": "18:00",
                }
            )

    interplant_specs = [
        ("LANE_SZ_SH", "PLT_SZ", "DC_SH", "FIXED_PER_TRIP", 105.0, 1200.0, 1450.0, 0.0, 3.5),
        ("LANE_SZ_WH", "PLT_SZ", "DC_WH", "DISTANCE_AND_FIXED", 760.0, 3500.0, 1000.0, 6.2, 11.5),
        ("LANE_SZ_BJ", "PLT_SZ", "DC_BJ", "DISTANCE_AND_FIXED", 1120.0, 5200.0, 1200.0, 6.5, 16.0),
        ("LANE_TJ_BJ", "PLT_TJ", "DC_BJ", "FIXED_PER_TRIP", 135.0, 1350.0, 1600.0, 0.0, 4.0),
        ("LANE_TJ_WH", "PLT_TJ", "DC_WH", "DISTANCE_AND_FIXED", 1140.0, 5000.0, 1200.0, 6.4, 16.5),
        ("LANE_TJ_SH", "PLT_TJ", "DC_SH", "DISTANCE_AND_FIXED", 1080.0, 4900.0, 1200.0, 6.3, 15.5),
    ]
    for lid, org, dst, rtype, dist, min_c, fix_c, per_km, tr_h in interplant_specs:
        lane_rows.append(
            {
                "lane_id": lid,
                "origin_site_id": org,
                "dest_site_id": dst,
                "transport_mode": "FTL",
                "vehicle_type": "TRUCK_10T_FTL",
                "rate_type": rtype,
                "distance_km": dist,
                "capacity_weight_kg": 18000.0,
                "capacity_volume_m3": 68.0,
                "capacity_pallets": 32.0,
                "min_charge_cny": min_c,
                "fixed_trip_cost_cny": fix_c,
                "rate_per_km_cny": per_km,
                "rate_per_kg_cny": 0.0,
                "transit_hours": tr_h,
                "cutoff_time_hhmm": "19:00",
            }
        )

    rng = random.Random(SEED + 10)
    for s in sites:
        if s["site_type"] != "CUSTOMER":
            continue
        cid = s["site_id"]
        dc = "DC_SH" if "_SH_" in cid else ("DC_BJ" if "_BJ_" in cid else "DC_WH")
        dist_km = round(rng.uniform(14.0, 48.0), 1)
        lane_rows.append(
            {
                "lane_id": f"LANE_{dc}_{cid}",
                "origin_site_id": dc,
                "dest_site_id": cid,
                "transport_mode": "LTL",
                "vehicle_type": "VAN_3T_LM",
                "rate_type": "PER_KG_WITH_MIN",
                "distance_km": dist_km,
                "capacity_weight_kg": 2200.0,
                "capacity_volume_m3": 12.0,
                "capacity_pallets": 6.0,
                "min_charge_cny": 240.0,
                "fixed_trip_cost_cny": 180.0,
                "rate_per_km_cny": 2.2,
                "rate_per_kg_cny": 0.38,
                "transit_hours": round(0.8 + dist_km / 32.0, 2),
                "cutoff_time_hhmm": "17:00",
            }
        )
    transport_lanes = pd.DataFrame(lane_rows)

    inv_rows: list[dict] = []
    for dc in ("DC_SH", "DC_BJ", "DC_WH"):
        for p in finished_products:
            fam = p["product_family"]
            ss = 160.0 if fam == "FAM_A" else (110.0 if fam == "FAM_B" else 65.0)
            inv_rows.append(
                {
                    "facility_id": dc,
                    "sku_id": p["sku_id"],
                    "initial_on_hand": ss * 1.4,
                    "safety_stock_s": ss,
                    "target_max_S": ss * 2.6,
                    "annual_holding_rate": 0.18,
                    "stockout_penalty_cny_per_unit": round(p["unit_value"] * 0.25, 2),
                }
            )
    for fac in ("PLT_SZ", "PLT_TJ"):
        for rm in raw_materials:
            ss = 420.0 if rm["sku_id"] in ("RM_01", "RM_02", "RM_03", "RM_04", "RM_09") else 280.0
            inv_rows.append(
                {
                    "facility_id": fac,
                    "sku_id": rm["sku_id"],
                    "initial_on_hand": ss * 1.5,
                    "safety_stock_s": ss,
                    "target_max_S": ss * 2.5,
                    "annual_holding_rate": 0.16,
                    "stockout_penalty_cny_per_unit": round(rm["unit_value"] * 0.30, 2),
                }
            )
    inventory_policies = pd.DataFrame(inv_rows)

    facility_expenses = pd.DataFrame(
        [
            {"facility_id": "PLT_SZ", "expense_type": "otherCost", "value_cny": 1800.0, "time_unit": "day", "product_unit": None, "time_period": "(All periods)"},
            {"facility_id": "PLT_SZ", "expense_type": "carryingCost", "value_cny": 0.35, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            {"facility_id": "PLT_TJ", "expense_type": "otherCost", "value_cny": 1500.0, "time_unit": "day", "product_unit": None, "time_period": "(All periods)"},
            {"facility_id": "PLT_TJ", "expense_type": "carryingCost", "value_cny": 0.32, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            {"facility_id": "DC_SH", "expense_type": "otherCost", "value_cny": 950.0, "time_unit": "day", "product_unit": None, "time_period": "(All periods)"},
            {"facility_id": "DC_SH", "expense_type": "carryingCost", "value_cny": 0.45, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            {"facility_id": "DC_SH", "expense_type": "facilityCost", "value_cny": 0.65, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            {"facility_id": "DC_BJ", "expense_type": "otherCost", "value_cny": 880.0, "time_unit": "day", "product_unit": None, "time_period": "(All periods)"},
            {"facility_id": "DC_BJ", "expense_type": "carryingCost", "value_cny": 0.42, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            {"facility_id": "DC_BJ", "expense_type": "facilityCost", "value_cny": 0.60, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            {"facility_id": "DC_WH", "expense_type": "otherCost", "value_cny": 720.0, "time_unit": "day", "product_unit": None, "time_period": "(All periods)"},
            {"facility_id": "DC_WH", "expense_type": "carryingCost", "value_cny": 0.36, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
            {"facility_id": "DC_WH", "expense_type": "facilityCost", "value_cny": 0.52, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        ]
    )

    return {
        "production_lines": production_lines,
        "changeover_matrix": changeover_matrix,
        "transport_lanes_and_rates": transport_lanes,
        "inventory_policies": inventory_policies,
        "bom": bom_df,
        "supplier_catalog": supplier_catalog_df,
        "facility_expenses": facility_expenses,
    }


def _simulate_sandbox_records(
    sites: list[dict],
    products: list[dict],
    raw_tables: dict[str, pd.DataFrame],
) -> dict[str, pd.DataFrame]:
    """模拟 24 周 360 笔客户订单的全链路四段流转与 4 类跨层联动事件。"""
    rng = random.Random(SEED + 99)
    customers = [s for s in sites if s["site_type"] == "CUSTOMER"]
    finished_products = [p for p in products if p["product_family"] != "RAW_MAT"]
    sku_ids = [p["sku_id"] for p in finished_products]
    sku_weights = [0.28, 0.24, 0.18, 0.14, 0.09, 0.07]

    lanes_df = raw_tables["transport_lanes_and_rates"]
    lane_map = {(r["origin_site_id"], r["dest_site_id"]): r for _, r in lanes_df.iterrows()}
    co_df = raw_tables["changeover_matrix"]
    co_map = {(r["from_sku_id"], r["to_sku_id"]): float(r["changeover_minutes"]) for _, r in co_df.iterrows()}
    lines_df = raw_tables["production_lines"]
    line_rate = {r["line_id"]: float(r["rate_units_per_hour"]) for _, r in lines_df.iterrows()}

    orders_rows: list[dict] = []
    ppo_rows: list[dict] = []
    wo_fb_rows: list[dict] = []
    flow_rows: list[dict] = []
    lm_rows: list[dict] = []
    raw_demand_rows: list[dict] = []

    line_last_sku = {"LINE_SZ_1": "SKU_A1", "LINE_SZ_2": "SKU_B1", "LINE_TJ_1": "SKU_A2", "LINE_TJ_2": "SKU_B2"}
    line_cap_loss = {
        (lid, f"W{wk:02d}"): {"co_hours": 0.0, "dt_hours": 6.0 if (lid == "LINE_SZ_1" and wk == 6) else 0.0}
        for lid in line_rate
        for wk in range(1, HORIZON_WEEKS + 1)
    }

    order_seq = 0
    for wk in range(1, HORIZON_WEEKS + 1):
        week_start = BASE_MONDAY + timedelta(days=(wk - 1) * 7)
        for slot in range(3):
            day_idx = (slot * 2) % 7
            day_dt = week_start + timedelta(days=day_idx)
            for cust in customers:
                order_seq += 1
                tid = f"TRC-{wk:02d}-{order_seq:04d}"
                wo_id = f"WO-{wk:02d}-{order_seq:04d}"
                flow_id = f"FLW-{wk:02d}-{order_seq:04d}"

                cid = cust["site_id"]
                dc = "DC_SH" if "_SH_" in cid else ("DC_BJ" if "_BJ_" in cid else "DC_WH")
                demand_wave = "W12_EAST_SURGE" if (wk == 12 and dc == "DC_SH") else "NORMAL"
                if wk == 6 and slot == 1 and cid == "CUST_SH_01":
                    sku = "SKU_A1"
                elif order_seq <= 6:
                    sku = sku_ids[order_seq - 1]
                else:
                    sku = rng.choices(sku_ids, weights=sku_weights, k=1)[0]

                base_qty = 180.0 if sku.startswith("SKU_A") else (110.0 if sku.startswith("SKU_B") else 55.0)
                if demand_wave == "W12_EAST_SURGE":
                    base_qty *= 1.35
                qty = float(round(base_qty * rng.uniform(0.85, 1.20)))

                created_at = day_dt + timedelta(hours=rng.randint(0, 4), minutes=rng.choice([0, 15, 30, 45]))
                due_hours = 36 if dc != "DC_WH" else 46
                customer_due_at = created_at + timedelta(hours=due_hours)

                if dc == "DC_SH":
                    factory = "PLT_SZ"
                elif dc == "DC_BJ":
                    factory = "PLT_TJ"
                else:
                    factory = "PLT_SZ" if (sku.startswith("SKU_A") or sku.startswith("SKU_C")) else "PLT_TJ"

                if factory == "PLT_SZ":
                    if wk == 6 and slot == 1 and cid == "CUST_SH_01":
                        line_id = "LINE_SZ_1"
                    else:
                        line_id = "LINE_SZ_1" if (sku.startswith("SKU_A") or sku.startswith("SKU_C")) and order_seq % 2 == 0 else "LINE_SZ_2"
                else:
                    line_id = "LINE_TJ_1" if not sku.startswith("SKU_C") else "LINE_TJ_2"

                inter_lane = lane_map[(factory, dc)]
                lm_lane = lane_map[(dc, cid)]
                inter_transit_h = float(inter_lane["transit_hours"])
                lm_transit_h = float(lm_lane["transit_hours"])

                earliest_start_at = created_at + timedelta(hours=2)
                if dc != "DC_WH" and (created_at.hour <= 9 and demand_wave == "NORMAL"):
                    target_dispatch_day = created_at.replace(hour=17, minute=0, second=0, microsecond=0)
                else:
                    target_dispatch_day = (created_at + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)

                if demand_wave == "W12_EAST_SURGE" or order_seq % 5 == 0:
                    target_dispatch_day = created_at.replace(hour=17, minute=0, second=0, microsecond=0)
                    customer_due_at = target_dispatch_day + timedelta(hours=8)

                raw_shopfloor_due = target_dispatch_day - timedelta(hours=inter_transit_h + 2.5)
                shopfloor_due_at = max(raw_shopfloor_due, earliest_start_at + timedelta(hours=1))

                prev_sku = line_last_sku[line_id]
                co_mins = co_map[(prev_sku, sku)]
                line_last_sku[line_id] = sku
                line_cap_loss[(line_id, f"W{wk:02d}")]["co_hours"] += co_mins / 60.0

                queue_mins = float(rng.randint(15, 75))
                reason = "NONE"
                extra_delay_mins = 0.0

                if wk == 6 and slot == 1 and line_id == "LINE_SZ_1":
                    reason = "BREAKDOWN"
                    extra_delay_mins = 360.0
                    queue_mins += 120.0
                elif demand_wave == "W12_EAST_SURGE":
                    reason = "WIP_BLOCK"
                    extra_delay_mins = float(rng.randint(120, 300))
                    queue_mins += 90.0
                elif wk == 18 and factory == "PLT_SZ" and sku in ("SKU_A1", "SKU_A2"):
                    reason = "MATERIAL_SHORT"
                    extra_delay_mins = float(rng.randint(180, 320))
                    queue_mins += 60.0
                elif co_mins >= 60.0:
                    reason = "CHANGEOVER"

                proc_mins = (qty / line_rate[line_id]) * 60.0
                actual_start_at = earliest_start_at + timedelta(minutes=queue_mins + co_mins)
                actual_finish_at = actual_start_at + timedelta(minutes=proc_mins + extra_delay_mins)
                wo_delay_mins = round((actual_finish_at - shopfloor_due_at).total_seconds() / 60.0, 2)

                depart_wait_h = 1.5 if reason == "NONE" else 3.0
                depart_at = actual_finish_at + timedelta(hours=depart_wait_h)
                arrive_at = depart_at + timedelta(hours=inter_transit_h)
                dc_sort_h = 2.0 if reason in ("NONE", "CHANGEOVER") else 3.5
                dc_ready_at = arrive_at + timedelta(hours=dc_sort_h)
                stockout_flag = reason in ("BREAKDOWN", "WIP_BLOCK", "MATERIAL_SHORT") or (dc_ready_at > target_dispatch_day)

                cut_off_at = target_dispatch_day
                missed_cutoff = dc_ready_at > cut_off_at
                gate_wait_mins = float(rng.randint(25, 65) if dc == "DC_SH" else rng.randint(10, 35))
                if not missed_cutoff:
                    planned_depart_at = cut_off_at + timedelta(minutes=30 + gate_wait_mins)
                    ship_day_str = cut_off_at.strftime("%Y%m%d")
                else:
                    next_wave = cut_off_at + timedelta(days=1)
                    while next_wave + timedelta(minutes=30) < dc_ready_at:
                        next_wave += timedelta(days=1)
                    planned_depart_at = max(
                        dc_ready_at + timedelta(minutes=gate_wait_mins),
                        next_wave + timedelta(minutes=30 + gate_wait_mins),
                    )
                    ship_day_str = planned_depart_at.strftime("%Y%m%d")

                actual_delivery_at = planned_depart_at + timedelta(hours=lm_transit_h)
                late_mins = round(max(0.0, (actual_delivery_at - customer_due_at).total_seconds() / 60.0), 2)
                shipment_id = f"SHP-{dc}-{ship_day_str}-W1"

                raw_demand_rows.append({"trace_id": tid, "customer_id": cid, "sku_id": sku, "order_qty": qty, "order_created_at": _iso(created_at), "customer_due_at": _iso(customer_due_at), "demand_wave": demand_wave})
                orders_rows.append({"trace_id": tid, "customer_id": cid, "sku_id": sku, "order_qty": qty, "order_created_at": _iso(created_at), "customer_due_at": _iso(customer_due_at), "scenario_id": SCENARIO_ID})
                ppo_rows.append({"run_id": RUN_ID, "wo_id": wo_id, "trace_id": tid, "factory_id": factory, "sku_id": sku, "planned_qty": qty, "earliest_start_at": _iso(earliest_start_at), "shopfloor_due_at": _iso(shopfloor_due_at), "priority": 10 if demand_wave == "W12_EAST_SURGE" else 50, "iteration_round": 0})
                wo_fb_rows.append({"run_id": RUN_ID, "wo_id": wo_id, "trace_id": tid, "adapter_level": "L1_PYTHON", "actual_start_at": _iso(actual_start_at), "actual_finish_at": _iso(actual_finish_at), "completed_qty": qty, "changeover_minutes": co_mins, "queue_wait_minutes": queue_mins, "delay_minutes": wo_delay_mins, "delay_reason_code": reason})
                flow_rows.append({"run_id": RUN_ID, "flow_id": flow_id, "trace_id": tid, "origin_site_id": factory, "dest_site_id": dc, "sku_id": sku, "shipped_qty": qty, "transport_mode": "FTL", "depart_at": _iso(depart_at), "arrive_at": _iso(arrive_at), "dc_ready_at": _iso(dc_ready_at), "stockout_flag": stockout_flag})
                lm_rows.append({"run_id": RUN_ID, "shipment_id": shipment_id, "trace_id": tid, "dc_site_id": dc, "customer_id": cid, "vehicle_type": str(lm_lane["vehicle_type"]), "cut_off_at": _iso(cut_off_at), "gate_wait_minutes": gate_wait_mins, "planned_depart_at": _iso(planned_depart_at), "actual_delivery_at": _iso(actual_delivery_at), "missed_cutoff_flag": missed_cutoff, "late_minutes": late_mins})

    cap_rows: list[dict] = []
    for _, lrow in lines_df.iterrows():
        lid = lrow["line_id"]
        fid = lrow["factory_id"]
        nominal = float(lrow["daily_shift_hours"]) * 7.0
        for wk in range(1, HORIZON_WEEKS + 1):
            pid = f"W{wk:02d}"
            loss = line_cap_loss[(lid, pid)]
            co_h = round(min(max(loss["co_hours"], 0.4), nominal * 0.35), 2)
            dt_h = round(loss["dt_hours"], 2)
            eff = round(max(0.1, (nominal - co_h - dt_h) / nominal), 4)
            cap_rows.append({"run_id": RUN_ID, "factory_id": fid, "period_id": pid, "line_or_family_id": lid, "nominal_cap_hours": nominal, "changeover_loss_hours": co_h, "downtime_loss_hours": dt_h, "effective_cap_ratio": eff})

    canonical_site_cols = ["site_id", "site_name", "site_type", "latitude", "longitude", "timezone", "open_hours_json", "dock_gates_count"]
    return {
        "raw_demand": pd.DataFrame(raw_demand_rows),
        "sites": pd.DataFrame(sites)[canonical_site_cols],
        "sites_full": pd.DataFrame(sites),
        "products": pd.DataFrame(products),
        "orders_trace": pd.DataFrame(orders_rows),
        "plant_production_orders": pd.DataFrame(ppo_rows),
        "shopfloor_wo_feedback": pd.DataFrame(wo_fb_rows),
        "shopfloor_capacity_feedback": pd.DataFrame(cap_rows),
        "interplant_and_dc_flows": pd.DataFrame(flow_rows),
        "lastmile_schedule_and_constraints": pd.DataFrame(lm_rows),
    }


def _write_case_package(
    case_dir: Path,
    sim: dict[str, pd.DataFrame],
    raw_tables: dict[str, pd.DataFrame],
) -> None:
    """将示例数据写入标准声明式案例包 ``cases/examples/sandbox_24w/``。"""
    base_dir = case_dir / "base"
    scen_dir = case_dir / "scenarios"
    base_dir.mkdir(parents=True, exist_ok=True)
    scen_dir.mkdir(parents=True, exist_ok=True)

    manifest = {
        "case_id": "sandbox_24w",
        "description": "Anylo Phase-1 Cross-Layer Sandbox (20 Suppliers x 2 Factories x 3 DCs x 5 Customers x 6 SKUs + 10 Raw Materials x 24 Weeks)",
        "scenario_version": "3.4.3",
        "scenario_type": "SIM",
        "horizon_start": "2027-01-04T00:00:00",
        "horizon_weeks": HORIZON_WEEKS,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": CNY_PER_USD,
        "default_country": "China",
        "alx_template_path": "data/alx_export_template/sim/带产线切换的太阳能板生产.xlsx",
    }
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8")

    sim["sites_full"].to_csv(base_dir / "sites.csv", index=False, encoding="utf-8-sig")
    sim["products"].to_csv(base_dir / "products.csv", index=False, encoding="utf-8-sig")
    raw_tables["bom"].to_csv(base_dir / "bom.csv", index=False, encoding="utf-8-sig")
    raw_tables["production_lines"].to_csv(base_dir / "production_lines.csv", index=False, encoding="utf-8-sig")
    raw_tables["changeover_matrix"].to_csv(base_dir / "changeover_matrix.csv", index=False, encoding="utf-8-sig")
    raw_tables["transport_lanes_and_rates"].to_csv(base_dir / "transport_lanes_and_rates.csv", index=False, encoding="utf-8-sig")
    raw_tables["inventory_policies"].to_csv(base_dir / "inventory_policies.csv", index=False, encoding="utf-8-sig")
    raw_tables["facility_expenses"].to_csv(base_dir / "facility_expenses.csv", index=False, encoding="utf-8-sig")
    sim["raw_demand"].to_csv(base_dir / "customer_demand_orders.csv", index=False, encoding="utf-8-sig")

    sup_edges, mfg_edges, dist_edges = convert_legacy_to_graph_edges(
        sim["sites_full"],
        sim["products"],
        raw_tables["bom"],
        raw_tables["supplier_catalog"],
        raw_tables["production_lines"],
        pd.DataFrame(columns=["destination_id", "sku_id", "sourcing_type", "source_ids"]),
        raw_tables["transport_lanes_and_rates"],
    )
    sup_edges.to_csv(base_dir / "supply_edges.csv", index=False, encoding="utf-8-sig")
    mfg_edges.to_csv(base_dir / "manufacturing_edges.csv", index=False, encoding="utf-8-sig")
    dist_edges.to_csv(base_dir / "distribution_edges.csv", index=False, encoding="utf-8-sig")

    baseline_overlay = {
        "scenario_id": "Anylo_Sandbox_24W_SIM",
        "description": "常态基线（含 W12 华东需求脉冲 1.35x 与站点全成本，无外部断链冲击）",
        "period_demand_multipliers": {"W12": 1.35},
        "path_co2_per_unit": {"TRUCK_10T_FTL": 0.00018, "TRUCK_5T_LTL": 0.00024, "VAN_3T_LM": 0.00032},
    }
    shock_events = [
        {
            "event_id": "EVT_W06_PLT_SZ_STOP",
            "name": "W06苏州工厂临时停机",
            "event_type": "FacilityStateChange",
            "target_kind": "Object",
            "target_object": "PLT_SZ",
            "new_state": "Temporarily closed",
            "occurrence_type": "Date",
            "occurrence_at": "2027-02-10T00:00:00",
            "probability": 1.0,
        },
        {
            "event_id": "EVT_W06_PLT_SZ_OPEN",
            "name": "W06苏州工厂恢复运行",
            "event_type": "FacilityStateChange",
            "target_kind": "Object",
            "target_object": "PLT_SZ",
            "new_state": "Open",
            "occurrence_type": "Delay",
            "delay_days": 2.0,
            "trigger": "W06苏州工厂临时停机",
            "probability": 1.0,
        },
        {
            "event_id": "EVT_W18_SUP01_STOP",
            "name": "W18主供应商断供",
            "event_type": "FacilityStateChange",
            "target_kind": "Object",
            "target_object": "SUP_01",
            "new_state": "Temporarily closed",
            "occurrence_type": "Date",
            "occurrence_at": "2027-05-03T00:00:00",
            "probability": 1.0,
        },
        {
            "event_id": "EVT_W18_SUP01_OPEN",
            "name": "W18主供应商恢复供货",
            "event_type": "FacilityStateChange",
            "target_kind": "Object",
            "target_object": "SUP_01",
            "new_state": "Open",
            "occurrence_type": "Delay",
            "delay_days": 5.0,
            "trigger": "W18主供应商断供",
            "probability": 1.0,
        },
    ]
    shock_overlay = {
        "scenario_id": "Anylo_Sandbox_24W_Shock",
        "description": "跨层冲击情景（W06 苏州厂停机 2 天 + W18 SUP_01 断供 5 天 + W12 华东需求 1.35x）",
        "period_demand_multipliers": {"W12": 1.35},
        "path_co2_per_unit": {"TRUCK_10T_FTL": 0.00018, "TRUCK_5T_LTL": 0.00024, "VAN_3T_LM": 0.00032},
        "events": shock_events,
    }
    mitigation_overlay = {
        "scenario_id": "Anylo_Sandbox_24W_Mitigation",
        "description": "抗冲击缓解情景（DC 安全库存/上限 +35% 且快速换型将换型耗时降至 0.75x）",
        "period_demand_multipliers": {"W12": 1.35},
        "inventory_multipliers": [
            {
                "site_type": "DC",
                "safety_stock_multiplier": 1.35,
                "target_max_multiplier": 1.35,
                "initial_on_hand_multiplier": 1.25,
            }
        ],
        "changeover_time_multiplier": 0.75,
        "path_co2_per_unit": {"TRUCK_10T_FTL": 0.00018, "TRUCK_5T_LTL": 0.00024, "VAN_3T_LM": 0.00032},
        "events": shock_events,
    }
    (scen_dir / "baseline.yaml").write_text(yaml.safe_dump(baseline_overlay, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (scen_dir / "shock_disruption.yaml").write_text(yaml.safe_dump(shock_overlay, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (scen_dir / "mitigation_buffer.yaml").write_text(yaml.safe_dump(mitigation_overlay, allow_unicode=True, sort_keys=False), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 Anylo 示例沙盘数据集与 cases/examples/sandbox_24w 案例包")
    parser.add_argument("--data-dir", type=Path, default=Path("data"), help="数据根目录（默认 data）")
    parser.add_argument("--case-dir", type=Path, default=Path("cases/examples/sandbox_24w"), help="声明式案例包目录")
    parser.add_argument("--overwrite-raw", action="store_true", help="显式允许覆盖已存在的 data/raw 文件")
    args = parser.parse_args()

    raw_dir = args.data_dir / "raw"
    canonical_dir = args.data_dir / "canonical"
    exchange_dir = Path("output") / "alx" / "sandbox_24w" / "inputs" / "sim"
    raw_dir.mkdir(parents=True, exist_ok=True)
    canonical_dir.mkdir(parents=True, exist_ok=True)
    exchange_dir.mkdir(parents=True, exist_ok=True)

    existing_raw = [p for p in raw_dir.iterdir() if p.is_file()]
    if existing_raw and not args.overwrite_raw:
        raise SystemExit(
            f"保护红线拦截：{raw_dir} 已包含 {len(existing_raw)} 个原始文件。如确需重建请传 --overwrite-raw。"
        )

    sites = _build_sites()
    products = _build_products()
    raw_tables = _build_raw_tables(sites, products)
    sim = _simulate_sandbox_records(sites, products, raw_tables)

    config_json = {
        "scenario_id": SCENARIO_ID,
        "run_id": RUN_ID,
        "seed": SEED,
        "horizon_weeks": HORIZON_WEEKS,
        "horizon_start": "2027-01-04T00:00:00+08:00",
        "horizon_end": "2027-06-20T23:59:59+08:00",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": CNY_PER_USD,
        "timezone": "Asia/Shanghai",
        "scale": {
            "suppliers": 20,
            "factories": 2,
            "dcs": 3,
            "customers": 5,
            "finished_skus": 6,
            "raw_materials": 10,
            "weeks": HORIZON_WEEKS,
            "orders": len(sim["orders_trace"]),
        },
        "shock_events": [
            {"id": "W06_LINE_BREAKDOWN", "factory": "PLT_SZ", "line": "LINE_SZ_1", "downtime_hours": 6.0},
            {"id": "W12_EAST_DEMAND_SURGE", "region": "DC_SH", "multiplier": 1.35},
            {"id": "W18_SUP_RM01_DELAY", "supplier": "SUP_01", "raw_sku": "RM_01", "target_factory": "PLT_SZ"},
        ],
    }
    (raw_dir / "sandbox_config.json").write_text(json.dumps(config_json, ensure_ascii=False, indent=2), encoding="utf-8")
    raw_tables["production_lines"].to_csv(raw_dir / "production_lines.csv", index=False, encoding="utf-8-sig")
    raw_tables["changeover_matrix"].to_csv(raw_dir / "changeover_matrix.csv", index=False, encoding="utf-8-sig")
    raw_tables["transport_lanes_and_rates"].to_csv(raw_dir / "transport_lanes_and_rates.csv", index=False, encoding="utf-8-sig")
    raw_tables["inventory_policies"].to_csv(raw_dir / "inventory_policies.csv", index=False, encoding="utf-8-sig")
    raw_tables["bom"].to_csv(raw_dir / "bom.csv", index=False, encoding="utf-8-sig")
    raw_tables["supplier_catalog"].to_csv(raw_dir / "supplier_catalog.csv", index=False, encoding="utf-8-sig")
    sim["raw_demand"].to_csv(raw_dir / "customer_demand_orders.csv", index=False, encoding="utf-8-sig")

    canonical_map = {
        "sites.csv": sim["sites"],
        "products.csv": sim["products"],
        "orders_trace.csv": sim["orders_trace"],
        "plant_production_orders.csv": sim["plant_production_orders"],
        "shopfloor_wo_feedback.csv": sim["shopfloor_wo_feedback"],
        "shopfloor_capacity_feedback.csv": sim["shopfloor_capacity_feedback"],
        "interplant_and_dc_flows.csv": sim["interplant_and_dc_flows"],
        "lastmile_schedule_and_constraints.csv": sim["lastmile_schedule_and_constraints"],
    }
    for fname, df in canonical_map.items():
        df.to_csv(canonical_dir / fname, index=False, encoding="utf-8-sig")

    _write_case_package(args.case_dir, sim, raw_tables)

    bundle = load_case_scenario(args.case_dir, "baseline")
    excel_path = exchange_dir / "baseline.xlsx"
    export_case_to_alx_excel(bundle, excel_path)

    print(
        f"生成完成: raw(8文件) -> {raw_dir}, canonical(8文件) -> {canonical_dir}, "
        f"case包 -> {args.case_dir}, excel(74 Sheets) -> {excel_path}"
    )


if __name__ == "__main__":
    main()
