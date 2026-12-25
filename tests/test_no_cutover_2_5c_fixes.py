"""NO-First Phase 2 / 2.5c：拍板项 ①② 的引擎侧验收。

覆盖范围：

- ① 采购 MOQ：``NoBusinessRule.edge_ids`` 按供应边逐条约束采购变量（``BUY``），
  与旧链 ``SupplierMoqHook`` 的逐边口径一致；站点口径在「无出向车道但有采购变量」时
  改用采购变量（不再退化为对恒零供给变量的空约束）；口径不可判定与引用不存在对象时 fail-closed；
- ① 指纹：``edge_ids`` 为空时从指纹载荷剔除，既有规则行指纹逐字节不变；
- ② 停线窗口：``LINE`` 只汇总该产线已登记产量变量的 SKU，仅当该产线无任何已登记 SKU 时才报错。
"""

from __future__ import annotations

import pytest

from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    OUTAGE_TARGET_LINE,
    SINK_ROLE,
    SOURCE_ROLE,
    TRANSIT_ROLE,
    NoArc,
    NoBusinessRule,
    NoDemand,
    NoLine,
    NoManufacturingEdge,
    NoModelInput,
    NoNode,
    NoOutageWindow,
    NoPeriod,
    NoSkuSpec,
    NoSupplyEdge,
)
from engine.no.kernel import run_no_plan

TOLERANCE = 1e-6
SKU = "SKU_A"
SKU_B = "SKU_B"
RAW = "RM_A"


def _solve(ir: NoModelInput, **config_overrides):
    params = {
        "num_periods": 2,
        "period_days": 30,
        "solver_preference": "HIGHS",
        "time_limit_seconds": 60.0,
    }
    params.update(config_overrides)
    return run_no_plan(ir, NoRunConfig(**params))


# ---------------------------------------------------------------- 案例构造


def _periods() -> tuple[NoPeriod, ...]:
    return (
        NoPeriod(0, "P1", "2027-01-01", "2027-01-30"),
        NoPeriod(1, "P2", "2027-01-31", "2027-03-01"),
    )


def _purchase_ir(**overrides) -> NoModelInput:
    """供应商 →（采购边，不经车道）→ 工厂 → 客户 的最小采购网络。"""
    return NoModelInput(
        periods=_periods(),
        nodes=(
            NoNode("SUP_1", "SUPPLIER", SOURCE_ROLE),
            NoNode("PLT_1", "PLANT", TRANSIT_ROLE),
            NoNode("CUST_1", "CUSTOMER", SINK_ROLE),
        ),
        arcs=(NoArc("L_PLT_CUST", "PLT_1", "CUST_1", ((SKU, 1.0),), "单件成本"),),
        skus=(SKU,),
        demands=(
            NoDemand("CUST_1", SKU, 0, 100.0),
            NoDemand("CUST_1", SKU, 1, 100.0),
        ),
        inventories=(),
        sku_specs=(NoSkuSpec(SKU, 20.0, 100.0),),
        supply_edges=(
            NoSupplyEdge("SE_1", "SUP_1", "PLT_1", SKU, 10.0, max_period_capacity_qty=500.0),
        ),
        **overrides,
    )


def _two_edge_ir(**overrides) -> NoModelInput:
    """同一供应商同一原料的两条供应边（起订量不同），用于验证逐边口径。"""
    base = _purchase_ir()
    return NoModelInput(
        periods=base.periods,
        nodes=base.nodes,
        arcs=base.arcs,
        skus=base.skus,
        demands=base.demands,
        inventories=base.inventories,
        sku_specs=base.sku_specs,
        supply_edges=(
            NoSupplyEdge("SE_1", "SUP_1", "PLT_1", SKU, 10.0, max_period_capacity_qty=500.0),
            NoSupplyEdge("SE_2", "SUP_1", "PLT_1", SKU, 12.0, max_period_capacity_qty=500.0),
        ),
        **overrides,
    )


def _line_ir(**overrides) -> NoModelInput:
    """工厂 + 单产线（只生产 SKU_A），IR 内另有不被该产线生产的 SKU_B。"""
    return NoModelInput(
        periods=_periods(),
        nodes=(
            NoNode("PLT_1", "PLANT", TRANSIT_ROLE),
            NoNode("CUST_1", "CUSTOMER", SINK_ROLE),
        ),
        arcs=(
            NoArc(
                "L_PLT_CUST",
                "PLT_1",
                "CUST_1",
                ((SKU, 1.0), (SKU_B, 1.0)),
                "单件成本",
            ),
        ),
        skus=(SKU, SKU_B),
        demands=(
            NoDemand("CUST_1", SKU, 0, 50.0),
            NoDemand("CUST_1", SKU, 1, 50.0),
        ),
        inventories=(),
        sku_specs=(NoSkuSpec(SKU, 20.0, 100.0), NoSkuSpec(SKU_B, 20.0, 100.0)),
        lines=(
            NoLine(
                line_id="LINE_1",
                factory_id="PLT_1",
                base_shifts=1,
                max_shifts=1,
                hours_per_shift_month=100.0,
                effective_cap_ratio=1.0,
                extra_shift_fixed_cost_cny=0.0,
                max_overtime_hours=0.0,
                overtime_cost_cny_per_hour=0.0,
                subcontract_allowed=False,
                subcontract_max_units=0.0,
                subcontract_premium_cny_per_unit=0.0,
            ),
        ),
        manufacturing_edges=(
            NoManufacturingEdge("PLT_1", "LINE_1", SKU, 1.0, 1.0),
        ),
        **overrides,
    )


def _purchase_qty(result, edge_id: str, period: str) -> float:
    table = result.tables["purchase"]
    rows = table[(table["edge_id"] == edge_id) & (table["period"] == period)]
    return float(rows["qty"].sum())


def _assert_moq_holds(qty: float, min_qty: float) -> None:
    assert qty <= TOLERANCE or qty >= min_qty - TOLERANCE, (
        f"采购量 {qty} 既不为 0 也不满足起订量 {min_qty}"
    )


# ---------------------------------------------------------------- ① 采购 MOQ（按供应边）


def test_edge_moq_binds_purchase_variables() -> None:
    """按边起订量生效：每期采购量只能是 0 或不低于起订量，且需求仍被满足。"""
    ir = _purchase_ir(
        business_rules=(
            NoBusinessRule(
                "MOQ_SE1",
                "MOQ",
                site_ids=("SUP_1",),
                sku_ids=(SKU,),
                min_qty=150.0,
                edge_ids=("SE_1",),
            ),
        )
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    for period in ("P1", "P2"):
        _assert_moq_holds(_purchase_qty(result, "SE_1", period), 150.0)
    total = _purchase_qty(result, "SE_1", "P1") + _purchase_qty(result, "SE_1", "P2")
    assert total >= 200.0 - TOLERANCE
    demand = result.tables["demand"]
    assert float(demand["unmet_qty"].sum()) <= TOLERANCE

    scopes = set(result.tables["custom_constraints"]["scope"])
    assert scopes == {f"SE_1|{SKU}"}


def test_edge_moq_is_per_edge_not_site_aggregate() -> None:
    """同一供应商同一原料的两条边各自满足自己的起订量（站点聚合会允许每边都低于起订量）。"""
    ir = _two_edge_ir(
        business_rules=(
            NoBusinessRule(
                "MOQ_SE1",
                "MOQ",
                site_ids=("SUP_1",),
                sku_ids=(SKU,),
                min_qty=150.0,
                edge_ids=("SE_1",),
            ),
            NoBusinessRule(
                "MOQ_SE2",
                "MOQ",
                site_ids=("SUP_1",),
                sku_ids=(SKU,),
                min_qty=60.0,
                edge_ids=("SE_2",),
            ),
        )
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    for period in ("P1", "P2"):
        _assert_moq_holds(_purchase_qty(result, "SE_1", period), 150.0)
        _assert_moq_holds(_purchase_qty(result, "SE_2", period), 60.0)


def test_site_moq_falls_back_to_purchase_variables() -> None:
    """站点口径：供应商没有出向车道时改用采购变量，不再退化为对恒零供给变量的空约束。"""
    ir = _purchase_ir(
        business_rules=(
            NoBusinessRule("MOQ_SUP", "MOQ", site_ids=("SUP_1",), sku_ids=(SKU,), min_qty=150.0),
        )
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    for period in ("P1", "P2"):
        _assert_moq_holds(_purchase_qty(result, "SE_1", period), 150.0)
    # 供给变量保持为 0：证明 MOQ 约束的是采购变量而不是结构性为零的源点供给量
    supply = result.tables["supply"]
    assert float(supply["qty"].abs().max()) <= TOLERANCE
    scopes = set(result.tables["custom_constraints"]["scope"])
    assert scopes == {f"SUP_1|{SKU}"}


def test_edge_moq_rejects_unknown_edge() -> None:
    ir = _purchase_ir(
        business_rules=(
            NoBusinessRule(
                "MOQ_BAD",
                "MOQ",
                site_ids=("SUP_1",),
                sku_ids=(SKU,),
                min_qty=60.0,
                edge_ids=("SE_404",),
            ),
        )
    )
    with pytest.raises(ValueError, match="未登记的供应边"):
        _solve(ir)


def test_edge_moq_rejects_edge_of_other_supplier() -> None:
    ir = _purchase_ir(
        business_rules=(
            NoBusinessRule(
                "MOQ_BAD",
                "MOQ",
                site_ids=("SUP_9",),
                sku_ids=(SKU,),
                min_qty=60.0,
                edge_ids=("SE_1",),
            ),
        )
    )
    with pytest.raises(ValueError, match="不在规则站点"):
        _solve(ir)


def test_edge_moq_rejects_raw_sku_mismatch() -> None:
    ir = _purchase_ir(
        business_rules=(
            NoBusinessRule(
                "MOQ_BAD",
                "MOQ",
                site_ids=("SUP_1",),
                sku_ids=(RAW,),
                min_qty=60.0,
                edge_ids=("SE_1",),
            ),
        )
    )
    with pytest.raises(ValueError, match="不在规则 SKU"):
        _solve(ir)


def test_edge_ids_only_valid_for_moq() -> None:
    ir = _purchase_ir(
        business_rules=(
            NoBusinessRule(
                "SRC_BAD",
                "SINGLE_SOURCE",
                customer_ids=("CUST_1",),
                sku_ids=(SKU,),
                edge_ids=("SE_1",),
            ),
        )
    )
    with pytest.raises(ValueError, match="只对 MOQ 规则有效"):
        _solve(ir)


def test_site_moq_without_lanes_source_or_purchase_still_fails() -> None:
    """既无出向车道、也不是供给源、也没有采购变量的站点仍然 fail-closed。"""
    ir = _purchase_ir(
        business_rules=(
            NoBusinessRule("MOQ_CUST", "MOQ", site_ids=("CUST_1",), sku_ids=(SKU,), min_qty=60.0),
        )
    )
    with pytest.raises(ValueError, match="无法约束起订量"):
        _solve(ir)


def test_site_moq_with_lanes_and_purchase_is_ambiguous() -> None:
    """同一站点同一 SKU 同时有出向车道与采购变量时口径不可判定，显式失败。"""
    base = _purchase_ir()
    ir = NoModelInput(
        periods=base.periods,
        nodes=base.nodes,
        arcs=(
            NoArc("L_SUP_PLT", "SUP_1", "PLT_1", ((SKU, 1.0),), "单件成本"),
            *base.arcs,
        ),
        skus=base.skus,
        demands=base.demands,
        inventories=base.inventories,
        sku_specs=base.sku_specs,
        supply_edges=base.supply_edges,
        business_rules=(
            NoBusinessRule("MOQ_SUP", "MOQ", site_ids=("SUP_1",), sku_ids=(SKU,), min_qty=60.0),
        ),
    )
    with pytest.raises(ValueError, match="edge_ids"):
        _solve(ir)


def test_edge_ids_absent_keeps_rule_fingerprint() -> None:
    """``edge_ids`` 为空时从指纹载荷剔除；给出边作用域时指纹随之变化。"""
    plain = _purchase_ir(
        business_rules=(
            NoBusinessRule("MOQ", "MOQ", site_ids=("SUP_1",), sku_ids=(SKU,), min_qty=60.0),
        )
    )
    explicit_empty = _purchase_ir(
        business_rules=(
            NoBusinessRule(
                "MOQ",
                "MOQ",
                site_ids=("SUP_1",),
                sku_ids=(SKU,),
                min_qty=60.0,
                edge_ids=(),
            ),
        )
    )
    with_edge = _purchase_ir(
        business_rules=(
            NoBusinessRule(
                "MOQ",
                "MOQ",
                site_ids=("SUP_1",),
                sku_ids=(SKU,),
                min_qty=60.0,
                edge_ids=("SE_1",),
            ),
        )
    )
    assert plain.fingerprint() == explicit_empty.fingerprint()
    assert with_edge.fingerprint() != plain.fingerprint()


# ---------------------------------------------------------------- ② 停线窗口多 SKU


def test_line_outage_only_counts_registered_skus() -> None:
    """产线只生产 SKU_A 时，停线窗口不再因 IR 内存在 SKU_B 而报错，且能力折减生效。"""
    ir = _line_ir(
        outage_windows=(
            NoOutageWindow("EV_LINE", OUTAGE_TARGET_LINE, "LINE_1", "P1", "P1", capacity_factor=0.5),
        )
    )
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    production = result.tables["production"]
    assert set(production["sku_id"]) == {SKU}
    p1 = float(production[production["period"] == "P1"]["qty"].sum())
    assert p1 <= 50.0 + TOLERANCE
    outages = result.tables["outage_windows"]
    assert bool(outages["satisfied"].all())
    demand = result.tables["demand"]
    assert float(demand["unmet_qty"].sum()) <= TOLERANCE


def test_line_outage_without_any_registered_sku_still_fails() -> None:
    """产线没有任何已登记产量变量时仍然显式失败。"""
    base = _line_ir()
    ir = NoModelInput(
        periods=base.periods,
        nodes=base.nodes,
        arcs=base.arcs,
        skus=base.skus,
        demands=base.demands,
        inventories=base.inventories,
        sku_specs=base.sku_specs,
        lines=base.lines,
        manufacturing_edges=(),
        outage_windows=(
            NoOutageWindow("EV_LINE", OUTAGE_TARGET_LINE, "LINE_1", "P1", "P1", capacity_factor=0.5),
        ),
    )
    with pytest.raises(ValueError, match="没有任何已登记的产量变量"):
        _solve(ir)
