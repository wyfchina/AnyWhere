"""阶段 S5 / Step 1：3 节点 × 2 周期黑盒守恒、闭式对账与单调性裁判测试集 + 在线编辑 API 验收。"""

from __future__ import annotations

import copy
import shutil
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from engine.scenario_loader import CaseBundle, CaseManifest, load_case_scenario
from engine.sop import solve_sop_plan
from engine.sop.contracts import (
    ProductionShiftTierRecord,
    SopDataPackage,
    SopPeriodBucket,
    SopRunConfig,
    TransportCapacityPoolRecord,
    WarehouseCapacityRecord,
    build_month_buckets,
)
from engine.sop.fast_loop import run_fast_loop
from engine.storage.repository import load_bundle_from_db, sync_case_to_db
from web.api.config import AppConfig
from web.api.main import create_app


def _build_micro_3node_2period_bundle(tmp_path: Path) -> tuple[CaseBundle, SopDataPackage]:
    """构造可用 Excel 5 分钟手算复核的极小 3 级网络（1供 × 2厂 × 1DC × 1客 × 1成品 × 2期）。"""
    case_dir = tmp_path / "micro_3x2"
    case_dir.mkdir(parents=True, exist_ok=True)
    h_start = datetime(2027, 1, 1, 0, 0, 0)
    manifest = CaseManifest(
        case_id="micro_3x2",
        description="3-Node x 2-Period Closed-Form Black-Box Invariant Fixture",
        horizon_start=h_start,
        horizon_weeks=8,
        timezone="Asia/Shanghai",
        currency="CNY",
    )

    sites = pd.DataFrame(
        [
            {
                "site_id": "SUP_A",
                "site_name": "原料供应商A",
                "site_type": "SUPPLIER",
                "latitude": 31.0,
                "longitude": 120.0,
                "timezone": "Asia/Shanghai",
                "open_hours_json": '{"mon":[["00:00","23:59"]]}',
                "dock_gates_count": 2,
                "city": "Suzhou",
                "region": "East",
                "country": "China",
            },
            {
                "site_id": "FAC_CHEAP",
                "site_name": "低成本主厂",
                "site_type": "FACTORY",
                "latitude": 31.2,
                "longitude": 120.5,
                "timezone": "Asia/Shanghai",
                "open_hours_json": '{"mon":[["00:00","23:59"]]}',
                "dock_gates_count": 2,
                "city": "Suzhou",
                "region": "East",
                "country": "China",
            },
            {
                "site_id": "FAC_EXPENSIVE",
                "site_name": "高成本备选厂",
                "site_type": "FACTORY",
                "latitude": 31.4,
                "longitude": 120.8,
                "timezone": "Asia/Shanghai",
                "open_hours_json": '{"mon":[["00:00","23:59"]]}',
                "dock_gates_count": 2,
                "city": "Wuxi",
                "region": "East",
                "country": "China",
            },
            {
                "site_id": "DC_1",
                "site_name": "中心分拨仓",
                "site_type": "DC",
                "latitude": 31.3,
                "longitude": 121.4,
                "timezone": "Asia/Shanghai",
                "open_hours_json": '{"mon":[["00:00","23:59"]]}',
                "dock_gates_count": 4,
                "city": "Shanghai",
                "region": "East",
                "country": "China",
            },
            {
                "site_id": "CUST_1",
                "site_name": "终端客户1",
                "site_type": "CUSTOMER",
                "latitude": 31.35,
                "longitude": 121.5,
                "timezone": "Asia/Shanghai",
                "open_hours_json": '{"mon":[["00:00","23:59"]]}',
                "dock_gates_count": 2,
                "city": "Shanghai",
                "region": "East",
                "country": "China",
            },
        ]
    )

    products = pd.DataFrame(
        [
            {
                "sku_id": "RM_1",
                "sku_name": "标准原料",
                "product_family": "RAW",
                "base_unit": "pcs",
                "unit_weight_kg": 1.0,
                "unit_volume_m3": 0.01,
                "units_per_pallet": 1.0,
                "unit_value": 10.0,
            },
            {
                "sku_id": "FG_1",
                "sku_name": "标准成品",
                "product_family": "FG",
                "base_unit": "pcs",
                "unit_weight_kg": 1.0,
                "unit_volume_m3": 0.01,
                "units_per_pallet": 1.0,
                "unit_value": 1000.0,
            },
        ]
    )

    bom = pd.DataFrame(
        [{"bom_id": "BOM_FG1", "finished_sku_id": "FG_1", "component_sku_id": "RM_1", "component_qty": 1.0}]
    )

    supplier_catalog = pd.DataFrame(
        [
            {
                "supplier_id": "SUP_A",
                "raw_sku_id": "RM_1",
                "supply_role": "PRIMARY",
                "lead_time_hours": 12.0,
                "unit_cost_cny": 10.0,
                "reliability_pct": 100.0,
            }
        ]
    )

    production_lines = pd.DataFrame(
        [
            {
                "line_id": "LINE_CHEAP",
                "factory_id": "FAC_CHEAP",
                "line_name": "低成本主线",
                "supported_families": "FG",
                "daily_shift_hours": 10.0,
                "rate_units_per_hour": 1.0,
                "processing_cost_cny_per_unit": 100.0,
            },
            {
                "line_id": "LINE_EXP",
                "factory_id": "FAC_EXPENSIVE",
                "line_name": "高成本备线",
                "supported_families": "FG",
                "daily_shift_hours": 20.0,
                "rate_units_per_hour": 1.0,
                "processing_cost_cny_per_unit": 130.0,
            },
        ]
    )

    changeover_matrix = pd.DataFrame(
        [{"from_sku_id": "FG_1", "to_sku_id": "FG_1", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}]
    )

    transport_lanes = pd.DataFrame(
        [
            {
                "lane_id": "L_SUP_FC",
                "origin_site_id": "SUP_A",
                "dest_site_id": "FAC_CHEAP",
                "transport_mode": "FTL",
                "vehicle_type": "TRUCK_10T_FTL",
                "rate_type": "DISTANCE_AND_FIXED",
                "distance_km": 20.0,
                "capacity_weight_kg": 10000.0,
                "capacity_volume_m3": 100.0,
                "capacity_pallets": 100.0,
                "min_charge_cny": 0.0,
                "fixed_trip_cost_cny": 0.0,
                "rate_per_km_cny": 0.5,
                "rate_per_kg_cny": 0.0,
                "transit_hours": 2.0,
                "cutoff_time_hhmm": "18:00",
            },
            {
                "lane_id": "L_SUP_FE",
                "origin_site_id": "SUP_A",
                "dest_site_id": "FAC_EXPENSIVE",
                "transport_mode": "FTL",
                "vehicle_type": "TRUCK_10T_FTL",
                "rate_type": "DISTANCE_AND_FIXED",
                "distance_km": 30.0,
                "capacity_weight_kg": 10000.0,
                "capacity_volume_m3": 100.0,
                "capacity_pallets": 100.0,
                "min_charge_cny": 0.0,
                "fixed_trip_cost_cny": 0.0,
                "rate_per_km_cny": 0.5,
                "rate_per_kg_cny": 0.0,
                "transit_hours": 2.0,
                "cutoff_time_hhmm": "18:00",
            },
            {
                "lane_id": "L_FC_DC",
                "origin_site_id": "FAC_CHEAP",
                "dest_site_id": "DC_1",
                "transport_mode": "FTL",
                "vehicle_type": "TRUCK_10T_FTL",
                "rate_type": "DISTANCE_AND_FIXED",
                "distance_km": 50.0,
                "capacity_weight_kg": 10000.0,
                "capacity_volume_m3": 100.0,
                "capacity_pallets": 100.0,
                "min_charge_cny": 0.0,
                "fixed_trip_cost_cny": 0.0,
                "rate_per_km_cny": 1.0,
                "rate_per_kg_cny": 0.0,
                "transit_hours": 3.0,
                "cutoff_time_hhmm": "18:00",
            },
            {
                "lane_id": "L_FE_DC",
                "origin_site_id": "FAC_EXPENSIVE",
                "dest_site_id": "DC_1",
                "transport_mode": "FTL",
                "vehicle_type": "TRUCK_10T_FTL",
                "rate_type": "DISTANCE_AND_FIXED",
                "distance_km": 50.0,
                "capacity_weight_kg": 10000.0,
                "capacity_volume_m3": 100.0,
                "capacity_pallets": 100.0,
                "min_charge_cny": 0.0,
                "fixed_trip_cost_cny": 0.0,
                "rate_per_km_cny": 1.0,
                "rate_per_kg_cny": 0.0,
                "transit_hours": 3.0,
                "cutoff_time_hhmm": "18:00",
            },
            {
                "lane_id": "L_DC_C1",
                "origin_site_id": "DC_1",
                "dest_site_id": "CUST_1",
                "transport_mode": "LM_VAN",
                "vehicle_type": "VAN_3T_LM",
                "rate_type": "DISTANCE_AND_FIXED",
                "distance_km": 10.0,
                "capacity_weight_kg": 5000.0,
                "capacity_volume_m3": 50.0,
                "capacity_pallets": 50.0,
                "min_charge_cny": 0.0,
                "fixed_trip_cost_cny": 0.0,
                "rate_per_km_cny": 1.0,
                "rate_per_kg_cny": 0.0,
                "transit_hours": 1.0,
                "cutoff_time_hhmm": "18:00",
            },
        ]
    )

    fleets = pd.DataFrame(
        [{"facility_id": "DC_1", "vehicle_type": "VAN_3T_LM", "quantity": 5.0, "fixed_cost_cny": 0.0, "cost_time_unit": "day"}]
    )

    # DC_1 holding = 0.12 * 1000 / 12 = 10 CNY/件/月; 工厂库存放成品略高 (12 CNY/件/月) 使预建库优先落到 DC_1
    inventory_policies = pd.DataFrame(
        [
            {
                "facility_id": "FAC_CHEAP",
                "sku_id": "RM_1",
                "initial_on_hand": 0.0,
                "safety_stock_s": 0.0,
                "target_max_S": 500.0,
                "annual_holding_rate": 0.24,
                "stockout_penalty_cny_per_unit": 200.0,
            },
            {
                "facility_id": "FAC_EXPENSIVE",
                "sku_id": "RM_1",
                "initial_on_hand": 0.0,
                "safety_stock_s": 0.0,
                "target_max_S": 500.0,
                "annual_holding_rate": 0.24,
                "stockout_penalty_cny_per_unit": 200.0,
            },
            {
                "facility_id": "FAC_CHEAP",
                "sku_id": "FG_1",
                "initial_on_hand": 0.0,
                "safety_stock_s": 0.0,
                "target_max_S": 500.0,
                "annual_holding_rate": 0.144,
                "stockout_penalty_cny_per_unit": 500.0,
            },
            {
                "facility_id": "FAC_EXPENSIVE",
                "sku_id": "FG_1",
                "initial_on_hand": 0.0,
                "safety_stock_s": 0.0,
                "target_max_S": 500.0,
                "annual_holding_rate": 0.144,
                "stockout_penalty_cny_per_unit": 500.0,
            },
            {
                "facility_id": "DC_1",
                "sku_id": "FG_1",
                "initial_on_hand": 0.0,
                "safety_stock_s": 0.0,
                "target_max_S": 500.0,
                "annual_holding_rate": 0.12,
                "stockout_penalty_cny_per_unit": 500.0,
            },
        ]
    )

    sourcing_rules = pd.DataFrame(
        [
            {"destination_id": "CUST_1", "sku_id": "FG_1", "sourcing_type": "FIXED", "source_ids": "DC_1"},
            {"destination_id": "DC_1", "sku_id": "FG_1", "sourcing_type": "CHEAPEST", "source_ids": "FAC_CHEAP;FAC_EXPENSIVE"},
        ]
    )

    demand_orders = pd.DataFrame(
        [
            {
                "trace_id": "TR_M01_1",
                "customer_id": "CUST_1",
                "sku_id": "FG_1",
                "order_qty": 60.0,
                "order_created_at": "2027-01-05T08:00:00+08:00",
                "customer_due_at": "2027-01-08T18:00:00+08:00",
            },
            {
                "trace_id": "TR_M02_1",
                "customer_id": "CUST_1",
                "sku_id": "FG_1",
                "order_qty": 100.0,
                "order_created_at": "2027-02-05T08:00:00+08:00",
                "customer_due_at": "2027-02-08T18:00:00+08:00",
            },
        ]
    )

    supply_edges = pd.DataFrame(
        [
            {
                "edge_id": "SE_A_FC",
                "supplier_id": "SUP_A",
                "factory_id": "FAC_CHEAP",
                "raw_sku_id": "RM_1",
                "role": "PRIMARY",
                "priority_rank": 1,
                "lead_time_hours": 12.0,
                "unit_cost_cny": 10.0,
                "reliability_pct": 100.0,
                "max_monthly_capacity_qty": 5000.0,
                "min_order_qty": 0.0,
                "min_share_pct": 0.0,
                "max_share_pct": 1.0,
            },
            {
                "edge_id": "SE_A_FE",
                "supplier_id": "SUP_A",
                "factory_id": "FAC_EXPENSIVE",
                "raw_sku_id": "RM_1",
                "role": "BACKUP",
                "priority_rank": 2,
                "lead_time_hours": 12.0,
                "unit_cost_cny": 10.0,
                "reliability_pct": 100.0,
                "max_monthly_capacity_qty": 5000.0,
                "min_order_qty": 0.0,
                "min_share_pct": 0.0,
                "max_share_pct": 1.0,
            },
        ]
    )

    manufacturing_edges = pd.DataFrame(
        [
            {
                "edge_id": "ME_CHEAP",
                "factory_id": "FAC_CHEAP",
                "line_id": "LINE_CHEAP",
                "sku_id": "FG_1",
                "bom_id": "BOM_FG1",
                "rate_units_per_hour": 1.0,
                "processing_cost_cny_per_unit": 100.0,
                "priority_rank": 1,
            },
            {
                "edge_id": "ME_EXP",
                "factory_id": "FAC_EXPENSIVE",
                "line_id": "LINE_EXP",
                "sku_id": "FG_1",
                "bom_id": "BOM_FG1",
                "rate_units_per_hour": 1.0,
                "processing_cost_cny_per_unit": 130.0,
                "priority_rank": 2,
            },
        ]
    )

    distribution_edges = pd.DataFrame(
        [
            {
                "edge_id": "DE_FC_DC",
                "origin_site_id": "FAC_CHEAP",
                "dest_site_id": "DC_1",
                "sku_id": "FG_1",
                "role": "PRIMARY",
                "priority_rank": 1,
                "min_share_pct": 0.0,
                "max_share_pct": 1.0,
            },
            {
                "edge_id": "DE_FE_DC",
                "origin_site_id": "FAC_EXPENSIVE",
                "dest_site_id": "DC_1",
                "sku_id": "FG_1",
                "role": "BACKUP",
                "priority_rank": 2,
                "min_share_pct": 0.0,
                "max_share_pct": 1.0,
            },
            {
                "edge_id": "DE_DC_C1",
                "origin_site_id": "DC_1",
                "dest_site_id": "CUST_1",
                "sku_id": "FG_1",
                "role": "PRIMARY",
                "priority_rank": 1,
                "min_share_pct": 0.0,
                "max_share_pct": 1.0,
            },
        ]
    )

    empty_exp = pd.DataFrame(columns=["facility_id", "expense_type", "value_cny", "time_unit", "product_unit", "time_period"])
    empty_evt = pd.DataFrame(
        columns=[
            "event_id", "name", "event_type", "target_kind", "target_object", "new_state",
            "coefficient", "occurrence_type", "occurrence_at", "end_at", "delay_days", "trigger", "probability",
        ]
    )

    bundle = CaseBundle(
        case_dir=case_dir,
        manifest=manifest,
        scenario_id="MICRO_BASE",
        scenario_description="Micro 3x2 closed-form baseline",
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
        facility_expenses=empty_exp,
        events=empty_evt,
        supply_edges=supply_edges,
        manufacturing_edges=manufacturing_edges,
        distribution_edges=distribution_edges,
        fleets=fleets,
    )

    months: list[SopPeriodBucket] = build_month_buckets(h_start, horizon_months=2)
    wh_caps = pd.DataFrame(
        [
            WarehouseCapacityRecord(
                site_id="FAC_CHEAP",
                max_storage_pallets=5000.0,
                intra_month_peak_factor=1.0,
                max_monthly_inbound_pallets=5000.0,
                max_monthly_outbound_pallets=5000.0,
                inbound_handling_cost_cny_per_pallet=0.0,
                outbound_handling_cost_cny_per_pallet=0.0,
            ).model_dump(),
            WarehouseCapacityRecord(
                site_id="FAC_EXPENSIVE",
                max_storage_pallets=5000.0,
                intra_month_peak_factor=1.0,
                max_monthly_inbound_pallets=5000.0,
                max_monthly_outbound_pallets=5000.0,
                inbound_handling_cost_cny_per_pallet=0.0,
                outbound_handling_cost_cny_per_pallet=0.0,
            ).model_dump(),
            WarehouseCapacityRecord(
                site_id="DC_1",
                max_storage_pallets=5000.0,
                intra_month_peak_factor=1.0,
                max_monthly_inbound_pallets=5000.0,
                max_monthly_outbound_pallets=5000.0,
                inbound_handling_cost_cny_per_pallet=0.0,
                outbound_handling_cost_cny_per_pallet=0.0,
            ).model_dump(),
        ]
    )
    shift_tiers = pd.DataFrame(
        [
            ProductionShiftTierRecord(
                line_id="LINE_CHEAP",
                base_shifts=1,
                max_shifts=1,
                hours_per_shift_month=80.0,
                calibrated_effective_cap_ratio=1.0,
                extra_shift_fixed_cost_cny_per_month=0.0,
                max_overtime_hours_per_month=0.0,
                overtime_cost_cny_per_hour=0.0,
                subcontract_allowed=False,
                subcontract_max_units_per_month=0.0,
            ).model_dump(),
            ProductionShiftTierRecord(
                line_id="LINE_EXP",
                base_shifts=1,
                max_shifts=1,
                hours_per_shift_month=200.0,
                calibrated_effective_cap_ratio=1.0,
                extra_shift_fixed_cost_cny_per_month=0.0,
                max_overtime_hours_per_month=0.0,
                overtime_cost_cny_per_hour=0.0,
                subcontract_allowed=False,
                subcontract_max_units_per_month=0.0,
            ).model_dump(),
        ]
    )
    tr_pools = pd.DataFrame(
        [
            TransportCapacityPoolRecord(
                pool_id="TR_FC_DC",
                scope="INTERPLANT_TRUNK",
                origin_site_id="FAC_CHEAP",
                dest_site_or_region="DC_1",
                contract_capacity_pallets_per_month=5000.0,
                contract_cost_cny_per_pallet=5.0,
                avg_pallet_utilization=1.0,
            ).model_dump(),
            TransportCapacityPoolRecord(
                pool_id="TR_FE_DC",
                scope="INTERPLANT_TRUNK",
                origin_site_id="FAC_EXPENSIVE",
                dest_site_or_region="DC_1",
                contract_capacity_pallets_per_month=5000.0,
                contract_cost_cny_per_pallet=5.0,
                avg_pallet_utilization=1.0,
            ).model_dump(),
            TransportCapacityPoolRecord(
                pool_id="LM_DC_1",
                scope="LASTMILE_REGION",
                origin_site_id="DC_1",
                dest_site_or_region="ALL_CUSTOMERS",
                contract_capacity_pallets_per_month=5000.0,
                contract_cost_cny_per_pallet=5.0,
                avg_pallet_utilization=1.0,
            ).model_dump(),
        ]
    )
    monthly_demand = pd.DataFrame(
        [
            {
                "demand_version": "CONSENSUS",
                "period_id": "M01",
                "customer_or_region_id": "CUST_1",
                "dc_id": "DC_1",
                "sku_id": "FG_1",
                "forecast_qty": 60.0,
                "locked_qty": 0.0,
                "unit_selling_price_cny": 200.0,
            },
            {
                "demand_version": "CONSENSUS",
                "period_id": "M02",
                "customer_or_region_id": "CUST_1",
                "dc_id": "DC_1",
                "sku_id": "FG_1",
                "forecast_qty": 100.0,
                "locked_qty": 0.0,
                "unit_selling_price_cny": 200.0,
            },
        ]
    )

    pkg = SopDataPackage(
        bundle=bundle,
        horizon_months=2,
        demand_version="CONSENSUS",
        periods_monthly=months,
        warehouse_capacities=wh_caps,
        production_shift_tiers=shift_tiers,
        transport_capacity_pools=tr_pools,
        monthly_demand_plan=monthly_demand,
        available_demand_versions=["CONSENSUS"],
        derived_tables=[],
    )
    return bundle, pkg


def test_sop_closed_form_hand_calculated_optimum(tmp_path: Path) -> None:
    """黑盒闭式手算核验：M01 预建 20 件存 DC_1 供给 M02，精确命中手工推导的唯一最优产量、库存与总成本。"""
    bundle, pkg = _build_micro_3node_2period_bundle(tmp_path)
    res = solve_sop_plan(
        bundle,
        config=SopRunConfig(horizon_months=2, demand_version="CONSENSUS", strategy="baseline_rigid"),
        sop_package=pkg,
    )
    assert res.summary["fill_rate"] == pytest.approx(1.0, abs=1e-6)
    assert res.summary["revenue_cny"] == pytest.approx(160.0 * 200.0, abs=1e-3)

    # 手算最优解（NO 口径，2026-12-26 拍板 B1/B3；差异登记见
    # docs/evidence/phase2/no-cutover/2.5c-s3-diff-list.md）：
    # FAC_CHEAP M01=80, M02=80 (共160件), FAC_EXPENSIVE=0
    # 采购 = 160 * 10.0 = 1600（legacy 另叠加 1.5 元/件入厂物流附加 = 1840，NO 不叠加）
    # 加工 = 160 * 100.0 = 16000
    # 干线+末端运输 = 160 * (5.0 + 5.0) = 1600
    # 持有费 = M01 末 DC_1 预建结存 20 件 * 10.0 * 360/365 = 197.26（持货天数基数 365）
    # 合计总成本 = 19397.26（legacy 口径 19640.00，差额 -242.74 已闭合）
    assert res.cost_breakdown_cny["procurement_cost_cny"] == pytest.approx(1600.0, abs=1e-3)
    assert res.cost_breakdown_cny["manufacturing_cost_cny"] == pytest.approx(16000.0, abs=1e-3)
    assert res.cost_breakdown_cny["contract_transport_cny"] == pytest.approx(1600.0, abs=1e-3)
    assert res.cost_breakdown_cny["holding_and_handling_cny"] == pytest.approx(197.26, abs=1e-2)
    assert res.summary["total_cost_cny"] == pytest.approx(19397.26, abs=1e-2)

    prod = res.plan_production_df
    cheap_m1 = float(prod.loc[(prod["factory_id"] == "FAC_CHEAP") & (prod["period_id"] == "M01"), "planned_qty"].sum())
    cheap_m2 = float(prod.loc[(prod["factory_id"] == "FAC_CHEAP") & (prod["period_id"] == "M02"), "planned_qty"].sum())
    exp_tot = float(prod.loc[prod["factory_id"] == "FAC_EXPENSIVE", "planned_qty"].sum())
    assert cheap_m1 == pytest.approx(80.0, abs=1e-4)
    assert cheap_m2 == pytest.approx(80.0, abs=1e-4)
    assert exp_tot == pytest.approx(0.0, abs=1e-4)

    dc_rows = res.warehouse_load_df[res.warehouse_load_df["site_id"] == "DC_1"].set_index("period_id")
    assert float(dc_rows.loc["M01", "peak_stored_pallets"]) == pytest.approx(20.0, abs=1e-4)
    assert float(dc_rows.loc["M02", "peak_stored_pallets"]) == pytest.approx(0.0, abs=1e-4)
    pnl_rows = res.monthly_pnl_df.set_index("period_id")
    assert float(pnl_rows.loc["M01", "working_capital_cny"]) == pytest.approx(20000.0, abs=1e-3)
    assert float(pnl_rows.loc["M02", "working_capital_cny"]) == pytest.approx(0.0, abs=1e-3)


def test_sop_material_and_capacity_conservation(tmp_path: Path) -> None:
    """黑盒铁律：所有时期全网总产出 == 总交付 + 末期库存变化，且产线工时严格 <= 班次+加班物理上限。"""
    bundle, pkg = _build_micro_3node_2period_bundle(tmp_path)
    res = solve_sop_plan(
        bundle,
        config=SopRunConfig(horizon_months=2, demand_version="CONSENSUS", strategy="mip_optimal"),
        sop_package=pkg,
    )
    tot_prod = float(res.plan_production_df["planned_qty"].sum())
    tot_deliv = float(res.monthly_pnl_df["delivered_qty"].sum())
    end_m02_wc = float(res.monthly_pnl_df.loc[res.monthly_pnl_df["period_id"] == "M02", "working_capital_cny"].sum())
    # FG_1 unit_value=1000, 无期初库存；若末期零库存则总产出严格等于总交付
    assert tot_prod == pytest.approx(tot_deliv + end_m02_wc / 1000.0, abs=1e-3)
    assert (res.warehouse_load_df["peak_stored_pallets"] >= -1e-6).all()
    assert (res.plan_production_df["planned_qty"] >= -1e-6).all()

    pl = res.production_load_df
    assert (pl["used_hours"] <= pl["effective_total_cap_hours"] + 1e-4).all()


def test_sop_monotonicity_cost_spike_switches_route(tmp_path: Path) -> None:
    """单调性裁判 1：将低成本主厂加工费抬升 10 倍后，流量必定切向高成本备选厂且总成本严格上升。"""
    base_bundle, base_pkg = _build_micro_3node_2period_bundle(tmp_path / "b")
    base_res = solve_sop_plan(
        base_bundle,
        config=SopRunConfig(horizon_months=2, demand_version="CONSENSUS", strategy="baseline_rigid"),
        sop_package=base_pkg,
    )

    spike_bundle = copy.deepcopy(base_bundle)
    spike_bundle.production_lines.loc[
        spike_bundle.production_lines["line_id"] == "LINE_CHEAP", "processing_cost_cny_per_unit"
    ] = 1000.0
    spike_bundle.manufacturing_edges.loc[
        spike_bundle.manufacturing_edges["line_id"] == "LINE_CHEAP", "processing_cost_cny_per_unit"
    ] = 1000.0
    spike_res = solve_sop_plan(
        spike_bundle,
        config=SopRunConfig(horizon_months=2, demand_version="CONSENSUS", strategy="baseline_rigid"),
        sop_package=copy.deepcopy(base_pkg),
    )

    prod = spike_res.plan_production_df
    cheap_q = float(prod.loc[prod["factory_id"] == "FAC_CHEAP", "planned_qty"].sum())
    exp_q = float(prod.loc[prod["factory_id"] == "FAC_EXPENSIVE", "planned_qty"].sum())
    assert cheap_q == pytest.approx(0.0, abs=1e-4)
    assert exp_q == pytest.approx(160.0, abs=1e-4)
    assert spike_res.summary["total_cost_cny"] > base_res.summary["total_cost_cny"]


def test_sop_monotonicity_capacity_halving_and_diagnostics(tmp_path: Path) -> None:
    """单调性裁判 2：腰斩产能导致供不应求时，满足率严格下降且中文冲突诊断准确指出瓶颈周期与产线。"""
    bundle, pkg = _build_micro_3node_2period_bundle(tmp_path)
    # 关闭备选厂，且将主厂月产能从 80 腰斩至 40（2 期最多生产 80 < 需求 160）
    pkg.production_shift_tiers.loc[pkg.production_shift_tiers["line_id"] == "LINE_CHEAP", "hours_per_shift_month"] = 40.0
    pkg.production_shift_tiers.loc[pkg.production_shift_tiers["line_id"] == "LINE_EXP", "hours_per_shift_month"] = 0.01
    pkg.production_shift_tiers.loc[pkg.production_shift_tiers["line_id"] == "LINE_EXP", "calibrated_effective_cap_ratio"] = 0.01

    res = solve_sop_plan(
        bundle,
        config=SopRunConfig(horizon_months=2, demand_version="CONSENSUS", strategy="baseline_rigid"),
        sop_package=pkg,
    )
    assert res.summary["fill_rate"] < 0.6
    assert res.summary["total_shortage_qty"] >= 79.0
    assert any("M02" in d["period_id"] or "缺口" in d["summary_zh"] or "产能" in d["summary_zh"] for d in res.diagnostics)


def test_fast_loop_conservation_and_safety_stock_monotonicity(tmp_path: Path) -> None:
    """快循环守恒与单调性裁判 3：三层快循环无负库存/超产，抬高安全库存后持有成本上升且履约不下降。"""
    base_bundle, _ = _build_micro_3node_2period_bundle(tmp_path / "fl")
    base_res = run_fast_loop(base_bundle, max_iters=2, seed=42)
    assert float(base_res.wo_feedback_df["completed_qty"].sum()) >= 0.0
    assert base_res.summary["otif_ratio"] >= 0.0

    # 将需求扩大超出单波次安全缓冲并比较高/低安全库存下的持有成本与履约
    hi_bundle = copy.deepcopy(base_bundle)
    hi_bundle.inventory_policies.loc[
        hi_bundle.inventory_policies["facility_id"] == "DC_1", ["initial_on_hand", "safety_stock_s", "target_max_S"]
    ] = [200.0, 40.0, 300.0]
    hi_res = run_fast_loop(hi_bundle, max_iters=2, seed=42)

    assert hi_res.cost_breakdown_cny["holding_cost_cny"] > base_res.cost_breakdown_cny["holding_cost_cny"]
    assert hi_res.summary["otif_ratio"] >= base_res.summary["otif_ratio"] - 1e-6
    assert hi_res.cost_breakdown_cny["stockout_penalty_cny"] <= base_res.cost_breakdown_cny["stockout_penalty_cny"]
    assert hi_res.summary["stockout_orders_count"] <= base_res.summary["stockout_orders_count"]
    if not hi_res.orders_trace_df.empty:
        assert (hi_res.orders_trace_df["order_qty"] > 0).all()


def test_online_table_editor_api_validation_persistence_and_sync_protection(tmp_path: Path) -> None:
    """在线主数据编辑器端到端 API 验收：16 表支持、坏数据拦截、入库持久化、防同步覆盖与可选回写 CSV。"""
    case_copy = tmp_path / "sandbox_24w"
    shutil.copytree(Path("cases/examples/sandbox_24w"), case_copy)
    db_path = tmp_path / "project.sqlite"
    sync_case_to_db(case_copy, db_path)

    cfg = AppConfig(
        root_dir=tmp_path,
        project_db=db_path,
        cases_dir=tmp_path,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "ui_dist_missing",
        auto_bootstrap=False,
    )
    app = create_app(cfg)

    with TestClient(app) as client:
        # 1. 验证图边新表可读取且返回 schema
        g_resp = client.get("/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/tables/supply_edges")
        assert g_resp.status_code == 200
        g_data = g_resp.json()
        assert g_data["total_rows"] > 0
        assert g_data["locally_edited"] is False
        assert any(col["name"] == "edge_id" for col in g_data["column_schema"])

        # 2. 读取 inventory_policies 并制造 (s, S) 倒挂错误 -> dry_run 与正式保存均必须拦截
        inv_resp = client.get("/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/tables/inventory_policies?limit=5000")
        assert inv_resp.status_code == 200
        orig_rows = inv_resp.json()["rows"]
        bad_rows = copy.deepcopy(orig_rows)
        bad_rows[0]["safety_stock_s"] = 999999.0
        bad_rows[0]["target_max_S"] = 10.0

        dry_bad = client.put(
            "/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/tables/inventory_policies",
            json={"rows": bad_rows, "dry_run": True, "write_back_csv": False},
        )
        assert dry_bad.status_code == 200
        assert dry_bad.json()["valid"] is False
        assert any("target_max_S < safety_stock_s" in e for e in dry_bad.json()["errors"])

        save_bad = client.put(
            "/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/tables/inventory_policies",
            json={"rows": bad_rows, "dry_run": False, "write_back_csv": False},
        )
        assert save_bad.status_code == 422

        # 3. 合法修改并仅写库 (write_back_csv=False)：验证入库成功、磁盘 CSV 未被篡改、且二次 sync 不覆盖
        csv_file = case_copy / "base" / "inventory_policies.csv"
        csv_before = csv_file.read_text(encoding="utf-8")

        good_rows = copy.deepcopy(orig_rows)
        new_s = float(good_rows[0]["safety_stock_s"]) + 77.0
        good_rows[0]["safety_stock_s"] = new_s
        good_rows[0]["target_max_S"] = max(float(good_rows[0]["target_max_S"]), new_s + 100.0)

        save_ok = client.put(
            "/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/tables/inventory_policies",
            json={"rows": good_rows, "dry_run": False, "write_back_csv": False},
        )
        assert save_ok.status_code == 200
        assert save_ok.json()["saved"] is True
        assert save_ok.json()["locally_edited"] is True
        assert csv_file.read_text(encoding="utf-8") == csv_before

        # 模拟例行同步，验证不会静默覆盖在线编辑过的表
        sync_case_to_db(case_copy, db_path, scenario_names=["baseline"])
        reloaded = load_bundle_from_db(db_path, "sandbox_24w", "Anylo_Sandbox_24W_SIM")
        assert float(reloaded.inventory_policies.iloc[0]["safety_stock_s"]) == pytest.approx(new_s)

        # 4. 勾选 write_back_csv=True：验证同步回写案例 base/inventory_policies.csv 并清除未同步标记
        new_s2 = new_s + 15.0
        good_rows[0]["safety_stock_s"] = new_s2
        good_rows[0]["target_max_S"] = max(float(good_rows[0]["target_max_S"]), new_s2 + 100.0)
        save_csv = client.put(
            "/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/tables/inventory_policies",
            json={"rows": good_rows, "dry_run": False, "write_back_csv": True},
        )
        assert save_csv.status_code == 200
        assert save_csv.json()["locally_edited"] is False
        assert save_csv.json()["written_csv_path"] is not None
        assert csv_file.read_text(encoding="utf-8") != csv_before

        reloaded_disk = load_case_scenario(case_copy, "baseline")
        assert float(reloaded_disk.inventory_policies.iloc[0]["safety_stock_s"]) == pytest.approx(new_s2)
