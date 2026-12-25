"""NO-First Phase 2 / 2.1：NO-L0 最小内核的独立验收。

覆盖范围（对应 2.1 独立验收必覆盖项）：
- 3 节点 × 2 周期手算守恒基线，误差 < 1e-6；
- 厂际直发、总仓 → 分仓 → 客户多跳路径、越库；
- ``kernel.py`` 行数 < 400；
- 结果可重复，输入与输出证据绑定（指纹）；
- 不可行时输出中文诊断；口径不符时编译器显式失败（fail-closed）。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

import engine.no.kernel as kernel_module
from engine.no.compiler import compile_no_model_input
from engine.no.contracts import NoPlanResult, NoRunConfig
from engine.no.kernel import default_l0_modules, run_no_plan
from engine.no.module_base import NoModelModule

TOLERANCE = 1e-6
START = date(2027, 1, 1)


def _bundle(
    *,
    sites: list[dict[str, Any]],
    products: list[dict[str, Any]],
    lanes: list[dict[str, Any]],
    demand: list[dict[str, Any]],
    inventory: list[dict[str, Any]] | None = None,
) -> dict[str, pd.DataFrame]:
    lane_columns = list(_lane("L", "O", "D").keys())
    return {
        "sites": pd.DataFrame(sites),
        "products": pd.DataFrame(products),
        "transport_lanes": pd.DataFrame(lanes, columns=lane_columns)
        if lanes
        else pd.DataFrame(columns=lane_columns),
        "demand_orders": pd.DataFrame(demand),
        "inventory_policies": pd.DataFrame(inventory) if inventory else pd.DataFrame(),
    }


def _lane(lane_id: str, origin: str, dest: str, **overrides: Any) -> dict[str, Any]:
    row = {
        "lane_id": lane_id,
        "origin_site_id": origin,
        "dest_site_id": dest,
        "transport_mode": "FTL",
        "rate_type": "PER_KG_WITH_MIN",
        "distance_km": 100.0,
        "capacity_weight_kg": 5000.0,
        "min_charge_cny": 0.0,
        "fixed_trip_cost_cny": 0.0,
        "rate_per_km_cny": 0.0,
        "rate_per_kg_cny": 0.0,
    }
    row.update(overrides)
    return row


def _order(trace_id: str, customer: str, qty: float, due: str) -> dict[str, Any]:
    return {
        "trace_id": trace_id,
        "customer_id": customer,
        "sku_id": "SKU_A",
        "order_qty": qty,
        "order_created_at": "2027-01-01",
        "customer_due_at": due,
    }


def _baseline_bundle() -> dict[str, pd.DataFrame]:
    """3 节点 × 2 周期手算基线：SUP_1 → DC_1 → CUST_1，外加一条更贵的直发车道。

    单件成本手算：
    - L_SUP_DC：PER_KG_WITH_MIN，0.2 元/kg × 10 kg = 2.0 元/件
    - L_DC_CUST：FIXED_PER_TRIP，500 元 ÷ (5000 kg ÷ 10 kg) = 1.0 元/件
    - L_SUP_CUST：PER_KG_WITH_MIN，0.4 元/kg × 10 kg = 4.0 元/件
    - 持货：0.2 × 100 × 30 ÷ 365 = 1.6438356164 元/件/期

    需求 P1 50 件、P2 40 件，DC_1 期初 60 件。最优解：
    - P1 用期初 50 件（仅出库 1 元/件），余 10 件结转并计 1 期持货；
    - P2 用结转 10 件 + 源点 30 件（入 2 元 + 出 1 元）。
    运输 = 90 × 1 + 30 × 2 = 150 元；持货 = 10 × 600 ÷ 365 = 16.4383561644 元；
    合计 166.4383561644 元。
    """
    return _bundle(
        sites=[
            {"site_id": "SUP_1", "site_name": "供应商", "site_type": "SUPPLIER"},
            {"site_id": "DC_1", "site_name": "总仓", "site_type": "DC"},
            {"site_id": "CUST_1", "site_name": "客户", "site_type": "CUSTOMER"},
        ],
        products=[
            {
                "sku_id": "SKU_A",
                "sku_name": "A",
                "base_unit": "pcs",
                "unit_weight_kg": 10.0,
                "unit_volume_m3": 0.1,
                "units_per_pallet": 20.0,
                "unit_value": 100.0,
            }
        ],
        lanes=[
            _lane("L_SUP_DC", "SUP_1", "DC_1", rate_per_kg_cny=0.2),
            _lane("L_DC_CUST", "DC_1", "CUST_1", rate_type="FIXED_PER_TRIP", fixed_trip_cost_cny=500.0),
            _lane("L_SUP_CUST", "SUP_1", "CUST_1", rate_per_kg_cny=0.4),
        ],
        demand=[_order("D1", "CUST_1", 50.0, "2027-01-15"), _order("D2", "CUST_1", 40.0, "2027-02-10")],
        inventory=[
            {
                "facility_id": "DC_1",
                "sku_id": "SKU_A",
                "initial_on_hand": 60.0,
                "safety_stock_s": 0.0,
                "target_max_S": 0.0,
                "annual_holding_rate": 0.2,
                "stockout_penalty_cny_per_unit": 0.0,
            }
        ],
    )


def _run(bundle: Any, config: NoRunConfig) -> tuple[Any, NoPlanResult]:
    model_input = compile_no_model_input(bundle, config)
    return model_input, run_no_plan(model_input, config)


def _assert_conservation(result: NoPlanResult) -> None:
    """用输出明细逐点复核守恒：期初 + 流入 + 供给 − 流出 = 期末；需求站点流入 = 送达。"""
    flows = result.flows
    supply = result.tables["supply"]
    inventory = result.inventory
    demand = result.demand

    for row in inventory.itertuples(index=False):
        inflow = flows[
            (flows["dest_site_id"] == row.site_id)
            & (flows["sku_id"] == row.sku_id)
            & (flows["period"] == row.period)
        ]["qty"].sum()
        outflow = flows[
            (flows["origin_site_id"] == row.site_id)
            & (flows["sku_id"] == row.sku_id)
            & (flows["period"] == row.period)
        ]["qty"].sum()
        supplied = supply[
            (supply["site_id"] == row.site_id)
            & (supply["sku_id"] == row.sku_id)
            & (supply["period"] == row.period)
        ]["qty"].sum()
        assert row.beginning_qty + inflow + supplied - outflow == pytest.approx(
            row.ending_qty, abs=TOLERANCE
        )

    for row in demand.itertuples(index=False):
        inflow = flows[
            (flows["dest_site_id"] == row.customer_id)
            & (flows["sku_id"] == row.sku_id)
            & (flows["period"] == row.period)
        ]["qty"].sum()
        assert inflow == pytest.approx(row.delivered_qty, abs=TOLERANCE)
        assert row.delivered_qty + row.unmet_qty == pytest.approx(row.demand_qty, abs=TOLERANCE)


# ------------------------------------------------------------------ 手算基线


def test_l0_handcalc_baseline_three_nodes_two_periods() -> None:
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    _, result = _run(_baseline_bundle(), config)

    assert result.status == "OPTIMAL"
    assert result.is_mip is False

    flows = result.flows.set_index(["lane_id", "period"])["qty"]
    assert flows[("L_SUP_DC", "P1")] == pytest.approx(0.0, abs=TOLERANCE)
    assert flows[("L_SUP_DC", "P2")] == pytest.approx(30.0, abs=TOLERANCE)
    assert flows[("L_DC_CUST", "P1")] == pytest.approx(50.0, abs=TOLERANCE)
    assert flows[("L_DC_CUST", "P2")] == pytest.approx(40.0, abs=TOLERANCE)
    assert flows[("L_SUP_CUST", "P1")] == pytest.approx(0.0, abs=TOLERANCE)
    assert flows[("L_SUP_CUST", "P2")] == pytest.approx(0.0, abs=TOLERANCE)

    supply = result.tables["supply"].set_index(["site_id", "sku_id", "period"])["qty"]
    assert supply[("SUP_1", "SKU_A", "P1")] == pytest.approx(0.0, abs=TOLERANCE)
    assert supply[("SUP_1", "SKU_A", "P2")] == pytest.approx(30.0, abs=TOLERANCE)

    inventory = result.inventory.set_index(["site_id", "sku_id", "period"])
    assert inventory.loc[("DC_1", "SKU_A", "P1"), "beginning_qty"] == pytest.approx(60.0, abs=TOLERANCE)
    assert inventory.loc[("DC_1", "SKU_A", "P1"), "ending_qty"] == pytest.approx(10.0, abs=TOLERANCE)
    assert inventory.loc[("DC_1", "SKU_A", "P2"), "beginning_qty"] == pytest.approx(10.0, abs=TOLERANCE)
    assert inventory.loc[("DC_1", "SKU_A", "P2"), "ending_qty"] == pytest.approx(0.0, abs=TOLERANCE)

    demand = result.demand.set_index(["customer_id", "sku_id", "period"])
    assert demand.loc[("CUST_1", "SKU_A", "P1"), "delivered_qty"] == pytest.approx(50.0, abs=TOLERANCE)
    assert demand.loc[("CUST_1", "SKU_A", "P2"), "delivered_qty"] == pytest.approx(40.0, abs=TOLERANCE)
    assert demand["unmet_qty"].sum() == pytest.approx(0.0, abs=TOLERANCE)

    holding = 10.0 * 0.2 * 100.0 * 30.0 / 365.0
    assert result.cost_breakdown["运输成本"] == pytest.approx(150.0, abs=TOLERANCE)
    assert result.cost_breakdown["持货成本"] == pytest.approx(holding, abs=TOLERANCE)
    assert result.objective_total == pytest.approx(150.0 + holding, abs=TOLERANCE)
    assert result.objective_check_delta < TOLERANCE

    _assert_conservation(result)


# ------------------------------------------------------------------ 三类路径


def test_l0_interplant_direct_shipment() -> None:
    """厂际直发：F1 → F2 直发（2.5 元/件）优于经总仓中转（3.0 元/件）。"""
    bundle = _bundle(
        sites=[
            {"site_id": "F1", "site_type": "FACTORY"},
            {"site_id": "F2", "site_type": "FACTORY"},
            {"site_id": "DC_1", "site_type": "DC"},
            {"site_id": "CUST_1", "site_type": "CUSTOMER"},
        ],
        products=[{"sku_id": "SKU_A", "unit_weight_kg": 10.0, "unit_value": 100.0}],
        lanes=[
            _lane("L_F1_DC", "F1", "DC_1", rate_per_kg_cny=0.1),
            _lane("L_DC_F2", "DC_1", "F2", rate_per_kg_cny=0.1),
            _lane("L_F1_F2", "F1", "F2", rate_per_kg_cny=0.15),
            _lane("L_F2_CUST", "F2", "CUST_1", rate_per_kg_cny=0.1),
        ],
        demand=[_order("D1", "CUST_1", 100.0, "2027-01-15")],
    )
    config = NoRunConfig(period_days=30, num_periods=1, start_date=START)
    model_input, result = _run(bundle, config)

    assert result.status == "OPTIMAL"
    roles = {node.site_id: node.role for node in model_input.nodes}
    assert roles == {"F1": "source", "DC_1": "transit", "F2": "transit", "CUST_1": "sink"}

    flows = result.flows.set_index(["lane_id", "period"])["qty"]
    assert flows[("L_F1_F2", "P1")] == pytest.approx(100.0, abs=TOLERANCE)
    assert flows[("L_F2_CUST", "P1")] == pytest.approx(100.0, abs=TOLERANCE)
    assert flows[("L_F1_DC", "P1")] == pytest.approx(0.0, abs=TOLERANCE)
    assert flows[("L_DC_F2", "P1")] == pytest.approx(0.0, abs=TOLERANCE)
    assert result.objective_total == pytest.approx(250.0, abs=TOLERANCE)
    _assert_conservation(result)


def test_l0_multi_hop_dc_to_customer() -> None:
    """总仓 → 分仓 → 客户多跳：3 跳路径（3.5 元/件）优于直发（5.0 元/件）。"""
    bundle = _bundle(
        sites=[
            {"site_id": "SUP_1", "site_type": "SUPPLIER"},
            {"site_id": "DC_MAIN", "site_type": "DC"},
            {"site_id": "WH_EAST", "site_type": "DC"},
            {"site_id": "CUST_1", "site_type": "CUSTOMER"},
        ],
        products=[{"sku_id": "SKU_A", "unit_weight_kg": 10.0, "unit_value": 100.0}],
        lanes=[
            _lane("L_SUP_MAIN", "SUP_1", "DC_MAIN", rate_per_kg_cny=0.2),
            _lane("L_MAIN_EAST", "DC_MAIN", "WH_EAST", rate_per_kg_cny=0.1),
            _lane("L_EAST_CUST", "WH_EAST", "CUST_1", rate_per_kg_cny=0.05),
            _lane("L_SUP_CUST", "SUP_1", "CUST_1", rate_per_kg_cny=0.5),
        ],
        demand=[_order("D1", "CUST_1", 100.0, "2027-01-15"), _order("D2", "CUST_1", 60.0, "2027-02-10")],
    )
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    _, result = _run(bundle, config)

    assert result.status == "OPTIMAL"
    flows = result.flows.set_index(["lane_id", "period"])["qty"]
    for period, qty in (("P1", 100.0), ("P2", 60.0)):
        assert flows[("L_SUP_MAIN", period)] == pytest.approx(qty, abs=TOLERANCE)
        assert flows[("L_MAIN_EAST", period)] == pytest.approx(qty, abs=TOLERANCE)
        assert flows[("L_EAST_CUST", period)] == pytest.approx(qty, abs=TOLERANCE)
        assert flows[("L_SUP_CUST", period)] == pytest.approx(0.0, abs=TOLERANCE)
    assert result.objective_total == pytest.approx(160.0 * 3.5, abs=TOLERANCE)
    _assert_conservation(result)


def test_l0_cross_dock_pass_through() -> None:
    """越库：货物经 CROSS_DOCK 站点当期穿越，期末零库存。"""
    bundle = _bundle(
        sites=[
            {"site_id": "SUP_1", "site_type": "SUPPLIER"},
            {"site_id": "XD_1", "site_type": "CROSS_DOCK"},
            {"site_id": "CUST_1", "site_type": "CUSTOMER"},
        ],
        products=[{"sku_id": "SKU_A", "unit_weight_kg": 10.0, "unit_value": 100.0}],
        lanes=[
            _lane("L_SUP_XD", "SUP_1", "XD_1", rate_per_kg_cny=0.1),
            _lane("L_XD_CUST", "XD_1", "CUST_1", rate_per_kg_cny=0.1),
        ],
        demand=[_order("D1", "CUST_1", 80.0, "2027-01-15"), _order("D2", "CUST_1", 60.0, "2027-02-10")],
        inventory=[
            {
                "facility_id": "XD_1",
                "sku_id": "SKU_A",
                "initial_on_hand": 0.0,
                "annual_holding_rate": 0.2,
                "stockout_penalty_cny_per_unit": 0.0,
            }
        ],
    )
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    model_input, result = _run(bundle, config)

    assert result.status == "OPTIMAL"
    assert {node.site_id: node.role for node in model_input.nodes}["XD_1"] == "transit"

    flows = result.flows.set_index(["lane_id", "period"])["qty"]
    assert flows[("L_SUP_XD", "P1")] == pytest.approx(80.0, abs=TOLERANCE)
    assert flows[("L_XD_CUST", "P1")] == pytest.approx(80.0, abs=TOLERANCE)
    assert flows[("L_SUP_XD", "P2")] == pytest.approx(60.0, abs=TOLERANCE)
    assert flows[("L_XD_CUST", "P2")] == pytest.approx(60.0, abs=TOLERANCE)

    inventory = result.inventory.set_index(["site_id", "sku_id", "period"])
    assert inventory.loc[("XD_1", "SKU_A", "P1"), "ending_qty"] == pytest.approx(0.0, abs=TOLERANCE)
    assert inventory.loc[("XD_1", "SKU_A", "P2"), "ending_qty"] == pytest.approx(0.0, abs=TOLERANCE)
    assert result.cost_breakdown["持货成本"] == pytest.approx(0.0, abs=TOLERANCE)
    assert result.objective_total == pytest.approx(280.0, abs=TOLERANCE)
    _assert_conservation(result)


# ------------------------------------------------------------------ 可重复与证据绑定


def test_l0_result_is_reproducible_and_evidence_bound() -> None:
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    bundle = _baseline_bundle()
    _, first = _run(bundle, config)
    _, second = _run(bundle, config)

    assert first.input_fingerprint == second.input_fingerprint
    assert first.config_fingerprint == second.config_fingerprint
    assert first.output_fingerprint == second.output_fingerprint
    assert first.objective_total == pytest.approx(second.objective_total, abs=TOLERANCE)
    for name in ("flows", "supply", "inventory", "demand"):
        pd.testing.assert_frame_equal(first.tables[name], second.tables[name])

    summary = first.summary_dict()
    assert summary["input_fingerprint"] == first.input_fingerprint
    assert summary["output_fingerprint"] == first.output_fingerprint
    # 2.2 起 KPI 门禁已接入：OPTIMAL 且无松弛、无缺口原料时允许发布
    assert summary["kpi_publishable"] is True
    assert summary["kpi_gate_reason"] == ""
    assert summary["modules"] == ["flow_balance", "demand_fulfillment", "inventory_carry"]
    assert any("供给" in line for line in summary["assumptions"])

    changed = _baseline_bundle()
    changed["demand_orders"].loc[0, "order_qty"] = 55.0
    _, third = _run(changed, config)
    assert third.input_fingerprint != first.input_fingerprint
    assert third.output_fingerprint != first.output_fingerprint


def test_kernel_stays_under_400_lines() -> None:
    kernel_path = Path(kernel_module.__file__)
    lines = kernel_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) < 400, f"kernel.py 当前 {len(lines)} 行，超过 400 行红线"


def test_l0_modules_satisfy_protocol() -> None:
    modules = default_l0_modules()
    assert [module.name for module in modules] == [
        "flow_balance",
        "demand_fulfillment",
        "inventory_carry",
    ]
    assert all(isinstance(module, NoModelModule) for module in modules)
    assert all(module.requires_mip is False for module in modules)


def test_compiler_accepts_case_bundle_like_object() -> None:
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    model_input = compile_no_model_input(SimpleNamespace(**_baseline_bundle()), config)
    assert [node.site_id for node in model_input.nodes] == ["CUST_1", "DC_1", "SUP_1"]
    assert [arc.lane_id for arc in model_input.arcs] == ["L_DC_CUST", "L_SUP_CUST", "L_SUP_DC"]
    assert model_input.demands[0].trace_ids == ("D1",)


# ------------------------------------------------------------------ 缺货、不可行与诊断


def test_l0_unmet_demand_penalty_and_service_floor() -> None:
    bundle = _bundle(
        sites=[
            {"site_id": "SUP_1", "site_type": "SUPPLIER"},
            {"site_id": "CUST_1", "site_type": "CUSTOMER"},
        ],
        products=[{"sku_id": "SKU_A", "unit_weight_kg": 10.0, "unit_value": 100.0}],
        lanes=[_lane("L_SUP_CUST", "SUP_1", "CUST_1", rate_per_kg_cny=1.0)],
        demand=[_order("D1", "CUST_1", 100.0, "2027-01-15")],
    )

    free = NoRunConfig(
        period_days=30,
        num_periods=1,
        start_date=START,
        allow_unmet_demand=True,
        default_unmet_penalty_cny_per_unit=5.0,
    )
    _, all_unmet = _run(bundle, free)
    assert all_unmet.status == "OPTIMAL"
    assert all_unmet.demand.loc[0, "delivered_qty"] == pytest.approx(0.0, abs=TOLERANCE)
    assert all_unmet.demand.loc[0, "unmet_qty"] == pytest.approx(100.0, abs=TOLERANCE)
    assert all_unmet.objective_total == pytest.approx(500.0, abs=TOLERANCE)

    floored = NoRunConfig(
        period_days=30,
        num_periods=1,
        start_date=START,
        allow_unmet_demand=True,
        default_unmet_penalty_cny_per_unit=5.0,
        min_service_level=0.5,
    )
    _, half = _run(bundle, floored)
    assert half.demand.loc[0, "delivered_qty"] == pytest.approx(50.0, abs=TOLERANCE)
    assert half.demand.loc[0, "unmet_qty"] == pytest.approx(50.0, abs=TOLERANCE)
    assert half.objective_total == pytest.approx(750.0, abs=TOLERANCE)
    _assert_conservation(half)

    with_policy = _bundle(
        sites=[
            {"site_id": "SUP_1", "site_type": "SUPPLIER"},
            {"site_id": "CUST_1", "site_type": "CUSTOMER"},
        ],
        products=[{"sku_id": "SKU_A", "unit_weight_kg": 10.0, "unit_value": 100.0}],
        lanes=[_lane("L_SUP_CUST", "SUP_1", "CUST_1", rate_per_kg_cny=1.0)],
        demand=[_order("D1", "CUST_1", 100.0, "2027-01-15")],
        inventory=[
            {
                "facility_id": "CUST_1",
                "sku_id": "SKU_A",
                "initial_on_hand": 0.0,
                "annual_holding_rate": 0.0,
                "stockout_penalty_cny_per_unit": 5.0,
            }
        ],
    )
    penalty_only = NoRunConfig(period_days=30, num_periods=1, start_date=START, allow_unmet_demand=True)
    _, from_policy = _run(with_policy, penalty_only)
    assert from_policy.demand.loc[0, "penalty_cny_per_unit"] == pytest.approx(5.0, abs=TOLERANCE)
    assert from_policy.objective_total == pytest.approx(500.0, abs=TOLERANCE)


def test_l0_infeasible_reports_chinese_diagnostics() -> None:
    bundle = _bundle(
        sites=[
            {"site_id": "SUP_1", "site_type": "SUPPLIER"},
            {"site_id": "CUST_1", "site_type": "CUSTOMER"},
        ],
        products=[{"sku_id": "SKU_A", "unit_weight_kg": 10.0, "unit_value": 100.0}],
        lanes=[],
        demand=[_order("D1", "CUST_1", 10.0, "2027-01-15")],
    )
    config = NoRunConfig(period_days=30, num_periods=1, start_date=START)
    model_input, result = _run(bundle, config)

    assert result.status == "INFEASIBLE"
    assert result.tables == {}
    assert result.diagnostics
    assert any("不可行" in line for line in result.diagnostics)
    assert any("需求" in line for line in result.diagnostics)
    assert any("无可用入向车道" in warning for warning in model_input.warnings)
    assert result.input_fingerprint
    assert result.output_fingerprint


# ------------------------------------------------------------------ 编译器口径与稀疏化


def test_compiler_prunes_lanes_that_cannot_reach_demand() -> None:
    bundle = _bundle(
        sites=[
            {"site_id": "SUP_1", "site_type": "SUPPLIER"},
            {"site_id": "DC_1", "site_type": "DC"},
            {"site_id": "CUST_1", "site_type": "CUSTOMER"},
            {"site_id": "DC_DEAD", "site_type": "DC"},
            {"site_id": "CUST_2", "site_type": "CUSTOMER"},
        ],
        products=[{"sku_id": "SKU_A", "unit_weight_kg": 10.0, "unit_value": 100.0}],
        lanes=[
            _lane("L_SUP_DC", "SUP_1", "DC_1", rate_per_kg_cny=0.2),
            _lane("L_DC_CUST", "DC_1", "CUST_1", rate_per_kg_cny=0.1),
            _lane("L_SUP_DEAD", "SUP_1", "DC_DEAD", rate_per_kg_cny=0.2),
            _lane("L_DEAD_CUST2", "DC_DEAD", "CUST_2", rate_per_kg_cny=0.1),
        ],
        demand=[_order("D1", "CUST_1", 10.0, "2027-01-15")],
    )
    config = NoRunConfig(period_days=30, num_periods=1, start_date=START)
    model_input, result = _run(bundle, config)

    assert [arc.lane_id for arc in model_input.arcs] == ["L_DC_CUST", "L_SUP_DC"]
    assert [node.site_id for node in model_input.nodes] == ["CUST_1", "DC_1", "SUP_1"]
    assert any("已剪枝" in warning and "L_SUP_DEAD" in warning for warning in model_input.warnings)
    assert result.status == "OPTIMAL"
    assert result.objective_total == pytest.approx(30.0, abs=TOLERANCE)


def test_compiler_fails_closed_on_out_of_horizon_demand() -> None:
    bundle = _baseline_bundle()
    config = NoRunConfig(period_days=30, num_periods=1, start_date=START)
    with pytest.raises(ValueError, match="超出计划期"):
        compile_no_model_input(bundle, config)


def test_compiler_fails_closed_on_trip_rate_without_capacity() -> None:
    bundle = _baseline_bundle()
    bundle["transport_lanes"].loc[
        bundle["transport_lanes"]["lane_id"] == "L_DC_CUST", "capacity_weight_kg"
    ] = 0.0
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    with pytest.raises(ValueError, match="capacity_weight_kg"):
        compile_no_model_input(bundle, config)


def test_compiler_fails_closed_on_unknown_sku() -> None:
    bundle = _baseline_bundle()
    bundle["demand_orders"].loc[0, "sku_id"] = "SKU_UNKNOWN"
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    with pytest.raises(ValueError, match="未登记 SKU"):
        compile_no_model_input(bundle, config)


def test_compiler_fails_closed_on_holding_without_unit_value() -> None:
    bundle = _baseline_bundle()
    bundle["products"].loc[0, "unit_value"] = None
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    with pytest.raises(ValueError, match="unit_value"):
        compile_no_model_input(bundle, config)


def test_compiler_fails_closed_on_demand_site_shipping_out() -> None:
    bundle = _baseline_bundle()
    bundle["sites"] = pd.concat(
        [bundle["sites"], pd.DataFrame([{"site_id": "CUST_2", "site_type": "CUSTOMER"}])],
        ignore_index=True,
    )
    bundle["transport_lanes"] = pd.concat(
        [bundle["transport_lanes"], pd.DataFrame([_lane("L_CUST_OUT", "CUST_1", "CUST_2")])],
        ignore_index=True,
    )
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    with pytest.raises(ValueError, match="出向车道"):
        compile_no_model_input(bundle, config)


def test_compiler_fails_closed_on_demand_site_inventory() -> None:
    bundle = _baseline_bundle()
    bundle["inventory_policies"] = pd.concat(
        [
            bundle["inventory_policies"],
            pd.DataFrame(
                [
                    {
                        "facility_id": "CUST_1",
                        "sku_id": "SKU_A",
                        "initial_on_hand": 5.0,
                        "annual_holding_rate": 0.0,
                        "stockout_penalty_cny_per_unit": 0.0,
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    with pytest.raises(ValueError, match="期初库存"):
        compile_no_model_input(bundle, config)


def test_compiler_fails_closed_on_unmet_without_penalty() -> None:
    bundle = _baseline_bundle()
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START, allow_unmet_demand=True)
    with pytest.raises(ValueError, match="缺货惩罚"):
        compile_no_model_input(bundle, config)


def test_compiler_fails_closed_on_missing_table_and_empty_demand() -> None:
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    bundle = _baseline_bundle()
    del bundle["transport_lanes"]
    with pytest.raises(ValueError, match="缺少必需输入表"):
        compile_no_model_input(bundle, config)

    empty = _baseline_bundle()
    empty["demand_orders"] = empty["demand_orders"].iloc[0:0]
    with pytest.raises(ValueError, match="无需求订单"):
        compile_no_model_input(empty, config)


def test_run_config_rejects_service_floor_without_unmet() -> None:
    with pytest.raises(ValueError, match="allow_unmet_demand"):
        NoRunConfig(period_days=30, num_periods=1, start_date=START, min_service_level=0.9)
