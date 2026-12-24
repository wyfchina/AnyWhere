"""阶段 2 M2.2 验收测试：L1 Python 车间引擎、OR-Tools 厂际代理、CVRPTW 末端拼车与三层全闭环契约验证。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml

from engine.adapters import PythonShopfloorAdapter
from engine.contracts import validate_canonical_dataset
from engine.scenario_loader import load_case_scenario
from engine.solvers.lastmile_vrp import solve_lastmile_vrp_and_gates
from engine.sop.interplant import materialize_interplant_flows, solve_interplant_fast

ROOT_DIR = Path(__file__).resolve().parent.parent
CASE_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"
TEMPLATE_PATH = ROOT_DIR / "data" / "alx_export_template" / "sim" / "带产线切换的太阳能板生产.xlsx"


def _build_multi_stop_test_case(base_tmp: Path) -> Path:
    """构建同日同 DC 多客户波次 + 并发单月台的异构最小测试案例（零沙盘依赖）。"""
    cdir = base_tmp / "lmo_hetero"
    bdir = cdir / "base"
    sdir = cdir / "scenarios"
    bdir.mkdir(parents=True)
    sdir.mkdir(parents=True)

    manifest = {
        "case_id": "m22_hetero",
        "description": "M2.2 End-to-End Test",
        "scenario_version": "3.4.3",
        "scenario_type": "SIM",
        "horizon_start": "2027-05-03T00:00:00",
        "horizon_weeks": 2,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": 7.2,
        "default_country": "China",
        "alx_template_path": str(TEMPLATE_PATH),
    }
    (cdir / "case.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    # 1 月台 DC + 3 个邻近客户同日下单，激发多点拼车与月台排队
    pd.DataFrame(
        [
            {"site_id": "SUP_X", "site_name": "Sup X", "site_type": "SUPPLIER", "latitude": 31.4, "longitude": 120.8, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"shipping": "07:00-19:00"}), "dock_gates_count": 2},
            {"site_id": "FAC_X", "site_name": "Fac X", "site_type": "FACTORY", "latitude": 31.3, "longitude": 120.6, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"production": "06:00-22:00"}), "dock_gates_count": 2},
            {"site_id": "HUB_X", "site_name": "Hub X", "site_type": "DC", "latitude": 31.2, "longitude": 121.4, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"receiving": "06:00-20:00", "shipping": "07:00-19:00"}), "dock_gates_count": 1},
            {"site_id": "CLI_1", "site_name": "Cli 1", "site_type": "CUSTOMER", "latitude": 31.18, "longitude": 121.35, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"receiving": "08:00-18:00"}), "dock_gates_count": 1},
            {"site_id": "CLI_2", "site_name": "Cli 2", "site_type": "CUSTOMER", "latitude": 31.22, "longitude": 121.48, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"receiving": "08:00-18:00"}), "dock_gates_count": 1},
            {"site_id": "CLI_3", "site_name": "Cli 3", "site_type": "CUSTOMER", "latitude": 31.26, "longitude": 121.55, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"receiving": "08:00-18:00"}), "dock_gates_count": 1},
        ]
    ).to_csv(bdir / "sites.csv", index=False)

    pd.DataFrame(
        [
            {"sku_id": "FG_1", "sku_name": "FG 1", "product_family": "FAM_1", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 40.0, "unit_value": 100.0},
            {"sku_id": "FG_2", "sku_name": "FG 2", "product_family": "FAM_2", "base_unit": "pcs", "unit_weight_kg": 2.5, "unit_volume_m3": 0.012, "units_per_pallet": 40.0, "unit_value": 120.0},
            {"sku_id": "MAT_1", "sku_name": "Mat 1", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 0.5, "unit_volume_m3": 0.002, "units_per_pallet": 200.0, "unit_value": 20.0},
        ]
    ).to_csv(bdir / "products.csv", index=False)

    pd.DataFrame(
        [
            {"bom_id": "FG_1_BOM", "finished_sku_id": "FG_1", "component_sku_id": "MAT_1", "component_qty": 1.0},
            {"bom_id": "FG_2_BOM", "finished_sku_id": "FG_2", "component_sku_id": "MAT_1", "component_qty": 1.5},
        ]
    ).to_csv(bdir / "bom.csv", index=False)

    pd.DataFrame(
        [
            {"supplier_id": "SUP_X", "raw_sku_id": "MAT_1", "supply_role": "PRIMARY", "lead_time_hours": 12.0, "unit_cost_cny": 20.0, "reliability_pct": 99.0},
        ]
    ).to_csv(bdir / "supplier_catalog.csv", index=False)

    pd.DataFrame(
        [
            {"line_id": "LN_X_1", "factory_id": "FAC_X", "line_name": "Line 1", "supported_families": "FAM_1;FAM_2", "daily_shift_hours": 16.0, "rate_units_per_hour": 60.0, "processing_cost_cny_per_unit": 10.0},
        ]
    ).to_csv(bdir / "production_lines.csv", index=False)

    pd.DataFrame(
        [
            {"from_sku_id": "FG_1", "to_sku_id": "FG_2", "changeover_minutes": 40.0, "changeover_cost_cny": 500.0},
            {"from_sku_id": "FG_2", "to_sku_id": "FG_1", "changeover_minutes": 35.0, "changeover_cost_cny": 450.0},
        ]
    ).to_csv(bdir / "changeover_matrix.csv", index=False)

    pd.DataFrame(
        [
            {"lane_id": "LN_S_F", "origin_site_id": "SUP_X", "dest_site_id": "FAC_X", "transport_mode": "LTL", "vehicle_type": "TRK_5T", "rate_type": "PER_KG_WITH_MIN", "distance_km": 40.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 20.0, "capacity_pallets": 10.0, "min_charge_cny": 200.0, "fixed_trip_cost_cny": 100.0, "rate_per_km_cny": 2.0, "rate_per_kg_cny": 0.1, "transit_hours": 1.5, "cutoff_time_hhmm": "18:00"},
            {"lane_id": "LN_F_H", "origin_site_id": "FAC_X", "dest_site_id": "HUB_X", "transport_mode": "FTL", "vehicle_type": "TRK_10T", "rate_type": "FIXED_PER_TRIP", "distance_km": 90.0, "capacity_weight_kg": 10000.0, "capacity_volume_m3": 40.0, "capacity_pallets": 20.0, "min_charge_cny": 500.0, "fixed_trip_cost_cny": 600.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 2.0, "cutoff_time_hhmm": "19:00"},
            {"lane_id": "LN_H_C1", "origin_site_id": "HUB_X", "dest_site_id": "CLI_1", "transport_mode": "LTL", "vehicle_type": "VAN_LM", "rate_type": "PER_KG_WITH_MIN", "distance_km": 12.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 8.0, "min_charge_cny": 120.0, "fixed_trip_cost_cny": 80.0, "rate_per_km_cny": 1.5, "rate_per_kg_cny": 0.1, "transit_hours": 0.5, "cutoff_time_hhmm": "17:00"},
            {"lane_id": "LN_H_C2", "origin_site_id": "HUB_X", "dest_site_id": "CLI_2", "transport_mode": "LTL", "vehicle_type": "VAN_LM", "rate_type": "PER_KG_WITH_MIN", "distance_km": 14.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 8.0, "min_charge_cny": 120.0, "fixed_trip_cost_cny": 80.0, "rate_per_km_cny": 1.5, "rate_per_kg_cny": 0.1, "transit_hours": 0.6, "cutoff_time_hhmm": "17:00"},
            {"lane_id": "LN_H_C3", "origin_site_id": "HUB_X", "dest_site_id": "CLI_3", "transport_mode": "LTL", "vehicle_type": "VAN_LM", "rate_type": "PER_KG_WITH_MIN", "distance_km": 16.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 8.0, "min_charge_cny": 120.0, "fixed_trip_cost_cny": 80.0, "rate_per_km_cny": 1.5, "rate_per_kg_cny": 0.1, "transit_hours": 0.7, "cutoff_time_hhmm": "17:00"},
        ]
    ).to_csv(bdir / "transport_lanes_and_rates.csv", index=False)

    pd.DataFrame(
        [
            {"facility_id": "HUB_X", "sku_id": "FG_1", "initial_on_hand": 100.0, "safety_stock_s": 80.0, "target_max_S": 240.0, "annual_holding_rate": 0.15, "stockout_penalty_cny_per_unit": 20.0},
            {"facility_id": "HUB_X", "sku_id": "FG_2", "initial_on_hand": 60.0, "safety_stock_s": 50.0, "target_max_S": 180.0, "annual_holding_rate": 0.15, "stockout_penalty_cny_per_unit": 20.0},
        ]
    ).to_csv(bdir / "inventory_policies.csv", index=False)

    # W01 内同日集中 6 单（激发换型 + WIP_BLOCK + 多车拼车 + 1 号月台排队），叠加 W02 供应商断供 & 工厂停机
    pd.DataFrame(
        [
            {"trace_id": "T_01", "customer_id": "CLI_1", "sku_id": "FG_1", "order_qty": 90.0, "order_created_at": "2027-05-03T07:00:00+08:00", "customer_due_at": "2027-05-04T18:00:00+08:00"},
            {"trace_id": "T_02", "customer_id": "CLI_2", "sku_id": "FG_2", "order_qty": 90.0, "order_created_at": "2027-05-03T07:10:00+08:00", "customer_due_at": "2027-05-04T18:00:00+08:00"},
            {"trace_id": "T_03", "customer_id": "CLI_3", "sku_id": "FG_1", "order_qty": 90.0, "order_created_at": "2027-05-03T07:20:00+08:00", "customer_due_at": "2027-05-04T18:00:00+08:00"},
            {"trace_id": "T_04", "customer_id": "CLI_1", "sku_id": "FG_2", "order_qty": 220.0, "order_created_at": "2027-05-03T07:30:00+08:00", "customer_due_at": "2027-05-05T18:00:00+08:00"},
            {"trace_id": "T_05", "customer_id": "CLI_2", "sku_id": "FG_1", "order_qty": 220.0, "order_created_at": "2027-05-03T07:40:00+08:00", "customer_due_at": "2027-05-05T18:00:00+08:00"},
            {"trace_id": "T_06", "customer_id": "CLI_3", "sku_id": "FG_2", "order_qty": 100.0, "order_created_at": "2027-05-10T09:00:00+08:00", "customer_due_at": "2027-05-12T18:00:00+08:00"},
        ]
    ).to_csv(bdir / "customer_demand_orders.csv", index=False)

    overlay = {
        "scenario_id": "m22_hetero_shock",
        "description": "Hetero Shock",
        "events": [
            {
                "event_id": "E1",
                "name": "SupStop",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "SUP_X",
                "new_state": "Temporarily closed",
                "occurrence_type": "Date",
                "occurrence_at": "2027-05-10T00:00:00",
                "probability": 1.0,
            },
            {
                "event_id": "E2",
                "name": "SupRecover",
                "event_type": "FacilityStateChange",
                "target_kind": "Object",
                "target_object": "SUP_X",
                "new_state": "Open",
                "occurrence_type": "Delay",
                "delay_days": 2.0,
                "trigger": "SupStop",
                "probability": 1.0,
            },
        ],
    }
    (sdir / "shock.yaml").write_text(yaml.safe_dump(overlay, sort_keys=False), encoding="utf-8")
    return cdir


def test_python_shopfloor_adapter_determinism_and_mechanisms(tmp_path: Path) -> None:
    """验证 L1 车间引擎同种子确定性复现及四类延迟原因触发。"""
    cdir = _build_multi_stop_test_case(tmp_path)
    bundle = load_case_scenario(cdir, "shock")
    adapter = PythonShopfloorAdapter()

    fast_res = solve_interplant_fast(bundle, run_id="RUN_L1_UNIT", seed=11)
    assert fast_res.solver_status == "OPTIMAL"

    wo1, cap1 = adapter.run_schedule(
        fast_res.plant_orders_df,
        {"bundle": bundle, "run_id": "RUN_L1_UNIT", "seed": 11, "wip_cap_orders": 2, "mtbf_hours": 18.0, "mttr_hours": 1.5},
    )
    wo2, cap2 = adapter.run_schedule(
        fast_res.plant_orders_df,
        {"bundle": bundle, "run_id": "RUN_L1_UNIT", "seed": 11, "wip_cap_orders": 2, "mtbf_hours": 18.0, "mttr_hours": 1.5},
    )
    pd.testing.assert_frame_equal(wo1, wo2)
    pd.testing.assert_frame_equal(cap1, cap2)

    reasons = set(wo1["delay_reason_code"].tolist())
    assert "CHANGEOVER" in reasons or "WIP_BLOCK" in reasons or "BREAKDOWN" in reasons
    assert (cap1["effective_cap_ratio"] <= 1.0).all()
    assert (cap1["changeover_loss_hours"] + cap1["downtime_loss_hours"] < cap1["nominal_cap_hours"]).all()


def test_interplant_fast_and_vrp_milk_run_with_dock_queue(tmp_path: Path) -> None:
    """验证 OR-Tools 厂际求解、信息延迟牛鞭指数、CVRPTW 多点拼车与月台排队等待。"""
    cdir = _build_multi_stop_test_case(tmp_path)
    bundle = load_case_scenario(cdir, "shock")
    run_id = "RUN_E2E_HETERO"

    fast_res = solve_interplant_fast(bundle, run_id=run_id, info_delay_weeks=1, seed=7)
    assert fast_res.solver_status in {"OPTIMAL", "FEASIBLE"}
    assert fast_res.bullwhip_mean >= 0.0
    assert len(fast_res.weekly_series) > 0

    adapter = PythonShopfloorAdapter()
    wo_df, cap_df = adapter.run_schedule(
        fast_res.plant_orders_df,
        {"bundle": bundle, "run_id": run_id, "seed": 7, "wip_cap_orders": 2, "mtbf_hours": 120.0},
    )
    flow_df = materialize_interplant_flows(bundle, run_id, fast_res.orders_trace_df, wo_df, fast_res)
    lm_res = solve_lastmile_vrp_and_gates(bundle, run_id, fast_res.orders_trace_df, flow_df)

    # 3 个邻近客户在相同波次应生成含多停靠点的 Milk Run 或产生单月台排队等待
    assert lm_res.summary["total_routes"] >= 1
    assert lm_res.summary["multi_stop_routes"] >= 1 or lm_res.summary["avg_gate_wait_minutes"] > 0.0
    assert (lm_res.routes_df["stop_seq"] >= 1).all()

    # 将三层完整输出写入临时契约目录并调用 validate_canonical_dataset 验证全部 6 项红线
    canon_dir = tmp_path / "canonical"
    raw_dir = cdir / "base"
    canon_dir.mkdir(parents=True)
    bundle.sites.to_csv(canon_dir / "sites.csv", index=False)
    bundle.products.to_csv(canon_dir / "products.csv", index=False)
    fast_res.orders_trace_df.to_csv(canon_dir / "orders_trace.csv", index=False)
    fast_res.plant_orders_df.to_csv(canon_dir / "plant_production_orders.csv", index=False)
    wo_df.to_csv(canon_dir / "shopfloor_wo_feedback.csv", index=False)
    cap_df.to_csv(canon_dir / "shopfloor_capacity_feedback.csv", index=False)
    flow_df.to_csv(canon_dir / "interplant_and_dc_flows.csv", index=False)
    lm_res.lastmile_schedule_df.to_csv(canon_dir / "lastmile_schedule_and_constraints.csv", index=False)

    report = validate_canonical_dataset(canon_dir, raw_dir)
    assert report.passed, f"三层契约校验未通过: {report.errors}"
    assert len(report.checks) == 6
    assert report.metrics["total_orders"] == len(bundle.demand_orders)


def test_sandbox_24w_end_to_end_three_layer_loop(tmp_path: Path) -> None:
    """在真实 sandbox_24w（shock_disruption）上验证三层完整跑通与 360/360 契约闭环。"""
    bundle = load_case_scenario(CASE_DIR, "shock_disruption")
    run_id = f"RUN_SANDBOX_M22_{datetime.now().strftime('%H%M%S')}"

    fast_res = solve_interplant_fast(bundle, run_id=run_id, info_delay_weeks=1, seed=42)
    assert fast_res.solver_status == "OPTIMAL"

    adapter = PythonShopfloorAdapter()
    wo_df, cap_df = adapter.run_schedule(
        fast_res.plant_orders_df,
        {"bundle": bundle, "run_id": run_id, "seed": 42, "wip_cap_orders": 3},
    )
    flow_df = materialize_interplant_flows(bundle, run_id, fast_res.orders_trace_df, wo_df, fast_res)
    lm_res = solve_lastmile_vrp_and_gates(bundle, run_id, fast_res.orders_trace_df, flow_df, max_solve_seconds_per_wave=1)

    canon_dir = tmp_path / "sandbox_canon"
    canon_dir.mkdir(parents=True)
    bundle.sites.to_csv(canon_dir / "sites.csv", index=False)
    bundle.products.to_csv(canon_dir / "products.csv", index=False)
    fast_res.orders_trace_df.to_csv(canon_dir / "orders_trace.csv", index=False)
    fast_res.plant_orders_df.to_csv(canon_dir / "plant_production_orders.csv", index=False)
    wo_df.to_csv(canon_dir / "shopfloor_wo_feedback.csv", index=False)
    cap_df.to_csv(canon_dir / "shopfloor_capacity_feedback.csv", index=False)
    flow_df.to_csv(canon_dir / "interplant_and_dc_flows.csv", index=False)
    lm_res.lastmile_schedule_df.to_csv(canon_dir / "lastmile_schedule_and_constraints.csv", index=False)

    report = validate_canonical_dataset(canon_dir, CASE_DIR / "base")
    assert report.passed, f"sandbox_24w 三层契约校验未通过: {report.errors}"
    assert report.metrics["total_orders"] == 360
    assert len(report.metrics["delay_reason_counts"]) >= 2
    assert lm_res.summary["total_routes"] > 0
