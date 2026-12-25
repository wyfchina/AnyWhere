"""2.5c-S5：供应商起点直供弧的采购计价（``NoArc.supply_unit_costs``，2026-12-26 拍板①）。

覆盖：

* 多供应商比价：两家供应商对同一 DC 直供成品时，采购单价**进目标函数**，优化器选低价货源；
* 报价缺失回退：``supplier_catalog`` 无对应 (供应商, SKU) 报价时按 SKU 货值计提并显式披露；
* 指纹守护：``supply_unit_costs`` 为空时输入指纹逐字节不变。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from engine.no.ir import (
    NoArc,
    NoDemand,
    NoInventory,
    NoManufacturingEdge,
    NoModelInput,
    NoNode,
    NoPeriod,
    NoSkuSpec,
)
from engine.project_templates import create_project_from_template
from engine.scenario_loader import load_case_scenario
from engine.sop import SopRunConfig, build_sop_data_package
from engine.sop.no_adapter import solve_sop_plan_via_no

#: 第二货源的报价（低价）与原货源的报价（高价）；SKU 货值为 SKU_FG_1 180 / SKU_FG_2 240。
_CHEAP_PRICES = {"SKU_FG_1": 150.0, "SKU_FG_2": 190.0}
_EXPENSIVE_PRICES = {"SKU_FG_1": 200.0, "SKU_FG_2": 260.0}
_UNIT_VALUES = {"SKU_FG_1": 180.0, "SKU_FG_2": 240.0}


def _distribution_bundle(tmp_path: Path):
    """纯分销模板（零工厂 / 零 BOM / 无 supply_edges，供应商直供 DC 成品）。"""
    case_dir = create_project_from_template(
        tmp_path / "cases", "s5_dist", template_id="distribution_only", horizon_weeks=12
    )
    return load_case_scenario(case_dir, "baseline")


def _add_second_supplier(bundle, supplier_id: str = "SUP_SRC_02") -> None:
    """复制原货源的站点 / 车道 / 分销边，得到第二家可直供两个 DC 的供应商。"""
    site_row = bundle.sites[bundle.sites["site_id"] == "SUP_SRC_01"].iloc[0].to_dict()
    site_row["site_id"] = supplier_id
    site_row["site_name"] = "第二外部成品货源仓"
    bundle.sites = pd.concat([bundle.sites, pd.DataFrame([site_row])], ignore_index=True)

    lanes = bundle.transport_lanes
    new_lanes = []
    for _, lane in lanes[lanes["origin_site_id"] == "SUP_SRC_01"].iterrows():
        rec = lane.to_dict()
        rec["lane_id"] = str(rec["lane_id"]).replace("LANE_SUP_", "LANE_SUP2_")
        rec["origin_site_id"] = supplier_id
        new_lanes.append(rec)
    bundle.transport_lanes = pd.concat([lanes, pd.DataFrame(new_lanes)], ignore_index=True)

    edges = bundle.distribution_edges
    new_edges = []
    for _, edge in edges[edges["origin_site_id"] == "SUP_SRC_01"].iterrows():
        rec = edge.to_dict()
        rec["edge_id"] = str(rec["edge_id"]).replace("DE_SUP_", "DE_SUP2_")
        rec["origin_site_id"] = supplier_id
        rec["lane_id"] = str(rec["lane_id"]).replace("LANE_SUP_", "LANE_SUP2_")
        new_edges.append(rec)
    bundle.distribution_edges = pd.concat([edges, pd.DataFrame(new_edges)], ignore_index=True)


def _catalog(prices_by_supplier: dict[str, dict[str, float]]) -> pd.DataFrame:
    rows = [
        {
            "supplier_id": supplier_id,
            "raw_sku_id": sku_id,
            "supply_role": "PRIMARY",
            "lead_time_hours": 24.0,
            "unit_cost_cny": unit_cost,
            "reliability_pct": 100.0,
        }
        for supplier_id, prices in prices_by_supplier.items()
        for sku_id, unit_cost in prices.items()
    ]
    return pd.DataFrame(rows)


def _solve(bundle):
    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")
    return solve_sop_plan_via_no(
        bundle,
        config=SopRunConfig(horizon_months=18, strategy="mip_optimal"),
        sop_package=pkg,
    )


def _expected_procurement(shipment_df: pd.DataFrame, origin: str, prices: dict[str, float]) -> float:
    rows = shipment_df[shipment_df["origin_site_id"] == origin]
    return float(sum(float(row.planned_qty) * prices[str(row.sku_id)] for row in rows.itertuples()))


def test_cheaper_supplier_wins_and_procurement_is_priced(tmp_path: Path) -> None:
    """两家供应商同价运、异价采购时，全部货量走低价货源，采购成本按低价计。"""
    bundle = _distribution_bundle(tmp_path)
    _add_second_supplier(bundle)
    bundle.supplier_catalog = _catalog(
        {"SUP_SRC_01": _EXPENSIVE_PRICES, "SUP_SRC_02": _CHEAP_PRICES}
    )

    result = _solve(bundle)

    assert result.solver_status == "OPTIMAL"
    shipment = result.plan_shipment_df
    expensive_qty = float(
        shipment[shipment["origin_site_id"] == "SUP_SRC_01"]["planned_qty"].abs().sum()
    )
    assert expensive_qty == pytest.approx(0.0, abs=1e-6)

    expected = _expected_procurement(shipment, "SUP_SRC_02", _CHEAP_PRICES)
    assert expected > 0
    assert result.cost_breakdown_cny["procurement_cost_cny"] == pytest.approx(expected, rel=1e-4)
    # 报价齐全时不得出现「按货值回退」披露
    assert not any("纯分销供应商报价缺失" in warning for warning in result.warnings)


def test_missing_quote_falls_back_to_unit_value_with_warning(tmp_path: Path) -> None:
    """``supplier_catalog`` 为空时按 SKU 货值计提采购成本，并在 warnings 中显式披露。"""
    bundle = _distribution_bundle(tmp_path)
    assert bundle.supplier_catalog.empty

    result = _solve(bundle)

    assert result.solver_status == "OPTIMAL"
    assert any(
        "纯分销供应商报价缺失，已按物料货值计提采购成本" in warning
        for warning in result.warnings
    )
    expected = _expected_procurement(result.plan_shipment_df, "SUP_SRC_01", _UNIT_VALUES)
    assert expected > 0
    assert result.cost_breakdown_cny["procurement_cost_cny"] == pytest.approx(expected, rel=1e-4)


def test_empty_supply_unit_costs_keeps_fingerprint() -> None:
    """``supply_unit_costs`` 为空时从指纹载荷剔除；登记后指纹随之变化。"""
    model_input = NoModelInput(
        periods=(
            NoPeriod(0, "P1", "2027-01-01", "2027-01-30"),
            NoPeriod(1, "P2", "2027-01-31", "2027-03-01"),
        ),
        nodes=(
            NoNode("SUP_01", "SUPPLIER", "source"),
            NoNode("PLT_SZ", "PLANT", "transit"),
            NoNode("CUST_SH", "CUSTOMER", "sink"),
        ),
        arcs=(NoArc("L1", "SUP_01", "PLT_SZ", (("RM_01", 1.5),), "PER_KG_WITH_MIN"),),
        skus=("RM_01", "SKU_A1"),
        demands=(NoDemand("CUST_SH", "SKU_A1", 0, 100.0, None, ("T1",)),),
        inventories=(NoInventory("PLT_SZ", "RM_01", 10.0, 0.25, None),),
        assumptions=("A1",),
        warnings=(),
        sku_specs=(NoSkuSpec("SKU_A1", 20.0, 100.0),),
        manufacturing_edges=(NoManufacturingEdge("PLT_SZ", "LINE_SZ_1", "SKU_A1", 50.0, 2.0),),
    )

    empty = replace(
        model_input,
        arcs=(replace(model_input.arcs[0], supply_unit_costs=()),),
    )
    assert empty.fingerprint() == model_input.fingerprint()
    assert model_input.arcs[0].supply_unit_cost("RM_01") == 0.0

    priced = replace(
        model_input,
        arcs=(replace(model_input.arcs[0], supply_unit_costs=(("RM_01", 9.5),)),),
    )
    assert priced.fingerprint() != model_input.fingerprint()
    assert priced.arcs[0].supply_unit_cost("RM_01") == pytest.approx(9.5)
