"""引擎解耦、声明式案例包、异构网络导出与真实 ALX 实跑结果解析验证测试。"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path

import openpyxl
import pandas as pd
import yaml

from engine.contracts import ShopfloorCapacityFeedbackRecord
from engine.exporters.alx_excel import EVENTS_13_HEADERS, export_case_to_alx_excel
from engine.parsers.alx_results import (
    AlxScenarioMetrics,
    build_capacity_feedback_from_alx,
    parse_alx_results_dir,
)
from engine.reconcile import compare_scenarios, render_comparison_markdown
from engine.scenario_loader import load_case_scenario

ROOT_DIR = Path(__file__).resolve().parent.parent
ENGINE_DIR = ROOT_DIR / "engine"
CASE_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"
REAL_RESULTS_DIR = ROOT_DIR / "output" / "alx" / "sandbox_24w" / "outputs" / "sim" / "base"
TEMPLATE_PATH = ROOT_DIR / "data" / "alx_export_template" / "sim" / "带产线切换的太阳能板生产.xlsx"


def test_engine_has_zero_case_hardcoding() -> None:
    """硬性守护：engine/ 目录下不得出现任何具体沙盘站点、产线或 SKU 编码。"""
    forbidden_tokens = (
        "PLT_SZ",
        "PLT_TJ",
        "DC_SH",
        "DC_BJ",
        "DC_WH",
        "CUST_SH",
        "LINE_SZ_1",
        "SKU_A1",
        "RM_01",
        "SUP_01",
    )
    for py_file in sorted(ENGINE_DIR.rglob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        for tok in forbidden_tokens:
            assert tok not in src, f"{py_file.relative_to(ROOT_DIR)} 包含案例硬编码 '{tok}'"


def test_universal_exporter_works_on_heterogeneous_case(tmp_path: Path) -> None:
    """用完全异构的极简案例验证通用加载器与 ALX 3.4.3 导出器零案例依赖。"""
    case_dir = tmp_path / "hetero_case"
    base_dir = case_dir / "base"
    scen_dir = case_dir / "scenarios"
    base_dir.mkdir(parents=True)
    scen_dir.mkdir(parents=True)

    manifest = {
        "case_id": "hetero_mini",
        "description": "Heterogeneous Smoke Case",
        "scenario_version": "3.4.3",
        "scenario_type": "SIM",
        "horizon_start": "2028-03-06T00:00:00",
        "horizon_weeks": 4,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": 7.0,
        "default_country": "Germany",
        "alx_template_path": str(TEMPLATE_PATH),
    }
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    pd.DataFrame(
        [
            {"site_id": "ALPHA_SUP", "site_name": "Alpha Supplier", "site_type": "SUPPLIER", "latitude": 50.11, "longitude": 8.68, "timezone": "Europe/Berlin", "open_hours_json": json.dumps({"shipping": "08:00-18:00"}), "dock_gates_count": 2, "city": "Frankfurt", "region": "HE", "country": "Germany"},
            {"site_id": "OMEGA_PLANT", "site_name": "Omega Plant", "site_type": "FACTORY", "latitude": 48.14, "longitude": 11.58, "timezone": "Europe/Berlin", "open_hours_json": json.dumps({"production": "06:00-22:00"}), "dock_gates_count": 3, "city": "Munich", "region": "BY", "country": "Germany"},
            {"site_id": "HUB_WEST", "site_name": "West Hub", "site_type": "DC", "latitude": 51.23, "longitude": 6.77, "timezone": "Europe/Berlin", "open_hours_json": json.dumps({"receiving": "06:00-20:00"}), "dock_gates_count": 2, "city": "Dusseldorf", "region": "NW", "country": "Germany"},
            {"site_id": "BUYER_1", "site_name": "Buyer One", "site_type": "CUSTOMER", "latitude": 50.94, "longitude": 6.96, "timezone": "Europe/Berlin", "open_hours_json": json.dumps({"receiving": "08:00-17:00"}), "dock_gates_count": 1, "city": "Cologne", "region": "NW", "country": "Germany"},
            {"site_id": "BUYER_2", "site_name": "Buyer Two", "site_type": "CUSTOMER", "latitude": 48.78, "longitude": 9.18, "timezone": "Europe/Berlin", "open_hours_json": json.dumps({"receiving": "08:00-17:00"}), "dock_gates_count": 1, "city": "Stuttgart", "region": "BW", "country": "Germany"},
        ]
    ).to_csv(base_dir / "sites.csv", index=False)

    pd.DataFrame(
        [
            {"sku_id": "ITEM_X", "sku_name": "Item X", "product_family": "FAM_X", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.04, "units_per_pallet": 25.0, "unit_value": 140.0},
            {"sku_id": "ITEM_Y", "sku_name": "Item Y", "product_family": "FAM_Y", "base_unit": "pcs", "unit_weight_kg": 12.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 210.0},
            {"sku_id": "PART_1", "sku_name": "Part 1", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 100.0, "unit_value": 21.0},
            {"sku_id": "PART_2", "sku_name": "Part 2", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 3.0, "unit_volume_m3": 0.01, "units_per_pallet": 80.0, "unit_value": 35.0},
        ]
    ).to_csv(base_dir / "products.csv", index=False)

    pd.DataFrame(
        [
            {"bom_id": "ITEM_X_BOM", "finished_sku_id": "ITEM_X", "component_sku_id": "PART_1", "component_qty": 2.0},
            {"bom_id": "ITEM_Y_BOM", "finished_sku_id": "ITEM_Y", "component_sku_id": "PART_2", "component_qty": 1.0},
        ]
    ).to_csv(base_dir / "bom.csv", index=False)

    pd.DataFrame(
        [
            {"supplier_id": "ALPHA_SUP", "raw_sku_id": "PART_1", "supply_role": "PRIMARY", "lead_time_hours": 12.0, "unit_cost_cny": 21.0, "reliability_pct": 99.0},
            {"supplier_id": "ALPHA_SUP", "raw_sku_id": "PART_2", "supply_role": "PRIMARY", "lead_time_hours": 14.0, "unit_cost_cny": 35.0, "reliability_pct": 98.0},
        ]
    ).to_csv(base_dir / "supplier_catalog.csv", index=False)

    pd.DataFrame(
        [
            {"line_id": "OMEGA_LINE_1", "factory_id": "OMEGA_PLANT", "line_name": "Main Line", "supported_families": "FAM_X;FAM_Y", "daily_shift_hours": 16.0, "rate_units_per_hour": 80.0, "processing_cost_cny_per_unit": 14.0},
        ]
    ).to_csv(base_dir / "production_lines.csv", index=False)

    pd.DataFrame(
        [
            {"from_sku_id": "ITEM_X", "to_sku_id": "ITEM_Y", "changeover_minutes": 45.0, "changeover_cost_cny": 700.0},
            {"from_sku_id": "ITEM_Y", "to_sku_id": "ITEM_X", "changeover_minutes": 60.0, "changeover_cost_cny": 840.0},
        ]
    ).to_csv(base_dir / "changeover_matrix.csv", index=False)

    pd.DataFrame(
        [
            {"lane_id": "L1", "origin_site_id": "ALPHA_SUP", "dest_site_id": "OMEGA_PLANT", "transport_mode": "LTL", "vehicle_type": "EURO_TRUCK", "rate_type": "PER_KG_WITH_MIN", "distance_km": 380.0, "capacity_weight_kg": 8000.0, "capacity_volume_m3": 32.0, "capacity_pallets": 16.0, "min_charge_cny": 400.0, "fixed_trip_cost_cny": 300.0, "rate_per_km_cny": 3.0, "rate_per_kg_cny": 0.3, "transit_hours": 6.5, "cutoff_time_hhmm": "18:00"},
            {"lane_id": "L2", "origin_site_id": "OMEGA_PLANT", "dest_site_id": "HUB_WEST", "transport_mode": "FTL", "vehicle_type": "EURO_TRAILER", "rate_type": "FIXED_PER_TRIP", "distance_km": 610.0, "capacity_weight_kg": 18000.0, "capacity_volume_m3": 68.0, "capacity_pallets": 32.0, "min_charge_cny": 1200.0, "fixed_trip_cost_cny": 2100.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 9.5, "cutoff_time_hhmm": "19:00"},
            {"lane_id": "L3", "origin_site_id": "HUB_WEST", "dest_site_id": "BUYER_1", "transport_mode": "LTL", "vehicle_type": "EURO_VAN", "rate_type": "PER_KG_WITH_MIN", "distance_km": 42.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 5.0, "min_charge_cny": 200.0, "fixed_trip_cost_cny": 150.0, "rate_per_km_cny": 2.0, "rate_per_kg_cny": 0.25, "transit_hours": 1.5, "cutoff_time_hhmm": "17:00"},
            {"lane_id": "L4", "origin_site_id": "HUB_WEST", "dest_site_id": "BUYER_2", "transport_mode": "LTL", "vehicle_type": "EURO_VAN", "rate_type": "PER_KG_WITH_MIN", "distance_km": 390.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 5.0, "min_charge_cny": 350.0, "fixed_trip_cost_cny": 280.0, "rate_per_km_cny": 2.2, "rate_per_kg_cny": 0.25, "transit_hours": 6.0, "cutoff_time_hhmm": "17:00"},
        ]
    ).to_csv(base_dir / "transport_lanes_and_rates.csv", index=False)

    pd.DataFrame(
        [
            {"facility_id": "HUB_WEST", "sku_id": "ITEM_X", "initial_on_hand": 150.0, "safety_stock_s": 80.0, "target_max_S": 240.0, "annual_holding_rate": 0.15, "stockout_penalty_cny_per_unit": 30.0},
            {"facility_id": "OMEGA_PLANT", "sku_id": "PART_1", "initial_on_hand": 300.0, "safety_stock_s": 120.0, "target_max_S": 360.0, "annual_holding_rate": 0.15, "stockout_penalty_cny_per_unit": 10.0},
        ]
    ).to_csv(base_dir / "inventory_policies.csv", index=False)

    pd.DataFrame(
        [
            {"facility_id": "HUB_WEST", "expense_type": "carryingCost", "value_cny": 0.7, "time_unit": "day", "product_unit": "pcs", "time_period": "(All periods)"},
        ]
    ).to_csv(base_dir / "facility_expenses.csv", index=False)

    pd.DataFrame(
        [
            {"trace_id": "T1", "customer_id": "BUYER_1", "sku_id": "ITEM_X", "order_qty": 90.0, "order_created_at": "2028-03-06T09:00:00+08:00", "customer_due_at": "2028-03-08T17:00:00+08:00"},
            {"trace_id": "T2", "customer_id": "BUYER_2", "sku_id": "ITEM_Y", "order_qty": 75.0, "order_created_at": "2028-03-13T09:00:00+08:00", "customer_due_at": "2028-03-15T17:00:00+08:00"},
        ]
    ).to_csv(base_dir / "customer_demand_orders.csv", index=False)

    overlay = {
        "scenario_id": "Hetero_Shock",
        "description": "Heterogeneous Shock",
        "period_demand_multipliers": {"W02": 1.4},
        "events": [
            {
                "event_id": "E1",
                "name": "PlantStop",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "OMEGA_PLANT",
                "new_state": "Temporarily closed",
                "occurrence_type": "Date",
                "occurrence_at": "2028-03-10T00:00:00",
                "probability": 1.0,
            }
        ],
    }
    (scen_dir / "shock.yaml").write_text(yaml.safe_dump(overlay, sort_keys=False), encoding="utf-8")

    bundle = load_case_scenario(case_dir, "shock")
    out_xlsx = tmp_path / "hetero_shock.xlsx"
    export_case_to_alx_excel(bundle, out_xlsx)

    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    assert len(wb.sheetnames) == 74
    assert wb["Suppliers"].max_row - 1 == 1
    assert wb["Factories"].max_row - 1 == 1
    assert wb["Distribution Centers"].max_row - 1 == 1
    assert wb["Customers"].max_row - 1 == 2
    assert wb["Periods"].max_row - 1 == 4
    assert wb["Periods"].cell(row=3, column=5).value == 1.4
    assert wb["Facility Expenses"].max_row - 1 == 1
    assert [c.value for c in wb["Events"][1]] == EVENTS_13_HEADERS
    assert wb["Events"].max_row - 1 == 1
    assert wb["Events"].cell(row=2, column=9).number_format == "M/d/yy HH:mm:ss"

    dash_pages = {r[1].value for r in wb["Experiment Dashboards"].iter_rows(min_row=2) if r[0].value == "Simulation"}
    assert "Service Level" in dash_pages
    assert "Available Inventory" in dash_pages
    # 确认单产线过滤器未残留旧名称且全部替换为 OMEGA_LINE_1
    dash_text = " ".join(str(c.value) for row in wb["Experiment Dashboards"].iter_rows(min_row=2) for c in row if c.value)
    assert "OMEGA_LINE_1" in dash_text
    assert "First-step Lines" not in dash_text

    with zipfile.ZipFile(out_xlsx, "r") as zf:
        assert "xl/sharedStrings.xml" in zf.namelist()
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        for el in rels_root:
            assert not el.attrib.get("Target", "").startswith("/xl/")


def test_scenario_overlay_derives_shock_and_mitigation(tmp_path: Path) -> None:
    """验证声明式案例包 cases/examples/sandbox_24w 可通过补丁派生 3 组对照工作簿。"""
    b_base = load_case_scenario(CASE_DIR, "baseline")
    b_shock = load_case_scenario(CASE_DIR, "shock_disruption")
    b_mit = load_case_scenario(CASE_DIR, "mitigation_buffer")

    assert len(b_base.events) == 0
    assert len(b_shock.events) == 4
    assert len(b_mit.events) == 4
    assert b_mit.changeover_matrix["changeover_minutes"].sum() < b_base.changeover_matrix["changeover_minutes"].sum()
    assert b_mit.inventory_policies[b_mit.inventory_policies["facility_id"] == "DC_SH"]["safety_stock_s"].sum() > (
        b_base.inventory_policies[b_base.inventory_policies["facility_id"] == "DC_SH"]["safety_stock_s"].sum()
    )

    p_shock = export_case_to_alx_excel(b_shock, tmp_path / "shock.xlsx")
    wb_s = openpyxl.load_workbook(p_shock, data_only=False)
    assert wb_s["Events"].max_row - 1 == 4
    assert wb_s["Facility Expenses"].max_row - 1 == 13
    for cell in wb_s["Events"][2]:
        if isinstance(cell.value, datetime):
            assert cell.number_format == "M/d/yy HH:mm:ss"


def test_parse_real_alx_results_and_compare() -> None:
    """用真实导出的 anyLogistix 3.4.3 规范实跑结果目录验证通用解析器与多场景对比器。"""
    base_metrics = parse_alx_results_dir(REAL_RESULTS_DIR, "baseline_3.4.3")
    assert base_metrics.pnl_balanced is True
    assert abs(base_metrics.pnl["Profit"] - 1178103.1852) < 0.05
    assert abs(base_metrics.pnl["Production Cost"] - 109292.0064) < 0.05
    assert abs(base_metrics.changeover_total_cost - 19586.9544) < 0.05
    assert base_metrics.production_orders_completed == 184
    assert base_metrics.production_orders_pending == 0
    assert base_metrics.monotonic_violations == 0
    assert len(base_metrics.line_stats) == 4

    # 验证由 ALX 实跑产线表反算的 shopfloor_capacity_feedback 严格满足 Pydantic 契约
    lines_df = pd.read_csv(CASE_DIR / "base" / "production_lines.csv")
    fb_df = build_capacity_feedback_from_alx(base_metrics, lines_df, run_id="RUN_ALX_SIM", horizon_weeks=24)
    assert len(fb_df) == 96
    for rec in fb_df.to_dict("records"):
        ShopfloorCapacityFeedbackRecord.model_validate(rec)

    # 构造对比情景并核验差值计算与 Markdown 渲染
    alt_metrics = AlxScenarioMetrics(
        scenario_id="mitigation_sim",
        source_dir="synthetic",
        pnl={**base_metrics.pnl, "Changeover Cost": 15000.0, "Profit": base_metrics.pnl["Profit"] + 5461.9091},
        total_cost=round(base_metrics.total_cost - 5461.9091, 4),
        pnl_balanced=True,
        production_orders_completed=184,
        production_orders_pending=0,
        total_produced_qty=base_metrics.total_produced_qty,
        total_processing_hours=base_metrics.total_processing_hours,
        backlog_orders_count=20,
        max_backlog_hours=9.5,
        monotonic_violations=0,
        line_stats=base_metrics.line_stats,
        changeover_total_hours=90.0,
        changeover_total_cost=15000.0,
        parsed_files=["synthetic_result.xlsx"],
    )
    comp = compare_scenarios([base_metrics, alt_metrics])
    assert comp["deltas_vs_baseline"]["mitigation_sim"]["changeover_cost"]["delta"] < 0
    md = render_comparison_markdown(comp)
    assert "baseline_3.4.3" in md
    assert "mitigation_sim" in md
    assert "闭合 / 0 笔" in md
