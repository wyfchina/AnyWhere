"""阶段 M-S1 18 个月 S&OP 双模内核（模式 B OR-Tools MIP + 模式 A ALX NO/GFA 导出）单元测试。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import openpyxl
import pandas as pd
import yaml

from engine.exporters import export_sop_to_alx_gfa_excel, export_sop_to_alx_no_excel
from engine.scenario_loader import load_case_scenario
from engine.sop import (
    SopRunConfig,
    build_sop_data_package,
    compare_sop_strategies,
    solve_sop_plan,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def _build_hetero_sop_case(tmp_path: Path) -> Path:
    """构造含显式 4 张 S&OP 契约表与强烈季节性冲突的异构 18 个月测试案例。"""
    cdir = tmp_path / "sop_hetero"
    bdir = cdir / "base"
    sdir = cdir / "scenarios"
    bdir.mkdir(parents=True)
    sdir.mkdir(parents=True)

    manifest = {
        "case_id": "nordic_mfg_18m",
        "description": "18M S&OP Seasonal Capacity & Warehouse Test",
        "scenario_version": "3.4.3",
        "scenario_type": "NO",
        "horizon_start": "2027-01-01T00:00:00",
        "horizon_weeks": 24,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "alx_export_currency": "USD",
        "cny_per_usd": 7.0,
        "default_country": "Germany",
        "alx_no_template_path": str(ROOT_DIR / "data" / "alx_export_template" / "no" / "主规划.xlsx"),
        "alx_gfa_template_path": str(ROOT_DIR / "data" / "alx_export_template" / "gfa" / "冷链（多梯队）.xlsx"),
    }
    (cdir / "case.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    pd.DataFrame(
        [
            {"site_id": "SUP_NORTH", "site_name": "North Raw", "site_type": "SUPPLIER", "latitude": 53.55, "longitude": 9.99, "timezone": "Europe/Berlin", "city": "Hamburg", "region": "HH", "country": "Germany"},
            {"site_id": "FAC_EAST", "site_name": "East Plant", "site_type": "FACTORY", "latitude": 51.34, "longitude": 12.37, "timezone": "Europe/Berlin", "city": "Leipzig", "region": "SN", "country": "Germany"},
            {"site_id": "HUB_CENT", "site_name": "Central DC", "site_type": "DC", "latitude": 50.11, "longitude": 8.68, "timezone": "Europe/Berlin", "city": "Frankfurt", "region": "HE", "country": "Germany"},
            {"site_id": "CUST_WEST", "site_name": "West Buyer", "site_type": "CUSTOMER", "latitude": 50.94, "longitude": 6.96, "timezone": "Europe/Berlin", "city": "Cologne", "region": "NW", "country": "Germany"},
        ]
    ).to_csv(bdir / "sites.csv", index=False)

    pd.DataFrame(
        [
            {"sku_id": "FG_PRO", "sku_name": "Pro Unit", "product_family": "FAM_PRO", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 10.0, "unit_value": 120.0},
            {"sku_id": "RM_CORE", "sku_name": "Core Mat", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 50.0, "unit_value": 25.0},
        ]
    ).to_csv(bdir / "products.csv", index=False)

    pd.DataFrame(
        [{"bom_id": "BOM_PRO", "finished_sku_id": "FG_PRO", "component_sku_id": "RM_CORE", "component_qty": 2.0}]
    ).to_csv(bdir / "bom.csv", index=False)

    pd.DataFrame(
        [{"supplier_id": "SUP_NORTH", "raw_sku_id": "RM_CORE", "supply_role": "PRIMARY", "lead_time_hours": 24.0, "unit_cost_cny": 25.0, "reliability_pct": 99.0}]
    ).to_csv(bdir / "supplier_catalog.csv", index=False)

    pd.DataFrame(
        [{"line_id": "L_EAST_1", "factory_id": "FAC_EAST", "line_name": "Line 1", "supported_families": "FAM_PRO", "daily_shift_hours": 8.0, "rate_units_per_hour": 10.0, "processing_cost_cny_per_unit": 15.0}]
    ).to_csv(bdir / "production_lines.csv", index=False)

    pd.DataFrame(
        [{"from_sku_id": "FG_PRO", "to_sku_id": "FG_PRO", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}]
    ).to_csv(bdir / "changeover_matrix.csv", index=False)

    pd.DataFrame(
        [
            {"lane_id": "LN_1", "origin_site_id": "FAC_EAST", "dest_site_id": "HUB_CENT", "transport_mode": "FTL", "vehicle_type": "TRUCK_10T", "rate_type": "FIXED_PER_TRIP", "distance_km": 380.0, "capacity_weight_kg": 10000.0, "capacity_volume_m3": 30.0, "capacity_pallets": 20.0, "min_charge_cny": 500.0, "fixed_trip_cost_cny": 1200.0, "rate_per_km_cny": 3.0, "rate_per_kg_cny": 0.05, "transit_hours": 8.0, "cutoff_time_hhmm": "17:00"},
            {"lane_id": "LN_2", "origin_site_id": "HUB_CENT", "dest_site_id": "CUST_WEST", "transport_mode": "FTL", "vehicle_type": "VAN_5T", "rate_type": "FIXED_PER_TRIP", "distance_km": 190.0, "capacity_weight_kg": 5000.0, "capacity_volume_m3": 15.0, "capacity_pallets": 10.0, "min_charge_cny": 300.0, "fixed_trip_cost_cny": 600.0, "rate_per_km_cny": 2.5, "rate_per_kg_cny": 0.05, "transit_hours": 4.0, "cutoff_time_hhmm": "17:00"},
        ]
    ).to_csv(bdir / "transport_lanes_and_rates.csv", index=False)

    pd.DataFrame(
        [
            {"facility_id": "FAC_EAST", "sku_id": "RM_CORE", "initial_on_hand": 1000.0, "safety_stock_s": 200.0, "target_max_S": 2500.0, "annual_holding_rate": 0.15, "stockout_penalty_cny_per_unit": 200.0},
            {"facility_id": "HUB_CENT", "sku_id": "FG_PRO", "initial_on_hand": 200.0, "safety_stock_s": 100.0, "target_max_S": 1000.0, "annual_holding_rate": 0.20, "stockout_penalty_cny_per_unit": 400.0},
        ]
    ).to_csv(bdir / "inventory_policies.csv", index=False)

    pd.DataFrame(
        [{"trace_id": "T1", "customer_id": "CUST_WEST", "sku_id": "FG_PRO", "order_qty": 350.0, "order_created_at": "2027-01-04T09:00:00", "customer_due_at": "2027-01-06T17:00:00"}]
    ).to_csv(bdir / "customer_demand_orders.csv", index=False)

    # 显式 4 张 S&OP 增量契约表：制造“旺季超单班产能 + 自有库容仅 100 托 + 协议运力偏紧”冲突
    pd.DataFrame(
        [
            {"site_id": "FAC_EAST", "effective_from_period": "M01", "max_storage_pallets": 150.0, "intra_month_peak_factor": 1.15, "max_monthly_inbound_pallets": 600.0, "max_monthly_outbound_pallets": 600.0, "inbound_handling_cost_cny_per_pallet": 10.0, "outbound_handling_cost_cny_per_pallet": 12.0, "overflow_rental_max_pallets": 300.0, "overflow_rental_cost_cny_per_pallet_month": 40.0},
            {"site_id": "HUB_CENT", "effective_from_period": "M01", "max_storage_pallets": 90.0, "intra_month_peak_factor": 1.15, "max_monthly_inbound_pallets": 600.0, "max_monthly_outbound_pallets": 600.0, "inbound_handling_cost_cny_per_pallet": 12.0, "outbound_handling_cost_cny_per_pallet": 15.0, "overflow_rental_max_pallets": 350.0, "overflow_rental_cost_cny_per_pallet_month": 45.0},
        ]
    ).to_csv(bdir / "warehouse_capacities.csv", index=False)

    # 基准 1 班 × 160h × 0.90 = 144h * 10 = 1440 pcs/月；可开至 2 班或加班
    pd.DataFrame(
        [
            {"line_id": "L_EAST_1", "base_shifts": 1, "max_shifts": 2, "hours_per_shift_month": 160.0, "calibrated_effective_cap_ratio": 0.90, "extra_shift_fixed_cost_cny_per_month": 12000.0, "max_overtime_hours_per_month": 40.0, "overtime_cost_cny_per_hour": 160.0, "subcontract_allowed": True, "subcontract_max_units_per_month": 500.0, "subcontract_premium_cny_per_unit": 35.0}
        ]
    ).to_csv(bdir / "production_shift_tiers.csv", index=False)

    # 10 pcs/pallet；旺季 2400 pcs -> 240 托，但协议运力池仅 170 托，需 Pre-build 或现货外协
    pd.DataFrame(
        [
            {"pool_id": "POOL_TR_EF", "scope": "INTERPLANT_TRUNK", "origin_site_id": "FAC_EAST", "dest_site_or_region": "HUB_CENT", "contract_capacity_pallets_per_month": 170.0, "contract_cost_cny_per_pallet": 120.0, "spot_overflow_max_pallets_per_month": 200.0, "spot_overflow_cost_cny_per_pallet": 210.0, "avg_pallet_utilization": 0.90},
            {"pool_id": "POOL_LM_HUB", "scope": "LASTMILE_REGION", "origin_site_id": "HUB_CENT", "dest_site_or_region": "*", "contract_capacity_pallets_per_month": 280.0, "contract_cost_cny_per_pallet": 95.0, "spot_overflow_max_pallets_per_month": 150.0, "spot_overflow_cost_cny_per_pallet": 165.0, "avg_pallet_utilization": 0.90},
        ]
    ).to_csv(bdir / "transport_capacity_pools.csv", index=False)

    # M01-M05 淡季 (800 pcs/月)，M06-M08 旺季飙至 2300 pcs/月，其余温和
    dem_rows = []
    for m_idx in range(1, 19):
        qty = 2300.0 if m_idx in (6, 7, 8, 17, 18) else (800.0 if m_idx <= 4 else 1350.0)
        dem_rows.append(
            {
                "demand_version": "CONSENSUS",
                "period_id": f"M{m_idx:02d}",
                "customer_or_region_id": "CUST_WEST",
                "dc_id": "HUB_CENT",
                "sku_id": "FG_PRO",
                "forecast_qty": qty,
                "locked_qty": qty * 0.5 if m_idx <= 2 else 0.0,
                "unit_selling_price_cny": 240.0,
            }
        )
    pd.DataFrame(dem_rows).to_csv(bdir / "monthly_demand_plan.csv", index=False)
    return cdir


def test_sandbox_backward_compatible_sop_and_compare() -> None:
    """无增量 S&OP CSV 时向后兼容自动推导，4 策略对比快速收敛。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    assert bundle.warehouse_capacities.empty
    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")
    assert set(pkg.derived_tables) == {
        "monthly_demand_plan",
        "warehouse_capacities",
        "production_shift_tiers",
        "transport_capacity_pools",
    }
    assert len(pkg.periods_monthly) == 18

    cmp_df, results = compare_sop_strategies(bundle, horizon_months=18, granularity="monthly_18", sop_package=pkg)
    assert len(cmp_df) == 4
    for st, res in results.items():
        assert res.elapsed_seconds < 5.0
        assert res.solver_status in ("OPTIMAL", "FEASIBLE")
        assert len(res.monthly_pnl_df) == 18
        assert len(res.to_heatmap_records()) > 0
        assert st in cmp_df["strategy"].tolist()


def test_hetero_sop_strategies_conflict_and_hybrid_granularity(tmp_path: Path) -> None:
    """高冲突季节性案例：验证策略 A/B/C/D 显著分化及近周远月双粒度一致性。"""
    cdir = _build_hetero_sop_case(tmp_path)
    bundle = load_case_scenario(cdir, "baseline")
    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")
    assert pkg.derived_tables == []

    cmp_df, results = compare_sop_strategies(bundle, horizon_months=18, granularity="monthly_18", sop_package=pkg)
    rigid = results["baseline_rigid"]
    prebuild = results["prebuild_overflow"]
    flex = results["flex_capacity"]
    opt = results["mip_optimal"]

    # 1. 刚性策略因单班 + 自有库容受限，必然在旺季暴露缺货
    assert rigid.summary["total_shortage_qty"] > 100.0
    # 2. Pre-build + 外租仓应启用外租溢流仓且显著降低缺货
    assert prebuild.cost_breakdown_cny["overflow_warehouse_rent_cny"] > 0.0
    assert prebuild.summary["total_shortage_qty"] < rigid.summary["total_shortage_qty"]
    # 3. 旺季弹性产能应启用增班/加班/现货外协并提升 Fill Rate
    assert (
        flex.cost_breakdown_cny["extra_shift_and_overtime_cny"]
        + flex.cost_breakdown_cny["subcontract_cost_cny"]
        + flex.cost_breakdown_cny["spot_transport_cny"]
    ) > 0.0
    assert flex.summary["fill_rate"] > rigid.summary["fill_rate"]
    # 4. 全局 MIP 应达到最高（或并列最高）18 个月总毛利
    assert opt.summary["gross_margin_cny"] >= max(
        rigid.summary["gross_margin_cny"],
        prebuild.summary["gross_margin_cny"],
        flex.summary["gross_margin_cny"],
    ) - 1.0
    assert opt.summary["fill_rate"] >= 0.99

    # 验证近 3 月按周 + 远 15 月按月双粒度求解仍正确归并至 M01..M18
    hyb = solve_sop_plan(
        bundle,
        config=SopRunConfig(horizon_months=18, granularity="hybrid_12w_15m", strategy="mip_optimal"),
        sop_package=pkg,
    )
    assert len(hyb.monthly_pnl_df) == 18
    assert abs(hyb.summary["total_demand_qty"] - opt.summary["total_demand_qty"]) < 1e-2
    assert hyb.summary["fill_rate"] >= 0.99

    # 需求上冲 15% 版本校验
    pkg_up = build_sop_data_package(bundle, horizon_months=18, demand_version="UPSIDE_15")
    assert abs(pkg_up.monthly_demand_plan["forecast_qty"].sum() / pkg.monthly_demand_plan["forecast_qty"].sum() - 1.15) < 1e-3


def test_alx_no_and_gfa_exporters_ooxml_and_no_template_leak(tmp_path: Path) -> None:
    """验证模式 A 60 表 NO 与 33 表 GFA 导出器结构、OOXML 兼容及零模板残留。"""
    cdir = _build_hetero_sop_case(tmp_path)
    bundle = load_case_scenario(cdir, "baseline")
    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")

    no_xlsx = tmp_path / "out" / "hetero_18m_NO.xlsx"
    export_sop_to_alx_no_excel(bundle, no_xlsx, sop_package=pkg)
    assert no_xlsx.is_file()

    with zipfile.ZipFile(no_xlsx, "r") as zf:
        assert "xl/sharedStrings.xml" in zf.namelist()

    wb_no = openpyxl.load_workbook(no_xlsx, read_only=True, data_only=True)
    assert len(wb_no.sheetnames) == 60
    assert "Historic Demand" in wb_no.sheetnames
    periods_rows = [r for r in wb_no["Periods"].iter_rows(min_row=2, values_only=True) if r and r[0]]
    assert len(periods_rows) == 18
    hist_rows = [r for r in wb_no["Historic Demand"].iter_rows(min_row=2, values_only=True) if r and r[0]]
    assert len(hist_rows) == 18
    assert round(sum(float(r[2]) for r in hist_rows), 2) == round(float(pkg.monthly_demand_plan["forecast_qty"].sum()), 2)
    # 确认模板原始案例 Laval / Cheese 已彻底清除
    no_dump = json.dumps(
        [list(r) for s in ("Factories", "Products", "Distribution Centers", "Customers") for r in wb_no[s].iter_rows(min_row=2, values_only=True)],
        ensure_ascii=False,
    )
    assert "Laval" not in no_dump and "Cheese" not in no_dump
    proc_types = {str(r[3]) for r in wb_no["Processing Cost"].iter_rows(min_row=2, values_only=True) if r and r[0]}
    assert proc_types == {"InShipmProc", "OutShipmProc"}
    exp_vals = [str(r[2]) for r in wb_no["Experiments"].iter_rows(min_row=2, values_only=True) if r and r[2] is not None]
    assert not any("Month " in v for v in exp_vals)
    no_units = [str(r[0]) for r in wb_no["Units"].iter_rows(min_row=2, values_only=True) if r and r[0] is not None]
    assert "pcs" not in no_units and "pallet" in no_units
    sto_rows = [list(r) for r in wb_no["Product Storages"].iter_rows(min_row=2, values_only=True) if r and r[0]]
    assert any(r[0] == "StoBase_All" and r[3] is True and r[5] is True and r[18] is True for r in sto_rows)
    assert all(r[3] is True and r[5] is True and r[18] is True for r in sto_rows if str(r[0]).startswith("StoInit_"))
    flow_rows_chk = [list(r) for r in wb_no["Product Flows"].iter_rows(min_row=2, values_only=True) if r and r[0]]
    assert any(str(r[0]).startswith("FlowSup_") for r in flow_rows_chk)
    assert any(str(r[0]).startswith("FlowTrunkBase_") for r in flow_rows_chk)
    assert any(str(r[0]) == "FlowBase_DC_Cust" for r in flow_rows_chk)
    assert all(
        r[3] is True and r[5] is True and r[7] is True and r[21] is True
        for r in flow_rows_chk
        if str(r[0]).startswith(("FlowSup_", "FlowTrunkBase_", "FlowBase_"))
    )
    assert all(r[3] is True for r in flow_rows_chk)
    wb_no.close()

    gfa_xlsx = tmp_path / "out" / "hetero_18m_GFA.xlsx"
    export_sop_to_alx_gfa_excel(bundle, gfa_xlsx, sop_package=pkg)
    assert gfa_xlsx.is_file()
    with zipfile.ZipFile(gfa_xlsx, "r") as zf:
        assert "xl/sharedStrings.xml" in zf.namelist()
    wb_gfa = openpyxl.load_workbook(gfa_xlsx, read_only=True, data_only=True)
    assert len(wb_gfa.sheetnames) == 33
    gfa_dump = json.dumps(
        [list(r) for s in ("Customers", "Products", "Distribution Centers") for r in wb_gfa[s].iter_rows(min_row=2, values_only=True)],
        ensure_ascii=False,
    )
    assert "Antihistamines" not in gfa_dump and "London" not in gfa_dump
    gfa_units = [str(r[0]) for r in wb_gfa["Units"].iter_rows(min_row=2, values_only=True) if r and r[0] is not None]
    assert "pcs" not in gfa_units
    registered_groups = {
        str(r[0]) for r in wb_gfa["Groups"].iter_rows(min_row=2, values_only=True) if r and r[0] is not None
    }
    assert {"Customers", "DCs", "Suppliers"}.issubset(registered_groups)
    for sub_sheet in ("Groups Customers", "Groups Sites", "Groups Suppliers"):
        sub_refs = {
            str(r[0]) for r in wb_gfa[sub_sheet].iter_rows(min_row=2, values_only=True) if r and r[0] is not None
        }
        assert sub_refs.issubset(registered_groups), f"{sub_sheet} 存在未在 Groups 注册的父组: {sub_refs - registered_groups}"
    wb_gfa.close()
