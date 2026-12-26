"""Phase 3 / 3.0-1：纯分销「供应商起点直供采购」接入全路径还原器的归因验收。

覆盖：

- 真实求解的纯分销网络（供应商 → 仓 → 客户）：``direct_supply_procurement`` 按
  ``(origin, dest, sku_id, period)`` 归因到首跳 ``leg I``，4 视图的量 / 采购 / 服务成本 / 利润闭合，
  且与求解器目标里的「采购成本」科目逐位一致；
- 与 ``purchase`` 表同键时**不重复计费**（``notes`` 留痕）；
- 结果包没有 ``direct_supply_procurement`` 表时行为与既有口径一致（采购按 0 归因，无新增留痕）。
"""

from __future__ import annotations

import json

import pandas as pd
import pytest

from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    SINK_ROLE,
    SOURCE_ROLE,
    TRANSIT_ROLE,
    NoArc,
    NoDemand,
    NoInventory,
    NoModelInput,
    NoNode,
    NoPeriod,
    NoRevenueRate,
    NoSkuSpec,
)
from engine.no.kernel import run_no_plan
from engine.no.postprocess.path_reconstructor import reconstruct_paths

TOLERANCE = 1e-6
SKU = "SKU_FG"
SUPPLY_UNIT_COST = 150.0
INBOUND_UNIT_COST = 2.0
OUTBOUND_UNIT_COST = 3.0
SELLING_PRICE = 200.0
DEMAND_QTY = 100.0


def _pure_distribution_ir(*, with_supply_cost: bool = True) -> NoModelInput:
    """单期纯分销网络：SUP_1 → DC_1 → CUST_1，无制造边、无供应边（采购只来自供应商起点直供）。"""
    supply_costs = ((SKU, SUPPLY_UNIT_COST),) if with_supply_cost else ()
    return NoModelInput(
        periods=(NoPeriod(0, "P1", "2027-01-01", "2027-01-30"),),
        nodes=(
            NoNode("SUP_1", "SUPPLIER", SOURCE_ROLE),
            NoNode("DC_1", "DC", TRANSIT_ROLE),
            NoNode("CUST_1", "CUSTOMER", SINK_ROLE),
        ),
        arcs=(
            NoArc(
                "L_SUP_DC1",
                "SUP_1",
                "DC_1",
                ((SKU, INBOUND_UNIT_COST),),
                "单件成本",
                supply_unit_costs=supply_costs,
            ),
            NoArc("L_DC1_CUST", "DC_1", "CUST_1", ((SKU, OUTBOUND_UNIT_COST),), "单件成本"),
        ),
        skus=(SKU,),
        demands=(NoDemand("CUST_1", SKU, 0, DEMAND_QTY),),
        inventories=(NoInventory("DC_1", SKU, 0.0, 0.5),),
        sku_specs=(NoSkuSpec(SKU, 20.0, 100.0),),
        revenue_rates=(NoRevenueRate("R1", SKU, SELLING_PRICE),),
    )


def _solve(ir: NoModelInput):
    config = NoRunConfig(
        num_periods=1,
        period_days=30,
        solver_preference="HIGHS",
        time_limit_seconds=60.0,
    )
    return run_no_plan(ir, config)


def _with_tables(base, tables: dict[str, pd.DataFrame]):
    """复用真实求解的结果对象，只替换明细表（确定性归因单测用）。"""
    fields = {name: getattr(base, name) for name in base.__dataclass_fields__}
    fields["tables"] = tables
    return base.__class__(**fields)


def test_direct_supply_procurement_lands_on_first_leg_and_closes_four_views() -> None:
    ir = _pure_distribution_ir()
    result = _solve(ir)
    assert result.status == "OPTIMAL"

    direct = result.tables["direct_supply_procurement"]
    assert not direct.empty
    expected_purchase = DEMAND_QTY * SUPPLY_UNIT_COST
    assert abs(float(direct["cost_cny"].sum()) - expected_purchase) < TOLERANCE
    assert abs(result.cost_breakdown["采购成本"] - expected_purchase) < TOLERANCE

    views = reconstruct_paths(ir, result)
    detail = views.path_detail
    assert len(detail) == 1
    row = detail.iloc[0]
    assert json.loads(str(row["hops"])) == ["SUP_1", "DC_1", "CUST_1"]
    assert abs(float(row["qty"]) - DEMAND_QTY) < TOLERANCE

    # 直供采购成本只落首跳 leg I（供应商 → 仓），第二跳为 0
    legs = json.loads(str(row["legs"]))
    assert len(legs) == 2
    assert legs[0]["origin"] == "SUP_1" and legs[0]["dest"] == "DC_1"
    assert abs(float(legs[0]["purchase_cost_cny"]) - expected_purchase) < TOLERANCE
    assert abs(float(legs[1]["purchase_cost_cny"])) < TOLERANCE

    expected_transport = DEMAND_QTY * (INBOUND_UNIT_COST + OUTBOUND_UNIT_COST)
    expected_cost_to_serve = expected_purchase + expected_transport
    expected_revenue = DEMAND_QTY * SELLING_PRICE
    assert abs(float(row["purchase_cost_cny"]) - expected_purchase) < TOLERANCE
    assert abs(float(row["transport_cost_cny"]) - expected_transport) < TOLERANCE
    assert abs(float(row["cost_to_serve_cny"]) - expected_cost_to_serve) < TOLERANCE
    assert abs(float(row["revenue_cny"]) - expected_revenue) < TOLERANCE
    assert abs(float(row["profit_cny"]) - (expected_revenue - expected_cost_to_serve)) < TOLERANCE

    # 4 视图闭合：量 / 收入 / 服务成本 / 利润逐位一致
    for view in (views.gross_margin, views.product_profitability, views.destination_profitability):
        assert not view.empty
        for column in ("qty", "revenue_cny", "cost_to_serve_cny", "profit_cny"):
            assert abs(float(view[column].sum()) - float(detail[column].sum())) < TOLERANCE

    # 与求解器目标科目闭合
    assert abs(float(detail["purchase_cost_cny"].sum()) - result.cost_breakdown["采购成本"]) < TOLERANCE
    assert not any("重复计费" in note for note in views.notes)


def test_direct_supply_is_not_double_counted_with_purchase_table() -> None:
    ir = _pure_distribution_ir()
    base = _solve(ir)
    assert base.status == "OPTIMAL"

    tables = dict(base.tables)
    tables["purchase"] = pd.DataFrame(
        [
            {
                "supplier_id": "SUP_1",
                "factory_id": "DC_1",
                "raw_sku_id": SKU,
                "period": "P1",
                "cost_cny": 1000.0,
            }
        ]
    )
    tables["direct_supply_procurement"] = pd.DataFrame(
        [
            {
                "lane_id": "L_SUP_DC1",
                "supplier_id": "SUP_1",
                "dest_site_id": "DC_1",
                "sku_id": SKU,
                "period": "P1",
                "qty": DEMAND_QTY,
                "unit_cost_cny": SUPPLY_UNIT_COST,
                "cost_cny": DEMAND_QTY * SUPPLY_UNIT_COST,
            }
        ]
    )
    views = reconstruct_paths(ir, _with_tables(base, tables))

    detail = views.path_detail
    assert len(detail) == 1
    # 同键已由 purchase 表逐原料归因 → 只计 purchase 的 1000，不叠加直供 15000
    assert abs(float(detail["purchase_cost_cny"].sum()) - 1000.0) < TOLERANCE
    assert any("重复计费" in note for note in views.notes)


def test_missing_direct_supply_table_keeps_existing_attribution() -> None:
    ir = _pure_distribution_ir(with_supply_cost=False)
    result = _solve(ir)
    assert result.status == "OPTIMAL"
    assert "direct_supply_procurement" not in result.tables

    views = reconstruct_paths(ir, result)
    detail = views.path_detail
    assert len(detail) == 1
    assert abs(float(detail["purchase_cost_cny"].sum())) < TOLERANCE
    assert not any("重复计费" in note for note in views.notes)
    assert any("结果包没有 purchase 明细" in note for note in views.notes)


def test_direct_supply_row_with_unknown_lane_is_ignored() -> None:
    ir = _pure_distribution_ir()
    base = _solve(ir)
    tables = dict(base.tables)
    tables["direct_supply_procurement"] = pd.DataFrame(
        [
            {
                "lane_id": "L_NOT_IN_IR",
                "sku_id": SKU,
                "period": "P1",
                "cost_cny": 999.0,
            }
        ]
    )
    views = reconstruct_paths(ir, _with_tables(base, tables))
    assert abs(float(views.path_detail["purchase_cost_cny"].sum())) < TOLERANCE


@pytest.mark.parametrize("period", ["P1"])
def test_direct_supply_attribution_is_period_scoped(period: str) -> None:
    """直供采购按期间归因：非当期金额不得串到当期路径。"""
    ir = _pure_distribution_ir()
    base = _solve(ir)
    tables = dict(base.tables)
    tables["direct_supply_procurement"] = pd.DataFrame(
        [
            {"lane_id": "L_SUP_DC1", "sku_id": SKU, "period": period, "cost_cny": 15000.0},
            {"lane_id": "L_SUP_DC1", "sku_id": SKU, "period": "P9", "cost_cny": 7777.0},
        ]
    )
    views = reconstruct_paths(ir, _with_tables(base, tables))
    assert abs(float(views.path_detail["purchase_cost_cny"].sum()) - 15000.0) < TOLERANCE
