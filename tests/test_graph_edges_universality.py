"""阶段 S5：纯图边契约（Deny by Default）、100×12 压测、外挂约束钩子、稀疏导出与 Simio 单厂切片测试。"""

from __future__ import annotations

import warnings
from datetime import datetime, timedelta
from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from engine.adapters import SimioContractError, SimioShopfloorAdapter, build_isa95_package
from engine.contracts import validate_graph_edges
from engine.erp.gate import run_erp_circuit_breaker
from engine.exporters.alx_excel import export_case_to_alx_excel
from engine.exporters.alx_no_excel import export_sop_to_alx_no_excel
from engine.scenario_loader import load_case_scenario
from engine.sop import (
    SingleSourceCustomerHook,
    SopRunConfig,
    SupplierMoqHook,
    build_sop_data_package,
    solve_sop_plan,
)
from scripts.generate_network_100x12_case import generate_network_100x12_case

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def test_graph_edge_contracts_deny_by_default_and_legacy_deprecation(tmp_path: Path) -> None:
    """校验 3 张图边表强约束：删除制造边触发熔断拦截、无兜底泄漏，旧格式触发 DeprecationWarning 且无兜底。"""
    cdir = generate_network_100x12_case(tmp_path / "net_case", seed=7)
    bundle = load_case_scenario(cdir, "baseline")

    # 1. 原生图边跨表外键与 SOLE 校验通过
    errs = validate_graph_edges(
        bundle.sites,
        bundle.products,
        bundle.production_lines,
        bundle.bom,
        bundle.supply_edges,
        bundle.manufacturing_edges,
        bundle.distribution_edges,
    )
    assert errs == []

    # 2. 故意删掉 SKU_01 全部制造边，验证熔断器直接阻断且 ALX 不写任何虚假制造行
    bad_mfg = bundle.manufacturing_edges[bundle.manufacturing_edges["sku_id"] != "SKU_01"].copy()
    bad_bundle = bundle
    bad_bundle.manufacturing_edges = bad_mfg
    pkg = build_sop_data_package(bad_bundle, horizon_months=6, demand_version="CONSENSUS")
    gate = run_erp_circuit_breaker(bad_bundle, sop_package=pkg)
    assert gate.passed is False
    assert any(v.rule_id == "ERP_UNMANUFACTURABLE_DEMAND_SKU" and v.row_key == "SKU_01" for v in gate.violations)

    # 3. 构造旧格式案例：无图边 CSV，仅有一条产线匹配 FAM_A；验证发出 DeprecationWarning 且不兜底 FAM_B
    leg_dir = tmp_path / "legacy_case"
    (leg_dir / "base").mkdir(parents=True)
    (leg_dir / "scenarios").mkdir(parents=True)
    (leg_dir / "case.yaml").write_text(
        """
case_id: leg_test
horizon_start: '2027-01-04T00:00:00'
horizon_weeks: 4
""",
        encoding="utf-8",
    )
    pd.DataFrame(
        [
            {"site_id": "S1", "site_name": "S1", "site_type": "SUPPLIER", "latitude": 31.2, "longitude": 121.0, "timezone": "Asia/Shanghai"},
            {"site_id": "F1", "site_name": "F1", "site_type": "FACTORY", "latitude": 31.3, "longitude": 120.6, "timezone": "Asia/Shanghai"},
            {"site_id": "F2", "site_name": "F2", "site_type": "FACTORY", "latitude": 39.1, "longitude": 117.2, "timezone": "Asia/Shanghai"},
            {"site_id": "D1", "site_name": "D1", "site_type": "DC", "latitude": 31.2, "longitude": 121.5, "timezone": "Asia/Shanghai"},
            {"site_id": "C1", "site_name": "C1", "site_type": "CUSTOMER", "latitude": 31.1, "longitude": 121.4, "timezone": "Asia/Shanghai"},
        ]
    ).to_csv(leg_dir / "base" / "sites.csv", index=False)
    pd.DataFrame(
        [
            {"sku_id": "FG_A", "sku_name": "A", "product_family": "FAM_A", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 20.0, "unit_value": 100.0},
            {"sku_id": "FG_B", "sku_name": "B", "product_family": "FAM_B", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 20.0, "unit_value": 120.0},
            {"sku_id": "RM_1", "sku_name": "R", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 0.5, "unit_volume_m3": 0.002, "units_per_pallet": 100.0, "unit_value": 20.0},
        ]
    ).to_csv(leg_dir / "base" / "products.csv", index=False)
    pd.DataFrame(
        [
            {"bom_id": "B_A", "finished_sku_id": "FG_A", "component_sku_id": "RM_1", "component_qty": 1.0},
            {"bom_id": "B_B", "finished_sku_id": "FG_B", "component_sku_id": "RM_1", "component_qty": 1.0},
        ]
    ).to_csv(leg_dir / "base" / "bom.csv", index=False)
    pd.DataFrame(
        [
            {"supplier_id": "S1", "raw_sku_id": "RM_1", "supply_role": "PRIMARY", "lead_time_hours": 12.0, "unit_cost_cny": 20.0, "reliability_pct": 99.0}
        ]
    ).to_csv(leg_dir / "base" / "supplier_catalog.csv", index=False)
    pd.DataFrame(
        [
            {"line_id": "L1", "factory_id": "F1", "line_name": "L1", "supported_families": "FAM_A", "daily_shift_hours": 16.0, "rate_units_per_hour": 50.0, "processing_cost_cny_per_unit": 10.0},
            {"line_id": "L2", "factory_id": "F2", "line_name": "L2", "supported_families": "FAM_B", "daily_shift_hours": 16.0, "rate_units_per_hour": 50.0, "processing_cost_cny_per_unit": 10.0},
        ]
    ).to_csv(leg_dir / "base" / "production_lines.csv", index=False)
    pd.DataFrame(
        [{"trace_id": "T1", "customer_id": "C1", "sku_id": "FG_A", "order_qty": 50.0, "order_created_at": "2027-01-04T08:00:00", "customer_due_at": "2027-01-06T08:00:00", "demand_wave": "BASE"}]
    ).to_csv(leg_dir / "base" / "customer_demand_orders.csv", index=False)

    with warnings.catch_warnings(record=True) as rec_warn:
        warnings.simplefilter("always")
        leg_bundle = load_case_scenario(leg_dir, "baseline")
    assert any(issubclass(w.category, DeprecationWarning) for w in rec_warn)
    # 严守 Deny by Default：L1 仅能造 FG_A，绝不能出现 (L1, FG_B) 或 (L2, FG_A)
    mfg_pairs = set(zip(leg_bundle.manufacturing_edges["line_id"], leg_bundle.manufacturing_edges["sku_id"]))
    assert mfg_pairs == {("L1", "FG_A"), ("L2", "FG_B")}


def test_100x12_enterprise_network_sop_solve_performance_and_constraints(tmp_path: Path) -> None:
    """100 供应商（3 SOLE + 97 互备）× 12 工厂（专属 + 互备）× 3 DC × 12 客户 18 个月全链路压测。"""
    cdir = generate_network_100x12_case(tmp_path / "enterprise_100x12", seed=42)
    bundle = load_case_scenario(cdir, "baseline")

    assert (bundle.sites["site_type"] == "SUPPLIER").sum() == 100
    assert (bundle.sites["site_type"] == "FACTORY").sum() == 12
    assert (bundle.sites["site_type"] == "DC").sum() == 3
    assert (bundle.sites["site_type"] == "CUSTOMER").sum() == 12
    assert len({str(x) for x in bundle.supply_edges.loc[bundle.supply_edges["role"] == "SOLE", "supplier_id"]}) == 3

    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")
    gate = run_erp_circuit_breaker(bundle, sop_package=pkg)
    assert gate.passed is True
    assert any(v.rule_id == "ERP_SINGLE_SOURCE_RISK" for v in gate.violations)

    res = solve_sop_plan(
        bundle,
        config=SopRunConfig(horizon_months=18, granularity="monthly_18", strategy="mip_optimal"),
        sop_package=pkg,
    )
    assert res.solver_status in ("OPTIMAL", "FEASIBLE")
    assert res.elapsed_seconds < 15.0
    assert res.summary["fill_rate"] >= 0.99

    # 校验专属 SKU（SKU_01 仅 PLT_01，SKU_02 仅 PLT_05）：非资质工厂不得有计划产量记录
    prod_df = res.plan_production_df
    sku01_facs = set(prod_df.loc[prod_df["sku_id"] == "SKU_01", "factory_id"].tolist())
    sku02_facs = set(prod_df.loc[prod_df["sku_id"] == "SKU_02", "factory_id"].tolist())
    assert sku01_facs == {"PLT_01"}
    assert sku02_facs == {"PLT_05"}

    # 校验单源断链诊断条目存在
    assert any(d["category"] == "SINGLE_SOURCE_EXPOSURE" for d in res.diagnostics)
    # 验证图边计数反映稀疏过滤而非 100x12x30 笛卡尔积
    assert res.summary["graph_stats"]["supply_edges"] == len(bundle.supply_edges)


def test_sop_constraint_hooks_moq_and_single_source() -> None:
    """验证可选 ConstraintHook（SupplierMoqHook 与 SingleSourceCustomerHook）可按需注入并生效。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    # 给沙盘复制一个带 MOQ 的 supply_edges 视图（RM_01 主供边设为 1500 件起订）
    b_hook = load_case_scenario(SANDBOX_CASE, "baseline")
    se = b_hook.supply_edges.copy()
    se.loc[se["raw_sku_id"] == "RM_01", "min_order_qty"] = 1500.0
    b_hook.supply_edges = se

    pkg = build_sop_data_package(bundle, horizon_months=6, demand_version="CONSENSUS")
    res = solve_sop_plan(
        b_hook,
        config=SopRunConfig(horizon_months=6, strategy="mip_optimal"),
        sop_package=pkg,
        constraint_hooks=[SupplierMoqHook(), SingleSourceCustomerHook(sku_ids={"SKU_A1"})],
    )
    assert res.solver_status in ("OPTIMAL", "FEASIBLE")
    hook_names = [h["name"] for h in res.summary["applied_hooks"]]
    assert hook_names == ["supplier_moq_hook", "single_source_customer_hook"]

    # 验证 SKU_A1 在每个 (DC, 月) 至多只有 1 家上游工厂有正发运量
    ship_a1 = res.plan_shipment_df[
        (res.plan_shipment_df["sku_id"] == "SKU_A1") & (res.plan_shipment_df["planned_qty"] > 1e-3)
    ]
    per_dc_m = ship_a1.groupby(["dest_site_id", "period_id"])["origin_site_id"].nunique()
    assert (per_dc_m <= 1).all()


def test_100x12_sparse_alx_no_and_sim_export(tmp_path: Path) -> None:
    """验证 100×12 案例导出 ALX NO/SIM 时严格按稀疏图边写 Paths / Product Flows / Production，杜绝全笛卡尔积膨胀。"""
    cdir = generate_network_100x12_case(tmp_path / "enterprise_100x12", seed=42)
    bundle = load_case_scenario(cdir, "baseline")
    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")

    no_xlsx = tmp_path / "out_no.xlsx"
    export_sop_to_alx_no_excel(bundle, no_xlsx, sop_package=pkg)
    wb_no = openpyxl.load_workbook(no_xlsx, read_only=True, data_only=True)

    prod_no_rows = [r for r in wb_no["Production"].iter_rows(min_row=2, values_only=True) if r and r[0]]
    expected_fac_sku_cnt = len(bundle.manufacturing_edges[["factory_id", "sku_id"]].drop_duplicates())
    assert len(prod_no_rows) == expected_fac_sku_cnt

    path_no_rows = [r for r in wb_no["Paths"].iter_rows(min_row=2, values_only=True) if r and r[0]]
    # 若无稀疏过滤，100×12=1200 条入厂路径 + 干线；稀疏模式下入厂对数应远小于 1200
    expected_sup_fac_cnt = len(bundle.supply_edges[["supplier_id", "factory_id"]].drop_duplicates())
    assert expected_sup_fac_cnt < 1200
    assert len(path_no_rows) < 1200
    wb_no.close()

    sim_xlsx = tmp_path / "out_sim.xlsx"
    export_case_to_alx_excel(bundle, sim_xlsx)
    wb_sim = openpyxl.load_workbook(sim_xlsx, read_only=True, data_only=True)
    ppp_rows = [r for r in wb_sim["Factories PPP"].iter_rows(min_row=2, values_only=True) if r and r[0]]
    assert len(ppp_rows) == expected_fac_sku_cnt
    wb_sim.close()


def test_simio_single_factory_slice_and_multi_factory_isolation(tmp_path: Path) -> None:
    """验证 Simio L2 适配器单厂切片（100×12 取单厂）与多厂不切片时的枢纽前缀防串厂隔离。"""
    cdir = generate_network_100x12_case(tmp_path / "enterprise_100x12", seed=42)
    bundle = load_case_scenario(cdir, "baseline")

    base_dt = datetime(2027, 1, 5, 8, 0)
    # 为 PLT_01 (专属 SKU_01) 和 PLT_05 (专属 SKU_02) 各造 1 笔合法工单
    orders_mix = pd.DataFrame(
        [
            {
                "run_id": "RUN_SLICE",
                "wo_id": "WO_PLT01_1",
                "trace_id": "TR_1",
                "factory_id": "PLT_01",
                "sku_id": "SKU_01",
                "planned_qty": 100.0,
                "earliest_start_at": base_dt.isoformat(),
                "shopfloor_due_at": (base_dt + timedelta(hours=16)).isoformat(),
                "priority": 1,
                "iteration_round": 0,
            },
            {
                "run_id": "RUN_SLICE",
                "wo_id": "WO_PLT05_1",
                "trace_id": "TR_2",
                "factory_id": "PLT_05",
                "sku_id": "SKU_02",
                "planned_qty": 100.0,
                "earliest_start_at": base_dt.isoformat(),
                "shopfloor_due_at": (base_dt + timedelta(hours=16)).isoformat(),
                "priority": 1,
                "iteration_round": 0,
            },
        ]
    )

    adapter = SimioShopfloorAdapter(exchange_root=tmp_path / "simio_ex")
    pkg_slice, _ = adapter.export_for_simio(bundle, orders_mix, factory_id="PLT_01", routing_mode="order")
    assert pkg_slice.factory_id == "PLT_01"
    mo_df = pkg_slice.tables["ManufacturingOrders"]
    assert set(mo_df["FactoryId"].tolist()) == {"PLT_01"}
    servers = pkg_slice.tables["Resources"][pkg_slice.tables["Resources"]["ObjectType"] == "SchedServer"]
    assert set(servers["FactoryId"].tolist()) == {"PLT_01"}

    # 未传入 factory_id（多厂联合导出）时，路由枢纽必须全部带工厂前缀 WC_<fid>_ 且不跨厂连线
    pkg_multi = build_isa95_package(bundle, orders_mix, {"mode": "plan", "routing_mode": "order"})
    res_df = pkg_multi.tables["Resources"]
    dest_df = pkg_multi.tables["RoutingDestinations"]
    line_to_fac = dict(
        zip(
            res_df.loc[res_df["ObjectType"] == "SchedServer", "ResourceName"],
            res_df.loc[res_df["ObjectType"] == "SchedServer", "FactoryId"],
        )
    )
    hubs = res_df[res_df["ObjectType"] == "SchedTransferNode"]
    assert all(str(r["ResourceName"]).startswith(f"WC_{r['FactoryId']}_") for _, r in hubs.iterrows())
    hub_to_fac = dict(zip(hubs["ResourceName"], hubs["FactoryId"]))
    for _, dr in dest_df.iterrows():
        line_name = str(dr["Node"]).replace("Input@", "")
        assert line_to_fac[line_name] == hub_to_fac[str(dr["ResourceName"])]

    # 指派非资质工厂（PLT_05 生产 SKU_01）必须被严格拦截
    bad_orders = pd.DataFrame(
        [
            {
                "run_id": "RUN_BAD",
                "wo_id": "WO_BAD",
                "trace_id": "TR_BAD",
                "factory_id": "PLT_05",
                "sku_id": "SKU_01",
                "planned_qty": 50.0,
                "earliest_start_at": base_dt.isoformat(),
                "shopfloor_due_at": (base_dt + timedelta(hours=12)).isoformat(),
                "priority": 1,
                "iteration_round": 0,
            }
        ]
    )
    with pytest.raises(SimioContractError):
        build_isa95_package(bundle, bad_orders, {"mode": "plan", "routing_mode": "order", "factory_id": "PLT_05"})
