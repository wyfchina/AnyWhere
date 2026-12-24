"""阶段 3 M3.2 验收测试：5 万+ SKU/千级客户压测、普适硬隔离/ADI-CV²/BOM 亲和度与快循环连通。"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from engine.etl import (
    AdiCv2Classifier,
    CustomerClusterConfig,
    ProductClusterConfig,
    cluster_case_bundle,
    render_fidelity_report_markdown,
)
from engine.scenario_loader import CaseBundle, CaseManifest
from engine.sop.fast_loop import run_fast_loop


def _make_manifest(case_id: str, horizon_weeks: int = 12) -> CaseManifest:
    return CaseManifest(
        case_id=case_id,
        description="M3.2 Clustering Test",
        scenario_version="3.4.3",
        scenario_type="SIM",
        horizon_start="2027-01-04T00:00:00",
        horizon_weeks=horizon_weeks,
        timezone="Asia/Shanghai",
        currency="CNY",
        alx_export_currency="USD",
        cny_per_usd=7.2,
        default_country="China",
    )


def test_50k_sku_1k_customer_stress_and_fidelity() -> None:
    """构造 50,000 SKU × 1,000 客户 × 100,000 订单压测集，核验运行效率与 <2% 守恒保真度。"""
    rng = np.random.default_rng(2027)
    n_skus = 50_000
    n_custs = 1_000
    n_orders = 100_000

    # 3 个区域中心（上海/北京/武汉周边离散分布）
    centers_lat = np.array([31.23, 39.90, 30.59])
    centers_lon = np.array([121.47, 116.40, 114.30])
    dcs = pd.DataFrame(
        [
            {"site_id": "SUP_1", "site_name": "Sup 1", "site_type": "SUPPLIER", "latitude": 31.4, "longitude": 120.8, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"shipping": "07:00-19:00"}), "dock_gates_count": 2},
            {"site_id": "FAC_1", "site_name": "Fac 1", "site_type": "FACTORY", "latitude": 31.3, "longitude": 120.6, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"production": "06:00-22:00"}), "dock_gates_count": 2},
            {"site_id": "DC_E", "site_name": "DC East", "site_type": "DC", "latitude": 31.23, "longitude": 121.47, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"shipping": "07:00-18:00"}), "dock_gates_count": 3},
            {"site_id": "DC_N", "site_name": "DC North", "site_type": "DC", "latitude": 39.90, "longitude": 116.40, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"shipping": "07:00-18:00"}), "dock_gates_count": 3},
            {"site_id": "DC_C", "site_name": "DC Central", "site_type": "DC", "latitude": 30.59, "longitude": 114.30, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"shipping": "07:00-18:00"}), "dock_gates_count": 3},
        ]
    )
    reg_idx = rng.integers(0, 3, size=n_custs)
    custs = pd.DataFrame(
        {
            "site_id": [f"CUST_{i:04d}" for i in range(n_custs)],
            "site_name": [f"Customer {i}" for i in range(n_custs)],
            "site_type": "CUSTOMER",
            "latitude": centers_lat[reg_idx] + rng.normal(0.0, 0.35, size=n_custs),
            "longitude": centers_lon[reg_idx] + rng.normal(0.0, 0.35, size=n_custs),
            "timezone": "Asia/Shanghai",
            "open_hours_json": json.dumps({"receiving": "08:00-18:00"}),
            "dock_gates_count": 1,
        }
    )
    sites_df = pd.concat([dcs, custs], ignore_index=True)

    fams = rng.choice(["FAM_A", "FAM_B", "FAM_C"], size=n_skus, p=[0.4, 0.35, 0.25])
    fg_df = pd.DataFrame(
        {
            "sku_id": [f"SKU_{i:05d}" for i in range(n_skus)],
            "sku_name": [f"Prod {i}" for i in range(n_skus)],
            "product_family": fams,
            "base_unit": "pcs",
            "unit_weight_kg": rng.uniform(1.0, 8.0, size=n_skus).round(2),
            "unit_volume_m3": rng.uniform(0.005, 0.04, size=n_skus).round(4),
            "units_per_pallet": rng.choice([20.0, 30.0, 40.0], size=n_skus),
            "unit_value": rng.uniform(50.0, 400.0, size=n_skus).round(2),
        }
    )
    rm_df = pd.DataFrame(
        [{"sku_id": "RAW_01", "sku_name": "Raw 01", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 0.5, "unit_volume_m3": 0.002, "units_per_pallet": 200.0, "unit_value": 15.0}]
    )
    products_df = pd.concat([fg_df, rm_df], ignore_index=True)

    # 100,000 条订单分布到 50,000 SKU 与 1,000 客户
    sku_pool = fg_df["sku_id"].to_numpy()
    cust_pool = custs["site_id"].to_numpy()
    dates = np.array([f"2027-01-{4 + (d % 21):02d}T09:00:00+08:00" for d in range(21)])
    due_dates = np.array([f"2027-01-{6 + (d % 21):02d}T18:00:00+08:00" for d in range(21)])
    d_idx = rng.integers(0, 21, size=n_orders)
    demand_df = pd.DataFrame(
        {
            "trace_id": [f"TR_{i:06d}" for i in range(n_orders)],
            "customer_id": cust_pool[rng.integers(0, n_custs, size=n_orders)],
            "sku_id": sku_pool[rng.integers(0, n_skus, size=n_orders)],
            "order_qty": rng.integers(5, 80, size=n_orders).astype(float),
            "order_created_at": dates[d_idx],
            "customer_due_at": due_dates[d_idx],
        }
    )

    bundle = CaseBundle(
        case_dir=Path("."),
        manifest=_make_manifest("stress_50k"),
        scenario_id="stress_50k_base",
        scenario_description="50k SKU Stress",
        sites=sites_df,
        products=products_df,
        bom=pd.DataFrame(columns=["bom_id", "finished_sku_id", "component_sku_id", "component_qty"]),
        supplier_catalog=pd.DataFrame(columns=["supplier_id", "raw_sku_id", "supply_role", "lead_time_hours", "unit_cost_cny", "reliability_pct"]),
        production_lines=pd.DataFrame([{"line_id": "L1", "factory_id": "FAC_1", "line_name": "L1", "supported_families": "FAM_A;FAM_B;FAM_C", "daily_shift_hours": 16.0, "rate_units_per_hour": 500.0, "processing_cost_cny_per_unit": 10.0}]),
        changeover_matrix=pd.DataFrame(columns=["from_sku_id", "to_sku_id", "changeover_minutes", "changeover_cost_cny"]),
        transport_lanes=pd.DataFrame(
            [
                {"lane_id": "L_FD", "origin_site_id": "FAC_1", "dest_site_id": "DC_E", "transport_mode": "FTL", "vehicle_type": "V10", "rate_type": "FIXED_PER_TRIP", "distance_km": 60.0, "capacity_weight_kg": 10000.0, "capacity_volume_m3": 40.0, "capacity_pallets": 20.0, "min_charge_cny": 300.0, "fixed_trip_cost_cny": 400.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 2.0, "cutoff_time_hhmm": "19:00"},
                {"lane_id": "L_DC", "origin_site_id": "DC_E", "dest_site_id": "CUST_0000", "transport_mode": "LTL", "vehicle_type": "VAN", "rate_type": "PER_KG_WITH_MIN", "distance_km": 20.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 8.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 60.0, "rate_per_km_cny": 1.5, "rate_per_kg_cny": 0.1, "transit_hours": 0.5, "cutoff_time_hhmm": "17:00"},
            ]
        ),
        inventory_policies=pd.DataFrame(columns=["facility_id", "sku_id", "initial_on_hand", "safety_stock_s", "target_max_S", "annual_holding_rate", "stockout_penalty_cny_per_unit"]),
        sourcing_rules=pd.DataFrame(columns=["destination_id", "sku_id", "sourcing_type", "source_ids"]),
        demand_orders=demand_df,
        facility_expenses=pd.DataFrame(columns=["facility_id", "expense_type", "value_cny", "time_unit", "product_unit", "time_period"]),
        events=pd.DataFrame(columns=["event_id", "name", "event_type", "target_kind", "target_object", "new_state", "coefficient", "occurrence_type", "occurrence_at", "end_at", "delay_days", "trigger", "probability"]),
    )

    t0 = time.perf_counter()
    res = cluster_case_bundle(
        bundle,
        product_cfg=ProductClusterConfig(target_clusters=40, seed=42),
        customer_cfg=CustomerClusterConfig(target_clusters=45, seed=42),
    )
    elapsed = time.perf_counter() - t0

    assert elapsed < 30.0, f"50k 聚类耗时过长: {elapsed:.2f}s"
    f = res.fidelity
    assert f.raw_finished_skus == n_skus
    assert f.rep_finished_skus <= 45
    assert f.raw_customers == n_custs
    assert f.rep_customers <= 45
    assert f.total_demand_qty_error_pct < 0.01
    assert f.total_demand_value_error_pct < 0.5
    assert f.weighted_ton_km_error_pct < 2.0
    assert f.service_area_max_diff_pct < 2.0
    assert f.passed is True
    assert len(res.sku_cluster_map) == n_skus
    assert len(res.customer_cluster_map) == n_custs
    # 反解权重在每个代表簇内之和必须等于 1
    share_sums = res.sku_cluster_map.groupby("rep_sku_id")["demand_share_in_cluster"].sum()
    assert np.allclose(share_sums.to_numpy(), 1.0, atol=1e-3)


def test_universal_hard_partition_pinned_adi_and_bom_affinity(tmp_path: Path) -> None:
    """验证冷链硬隔离、KA/重点 SKU 白名单、ADI-CV² 四象限、BOM 签名零混并与外部矩阵。"""
    sites_df = pd.DataFrame(
        [
            {"site_id": "SUP_1", "site_name": "S1", "site_type": "SUPPLIER", "latitude": 31.4, "longitude": 120.8, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"shipping": "07:00-19:00"}), "dock_gates_count": 2},
            {"site_id": "FAC_1", "site_name": "F1", "site_type": "FACTORY", "latitude": 31.3, "longitude": 120.6, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"production": "06:00-22:00"}), "dock_gates_count": 2},
            {"site_id": "DC_1", "site_name": "D1", "site_type": "DC", "latitude": 31.23, "longitude": 121.47, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"shipping": "07:00-18:00"}), "dock_gates_count": 2},
            {"site_id": "KA_CUST", "site_name": "KA VIP", "site_type": "CUSTOMER", "latitude": 31.20, "longitude": 121.42, "timezone": "Asia/Shanghai", "service_tier": "KA"},
            {"site_id": "C_A", "site_name": "CA", "site_type": "CUSTOMER", "latitude": 31.21, "longitude": 121.43, "timezone": "Asia/Shanghai", "service_tier": "STD"},
            {"site_id": "C_B", "site_name": "CB", "site_type": "CUSTOMER", "latitude": 31.22, "longitude": 121.44, "timezone": "Asia/Shanghai", "service_tier": "STD"},
        ]
    )
    products_df = pd.DataFrame(
        [
            {"sku_id": "VIP_SKU", "sku_name": "VIP", "product_family": "DAIRY", "temp_zone": "CHILLED", "base_unit": "pcs", "unit_weight_kg": 1.0, "unit_volume_m3": 0.01, "units_per_pallet": 40.0, "unit_value": 200.0},
            {"sku_id": "CH_1", "sku_name": "CH1", "product_family": "DAIRY", "temp_zone": "CHILLED", "base_unit": "pcs", "unit_weight_kg": 1.0, "unit_volume_m3": 0.01, "units_per_pallet": 40.0, "unit_value": 50.0},
            {"sku_id": "CH_2", "sku_name": "CH2", "product_family": "DAIRY", "temp_zone": "CHILLED", "base_unit": "pcs", "unit_weight_kg": 1.0, "unit_volume_m3": 0.01, "units_per_pallet": 40.0, "unit_value": 55.0},
            {"sku_id": "FZ_1", "sku_name": "FZ1", "product_family": "DAIRY", "temp_zone": "FROZEN", "base_unit": "pcs", "unit_weight_kg": 1.0, "unit_volume_m3": 0.01, "units_per_pallet": 40.0, "unit_value": 60.0},
            {"sku_id": "FZ_2", "sku_name": "FZ2", "product_family": "DAIRY", "temp_zone": "FROZEN", "base_unit": "pcs", "unit_weight_kg": 1.0, "unit_volume_m3": 0.01, "units_per_pallet": 40.0, "unit_value": 65.0},
            {"sku_id": "RM_A", "sku_name": "RMA", "product_family": "RAW_MAT", "temp_zone": "AMBIENT", "base_unit": "pcs", "unit_weight_kg": 0.2, "unit_volume_m3": 0.002, "units_per_pallet": 200.0, "unit_value": 10.0},
            {"sku_id": "RM_B", "sku_name": "RMB", "product_family": "RAW_MAT", "temp_zone": "AMBIENT", "base_unit": "pcs", "unit_weight_kg": 0.2, "unit_volume_m3": 0.002, "units_per_pallet": 200.0, "unit_value": 12.0},
        ]
    )
    # CH_1 与 CH_2 虽同温层但使用不同原料 BOM；FZ_1 与 FZ_2 使用相同原料
    bom_df = pd.DataFrame(
        [
            {"bom_id": "B_CH1", "finished_sku_id": "CH_1", "component_sku_id": "RM_A", "component_qty": 1.0},
            {"bom_id": "B_CH2", "finished_sku_id": "CH_2", "component_sku_id": "RM_B", "component_qty": 1.0},
            {"bom_id": "B_FZ1", "finished_sku_id": "FZ_1", "component_sku_id": "RM_B", "component_qty": 2.0},
            {"bom_id": "B_FZ2", "finished_sku_id": "FZ_2", "component_sku_id": "RM_B", "component_qty": 2.0},
        ]
    )

    # 构造覆盖 SMOOTH(CH_1), INTERMITTENT(FZ_1), LUMPY(CH_2) 的时序订单
    dem_rows = []
    for wk in range(8):
        dt = f"2027-01-{4 + wk * 7 if wk < 3 else 4}T09:00:00+08:00"
        dt = (pd.Timestamp("2027-01-04T09:00:00+08:00") + pd.Timedelta(days=wk * 7)).isoformat()
        due = (pd.Timestamp("2027-01-06T18:00:00+08:00") + pd.Timedelta(days=wk * 7)).isoformat()
        dem_rows.append({"trace_id": f"SM_{wk}", "customer_id": "KA_CUST", "sku_id": "CH_1", "order_qty": 100.0, "order_created_at": dt, "customer_due_at": due})
        if wk in (0, 6):
            dem_rows.append({"trace_id": f"INT_{wk}", "customer_id": "C_A", "sku_id": "FZ_1", "order_qty": 50.0, "order_created_at": dt, "customer_due_at": due})
            dem_rows.append({"trace_id": f"LMP_{wk}", "customer_id": "C_B", "sku_id": "CH_2", "order_qty": 10.0 if wk == 0 else 200.0, "order_created_at": dt, "customer_due_at": due})
    dem_rows.append({"trace_id": "VIP_1", "customer_id": "KA_CUST", "sku_id": "VIP_SKU", "order_qty": 40.0, "order_created_at": "2027-01-04T09:00:00+08:00", "customer_due_at": "2027-01-06T18:00:00+08:00"})
    dem_rows.append({"trace_id": "FZ2_1", "customer_id": "C_B", "sku_id": "FZ_2", "order_qty": 30.0, "order_created_at": "2027-01-04T09:00:00+08:00", "customer_due_at": "2027-01-06T18:00:00+08:00"})

    # 外部真实路网距离矩阵
    ext_path = tmp_path / "ext_dist.csv"
    pd.DataFrame(
        [
            {"origin_site_id": "DC_1", "dest_site_id": "KA_CUST", "distance_km": 12.0},
            {"origin_site_id": "DC_1", "dest_site_id": "C_A", "distance_km": 15.0},
            {"origin_site_id": "DC_1", "dest_site_id": "C_B", "distance_km": 18.0},
        ]
    ).to_csv(ext_path, index=False)

    # 1. 验证 ADI-CV² 四象限分类准确性
    cls_res = AdiCv2Classifier().classify(pd.DataFrame(dem_rows), products_df, horizon_weeks=8, horizon_start="2027-01-04T00:00:00")
    cls_map = dict(zip(cls_res["sku_id"], cls_res["demand_class"]))
    assert cls_map["CH_1"] == "SMOOTH"
    assert cls_map["FZ_1"] == "INTERMITTENT"
    assert cls_map["CH_2"] == "LUMPY"

    bundle = CaseBundle(
        case_dir=tmp_path,
        manifest=_make_manifest("cold_chain", horizon_weeks=8),
        scenario_id="cold_chain_base",
        scenario_description="Cold Chain",
        sites=sites_df,
        products=products_df,
        bom=bom_df,
        supplier_catalog=pd.DataFrame(
            [
                {"supplier_id": "SUP_1", "raw_sku_id": "RM_A", "supply_role": "PRIMARY", "lead_time_hours": 8.0, "unit_cost_cny": 10.0, "reliability_pct": 99.0},
                {"supplier_id": "SUP_1", "raw_sku_id": "RM_B", "supply_role": "PRIMARY", "lead_time_hours": 8.0, "unit_cost_cny": 12.0, "reliability_pct": 99.0},
            ]
        ),
        production_lines=pd.DataFrame([{"line_id": "L1", "factory_id": "FAC_1", "line_name": "L1", "supported_families": "DAIRY", "daily_shift_hours": 16.0, "rate_units_per_hour": 100.0, "processing_cost_cny_per_unit": 8.0}]),
        changeover_matrix=pd.DataFrame(columns=["from_sku_id", "to_sku_id", "changeover_minutes", "changeover_cost_cny"]),
        transport_lanes=pd.DataFrame([{"lane_id": "L1", "origin_site_id": "FAC_1", "dest_site_id": "DC_1", "transport_mode": "FTL", "vehicle_type": "V10", "rate_type": "FIXED_PER_TRIP", "distance_km": 40.0, "capacity_weight_kg": 10000.0, "capacity_volume_m3": 40.0, "capacity_pallets": 20.0, "min_charge_cny": 300.0, "fixed_trip_cost_cny": 400.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 1.5, "cutoff_time_hhmm": "19:00"}]),
        inventory_policies=pd.DataFrame(columns=["facility_id", "sku_id", "initial_on_hand", "safety_stock_s", "target_max_S", "annual_holding_rate", "stockout_penalty_cny_per_unit"]),
        sourcing_rules=pd.DataFrame(columns=["destination_id", "sku_id", "sourcing_type", "source_ids"]),
        demand_orders=pd.DataFrame(dem_rows),
        facility_expenses=pd.DataFrame(columns=["facility_id", "expense_type", "value_cny", "time_unit", "product_unit", "time_period"]),
        events=pd.DataFrame(columns=["event_id", "name", "event_type", "target_kind", "target_object", "new_state", "coefficient", "occurrence_type", "occurrence_at", "end_at", "delay_days", "trigger", "probability"]),
    )

    res = cluster_case_bundle(
        bundle,
        product_cfg=ProductClusterConfig(
            hard_partition_cols=["product_family", "temp_zone"],
            pinned_sku_ids=["VIP_SKU"],
            demand_classifier="adi_cv2",
            bom_affinity_mode="signature",
            target_clusters=4,
        ),
        customer_cfg=CustomerClusterConfig(
            hard_partition_cols=["service_tier"],
            pinned_customer_ids=["KA_CUST"],
            geo_mode="grid",
            grid_step_deg=0.1,
            distance_metric="matrix",
            external_distance_matrix_path=str(ext_path),
        ),
    )

    assert "VIP_SKU" in set(res.clustered_bundle.products["sku_id"])
    assert "KA_CUST" in set(res.clustered_bundle.sites["site_id"])
    # 硬隔离 + BOM 签名保证零跨温层混并与零 BOM 混并
    assert res.fidelity.cross_bom_mix_rate == 0.0
    md = render_fidelity_report_markdown(res)
    assert "跨 BOM 组件混并率" in md


def test_clustered_bundle_runs_through_fast_loop() -> None:
    """验证 60 SKU × 30 客户案例降维后可直接送入快循环收敛并 6/6 契约通过。"""
    rng = np.random.default_rng(99)
    dcs = pd.DataFrame(
        [
            {"site_id": "SUP_1", "site_name": "Sup 1", "site_type": "SUPPLIER", "latitude": 31.4, "longitude": 120.8, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"shipping": "07:00-19:00"}), "dock_gates_count": 2},
            {"site_id": "FAC_1", "site_name": "Fac 1", "site_type": "FACTORY", "latitude": 31.3, "longitude": 120.6, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"production": "06:00-22:00"}), "dock_gates_count": 2},
            {"site_id": "DC_1", "site_name": "DC 1", "site_type": "DC", "latitude": 31.23, "longitude": 121.47, "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"receiving": "06:00-20:00", "shipping": "07:00-19:00"}), "dock_gates_count": 3},
        ]
    )
    custs = pd.DataFrame(
        [
            {"site_id": f"C_{i:03d}", "site_name": f"Cust {i}", "site_type": "CUSTOMER", "latitude": 31.1 + float(rng.uniform(-0.2, 0.2)), "longitude": 121.4 + float(rng.uniform(-0.2, 0.2)), "timezone": "Asia/Shanghai", "open_hours_json": json.dumps({"receiving": "08:00-18:00"}), "dock_gates_count": 1}
            for i in range(30)
        ]
    )
    fg_df = pd.DataFrame(
        [
            {"sku_id": f"P_{i:03d}", "sku_name": f"P {i}", "product_family": "FAM_A" if i % 2 == 0 else "FAM_B", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 40.0, "unit_value": 120.0}
            for i in range(60)
        ]
    )
    rm_df = pd.DataFrame(
        [{"sku_id": "RM_1", "sku_name": "RM 1", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 0.5, "unit_volume_m3": 0.002, "units_per_pallet": 200.0, "unit_value": 20.0}]
    )
    bom_df = pd.DataFrame(
        [{"bom_id": f"P_{i:03d}_B", "finished_sku_id": f"P_{i:03d}", "component_sku_id": "RM_1", "component_qty": 1.0} for i in range(60)]
    )
    dem_rows = []
    for i in range(60):
        dem_rows.append(
            {
                "trace_id": f"D_{i:03d}",
                "customer_id": f"C_{i % 30:03d}",
                "sku_id": f"P_{i:03d}",
                "order_qty": 40.0,
                "order_created_at": f"2027-01-{4 + (i % 4) * 7:02d}T09:00:00+08:00",
                "customer_due_at": f"2027-01-{6 + (i % 4) * 7:02d}T18:00:00+08:00",
            }
        )

    bundle = CaseBundle(
        case_dir=Path("."),
        manifest=_make_manifest("cluster_fast", horizon_weeks=4),
        scenario_id="cluster_fast_base",
        scenario_description="Cluster to FastLoop",
        sites=pd.concat([dcs, custs], ignore_index=True),
        products=pd.concat([fg_df, rm_df], ignore_index=True),
        bom=bom_df,
        supplier_catalog=pd.DataFrame([{"supplier_id": "SUP_1", "raw_sku_id": "RM_1", "supply_role": "PRIMARY", "lead_time_hours": 8.0, "unit_cost_cny": 20.0, "reliability_pct": 99.0}]),
        production_lines=pd.DataFrame([{"line_id": "L1", "factory_id": "FAC_1", "line_name": "L1", "supported_families": "FAM_A;FAM_B", "daily_shift_hours": 16.0, "rate_units_per_hour": 120.0, "processing_cost_cny_per_unit": 10.0}]),
        changeover_matrix=pd.DataFrame(columns=["from_sku_id", "to_sku_id", "changeover_minutes", "changeover_cost_cny"]),
        transport_lanes=pd.DataFrame(
            [
                {"lane_id": "LN_SF", "origin_site_id": "SUP_1", "dest_site_id": "FAC_1", "transport_mode": "LTL", "vehicle_type": "V5", "rate_type": "PER_KG_WITH_MIN", "distance_km": 30.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 20.0, "capacity_pallets": 10.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 80.0, "rate_per_km_cny": 2.0, "rate_per_kg_cny": 0.1, "transit_hours": 1.0, "cutoff_time_hhmm": "18:00"},
                {"lane_id": "LN_FD", "origin_site_id": "FAC_1", "dest_site_id": "DC_1", "transport_mode": "FTL", "vehicle_type": "V10", "rate_type": "FIXED_PER_TRIP", "distance_km": 40.0, "capacity_weight_kg": 10000.0, "capacity_volume_m3": 40.0, "capacity_pallets": 20.0, "min_charge_cny": 300.0, "fixed_trip_cost_cny": 400.0, "rate_per_km_cny": 0.0, "rate_per_kg_cny": 0.0, "transit_hours": 1.5, "cutoff_time_hhmm": "19:00"},
                {"lane_id": "LN_DC", "origin_site_id": "DC_1", "dest_site_id": "C_000", "transport_mode": "LTL", "vehicle_type": "VAN", "rate_type": "PER_KG_WITH_MIN", "distance_km": 15.0, "capacity_weight_kg": 2000.0, "capacity_volume_m3": 10.0, "capacity_pallets": 8.0, "min_charge_cny": 100.0, "fixed_trip_cost_cny": 60.0, "rate_per_km_cny": 1.5, "rate_per_kg_cny": 0.1, "transit_hours": 0.5, "cutoff_time_hhmm": "17:00"},
            ]
        ),
        inventory_policies=pd.DataFrame([{"facility_id": "DC_1", "sku_id": "P_000", "initial_on_hand": 100.0, "safety_stock_s": 50.0, "target_max_S": 150.0, "annual_holding_rate": 0.12, "stockout_penalty_cny_per_unit": 20.0}]),
        sourcing_rules=pd.DataFrame(columns=["destination_id", "sku_id", "sourcing_type", "source_ids"]),
        demand_orders=pd.DataFrame(dem_rows),
        facility_expenses=pd.DataFrame(columns=["facility_id", "expense_type", "value_cny", "time_unit", "product_unit", "time_period"]),
        events=pd.DataFrame(columns=["event_id", "name", "event_type", "target_kind", "target_object", "new_state", "coefficient", "occurrence_type", "occurrence_at", "end_at", "delay_days", "trigger", "probability"]),
    )

    cl_res = cluster_case_bundle(
        bundle,
        product_cfg=ProductClusterConfig(target_clusters=8, bom_affinity_mode="signature"),
        customer_cfg=CustomerClusterConfig(target_clusters=6),
    )
    fast_res = run_fast_loop(cl_res.clustered_bundle, max_iters=3, seed=42)
    assert fast_res.converged is True
    assert fast_res.validation_passed is True, fast_res.validation_errors
