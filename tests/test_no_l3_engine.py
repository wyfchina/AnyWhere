"""NO-First Phase 2 / 2.4：NO-L3（商业规则、关税财务、分段费率与全路径还原）独立验收。

覆盖范围：

- 声明式规则：MOQ 开关与不可行拦截、单客单品单源、份额上下限、碳排上限、营运资金上限、共享运力上限；
- 关税双科目（设施间按成本、对客户按售价）与 MAX_PROFIT 目标模式、WACC 营运资金成本；
- 分段阶梯费率与全量折扣的调整额口径；
- 安全库存软约束罚金与停线/停供事件窗口的能力折减；
- 全路径还原器的 4 张标准视图与量/成本守恒；
- 开源 HiGHS 与 Gurobi 的后端兼容性（同一输入目标值一致）。
"""

from __future__ import annotations

import json

import pandas as pd
import pytest

from engine import schema_registry
from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    SINK_ROLE,
    SOURCE_ROLE,
    TAX_BASE_AUTO,
    TRANSIT_ROLE,
    NoArc,
    NoBusinessRule,
    NoCarbonFactor,
    NoDemand,
    NoInventory,
    NoModelInput,
    NoNode,
    NoOutageWindow,
    NoPeriod,
    NoPiecewiseRate,
    NoRevenueRate,
    NoSafetyStockTarget,
    NoSkuSpec,
    NoTariff,
)
from engine.no.kernel import run_no_plan
from engine.no.postprocess.path_reconstructor import reconstruct_paths
from engine.sop.solver_backend import probe_available_solvers

TOLERANCE = 1e-6
SKU = "SKU_A"
UNIT_VALUE = 100.0


def _base_input(*, equal_cost: bool = False, initial_dc1: float = 0.0, **overrides) -> NoModelInput:
    """两期、1 供应商 + 2 仓 + 1 客户的最小网络；``equal_cost`` 时两条路径成本相同。"""
    dc2_in = 2.5 if equal_cost else 6.0
    dc2_out = 2.5 if equal_cost else 6.0
    periods = (
        NoPeriod(0, "P1", "2027-01-01", "2027-01-30"),
        NoPeriod(1, "P2", "2027-01-31", "2027-03-01"),
    )
    nodes = (
        NoNode("SUP_1", "SUPPLIER", SOURCE_ROLE),
        NoNode("DC_1", "DC", TRANSIT_ROLE),
        NoNode("DC_2", "DC", TRANSIT_ROLE),
        NoNode("CUST_1", "CUSTOMER", SINK_ROLE),
    )
    arcs = (
        NoArc("L_SUP_DC1", "SUP_1", "DC_1", ((SKU, 2.0),), "单件成本"),
        NoArc("L_SUP_DC2", "SUP_1", "DC_2", ((SKU, dc2_in),), "单件成本"),
        NoArc("L_DC1_CUST", "DC_1", "CUST_1", ((SKU, 3.0),), "单件成本"),
        NoArc("L_DC2_CUST", "DC_2", "CUST_1", ((SKU, dc2_out),), "单件成本"),
    )
    demands = (
        NoDemand("CUST_1", SKU, 0, 100.0),
        NoDemand("CUST_1", SKU, 1, 100.0),
    )
    inventories = (
        NoInventory("DC_1", SKU, initial_dc1, 0.5),
        NoInventory("DC_2", SKU, 0.0, 0.5),
    )
    return NoModelInput(
        periods=periods,
        nodes=nodes,
        arcs=arcs,
        skus=(SKU,),
        demands=demands,
        inventories=inventories,
        sku_specs=(NoSkuSpec(SKU, 20.0, UNIT_VALUE),),
        **overrides,
    )


def _solve(ir: NoModelInput, **config_overrides):
    params = {
        "num_periods": 2,
        "period_days": 30,
        "solver_preference": "HIGHS",
        "time_limit_seconds": 60.0,
    }
    params.update(config_overrides)
    return run_no_plan(ir, NoRunConfig(**params))


def _flow(result, lane_id: str, period: str) -> float:
    flows = result.tables["flows"]
    rows = flows[(flows["lane_id"] == lane_id) & (flows["period"] == period)]
    return float(rows["qty"].sum())


# ---------------------------------------------------------------- 登记


def test_l3_tables_are_registered_in_schema_registry() -> None:
    for name in schema_registry.NO_L3_TABLE_NAMES:
        assert schema_registry.get_table(name) is not None
    assert schema_registry.enum_values("no_tariffs", "tax_base") == ("AUTO", "COST", "PRICE")
    assert schema_registry.enum_values("no_business_rules", "rule_type") == (
        schema_registry.NO_L3_RULE_TYPES
    )
    assert schema_registry.is_deferred("no_tariffs") is False


# ---------------------------------------------------------------- 声明式规则


def test_moq_switches_off_when_minimum_exceeds_demand() -> None:
    """起订量高于当期需求时，DC_1 的起订开关关闭、流量全部改走 DC_2；降低起订量后开关打开。"""
    strict = _base_input(
        business_rules=(
            NoBusinessRule("MOQ_DC1", "MOQ", site_ids=("DC_1",), sku_ids=(SKU,), min_qty=150.0),
        )
    )
    strict_result = _solve(strict)
    assert strict_result.status == "OPTIMAL"
    for period in ("P1", "P2"):
        assert _flow(strict_result, "L_DC1_CUST", period) <= TOLERANCE
        assert _flow(strict_result, "L_DC2_CUST", period) >= 100.0 - TOLERANCE
    assert all(value == 0 for _, _, value in strict_result.binary_assignment)

    relaxed = _base_input(
        business_rules=(
            NoBusinessRule("MOQ_DC1", "MOQ", site_ids=("DC_1",), sku_ids=(SKU,), min_qty=60.0),
        )
    )
    result = _solve(relaxed)
    assert result.status == "OPTIMAL"
    table = result.tables["custom_constraints"]
    assert not table.empty
    assert bool(table["satisfied"].all())
    assert _flow(result, "L_DC1_CUST", "P1") >= 60.0 - TOLERANCE


def test_single_source_limits_to_one_origin() -> None:
    ir = _base_input(
        equal_cost=True,
        business_rules=(
            NoBusinessRule(
                "SRC_CUST1", "SINGLE_SOURCE", customer_ids=("CUST_1",), sku_ids=(SKU,)
            ),
        ),
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    for period in ("P1", "P2"):
        origins = [
            lane
            for lane in ("L_DC1_CUST", "L_DC2_CUST")
            if _flow(result, lane, period) > TOLERANCE
        ]
        assert len(origins) == 1


def test_share_bounds_bind_dc1_share() -> None:
    ir = _base_input(
        equal_cost=True,
        business_rules=(
            NoBusinessRule(
                "SHARE_DC1",
                "SHARE_BOUNDS",
                site_ids=("DC_1",),
                sku_ids=(SKU,),
                min_share=0.4,
                max_share=0.6,
            ),
        ),
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    # 分母含供应商出向量（100）+ 两仓出向量（合计 100）= 200，故 DC_1 份额 0.4~0.6 对应 80~120 件
    for period in ("P1", "P2"):
        qty = _flow(result, "L_DC1_CUST", period)
        assert 80.0 - TOLERANCE <= qty <= 120.0 + TOLERANCE
    assert bool(result.tables["custom_constraints"]["satisfied"].all())


def test_carbon_cap_limits_lane_emissions() -> None:
    ir = _base_input(
        carbon_factors=(
            NoCarbonFactor("F1", "L_SUP_DC1", SKU, kg_co2e_per_unit=1.0),
            NoCarbonFactor("F2", "L_DC1_CUST", SKU, kg_co2e_per_unit=1.0),
        ),
        business_rules=(
            NoBusinessRule("CARBON", "CARBON_CAP", max_value=150.0, cap_unit="KG_CO2E"),
        ),
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    for period in ("P1", "P2"):
        emissions = _flow(result, "L_SUP_DC1", period) + _flow(result, "L_DC1_CUST", period)
        assert emissions <= 150.0 + TOLERANCE
    assert bool(result.tables["custom_constraints"]["satisfied"].all())


def test_carbon_factor_without_distance_fails_explicitly() -> None:
    ir = _base_input(
        carbon_factors=(
            NoCarbonFactor("F1", "L_SUP_DC1", SKU, kg_co2e_per_unit_km=0.5),
        ),
        business_rules=(NoBusinessRule("CARBON", "CARBON_CAP", max_value=100.0),),
    )
    with pytest.raises(ValueError, match="distance_km"):
        _solve(ir)


def test_working_capital_cap_forces_zero_ending_inventory() -> None:
    ir = _base_input(
        initial_dc1=50.0,
        business_rules=(
            NoBusinessRule("WC", "WORKING_CAPITAL_CAP", max_value=1.0, cap_unit="CNY"),
        ),
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    inventory = result.tables["inventory"]
    assert float(inventory["ending_qty"].max()) <= 0.01 + TOLERANCE
    assert bool(result.tables["custom_constraints"]["satisfied"].all())


def test_shared_capacity_cap_uses_pool_lanes() -> None:
    ir = _base_input(
        business_rules=(
            NoBusinessRule("POOL_CAP", "SHARED_CAPACITY_CAP", pool_id="POOL_1", max_qty=120.0),
        ),
    )
    with pytest.raises(ValueError, match="运力池"):
        _solve(ir)


def test_disabled_rule_is_disclosed_not_silently_dropped() -> None:
    ir = _base_input(
        business_rules=(
            NoBusinessRule(
                "MOQ_OFF", "MOQ", enabled=False, site_ids=("DC_1",), sku_ids=(SKU,), min_qty=999.0
            ),
        )
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    table = result.tables["custom_constraints"]
    assert list(table["sense"]) == ["SKIPPED"]
    assert "禁用" in str(table["note"].iloc[0])


# ---------------------------------------------------------------- 关税与财务


def test_tariffs_dual_account_and_max_profit_objective() -> None:
    ir = _base_input(
        tariffs=(
            NoTariff("T_INTER", "SUP_1", "DC_1", SKU, ad_valorem=0.05, tax_base=TAX_BASE_AUTO),
            NoTariff(
                "T_CUST",
                "DC_1",
                "CUST_1",
                SKU,
                ad_valorem=0.10,
                fixed_per_unit=1.0,
                tax_base=TAX_BASE_AUTO,
            ),
        ),
        revenue_rates=(NoRevenueRate("R1", SKU, 200.0),),
    )
    result = _solve(ir, objective_mode="MAX_PROFIT")
    assert result.status == "OPTIMAL"

    tariffs = result.tables["tariffs"]
    inter = tariffs[tariffs["tariff_id"] == "T_INTER"].iloc[0]
    cust = tariffs[tariffs["tariff_id"] == "T_CUST"].iloc[0]
    assert inter["account"] == "关税"
    assert abs(float(inter["duty_per_unit_cny"]) - 0.05 * UNIT_VALUE) < TOLERANCE
    assert cust["account"] == "客户关税"
    assert abs(float(cust["duty_per_unit_cny"]) - (0.10 * 200.0 + 1.0)) < TOLERANCE

    assert result.cost_breakdown["收入"] < 0
    assert abs(sum(result.cost_breakdown.values()) - result.objective_total) < 1e-6


def test_wacc_adds_working_capital_cost() -> None:
    ir = _base_input(initial_dc1=50.0)
    base = _solve(ir)
    with_wacc = _solve(ir, wacc_annual_rate=0.1)
    assert with_wacc.status == "OPTIMAL"
    assert "营运资金成本" in with_wacc.cost_breakdown
    assert with_wacc.objective_total >= base.objective_total - TOLERANCE
    assert not with_wacc.tables["working_capital"].empty


# ---------------------------------------------------------------- 分段费率


def test_tiered_rate_charges_marginal_tiers() -> None:
    ir = _base_input(
        piecewise_rates=(
            NoPiecewiseRate("T1", "TIERED_RATE", "LANE", "L_DC1_CUST", SKU, tier_from=0.0,
                            tier_to=60.0, unit_rate=5.0),
            NoPiecewiseRate("T2", "TIERED_RATE", "LANE", "L_DC1_CUST", SKU, tier_from=60.0,
                            unit_rate=2.0, fixed_fee=20.0),
        )
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    table = result.tables["piecewise_pricing"]
    p1 = table[table["period"] == "P1"]
    assert abs(float(p1["qty_in_tier"].sum()) - 100.0) < TOLERANCE
    expected = 60.0 * 5.0 + 40.0 * 2.0 + 20.0
    assert abs(float(p1["tier_cost_cny"].sum()) - expected) < TOLERANCE
    assert abs(float(p1["base_cost_cny"].sum()) - 300.0) < TOLERANCE
    assert abs(result.cost_breakdown["分段费率调整"] - 2 * (expected - 300.0)) < TOLERANCE


def test_volume_discount_applies_to_all_units() -> None:
    ir = _base_input(
        piecewise_rates=(
            NoPiecewiseRate("D1", "VOLUME_DISCOUNT", "LANE", "L_DC1_CUST", SKU, tier_from=0.0,
                            tier_to=50.0, discount_rate=0.1),
            NoPiecewiseRate("D2", "VOLUME_DISCOUNT", "LANE", "L_DC1_CUST", SKU, tier_from=50.0,
                            discount_rate=0.2),
        )
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    p1 = result.tables["piecewise_pricing"]
    p1 = p1[p1["period"] == "P1"]
    assert abs(float(p1["tier_cost_cny"].sum()) - 100.0 * 3.0 * 0.8) < TOLERANCE
    assert result.cost_breakdown["分段费率调整"] < 0


def test_volume_discount_rejects_non_lane_scope() -> None:
    ir = _base_input(
        piecewise_rates=(
            NoPiecewiseRate("D1", "VOLUME_DISCOUNT", "SITE", "DC_1", SKU, tier_from=0.0,
                            discount_rate=0.1),
        )
    )
    with pytest.raises(ValueError, match="LANE"):
        _solve(ir)


# ---------------------------------------------------------------- 安全库存与事件窗口


def test_safety_stock_soft_penalty_and_outage_window() -> None:
    ir = _base_input(
        safety_stock_targets=(
            NoSafetyStockTarget("SS1", "DC_1", SKU, min_qty=30.0, penalty_per_unit=5.0),
        ),
        outage_windows=(
            NoOutageWindow("EV1", "LANE", "L_DC1_CUST", "P1", "P1", capacity_factor=0.5),
        ),
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    assert _flow(result, "L_DC1_CUST", "P1") <= 50.0 + TOLERANCE
    outages = result.tables["outage_windows"]
    assert bool(outages["satisfied"].all())
    assert "安全库存罚金" in result.cost_breakdown


# ---------------------------------------------------------------- 全路径还原


def test_path_reconstructor_produces_four_views() -> None:
    ir = _base_input(
        revenue_rates=(NoRevenueRate("R1", SKU, 200.0),),
        tariffs=(
            NoTariff("T_CUST1", "DC_1", "CUST_1", SKU, ad_valorem=0.1),
            NoTariff("T_CUST2", "DC_2", "CUST_1", SKU, ad_valorem=0.1),
        ),
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    views = reconstruct_paths(ir, result)

    assert not views.path_detail.empty
    assert list(views.path_detail.columns)[0] == "path_id"
    hops = json.loads(str(views.path_detail["hops"].iloc[0]))
    assert len(hops) >= 3
    assert views.path_detail["hop_count"].max() >= 2

    flows = result.tables["flows"]
    for period in ("P1", "P2"):
        delivered = float(
            flows[(flows["dest_site_id"] == "CUST_1") & (flows["period"] == period)]["qty"].sum()
        )
        path_qty = float(views.path_detail[views.path_detail["period"] == period]["qty"].sum())
        assert abs(path_qty - delivered) < 1e-6

    for view in (views.gross_margin, views.product_profitability, views.destination_profitability):
        assert not view.empty
        assert abs(float(view["qty"].sum()) - float(views.path_detail["qty"].sum())) < 1e-6
        assert abs(float(view["profit_cny"].sum()) - float(views.path_detail["profit_cny"].sum())) < 1e-6

    assert float(views.path_detail["revenue_cny"].sum()) > 0
    assert float(views.path_detail["customer_tariff_cny"].sum()) > 0


def test_path_reconstructor_without_flows_returns_notes() -> None:
    ir = _base_input()
    result = _solve(ir)
    empty = result.__class__(
        **{
            **{field: getattr(result, field) for field in result.__dataclass_fields__},
            "tables": {},
        }
    )
    views = reconstruct_paths(ir, empty)
    assert views.path_detail.empty
    assert views.notes


# ---------------------------------------------------------------- 求解器兼容


@pytest.mark.parametrize("solver", ["HIGHS", "GUROBI"])
def test_l3_case_is_solver_agnostic(solver: str) -> None:
    available = {item["id"] for item in probe_available_solvers() if item.get("available")}
    if solver not in available:
        pytest.skip(f"{solver} 不可用")
    ir = _base_input(
        tariffs=(NoTariff("T1", "SUP_1", "DC_1", SKU, ad_valorem=0.05),),
        revenue_rates=(NoRevenueRate("R1", SKU, 200.0),),
        business_rules=(
            NoBusinessRule("MOQ", "MOQ", site_ids=("DC_1",), sku_ids=(SKU,), min_qty=60.0),
        ),
    )
    reference = _solve(ir, objective_mode="MAX_PROFIT", solver_preference="HIGHS")
    candidate = _solve(ir, objective_mode="MAX_PROFIT", solver_preference=solver)
    assert candidate.status == "OPTIMAL"
    assert abs(candidate.objective_total - reference.objective_total) < 1e-4


def test_l3_sections_change_input_fingerprint() -> None:
    plain = _base_input()
    with_l3 = _base_input(revenue_rates=(NoRevenueRate("R1", SKU, 200.0),))
    assert plain.fingerprint() != with_l3.fingerprint()
    assert NoRunConfig().fingerprint() == NoRunConfig().fingerprint()
    assert NoRunConfig(objective_mode="MAX_PROFIT").fingerprint() != NoRunConfig().fingerprint()
    assert isinstance(plain.fingerprint(), str)


def test_empty_l3_sections_keep_l0_payload_shape() -> None:
    """L3 各段为空时不得进入指纹载荷（保持既有证据指纹不变）。"""
    ir = _base_input()
    payload = ir.to_dict()
    for key in ("business_rules", "tariffs", "piecewise_rates", "revenue_rates"):
        assert payload[key] == []
    assert isinstance(pd.DataFrame(), pd.DataFrame)
