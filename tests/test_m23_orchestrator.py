"""阶段 2 M2.3 验收测试：快慢双循环收敛、工程库四段式溯源落盘、ALX 对账与蒙特卡洛批跑。"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from engine.parsers.alx_results import parse_alx_results_dir
from engine.scenario_loader import load_case_scenario
from engine.sop.fast_loop import (
    reconcile_fast_vs_alx,
    render_fast_vs_alx_markdown,
    render_monte_carlo_markdown,
    run_fast_loop,
    run_monte_carlo,
)
from engine.storage import init_project_db
from engine.storage.models import OrderTraceRow, SimulationRunRow

ROOT_DIR = Path(__file__).resolve().parent.parent
CASE_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"
RUNS_DIR = ROOT_DIR / "output" / "alx" / "sandbox_24w" / "outputs" / "sim"
TEMPLATE_PATH = ROOT_DIR / "data" / "alx_export_template" / "sim" / "带产线切换的太阳能板生产.xlsx"


def _create_hetero_case(base_tmp: Path) -> Path:
    cdir = base_tmp / "hetero_m23"
    bdir = cdir / "base"
    sdir = cdir / "scenarios"
    bdir.mkdir(parents=True)
    sdir.mkdir(parents=True)

    manifest = {
        "case_id": "m23_hetero",
        "description": "Hetero M2.3 Convergence Test",
        "scenario_version": "3.4.3",
        "scenario_type": "SIM",
        "horizon_start": "2027-07-05T00:00:00",
        "horizon_weeks": 2,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": 7.2,
        "default_country": "China",
        "alx_template_path": str(TEMPLATE_PATH),
    }
    (cdir / "case.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    pd.DataFrame(
        [
            {"site_id": "S_1", "site_name": "Sup 1", "site_type": "SUPPLIER", "latitude": 30.2, "longitude": 120.1, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"shipping": "07:00-19:00"}), "dock_gates_count": 2},
            {"site_id": "F_1", "site_name": "Fac 1", "site_type": "FACTORY", "latitude": 30.3, "longitude": 120.3, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"production": "06:00-22:00"}), "dock_gates_count": 2},
            {"site_id": "D_1", "site_name": "Hub 1", "site_type": "DC", "latitude": 30.5, "longitude": 120.6, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"receiving": "06:00-20:00", "shipping": "07:00-19:00"}), "dock_gates_count": 2},
            {"site_id": "C_1", "site_name": "Cust 1", "site_type": "CUSTOMER", "latitude": 30.55, "longitude": 120.7, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"receiving": "08:00-18:00"}), "dock_gates_count": 1},
            {"site_id": "C_2", "site_name": "Cust 2", "site_type": "CUSTOMER", "latitude": 30.6, "longitude": 120.75, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"receiving": "08:00-18:00"}), "dock_gates_count": 1},
        ]
    ).to_csv(bdir / "sites.csv", index=False)

    pd.DataFrame(
        [
            {"sku_id": "P_A", "sku_name": "Prod A", "product_family": "FA", "base_unit": "pcs", "unit_weight_kg": 1.0, "unit_volume_m3": 0.01, "units_per_pallet": 50.0, "unit_value": 100.0},
            {"sku_id": "M_A", "sku_name": "Mat A", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 0.2, "unit_volume_m3": 0.002, "units_per_pallet": 200.0, "unit_value": 15.0},
        ]
    ).to_csv(bdir / "products.csv", index=False)

    pd.DataFrame(
        [{"bom_id": "P_A_BOM", "finished_sku_id": "P_A", "component_sku_id": "M_A", "component_qty": 1.0}]
    ).to_csv(bdir / "bom.csv", index=False)

    pd.DataFrame(
        [{"supplier_id": "S_1", "raw_sku_id": "M_A", "supply_role": "PRIMARY", "lead_time_hours": 8.0, "unit_cost_cny": 15.0, "reliability_pct": 99.0}]
    ).to_csv(bdir / "supplier_catalog.csv", index=False)

    pd.DataFrame(
        [{"line_id": "L_1", "factory_id": "F_1", "line_name": "Line 1", "supported_families": "FA", "daily_shift_hours": 16.0, "rate_units_per_hour": 100.0, "processing_cost_cny_per_unit": 8.0}]
    ).to_csv(bdir / "production_lines.csv", index=False)

    pd.DataFrame(
        columns=["from_sku_id", "to_sku_id", "changeover_minutes", "changeover_cost_cny"]
    ).to_csv(bdir / "changeover_matrix.csv", index=False)

    pd.DataFrame(
        [
            {"lane_id": "LN1", "origin_site_id": "S_1", "dest_site_id": "F_1", "transport_mode": "LTL", "vehicle_type": "V5", "rate_type": "PER_KG_WITH_MIN", "distance_km": 30.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 20.0, "capacity_pallets": 10.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 80.0, "rate_per_km_cny": 2.0, "rate_per_kg_cny": 0.1, "transit_hours": 1.0, "cutoff_time_hhmm": "18:00"},
            {"lane_id": "LN2", "origin_site_id": "F_1", "dest_site_id": "D_1", "transport_mode": "FTL", "vehicle_type": "V10", "rate_type": "FIXED_PER_TRIP", "distance_km": 40.0, "capacity_weight_kg": 10000.0, "capacity_volume_m3": 40.0, "capacity_pallets": 20.0, "min_charge_cny": 300.0, "fixed_trip_cost_cny": 400.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 1.5, "cutoff_time_hhmm": "19:00"},
            {"lane_id": "LN3", "origin_site_id": "D_1", "dest_site_id": "C_1", "transport_mode": "LTL", "vehicle_type": "VAN", "rate_type": "PER_KG_WITH_MIN", "distance_km": 15.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 8.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 60.0, "rate_per_km_cny": 1.5, "rate_per_kg_cny": 0.1, "transit_hours": 0.5, "cutoff_time_hhmm": "17:00"},
            {"lane_id": "LN4", "origin_site_id": "D_1", "dest_site_id": "C_2", "transport_mode": "LTL", "vehicle_type": "VAN", "rate_type": "PER_KG_WITH_MIN", "distance_km": 20.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 8.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 60.0, "rate_per_km_cny": 1.5, "rate_per_kg_cny": 0.1, "transit_hours": 0.6, "cutoff_time_hhmm": "17:00"},
        ]
    ).to_csv(bdir / "transport_lanes_and_rates.csv", index=False)

    pd.DataFrame(
        [{"facility_id": "D_1", "sku_id": "P_A", "initial_on_hand": 100.0, "safety_stock_s": 50.0, "target_max_S": 150.0, "annual_holding_rate": 0.12, "stockout_penalty_cny_per_unit": 20.0}]
    ).to_csv(bdir / "inventory_policies.csv", index=False)

    pd.DataFrame(
        [
            {"trace_id": "HT_1", "customer_id": "C_1", "sku_id": "P_A", "order_qty": 80.0, "order_created_at": "2027-07-05T08:00:00+08:00", "customer_due_at": "2027-07-06T18:00:00+08:00"},
            {"trace_id": "HT_2", "customer_id": "C_2", "sku_id": "P_A", "order_qty": 90.0, "order_created_at": "2027-07-12T08:00:00+08:00", "customer_due_at": "2027-07-13T18:00:00+08:00"},
        ]
    ).to_csv(bdir / "customer_demand_orders.csv", index=False)
    return cdir


def test_fast_loop_convergence_and_db_persistence(tmp_path: Path) -> None:
    """验证 sandbox_24w 与异构案例均完成 >=2 轮迭代、6/6 契约通过并写入 project.sqlite。"""
    db_path = tmp_path / "m23.sqlite"

    # 1. 异构案例闭环
    h_dir = _create_hetero_case(tmp_path)
    h_bundle = load_case_scenario(h_dir, "baseline")
    h_res = run_fast_loop(h_bundle, max_iters=4, seed=42, project_db=db_path)
    assert len(h_res.iterations) >= 2
    assert h_res.converged is True
    assert h_res.validation_passed is True

    # 2. 真实 24 周沙盘闭环 + 落盘溯源检查
    s_bundle = load_case_scenario(CASE_DIR, "baseline")
    s_res = run_fast_loop(s_bundle, max_iters=5, seed=42, project_db=db_path)
    assert len(s_res.iterations) >= 2
    assert s_res.converged is True
    assert s_res.validation_passed is True
    assert len(s_res.orders_trace_df) == 360

    engine = init_project_db(db_path)
    try:
        with Session(engine) as session:
            assert session.get(SimulationRunRow, s_res.run_id) is not None
            trace_cnt = session.scalar(
                select(func.count()).select_from(OrderTraceRow).where(OrderTraceRow.run_id == s_res.run_id)
            )
            assert trace_cnt == 360
    finally:
        engine.dispose()

    # 3. 快慢对账（若本地存在 runs/base）
    if (RUNS_DIR / "base").is_dir():
        alx_base = parse_alx_results_dir(RUNS_DIR / "base", "base")
        recon = reconcile_fast_vs_alx(s_res, alx_base, s_bundle)
        assert len(recon["items"]) == 6
        md = render_fast_vs_alx_markdown(recon)
        assert "快循环（L1+OR-Tools）与慢校验（anyLogistix 3.4.3）对账报告" in md


def test_monte_carlo_reproducibility_and_quantiles() -> None:
    """验证蒙特卡洛多随机种子批量实验可确定性复现并产出完整分位数统计。"""
    bundle = load_case_scenario(CASE_DIR, "baseline")
    mc1 = run_monte_carlo(bundle, n_replications=5, base_seed=2027, demand_cv=0.10, max_iters=2)
    mc2 = run_monte_carlo(bundle, n_replications=5, base_seed=2027, demand_cv=0.10, max_iters=2)

    assert mc1.n_replications == 5
    assert mc1.metrics_stats == mc2.metrics_stats
    for key in ("total_cost_cny", "otif_ratio", "avg_effective_cap_ratio", "changeover_hours"):
        st = mc1.metrics_stats[key]
        assert st["min"] <= st["p10"] <= st["p50"] <= st["p90"] <= st["p95"] <= st["max"]

    md = render_monte_carlo_markdown(mc1)
    assert "P50" in md and "P90" in md and "P95" in md
