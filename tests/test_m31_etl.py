"""阶段 3 M3.1 验收测试：声明式脏数据 ETL、多表装配、两级单位换算与零静默丢失审计。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import yaml

from engine.etl import (
    EtlMappingConfig,
    run_etl_pipeline,
)
from engine.scenario_loader import load_case_scenario
from engine.storage import load_bundle_from_db, sync_case_to_db


def test_etl_joins_glob_two_tier_units_and_dirty_audit(tmp_path: Path) -> None:
    """验证 glob 分片、订单头/行 Join、两级单位换算、5 类脏数据隔离与规范库衔接。"""
    raw_dir = tmp_path / "erp_raw"
    raw_dir.mkdir(parents=True)

    # 城市坐标参考词典
    pd.DataFrame(
        [{"city": "Suzhou", "latitude": 31.3041, "longitude": 120.5954}]
    ).to_csv(raw_dir / "geo_dict.csv", index=False)

    # 1. 节点表（含行业扩展列 temp_zone/service_tier、缺失但可补齐坐标、完全无法补齐坐标）
    pd.DataFrame(
        [
            {"node_code": "S_01", "node_name": "Sup 1", "role": "SUPPLIER", "lat": 31.4, "lon": 120.9, "city": "Kunshan", "service_tier": "STD"},
            {"node_code": "F_01", "node_name": "Fac SZ", "role": "FACTORY", "lat": None, "lon": None, "city": "Suzhou", "service_tier": "STD"},
            {"node_code": "D_01", "node_name": "DC SH", "role": "DC", "lat": 31.23, "lon": 121.47, "city": "Shanghai", "service_tier": "COLD"},
            {"node_code": "C_01", "node_name": "Cust 1", "role": "CUSTOMER", "lat": 31.18, "lon": 121.41, "city": "Shanghai", "service_tier": "KA"},
            {"node_code": "C_BAD", "node_name": "Bad Coord", "role": "CUSTOMER", "lat": 0.0, "lon": 0.0, "city": "Nowhere", "service_tier": "STD"},
        ]
    ).to_csv(raw_dir / "sites.csv", index=False)

    # 2. 物料表（含冷链温层扩展列 temp_zone）
    pd.DataFrame(
        [
            {"sku_id": "ITEM_A", "sku_name": "Item A", "product_family": "FAM_1", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 40.0, "unit_value": 100.0, "temp_zone": "CHILLED"},
            {"sku_id": "ITEM_B", "sku_name": "Item B", "product_family": "FAM_1", "base_unit": "pcs", "unit_weight_kg": 3.0, "unit_volume_m3": 0.02, "units_per_pallet": 30.0, "unit_value": 150.0, "temp_zone": "FROZEN"},
            {"sku_id": "ITEM_C", "sku_name": "Item C", "product_family": "FAM_2", "base_unit": "pcs", "unit_weight_kg": 1.5, "unit_volume_m3": 0.01, "units_per_pallet": 50.0, "unit_value": 80.0, "temp_zone": "AMBIENT"},
            {"sku_id": "RAW_1", "sku_name": "Raw 1", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 0.5, "unit_volume_m3": 0.002, "units_per_pallet": 200.0, "unit_value": 20.0, "temp_zone": "AMBIENT"},
        ]
    ).to_csv(raw_dir / "products.csv", index=False)

    # 3. BOM 表（含 1 条合法、1 条自循环、1 条孤儿原料）
    pd.DataFrame(
        [
            {"bom_id": "B_A", "finished_sku_id": "ITEM_A", "component_sku_id": "RAW_1", "component_qty": 2.0},
            {"bom_id": "B_CYC", "finished_sku_id": "ITEM_B", "component_sku_id": "ITEM_B", "component_qty": 1.0},
            {"bom_id": "B_ORP", "finished_sku_id": "ITEM_C", "component_sku_id": "RAW_GHOST", "component_qty": 1.0},
        ]
    ).to_csv(raw_dir / "bom.csv", index=False)

    pd.DataFrame(
        [{"supplier_id": "S_01", "raw_sku_id": "RAW_1", "supply_role": "PRIMARY", "lead_time_hours": 12.0, "unit_cost_cny": 3.0, "ccy": "USD", "reliability_pct": 99.0}]
    ).to_csv(raw_dir / "suppliers.csv", index=False)

    pd.DataFrame(
        [{"line_id": "L_1", "factory_id": "F_01", "line_name": "Main", "supported_families": "FAM_1;FAM_2", "daily_shift_hours": 16.0, "rate_units_per_hour": 80.0, "processing_cost_cny_per_unit": 10.0}]
    ).to_csv(raw_dir / "lines.csv", index=False)

    pd.DataFrame(
        [
            {"lane_id": "LN1", "origin_site_id": "S_01", "dest_site_id": "F_01", "transport_mode": "LTL", "vehicle_type": "V5", "rate_type": "PER_KG_WITH_MIN", "distance_km": 40.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 20.0, "capacity_pallets": 10.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 80.0, "rate_per_km_cny": 2.0, "rate_per_kg_cny": 0.1, "transit_hours": 1.5, "cutoff_time_hhmm": "18:00"},
            {"lane_id": "LN2", "origin_site_id": "F_01", "dest_site_id": "D_01", "transport_mode": "FTL", "vehicle_type": "V10", "rate_type": "FIXED_PER_TRIP", "distance_km": 60.0, "capacity_weight_kg": 10000.0, "capacity_volume_m3": 40.0, "capacity_pallets": 20.0, "min_charge_cny": 300.0, "fixed_trip_cost_cny": 400.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 2.0, "cutoff_time_hhmm": "19:00"},
            {"lane_id": "LN3", "origin_site_id": "D_01", "dest_site_id": "C_01", "transport_mode": "LTL", "vehicle_type": "VAN", "rate_type": "PER_KG_WITH_MIN", "distance_km": 15.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 8.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 60.0, "rate_per_km_cny": 1.5, "rate_per_kg_cny": 0.1, "transit_hours": 0.5, "cutoff_time_hhmm": "17:00"},
        ]
    ).to_csv(raw_dir / "lanes.csv", index=False)

    # 4. 库存表（负库存归零 + 孤儿站点隔离）
    pd.DataFrame(
        [
            {"facility_id": "D_01", "sku_id": "ITEM_A", "initial_on_hand": -50.0, "safety_stock_s": 20.0, "target_max_S": 100.0, "annual_holding_rate": 0.15, "stockout_penalty_cny_per_unit": 20.0},
            {"facility_id": "D_GHOST", "sku_id": "ITEM_A", "initial_on_hand": 10.0, "safety_stock_s": 5.0, "target_max_S": 20.0, "annual_holding_rate": 0.15, "stockout_penalty_cny_per_unit": 20.0},
        ]
    ).to_csv(raw_dir / "inventory.csv", index=False)

    # 5. 订单头分片（glob）+ 订单行表 Join（涵盖两级单位、Excel 日期序列、逆序交期、非正量、未知单位、大促与普通极值）
    pd.DataFrame(
        [
            {"hdr_id": "H1", "cust_code": "C_01", "created_str": "2027-01-04 09:00:00", "due_str": "2027-01-06 18:00:00", "demand_wave": "NORMAL"},
            {"hdr_id": "H2", "cust_code": "C_01", "created_str": "2027/01/05 09:00", "due_str": "2027-01-04 08:00:00", "demand_wave": "NORMAL"},
            {"hdr_id": "H3", "cust_code": "C_01", "created_str": "46393", "due_str": "2027-01-08 18:00:00", "demand_wave": "PROMO_1111"},
            {"hdr_id": "H4", "cust_code": "C_01", "created_str": "bad_date", "due_str": "2027-01-10 18:00:00", "demand_wave": "NORMAL"},
            {"hdr_id": "H5", "cust_code": "C_BAD", "created_str": "2027-01-09 09:00:00", "due_str": "2027-01-11 18:00:00", "demand_wave": "NORMAL"},
        ]
    ).to_csv(raw_dir / "order_hdr_01.csv", index=False)

    pd.DataFrame(
        [
            {"hdr_id": "H6", "cust_code": "C_01", "created_str": "2027-01-10 09:00:00", "due_str": "2027-01-12 18:00:00", "demand_wave": "NORMAL"},
            {"hdr_id": "H7", "cust_code": "C_01", "created_str": "2027-01-11 09:00:00", "due_str": "2027-01-13 18:00:00", "demand_wave": "NORMAL"},
            {"hdr_id": "H8", "cust_code": "C_01", "created_str": "2027-01-12 09:00:00", "due_str": "2027-01-14 18:00:00", "demand_wave": "NORMAL"},
            {"hdr_id": "H9", "cust_code": "C_01", "created_str": "2027-01-13 09:00:00", "due_str": "2027-01-15 18:00:00", "demand_wave": "NORMAL"},
        ]
    ).to_csv(raw_dir / "order_hdr_02.csv", index=False)

    pd.DataFrame(
        [
            {"hdr_id": "H1", "line_no": "TRC_01", "sku_id": "ITEM_A", "qty_raw": 2.0, "uom": "BOX"},      # -> 2 * 12 = 24
            {"hdr_id": "H2", "line_no": "TRC_02", "sku_id": "ITEM_B", "qty_raw": 2.0, "uom": "BOX"},      # -> 2 * 24 = 48 (逆序修复)
            {"hdr_id": "H3", "line_no": "TRC_03", "sku_id": "ITEM_A", "qty_raw": 5000.0, "uom": "pcs"},   # -> 大促波次豁免
            {"hdr_id": "H4", "line_no": "TRC_04", "sku_id": "ITEM_C", "qty_raw": 1.0, "uom": "BOX"},      # -> bad_date 隔离
            {"hdr_id": "H5", "line_no": "TRC_05", "sku_id": "ITEM_C", "qty_raw": 1.0, "uom": "BOX"},      # -> C_BAD 被隔离后导致孤儿客户
            {"hdr_id": "H6", "line_no": "TRC_06", "sku_id": "ITEM_C", "qty_raw": 3.0, "uom": "BOX"},      # -> 3 * 10 = 30 (全局回退)
            {"hdr_id": "H7", "line_no": "TRC_07", "sku_id": "ITEM_A", "qty_raw": 1.0, "uom": "DRUM"},     # -> 未知单位隔离
            {"hdr_id": "H8", "line_no": "TRC_08", "sku_id": "ITEM_A", "qty_raw": -5.0, "uom": "pcs"},     # -> 非正数量隔离
            {"hdr_id": "H9", "line_no": "TRC_09", "sku_id": "ITEM_A", "qty_raw": 20.0, "uom": "pcs"},     # -> 正常
            {"hdr_id": "H9", "line_no": "TRC_10", "sku_id": "ITEM_A", "qty_raw": 21.0, "uom": "pcs"},     # -> 正常
            {"hdr_id": "H9", "line_no": "TRC_11", "sku_id": "ITEM_A", "qty_raw": 19.0, "uom": "pcs"},     # -> 正常
            {"hdr_id": "H9", "line_no": "TRC_12", "sku_id": "ITEM_A", "qty_raw": 4000.0, "uom": "pcs"},   # -> 默认 flag 保留极端峰值
        ]
    ).to_csv(raw_dir / "order_lines.csv", index=False)

    cfg_dict = {
        "case_manifest": {
            "case_id": "etl_smoke",
            "description": "ETL Universal Spec Smoke",
            "scenario_version": "3.4.3",
            "scenario_type": "SIM",
            "horizon_start": "2027-01-04T00:00:00",
            "horizon_weeks": 2,
            "timezone": "Asia/Shanghai",
            "currency": "CNY",
            "alx_export_currency": "USD",
            "cny_per_usd": 7.2,
            "default_country": "China",
        },
        "sources": [
            {"source_id": "sites_src", "target_table": "sites", "path": "erp_raw/sites.csv"},
            {"source_id": "prod_src", "target_table": "products", "path": "erp_raw/products.csv"},
            {"source_id": "bom_src", "target_table": "bom", "path": "erp_raw/bom.csv"},
            {"source_id": "sup_src", "target_table": "supplier_catalog", "path": "erp_raw/suppliers.csv"},
            {"source_id": "line_src", "target_table": "production_lines", "path": "erp_raw/lines.csv"},
            {"source_id": "lane_src", "target_table": "transport_lanes", "path": "erp_raw/lanes.csv"},
            {"source_id": "inv_src", "target_table": "inventory_policies", "path": "erp_raw/inventory.csv"},
            {"source_id": "hdr_src", "target_table": None, "path": "erp_raw/order_hdr_*.csv"},
            {"source_id": "line_item_src", "target_table": None, "path": "erp_raw/order_lines.csv"},
        ],
        "joins": [
            {
                "target_table": "demand_orders",
                "left_source_id": "line_item_src",
                "right_source_id": "hdr_src",
                "left_on": ["hdr_id"],
                "right_on": ["hdr_id"],
                "how": "left",
            }
        ],
        "column_mappings": {
            "sites": {"node_code": "site_id", "node_name": "site_name", "role": "site_type", "lat": "latitude", "lon": "longitude"},
            "demand_orders": {"line_no": "trace_id", "cust_code": "customer_id", "qty_raw": "order_qty", "created_str": "order_created_at", "due_str": "customer_due_at"},
        },
        "unit_conversions": {
            "demand_orders": {
                "sku_col": "sku_id",
                "unit_col": "uom",
                "qty_cols": ["order_qty"],
                "target_unit": "pcs",
                "sku_unit_factors": {"ITEM_A": {"BOX": 12.0}, "ITEM_B": {"BOX": 24.0}},
                "global_unit_factors": {"BOX": 10.0, "pcs": 1.0},
            }
        },
        "currency_conversions": {
            "supplier_catalog": {
                "target_currency": "CNY",
                "currency_col": "ccy",
                "amount_cols": ["unit_cost_cny"],
                "rates_to_target": {"USD": 7.2, "CNY": 1.0},
            }
        },
        "geo_lookup_path": "erp_raw/geo_dict.csv",
        "cleaning": {
            "outlier_method": "modified_zscore",
            "outlier_threshold": 3.5,
            "outlier_exempt_waves": ["PROMO_1111"],
            "outlier_action": "flag",
        },
    }
    cfg_path = tmp_path / "etl_cfg.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg_dict, sort_keys=False), encoding="utf-8")

    hook_calls: list[str] = []

    def pre_hook(tbls: dict[str, pd.DataFrame], _cfg: EtlMappingConfig) -> dict[str, pd.DataFrame]:
        hook_calls.append("pre")
        return tbls

    def post_hook(tbls: dict[str, pd.DataFrame], _cfg: EtlMappingConfig) -> dict[str, pd.DataFrame]:
        hook_calls.append("post")
        return tbls

    out_case = tmp_path / "clean_case"
    rep_dir = tmp_path / "etl_reports"
    db_path = tmp_path / "etl_proj.sqlite"

    res = run_etl_pipeline(
        config=cfg_path,
        pre_clean_hooks=[pre_hook],
        post_clean_hooks=[post_hook],
        out_case_dir=out_case,
        report_dir=rep_dir,
        project_db=db_path,
    )

    assert hook_calls == ["pre", "post"]
    # 1. 核验两级单位换算与币种折算
    dem_map = dict(zip(res.bundle.demand_orders["trace_id"], res.bundle.demand_orders["order_qty"]))
    assert dem_map["TRC_01"] == 24.0
    assert dem_map["TRC_02"] == 48.0
    assert dem_map["TRC_06"] == 30.0
    # 默认 flag 不截断或丢弃真实峰值
    assert dem_map["TRC_03"] == 5000.0
    assert dem_map["TRC_12"] == 4000.0
    assert float(res.bundle.supplier_catalog["unit_cost_cny"].iloc[0]) == 21.6

    # 2. 核验零静默丢数据与 5 类脏数据修复/隔离
    assert len(res.bundle.sites) == 4  # F_01 经苏州词典补齐，C_BAD 被隔离
    assert len(res.bundle.bom) == 1  # 自循环与孤儿被隔离
    assert float(res.bundle.inventory_policies["initial_on_hand"].iloc[0]) == 0.0  # 负库存归零
    assert res.audit.total_repaired_rows >= 3  # 坐标补齐 + 负库存归零 + 逆序交期
    assert res.audit.total_flagged_rows == 1   # 仅 TRC_12 标警，TRC_03 因 PROMO_1111 豁免未标警

    q_dem = res.quarantined["demand_orders"]
    assert set(q_dem["_issue_code"]) == {"UNKNOWN_UNIT", "BAD_DATE", "ORPHAN_CUSTOMER", "NON_POSITIVE_QTY"}
    assert (rep_dir / "etl_quality_report.md").is_file()
    assert (rep_dir / "quarantine" / "demand_orders.csv").is_file()

    # 3. 核验行业扩展列透传且产物直接兼容 load_case_scenario 与 project.sqlite
    assert "temp_zone" in res.bundle.products.columns
    assert "service_tier" in res.bundle.sites.columns
    reloaded = load_case_scenario(out_case, "baseline")
    assert len(reloaded.demand_orders) == len(res.bundle.demand_orders)
    sync_case_to_db(out_case, db_path)
    from_db = load_bundle_from_db(db_path, "etl_smoke", "baseline")
    assert len(from_db.demand_orders) == len(res.bundle.demand_orders)
