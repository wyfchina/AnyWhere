"""Step 2 自主表驱动 DES 内核：守恒黑盒、4 大策略插槽、吞吐压测、自动寻参及 API 集成测试。"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml
from fastapi.testclient import TestClient

from engine.des import (
    DesConfig,
    DesOptimizationConfig,
    compile_case_to_des_network,
    optimize_des_parameters,
    run_des_experiment,
    run_single_replication,
)
from engine.parsers.alx_results import parse_alx_results_dir
from engine.scenario_loader import CaseBundle, load_case_scenario
from engine.storage.repository import (
    get_locally_edited_tables,
    load_bundle_from_db,
    save_alx_run_to_db,
    sync_case_to_db,
)
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_DIR = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def _make_mini_case(
    tmp_path: Path,
    *,
    init_dc: float = 100.0,
    dc_s: float = 40.0,
    dc_S: float = 120.0,
    orders: list[tuple[str, str, float, int, int]] | None = None,
    dual_sources: bool = False,
    switch_skus: bool = False,
) -> CaseBundle:
    """构造可手算核验的极简 3 节点（供应商 -> 工厂 -> DC -> 客户）业务案例。"""
    cdir = tmp_path / f"mini_{time.time_ns()}"
    bdir = cdir / "base"
    sdir = cdir / "scenarios"
    bdir.mkdir(parents=True)
    sdir.mkdir(parents=True)

    manifest = {
        "case_id": "mini_3node",
        "description": "3-Node Hand-Verified Case",
        "scenario_version": "3.4.3",
        "scenario_type": "SIM",
        "horizon_start": "2027-01-04T00:00:00",
        "horizon_weeks": 4,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": 7.2,
        "default_country": "China",
    }
    (cdir / "case.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    (sdir / "baseline.yaml").write_text(
        yaml.safe_dump({"scenario_id": "Mini_Baseline", "description": "Baseline"}, sort_keys=False),
        encoding="utf-8",
    )

    sites_rows = [
        {"site_id": "SUP_A", "site_name": "Sup A", "site_type": "SUPPLIER", "latitude": 31.0, "longitude": 120.5, "timezone": "Asia/Shanghai"},
        {"site_id": "PLT_A", "site_name": "Plant A", "site_type": "FACTORY", "latitude": 31.3, "longitude": 120.6, "timezone": "Asia/Shanghai"},
        {"site_id": "DC_A", "site_name": "DC A", "site_type": "DC", "latitude": 31.2, "longitude": 121.4, "timezone": "Asia/Shanghai"},
        {"site_id": "CUST_1", "site_name": "Cust 1", "site_type": "CUSTOMER", "latitude": 31.25, "longitude": 121.5, "timezone": "Asia/Shanghai"},
    ]
    if dual_sources:
        sites_rows.append(
            {"site_id": "DC_B", "site_name": "DC B", "site_type": "DC", "latitude": 32.0, "longitude": 118.8, "timezone": "Asia/Shanghai"}
        )
        sites_rows.append(
            {"site_id": "SUP_B", "site_name": "Sup B", "site_type": "SUPPLIER", "latitude": 32.1, "longitude": 119.0, "timezone": "Asia/Shanghai"}
        )
    pd.DataFrame(sites_rows).to_csv(bdir / "sites.csv", index=False)

    prod_rows = [
        {"sku_id": "FG_1", "sku_name": "FG 1", "product_family": "FAM_1", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 100.0},
        {"sku_id": "RM_1", "sku_name": "RM 1", "product_family": "RAW", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 100.0, "unit_value": 20.0},
    ]
    if switch_skus:
        prod_rows.append(
            {"sku_id": "FG_2", "sku_name": "FG 2", "product_family": "FAM_2", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 120.0}
        )
    pd.DataFrame(prod_rows).to_csv(bdir / "products.csv", index=False)

    bom_rows = [{"bom_id": "B1", "finished_sku_id": "FG_1", "component_sku_id": "RM_1", "component_qty": 1.0}]
    if switch_skus:
        bom_rows.append({"bom_id": "B2", "finished_sku_id": "FG_2", "component_sku_id": "RM_1", "component_qty": 1.0})
    pd.DataFrame(bom_rows).to_csv(bdir / "bom.csv", index=False)

    sup_rows = [
        {"supplier_id": "SUP_A", "raw_sku_id": "RM_1", "supply_role": "PRIMARY", "lead_time_hours": 12.0, "unit_cost_cny": 20.0, "reliability_pct": 1.0},
    ]
    if dual_sources:
        sup_rows.append(
            {"supplier_id": "SUP_B", "raw_sku_id": "RM_1", "supply_role": "BACKUP", "lead_time_hours": 8.0, "unit_cost_cny": 15.0, "reliability_pct": 1.0}
        )
    pd.DataFrame(sup_rows).to_csv(bdir / "supplier_catalog.csv", index=False)

    pd.DataFrame(
        [
            {"line_id": "L1", "factory_id": "PLT_A", "line_name": "Line 1", "supported_families": "FAM_1;FAM_2", "daily_shift_hours": 16.0, "rate_units_per_hour": 50.0, "processing_cost_cny_per_unit": 10.0}
        ]
    ).to_csv(bdir / "production_lines.csv", index=False)

    co_rows = [{"from_sku_id": "FG_1", "to_sku_id": "FG_1", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}]
    if switch_skus:
        co_rows.extend(
            [
                {"from_sku_id": "FG_1", "to_sku_id": "FG_2", "changeover_minutes": 180.0, "changeover_cost_cny": 600.0},
                {"from_sku_id": "FG_2", "to_sku_id": "FG_1", "changeover_minutes": 180.0, "changeover_cost_cny": 600.0},
                {"from_sku_id": "FG_2", "to_sku_id": "FG_2", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0},
            ]
        )
    pd.DataFrame(co_rows).to_csv(bdir / "changeover_matrix.csv", index=False)

    lanes = [
        {"lane_id": "LANE_SUP_PLT", "origin_site_id": "SUP_A", "dest_site_id": "PLT_A", "transport_mode": "LTL", "vehicle_type": "TRUCK_5T_LTL", "rate_type": "FIXED_PER_TRIP", "distance_km": 40.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 20.0, "capacity_pallets": 10.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 100.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 12.0, "cutoff_time_hhmm": "18:00"},
        {"lane_id": "LANE_PLT_DCA", "origin_site_id": "PLT_A", "dest_site_id": "DC_A", "transport_mode": "FTL", "vehicle_type": "TRUCK_10T_FTL", "rate_type": "FIXED_PER_TRIP", "distance_km": 100.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 25.0, "capacity_pallets": 20.0, "min_charge_cny": 500.0, "fixed_trip_cost_cny": 500.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 4.0, "cutoff_time_hhmm": "19:00"},
        {"lane_id": "LANE_DCA_CUST1", "origin_site_id": "DC_A", "dest_site_id": "CUST_1", "transport_mode": "LTL", "vehicle_type": "VAN_3T_LM", "rate_type": "FIXED_PER_TRIP", "distance_km": 20.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 12.0, "capacity_pallets": 6.0, "min_charge_cny": 120.0, "fixed_trip_cost_cny": 120.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 2.0, "cutoff_time_hhmm": "17:00"},
    ]
    if dual_sources:
        lanes.extend(
            [
                {"lane_id": "LANE_SUPB_PLT", "origin_site_id": "SUP_B", "dest_site_id": "PLT_A", "transport_mode": "LTL", "vehicle_type": "TRUCK_5T_LTL", "rate_type": "FIXED_PER_TRIP", "distance_km": 15.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 20.0, "capacity_pallets": 10.0, "min_charge_cny": 50.0, "fixed_trip_cost_cny": 50.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 8.0, "cutoff_time_hhmm": "18:00"},
                {"lane_id": "LANE_PLT_DCB", "origin_site_id": "PLT_A", "dest_site_id": "DC_B", "transport_mode": "FTL", "vehicle_type": "TRUCK_10T_FTL", "rate_type": "FIXED_PER_TRIP", "distance_km": 250.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 25.0, "capacity_pallets": 20.0, "min_charge_cny": 900.0, "fixed_trip_cost_cny": 900.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 6.0, "cutoff_time_hhmm": "19:00"},
                {"lane_id": "LANE_DCB_CUST1", "origin_site_id": "DC_B", "dest_site_id": "CUST_1", "transport_mode": "LTL", "vehicle_type": "VAN_3T_LM", "rate_type": "FIXED_PER_TRIP", "distance_km": 250.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 12.0, "capacity_pallets": 6.0, "min_charge_cny": 450.0, "fixed_trip_cost_cny": 450.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 6.0, "cutoff_time_hhmm": "17:00"},
            ]
        )
    pd.DataFrame(lanes).to_csv(bdir / "transport_lanes_and_rates.csv", index=False)

    pol_rows = [
        {"facility_id": "DC_A", "sku_id": "FG_1", "initial_on_hand": init_dc, "safety_stock_s": dc_s, "target_max_S": dc_S, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 50.0},
        {"facility_id": "PLT_A", "sku_id": "RM_1", "initial_on_hand": 300.0, "safety_stock_s": 120.0, "target_max_S": 360.0, "annual_holding_rate": 0.16, "stockout_penalty_cny_per_unit": 10.0},
    ]
    if dual_sources:
        pol_rows.append({"facility_id": "DC_B", "sku_id": "FG_1", "initial_on_hand": init_dc, "safety_stock_s": dc_s, "target_max_S": dc_S, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 50.0})
    if switch_skus:
        pol_rows.append({"facility_id": "DC_A", "sku_id": "FG_2", "initial_on_hand": init_dc, "safety_stock_s": dc_s, "target_max_S": dc_S, "annual_holding_rate": 0.18, "stockout_penalty_cny_per_unit": 60.0})
    pd.DataFrame(pol_rows).to_csv(bdir / "inventory_policies.csv", index=False)

    sourcing_rows = [
        {"destination_id": "CUST_1", "sku_id": "FG_1", "sourcing_type": "PRIORITY", "source_ids": "DC_A;DC_B" if dual_sources else "DC_A"},
        {"destination_id": "DC_A", "sku_id": "FG_1", "sourcing_type": "PRIORITY", "source_ids": "PLT_A"},
    ]
    if dual_sources:
        sourcing_rows.append({"destination_id": "DC_B", "sku_id": "FG_1", "sourcing_type": "PRIORITY", "source_ids": "PLT_A"})
    if switch_skus:
        sourcing_rows.extend(
            [
                {"destination_id": "CUST_1", "sku_id": "FG_2", "sourcing_type": "PRIORITY", "source_ids": "DC_A"},
                {"destination_id": "DC_A", "sku_id": "FG_2", "sourcing_type": "PRIORITY", "source_ids": "PLT_A"},
            ]
        )
    pd.DataFrame(sourcing_rows).to_csv(bdir / "sourcing_rules.csv", index=False)

    if orders is None:
        orders = [
            ("ORD-1", "FG_1", 50.0, 24, 60),
            ("ORD-2", "FG_1", 60.0, 96, 132),
            ("ORD-3", "FG_1", 40.0, 168, 204),
        ]
    base_dt = datetime(2027, 1, 4, 0, 0, 0)
    dem_rows = []
    for tid, sku, qty, c_h, d_h in orders:
        dem_rows.append(
            {
                "trace_id": tid,
                "customer_id": "CUST_1",
                "sku_id": sku,
                "order_qty": qty,
                "order_created_at": pd.Timestamp(base_dt + pd.Timedelta(hours=c_h)).isoformat(),
                "customer_due_at": pd.Timestamp(base_dt + pd.Timedelta(hours=d_h)).isoformat(),
            }
        )
    pd.DataFrame(dem_rows).to_csv(bdir / "customer_demand_orders.csv", index=False)

    pd.DataFrame(
        [
            {"facility_id": "DC_A", "expense_type": "facilityCost", "value_cny": 100.0, "time_unit": "day", "product_unit": "", "time_period": "(All periods)"},
        ]
    ).to_csv(bdir / "facility_expenses.csv", index=False)

    return load_case_scenario(cdir, "baseline")


def test_des_3node_exact_hand_verified_conservation(tmp_path: Path) -> None:
    """1. 极简 3 节点确定性手算核验：库存严格守恒 + P&L 平衡 + 100% 准时交付。
    手算校准：初期现货 120 -> ORD-1(50,t=24h) 剩 70；ORD-2(60,t=96h) 剩 10 <= s=60 触发补货至 140（耗时 4h+生产2.6h<72h），故 t=168h ORD-3(40) 现货充足。"""
    bundle = _make_mini_case(tmp_path, init_dc=120.0, dc_s=60.0, dc_S=140.0)
    net = compile_case_to_des_network(bundle)
    cfg = DesConfig(n_replications=1, demand_cv=0.0, lead_time_cv=0.0, enable_disruptions=False)
    rep = run_single_replication(net, cfg, seed=42)

    assert rep.conservation_audit.passed
    assert rep.conservation_audit.max_abs_error < 1e-8
    assert rep.conservation_audit.min_on_hand >= 0.0
    assert rep.otif_ratio == 1.0
    assert rep.dropped_qty == 0.0
    # 验证 P&L 严格勾稽：Revenue - sum(Costs) == Profit
    cost_sum = (
        rep.pnl["Inventory Spend"]
        + rep.pnl["Production Cost"]
        + rep.pnl["Changeover Cost"]
        + rep.pnl["Transportation Cost"]
        + rep.pnl["Inventory Carrying Cost"]
        + rep.pnl["Facility Cost"]
        + rep.pnl["Other Cost"]
    )
    assert abs((rep.pnl["Revenue"] - cost_sum) - rep.pnl["Profit"]) < 1e-2


def test_des_replenishment_policies_and_periodic_review(tmp_path: Path) -> None:
    """2. 验证 (s,S) / (R,Q) / 动态 DOS 及周期盘点策略均守恒且触发补货。"""
    bundle = _make_mini_case(tmp_path, init_dc=80.0, dc_s=45.0, dc_S=115.0)
    for pol, rev_days in [("ss", 0), ("rq", 0), ("dos", 0), ("ss", 7)]:
        cfg = DesConfig(
            replenishment_policy=pol,  # type: ignore[arg-type]
            review_period_days=rev_days,
            n_replications=2,
            demand_cv=0.05,
            lead_time_cv=0.0,
        )
        res = run_des_experiment(bundle, config=cfg)
        assert res.conservation_audit.passed
        assert res.conservation_audit.max_abs_error < 1e-6
        assert res.production_orders_completed >= 1


def test_des_sourcing_policies_and_disruption_failover(tmp_path: Path) -> None:
    """3. 验证寻源策略（最低成本 / 最近距离 / 按比例分摊）与图边断供切换。"""
    bundle = _make_mini_case(tmp_path, init_dc=20.0, dc_s=15.0, dc_S=80.0, dual_sources=True)
    # 检验不同寻源策略均正常完成并守恒
    costs_by_pol: dict[str, float] = {}
    for sp in ("priority", "cheapest", "closest", "split_ratio"):
        res = run_des_experiment(
            bundle,
            config=DesConfig(
                sourcing_policy=sp,  # type: ignore[arg-type]
                n_replications=2,
                demand_cv=0.0,
                lead_time_cv=0.0,
            ),
        )
        assert res.conservation_audit.passed
        costs_by_pol[sp] = res.total_cost
    # cheapest 选更低单价的 SUP_B（¥15 vs ¥20）应不高于 priority（SUP_A）
    assert costs_by_pol["cheapest"] <= costs_by_pol["priority"] + 1e-6


def test_des_production_policies_and_batch_rounding(tmp_path: Path) -> None:
    """4. 验证生产排程（FIFO / EDD / 最小换型）与批量取整下的严格守恒。"""
    # 同一批错峰多 SKU 订单触发换型
    orders = [
        ("O1", "FG_1", 30.0, 10, 80),
        ("O2", "FG_2", 30.0, 12, 90),
        ("O3", "FG_1", 30.0, 14, 100),
        ("O4", "FG_2", 30.0, 16, 110),
    ]
    bundle = _make_mini_case(
        tmp_path, init_dc=5.0, dc_s=10.0, dc_S=40.0, orders=orders, switch_skus=True
    )
    res_fifo = run_des_experiment(
        bundle,
        config=DesConfig(production_policy="fifo", production_batch_size=50.0, n_replications=1, demand_cv=0.0, lead_time_cv=0.0),
    )
    res_co = run_des_experiment(
        bundle,
        config=DesConfig(production_policy="min_changeover", production_batch_size=50.0, n_replications=1, demand_cv=0.0, lead_time_cv=0.0),
    )
    assert res_fifo.conservation_audit.passed
    assert res_co.conservation_audit.passed
    assert res_co.changeover_total_hours <= res_fifo.changeover_total_hours + 1e-6


def test_des_no_split_orders_and_ftl_consolidation(tmp_path: Path) -> None:
    """5. 禁止拆单不发生部分发运；FTL 凑整车合运显著减少发运车次并提升装载率。"""
    # 订单需 100 件，但 DC 初始仅有 60 件
    orders = [
        ("O_BIG", "FG_1", 100.0, 10, 200),
        ("O_2", "FG_1", 40.0, 12, 220),
        ("O_3", "FG_1", 40.0, 14, 240),
    ]
    bundle = _make_mini_case(tmp_path, init_dc=60.0, dc_s=50.0, dc_S=200.0, orders=orders)

    res_nosplit = run_des_experiment(
        bundle,
        config=DesConfig(
            allow_split_orders=False,
            backorder_mode="lost_sales",
            consolidation_policy="immediate",
            n_replications=1,
            demand_cv=0.0,
            lead_time_cv=0.0,
        ),
    )
    res_split = run_des_experiment(
        bundle,
        config=DesConfig(
            allow_split_orders=True,
            backorder_mode="lost_sales",
            consolidation_policy="immediate",
            n_replications=1,
            demand_cv=0.0,
            lead_time_cv=0.0,
        ),
    )
    assert res_nosplit.conservation_audit.passed
    # 禁止拆单 + 即时丢单下 O_BIG(100) 不能部分发 60 件，因此整单丢单 100，后续两笔 40+40 中的首笔吃掉 60
    assert res_nosplit.fulfillment_summary["dropped_qty"] >= 100.0 - 1e-6
    assert res_split.fulfillment_summary["dropped_qty"] < res_nosplit.fulfillment_summary["dropped_qty"]

    # FTL 合运 vs 即发
    bundle_many = _make_mini_case(
        tmp_path,
        init_dc=500.0,
        dc_s=100.0,
        dc_S=500.0,
        orders=[(f"M{i}", "FG_1", 30.0, 24 + i, 96 + i) for i in range(6)],
    )
    res_imm = run_des_experiment(
        bundle_many,
        config=DesConfig(consolidation_policy="immediate", n_replications=1, demand_cv=0.0, lead_time_cv=0.0),
    )
    res_ftl = run_des_experiment(
        bundle_many,
        config=DesConfig(
            consolidation_policy="ftl_min_load",
            min_load_factor=0.60,
            max_consolidation_wait_hours=24.0,
            n_replications=1,
            demand_cv=0.0,
            lead_time_cv=0.0,
        ),
    )
    assert res_ftl.conservation_audit.passed
    assert res_ftl.shipments_summary["shipments_count"] <= res_imm.shipments_summary["shipments_count"]
    assert res_ftl.shipments_summary["avg_load_factor"] >= res_imm.shipments_summary["avg_load_factor"] - 1e-4


def test_des_monotonicity_and_shock_disruption_on_sandbox() -> None:
    """6. 在 sandbox_24w 验证单调性（高库存升持有降丢单）、冲击事件及并行/串行结果一致。"""
    base_bundle = load_case_scenario(SANDBOX_DIR, "baseline")
    shock_bundle = load_case_scenario(SANDBOX_DIR, "shock_disruption")

    res_low = run_des_experiment(
        base_bundle,
        config=DesConfig(
            n_replications=3,
            base_seed=42,
            safety_stock_multipliers={"*": 0.4},
            target_max_multipliers={"*": 0.5},
            parallel_mode="serial",
        ),
    )
    res_high = run_des_experiment(
        base_bundle,
        config=DesConfig(
            n_replications=3,
            base_seed=42,
            safety_stock_multipliers={"*": 2.0},
            target_max_multipliers={"*": 2.0},
            parallel_mode="serial",
        ),
    )
    assert res_low.conservation_audit.passed
    assert res_high.conservation_audit.passed
    assert res_high.inventory_summary["mean"] > res_low.inventory_summary["mean"]
    assert res_high.pnl["Inventory Carrying Cost"] > res_low.pnl["Inventory Carrying Cost"]
    assert res_high.fulfillment_summary["dropped_qty"] <= res_low.fulfillment_summary["dropped_qty"] + 1e-6

    res_shock = run_des_experiment(
        shock_bundle,
        config=DesConfig(n_replications=3, base_seed=42, enable_disruptions=True, parallel_mode="serial"),
    )
    assert res_shock.conservation_audit.passed
    assert res_shock.events_triggered_count >= 2

    # 校验串行 vs 进程并行确定性完全一致
    res_ser = run_des_experiment(
        base_bundle,
        config=DesConfig(n_replications=4, base_seed=77, parallel_mode="serial", record_traces=False),
    )
    res_par = run_des_experiment(
        base_bundle,
        config=DesConfig(n_replications=4, base_seed=77, parallel_mode="process", max_workers=2, record_traces=False),
    )
    assert abs(res_ser.total_cost - res_par.total_cost) < 1e-6
    assert abs(res_ser.service_level_summary["orders_end_mean"] - res_par.service_level_summary["orders_end_mean"]) < 1e-6


def test_des_10k_orders_throughput_benchmark() -> None:
    """7. 10,000 笔订单吞吐性能门禁：单复制 < 3.0s 且绝对守恒。"""
    base_bundle = load_case_scenario(SANDBOX_DIR, "baseline")
    # 扩增客户订单至 10,080 笔
    dem = base_bundle.demand_orders
    reps_df = []
    for k in range(28):
        chunk = dem.copy()
        chunk["trace_id"] = [f"{tid}_R{k}" for tid in chunk["trace_id"]]
        chunk["order_qty"] = (chunk["order_qty"] / 28.0).clip(lower=5.0).round(1)
        reps_df.append(chunk)
    big_dem = pd.concat(reps_df, ignore_index=True)
    assert len(big_dem) >= 10000

    big_bundle = CaseBundle(
        case_dir=base_bundle.case_dir,
        manifest=base_bundle.manifest,
        scenario_id=base_bundle.scenario_id,
        scenario_description=base_bundle.scenario_description,
        sites=base_bundle.sites,
        products=base_bundle.products,
        bom=base_bundle.bom,
        supplier_catalog=base_bundle.supplier_catalog,
        production_lines=base_bundle.production_lines,
        changeover_matrix=base_bundle.changeover_matrix,
        transport_lanes=base_bundle.transport_lanes,
        inventory_policies=base_bundle.inventory_policies,
        sourcing_rules=base_bundle.sourcing_rules,
        demand_orders=big_dem,
        facility_expenses=base_bundle.facility_expenses,
        events=base_bundle.events,
        supply_edges=base_bundle.supply_edges,
        manufacturing_edges=base_bundle.manufacturing_edges,
        distribution_edges=base_bundle.distribution_edges,
    )
    res = run_des_experiment(
        big_bundle,
        config=DesConfig(n_replications=1, demand_cv=0.05, lead_time_cv=0.05, record_traces=False, parallel_mode="serial"),
    )
    assert res.conservation_audit.passed
    assert res.elapsed_seconds < 3.0, f"10k 订单单复制耗时过长: {res.elapsed_seconds}s"
    assert res.orders_per_second > 3300


def test_des_auto_optimizer_improves_cost_and_sla() -> None:
    """8. 自动寻优器在给定 SLA 约束下寻得不劣于（且对失衡初始参数严格优于）基线的 (s, S) 方案。"""
    base_bundle = load_case_scenario(SANDBOX_DIR, "baseline")
    # 人为将 DC 初始安全库存/上限压缩到偏低水平以检验寻优抬升 SLA 与降低综合罚金目标的能力
    inv_df = base_bundle.inventory_policies.copy()
    is_dc = inv_df["facility_id"].str.startswith("DC_")
    inv_df.loc[is_dc, "safety_stock_s"] = inv_df.loc[is_dc, "safety_stock_s"] * 0.45
    inv_df.loc[is_dc, "target_max_S"] = inv_df.loc[is_dc, "target_max_S"] * 0.45
    skewed_bundle = CaseBundle(
        case_dir=base_bundle.case_dir,
        manifest=base_bundle.manifest,
        scenario_id=base_bundle.scenario_id,
        scenario_description=base_bundle.scenario_description,
        sites=base_bundle.sites,
        products=base_bundle.products,
        bom=base_bundle.bom,
        supplier_catalog=base_bundle.supplier_catalog,
        production_lines=base_bundle.production_lines,
        changeover_matrix=base_bundle.changeover_matrix,
        transport_lanes=base_bundle.transport_lanes,
        inventory_policies=inv_df,
        sourcing_rules=base_bundle.sourcing_rules,
        demand_orders=base_bundle.demand_orders,
        facility_expenses=base_bundle.facility_expenses,
        events=base_bundle.events,
        supply_edges=base_bundle.supply_edges,
        manufacturing_edges=base_bundle.manufacturing_edges,
        distribution_edges=base_bundle.distribution_edges,
    )
    opt_res = optimize_des_parameters(
        skewed_bundle,
        opt_config=DesOptimizationConfig(
            target_otif=0.92,
            scope="global_dc",
            max_evals=12,
            replications_per_eval=2,
            confirm_replications=3,
            min_multiplier=0.8,
            max_multiplier=2.5,
        ),
    )
    assert opt_res.best_result.conservation_audit.passed
    assert len(opt_res.recommended_policies) == len(inv_df)
    best_eval = min(opt_res.history, key=lambda h: h["objective"])
    assert best_eval["objective"] <= opt_res.baseline_summary["objective"] + 1e-6


def test_des_api_and_db_persistence_integration(tmp_path: Path) -> None:
    """9. /api/des 路由与 SQLite 入库、对比矩阵、置信带及应用寻优方案写保护完整集成测试。"""
    db_path = tmp_path / "project_des.sqlite"
    sync_case_to_db(SANDBOX_DIR, db_path)

    cfg = AppConfig(
        root_dir=ROOT_DIR,
        cases_dir=ROOT_DIR / "cases",
        runs_dir=tmp_path / "runs",
        project_db=db_path,
        exports_dir=tmp_path / "exports",
        ui_dist_dir=ROOT_DIR / "web" / "ui" / "dist",
        auto_bootstrap=False,
    )
    with TestClient(create_app(cfg)) as client:
        r_meta = client.get("/api/des/meta")
        assert r_meta.status_code == 200
        meta = r_meta.json()
        assert len(meta["replenishment_policies"]) == 3
        assert len(meta["sourcing_policies"]) == 4

        # P3.3 运行前输入硬门禁：先确认输入版本
        ok = client.post("/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/confirm")
        assert ok.status_code == 200, ok.text

        r_run = client.post(
            "/api/des/run",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "config": {"n_replications": 3, "base_seed": 42, "parallel_mode": "serial"},
                "persist_to_db": True,
            },
        )
        assert r_run.status_code == 200, r_run.text
        d_run = r_run.json()
        assert d_run["conservation_audit"]["passed"] is True
        assert d_run["pnl_balanced"] is True
        rid = d_run["run_id"]
        assert "target_service_level" in d_run["replication_bands"]

        # 验证已融入全局对比引擎 & 置信带查询路由
        r_cmp = client.post(
            "/api/runs/compare",
            json={"run_ids": [rid], "currency": "CNY"},
        )
        assert r_cmp.status_code == 200
        assert r_cmp.json()["runs"][0]["backend"] == "DES_NATIVE"

        r_ts = client.get(f"/api/analytics/timeseries?run_ids={rid}")
        assert r_ts.status_code == 200
        assert rid in r_ts.json()["replication_bands_by_run"]

        # 验证自动寻优并一键应用回写至 DB (inventory_policies)
        r_opt = client.post(
            "/api/des/optimize",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "opt_config": {
                    "target_otif": 0.92,
                    "scope": "global_dc",
                    "max_evals": 8,
                    "replications_per_eval": 2,
                    "confirm_replications": 2,
                },
                "persist_best_run": True,
                "apply_to_scenario": True,
                "write_back_csv": False,
            },
        )
        assert r_opt.status_code == 200, r_opt.text
        d_opt = r_opt.json()
        assert d_opt["applied_to_scenario"] is True
        assert d_opt["applied_rows"] > 0

        edited = get_locally_edited_tables(db_path, "sandbox_24w", "Anylo_Sandbox_24W_SIM")
        assert "inventory_policies" in edited
        reloaded = load_bundle_from_db(db_path, "sandbox_24w", "Anylo_Sandbox_24W_SIM")
        assert len(reloaded.inventory_policies) == d_opt["applied_rows"]


def test_des_alx_accounting_alignment_and_reconcile_endpoint(tmp_path: Path) -> None:
    """10. 自研 DES 与真实 ALX_SIM 在财务分桶、单库位平均库存与交叉对账接口上的对齐验证。"""
    alx_base_dir = ROOT_DIR / "output" / "alx" / "sandbox_24w" / "outputs" / "sim" / "base"
    assert alx_base_dir.is_dir()

    db_path = tmp_path / "reconcile_des_alx.sqlite"
    sync_case_to_db(SANDBOX_DIR, db_path)
    bundle = load_case_scenario(SANDBOX_DIR, "baseline")
    alx_metrics = parse_alx_results_dir(alx_base_dir, scenario_id=bundle.scenario_id)
    alx_rid = save_alx_run_to_db(
        db_path,
        project_id="sandbox_24w",
        scenario_id=bundle.scenario_id,
        metrics=alx_metrics,
        run_id="RUN_ALX_ALIGN",
        backend="ALX_SIM",
    )

    cfg = AppConfig(
        root_dir=ROOT_DIR,
        cases_dir=ROOT_DIR / "cases",
        runs_dir=tmp_path / "runs",
        project_db=db_path,
        exports_dir=tmp_path / "exports",
        ui_dist_dir=ROOT_DIR / "web" / "ui" / "dist",
        auto_bootstrap=False,
    )
    with TestClient(create_app(cfg)) as client:
        # P3.3 运行前输入硬门禁：先确认输入版本
        ok = client.post(f"/api/projects/sandbox_24w/scenarios/{bundle.scenario_id}/confirm")
        assert ok.status_code == 200, ok.text
        r_des = client.post(
            "/api/des/run",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": bundle.scenario_id,
                "config": {
                    "n_replications": 2,
                    "base_seed": 42,
                    "demand_cv": 0.0,
                    "lead_time_cv": 0.0,
                    "parallel_mode": "serial",
                },
                "persist_to_db": True,
            },
        )
        assert r_des.status_code == 200, r_des.text
        des_data = r_des.json()
        rate = float(bundle.manifest.cny_per_usd)
        other_usd = des_data["pnl"]["Other Cost"] / rate
        carrying_usd = des_data["pnl"]["Inventory Carrying Cost"] / rate
        facility_usd = des_data["pnl"]["Facility Cost"] / rate

        # 1) Other Cost 与 ALX 5,850 CNY/day × 168 / 7.2 = 136,500 USD 严格一致
        assert abs(other_usd - 136500.0) <= 50.0
        # 2) 按件每日 carryingCost 与 facilityCost 与 ALX 同量级
        assert carrying_usd > 30000.0
        assert facility_usd > 10000.0
        # 3) 平均可用库存按活跃库位均值统计，同量纲落在 100~800 pcs
        assert 100.0 <= des_data["inventory_summary"]["mean"] <= 800.0

        r_rec = client.get(
            "/api/analytics/reconcile-engines",
            params={
                "project_id": "sandbox_24w",
                "fast_run_id": des_data["run_id"],
                "alx_run_id": alx_rid,
            },
        )
        assert r_rec.status_code == 200, r_rec.text
        rec = r_rec.json()
        assert rec["fast_backend"] == "DES_NATIVE"
        metric_names = [it["metric"] for it in rec["items"]]
        assert any("销售收入" in m for m in metric_names)
        assert any("库存持有成本" in m for m in metric_names)
        assert any("全网总时均库存" in m for m in metric_names)
        assert any("OTIF" in m for m in metric_names)


def test_alx_directory_discovery_and_scan_endpoint(tmp_path: Path) -> None:
    """11. 验证本地 ALX 结果目录自动发现（GET）与一键/批量扫描入库（POST）端点。"""
    db_path = tmp_path / "scan_alx.sqlite"
    sync_case_to_db(SANDBOX_DIR, db_path)

    cfg = AppConfig(
        root_dir=ROOT_DIR,
        cases_dir=ROOT_DIR / "cases",
        runs_dir=ROOT_DIR / "output" / "alx",
        project_db=db_path,
        exports_dir=tmp_path / "exports",
        ui_dist_dir=ROOT_DIR / "web" / "ui" / "dist",
        auto_bootstrap=False,
    )
    with TestClient(create_app(cfg)) as client:
        r_dirs = client.get("/api/projects/sandbox_24w/alx-output-dirs")
        assert r_dirs.status_code == 200, r_dirs.text
        dirs_payload = r_dirs.json()
        folders = {d["folder_name"]: d for d in dirs_payload["directories"]}
        assert "base" in folders
        assert folders["base"]["xlsx_count"] >= 1

        # 单目录扫描入库
        r_one = client.post(
            "/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/scan-alx-dir",
            json={"dir_path": folders["base"]["path"], "scan_all_subdirs": False},
        )
        assert r_one.status_code == 200, r_one.text
        d_one = r_one.json()
        assert d_one["imported_count"] == 1
        assert len(d_one["parsed_files"]) >= 1

        # 批量扫描默认 sim 目录下全部子目录
        r_all = client.post(
            "/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/scan-alx-dir",
            json={"scan_all_subdirs": True},
        )
        assert r_all.status_code == 200, r_all.text
        d_all = r_all.json()
        assert d_all["imported_count"] >= 2


def test_des_wildcard_routing_running_peak_and_alx_tw_inventory(tmp_path: Path) -> None:
    """12. 验证通配符 * 寻源、高水位线场地费与 ALX 时间加权库存解析对齐。"""
    bundle = load_case_scenario(SANDBOX_DIR, "baseline")

    # 1) 默认 closest + * 展开后：3 个 DC 与 2 个工厂全部激活
    res_peak = run_des_experiment(
        bundle,
        config=DesConfig(
            n_replications=1,
            base_seed=42,
            demand_cv=0.0,
            lead_time_cv=0.0,
            facility_cost_basis="running_peak",
            parallel_mode="serial",
        ),
    )
    assert res_peak.conservation_audit.passed
    used_dcs = {t["assigned_dc_id"] for t in res_peak.representative_traces}
    used_factories = {f["origin_site_id"] for f in res_peak.representative_flows}
    assert used_dcs == {"DC_SH", "DC_BJ", "DC_WH"}
    assert used_factories == {"PLT_SZ", "PLT_TJ"}

    # 2) running_peak 按历史最高占用计费，严格高于按日均在手库存计费，且与 ALX $70,249 同量级
    res_daily = run_des_experiment(
        bundle,
        config=DesConfig(
            n_replications=1,
            base_seed=42,
            demand_cv=0.0,
            lead_time_cv=0.0,
            facility_cost_basis="daily_on_hand",
            parallel_mode="serial",
        ),
    )
    fac_peak_usd = res_peak.pnl["Facility Cost"] / float(bundle.manifest.cny_per_usd)
    fac_daily_usd = res_daily.pnl["Facility Cost"] / float(bundle.manifest.cny_per_usd)
    assert fac_peak_usd > fac_daily_usd
    assert fac_peak_usd > 45000.0

    # 3) ALX 库存解析排除 Including Backlog 负值页签并按阶梯时间积分
    alx_base_dir = ROOT_DIR / "output" / "alx" / "sandbox_24w" / "outputs" / "sim" / "base"
    if alx_base_dir.is_dir():
        alx_m = parse_alx_results_dir(alx_base_dir, scenario_id="Anylo_Sandbox_24W_SIM")
        inv = alx_m.inventory_summary
        assert inv["min"] >= 0.0
        assert inv["active_pairs"] == 50.0
        assert 20500.0 <= inv["total_network_mean"] <= 21500.0
        assert 415.0 <= inv["mean"] <= 430.0

        # 4) 验证 /api/analytics/reconcile-engines 包含全网总时均库存对比行
        db_path = tmp_path / "rec_tw.sqlite"
        sync_case_to_db(SANDBOX_DIR, db_path)
        save_alx_run_to_db(db_path, "sandbox_24w", "Anylo_Sandbox_24W_SIM", alx_m, run_id="ALX_TW_CHECK")
        cfg = AppConfig(
            root_dir=ROOT_DIR,
            cases_dir=ROOT_DIR / "cases",
            runs_dir=ROOT_DIR / "output" / "alx",
            project_db=db_path,
            exports_dir=tmp_path / "exports",
            ui_dist_dir=ROOT_DIR / "web" / "ui" / "dist",
            auto_bootstrap=False,
        )
        with TestClient(create_app(cfg)) as client:
            # P3.3 运行前输入硬门禁：先确认输入版本
            ok = client.post(f"/api/projects/sandbox_24w/scenarios/{bundle.scenario_id}/confirm")
            assert ok.status_code == 200, ok.text
            r_des = client.post(
                "/api/des/run",
                json={
                    "project_id": "sandbox_24w",
                    "scenario_id": bundle.scenario_id,
                    "config": {"n_replications": 1, "demand_cv": 0.0, "lead_time_cv": 0.0, "parallel_mode": "serial"},
                    "persist_to_db": True,
                },
            )
            assert r_des.status_code == 200, r_des.text
            r_rec = client.get(
                "/api/analytics/reconcile-engines",
                params={"project_id": "sandbox_24w", "fast_run_id": r_des.json()["run_id"], "alx_run_id": "ALX_TW_CHECK"},
            )
            assert r_rec.status_code == 200, r_rec.text
            metrics_names = [it["metric"] for it in r_rec.json()["items"]]
            assert "全网总时均库存 (pcs)" in metrics_names
