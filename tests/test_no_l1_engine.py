"""NO-First Phase 2 / 2.2：NO-L1（制造与产能弹性）的独立验收。

覆盖范围：

- 制造资质边 Deny by Default、BOM 耗用与多级自产、显式采购注入工厂原料守恒；
- 班次阶梯（含 DEFAULT 与期间专属行回退）、5 天工作制推导、增开班次、加班与委外；
- 自有库容峰值、出入库吞吐、溢流外租仓，以及 CROSS_DOCK 期末零库存；
- 长协与现货运力池、满载折算，以及被覆盖车道单件成本置 0（POOL_BASED）；
- 锁定期工单、冻结区、防抖动惩罚与产能调整阻尼；
- KPI 门禁（未收敛 / 松弛触发 / 无供给原料）与持货 ÷365 与旧链 ÷12 的显式口径核对；
- ``kernel.py`` 行数 < 400、L0 纯 LP 行为不变、编译器 fail-closed。
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import engine.no.kernel as kernel_module
from engine.no.compiler import compile_no_model_input
from engine.no.compiler_l1 import attach_no_l1
from engine.no.contracts import NoRunConfig
from engine.no.kernel import default_l0_modules, default_l1_modules, run_no_plan

TOLERANCE = 1e-6
START = date(2027, 1, 1)
HOLDING_RATE = 0.2
UNIT_VALUE_FG = 100.0


# ---------------------------------------------------------------- 案例构造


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


def _order(trace_id: str, customer: str, sku: str, qty: float, due: str) -> dict[str, Any]:
    return {
        "trace_id": trace_id,
        "customer_id": customer,
        "sku_id": sku,
        "order_qty": qty,
        "order_created_at": "2027-01-01",
        "customer_due_at": due,
    }


def _policy(site: str, sku: str, initial: float = 0.0) -> dict[str, Any]:
    return {
        "facility_id": site,
        "sku_id": sku,
        "initial_on_hand": initial,
        "safety_stock_s": 0.0,
        "target_max_S": 0.0,
        "annual_holding_rate": HOLDING_RATE,
        "stockout_penalty_cny_per_unit": 0.0,
    }


def _shift_tier(**overrides: Any) -> dict[str, Any]:
    row = {
        "line_id": "LINE_1",
        "period_id": "DEFAULT",
        "base_shifts": 1,
        "max_shifts": 3,
        "hours_per_shift_month": 160.0,
        "calibrated_effective_cap_ratio": 1.0,
        "extra_shift_fixed_cost_cny_per_month": 1000.0,
        "max_overtime_hours_per_month": 40.0,
        "overtime_cost_cny_per_hour": 50.0,
        "subcontract_allowed": True,
        "subcontract_max_units_per_month": 0.0,
        "subcontract_premium_cny_per_unit": 0.0,
    }
    row.update(overrides)
    return row


def _warehouse(site: str, **overrides: Any) -> dict[str, Any]:
    row = {
        "site_id": site,
        "effective_from_period": "M01",
        "max_storage_pallets": 1000.0,
        "intra_month_peak_factor": 1.15,
        "max_monthly_inbound_pallets": 1000.0,
        "max_monthly_outbound_pallets": 1000.0,
        "inbound_handling_cost_cny_per_pallet": 12.0,
        "outbound_handling_cost_cny_per_pallet": 15.0,
        "overflow_rental_max_pallets": 100.0,
        "overflow_rental_cost_cny_per_pallet_month": 45.0,
    }
    row.update(overrides)
    return row


def _pool(pool_id: str, scope: str, origin: str, dest: str) -> dict[str, Any]:
    return {
        "pool_id": pool_id,
        "scope": scope,
        "origin_site_id": origin,
        "dest_site_or_region": dest,
        "contract_capacity_pallets_per_month": 100.0,
        "contract_cost_cny_per_pallet": 180.0 if scope == "INTERPLANT_TRUNK" else 120.0,
        "spot_overflow_max_pallets_per_month": 100.0,
        "spot_overflow_cost_cny_per_pallet": 260.0 if scope == "INTERPLANT_TRUNK" else 180.0,
        "avg_pallet_utilization": 0.85,
    }


def _l1_bundle(
    *,
    demand: list[dict[str, Any]] | None = None,
    tiers: list[dict[str, Any]] | None = None,
    warehouses: list[dict[str, Any]] | None = None,
    policies: list[dict[str, Any]] | None = None,
    mid_site: tuple[str, str] = ("DC_1", "DC"),
    extra_products: list[dict[str, Any]] | None = None,
    extra_bom: list[dict[str, Any]] | None = None,
    extra_edges: list[dict[str, Any]] | None = None,
    firm_orders: list[dict[str, Any]] | None = None,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    mid_id, mid_type = mid_site
    products = [
        {
            "sku_id": "RM_1",
            "sku_name": "原料",
            "base_unit": "pcs",
            "unit_weight_kg": 5.0,
            "unit_volume_m3": 0.05,
            "units_per_pallet": 50.0,
            "unit_value": 10.0,
        },
        {
            "sku_id": "FG_1",
            "sku_name": "成品",
            "base_unit": "pcs",
            "unit_weight_kg": 10.0,
            "unit_volume_m3": 0.1,
            "units_per_pallet": 20.0,
            "unit_value": UNIT_VALUE_FG,
        },
    ]
    products.extend(extra_products or [])
    bom = [{"finished_sku_id": "FG_1", "component_sku_id": "RM_1", "component_qty": 2.0}]
    bom.extend(extra_bom or [])
    edges = [
        {
            "factory_id": "FAC_1",
            "line_id": "LINE_1",
            "sku_id": "FG_1",
            "rate_units_per_hour": 10.0,
            "processing_cost_cny_per_unit": 5.0,
            "yield_rate": 1.0,
            "role": "PRIMARY",
            "priority_rank": 1,
        }
    ]
    edges.extend(extra_edges or [])
    bundle: dict[str, Any] = {
        "sites": pd.DataFrame(
            [
                {"site_id": "SUP_1", "site_name": "供应商", "site_type": "SUPPLIER"},
                {"site_id": "FAC_1", "site_name": "工厂", "site_type": "FACTORY"},
                {"site_id": mid_id, "site_name": "中转", "site_type": mid_type},
                {"site_id": "CUST_1", "site_name": "客户", "site_type": "CUSTOMER"},
            ]
        ),
        "products": pd.DataFrame(products),
        "transport_lanes": pd.DataFrame(
            [
                _lane("L_FAC_MID", "FAC_1", mid_id, rate_per_kg_cny=0.2),
                _lane("L_MID_CUST", mid_id, "CUST_1", rate_type="FIXED_PER_TRIP", fixed_trip_cost_cny=500.0),
            ]
        ),
        "demand_orders": pd.DataFrame(
            demand
            or [
                _order("D1", "CUST_1", "FG_1", 100.0, "2027-01-15"),
                _order("D2", "CUST_1", "FG_1", 80.0, "2027-02-10"),
            ]
        ),
        "inventory_policies": pd.DataFrame(
            policies
            if policies is not None
            else [
                _policy("FAC_1", "FG_1"),
                _policy("FAC_1", "RM_1"),
                _policy(mid_id, "FG_1"),
            ]
        ),
        "bom": pd.DataFrame(bom),
        "manufacturing_edges": pd.DataFrame(edges),
        "supply_edges": pd.DataFrame(
            [
                {
                    "supplier_id": "SUP_1",
                    "factory_id": "FAC_1",
                    "raw_sku_id": "RM_1",
                    "unit_cost_cny": 3.0,
                    "role": "PRIMARY",
                    "priority_rank": 1,
                }
            ]
        ),
        "production_lines": pd.DataFrame([{"line_id": "LINE_1", "factory_id": "FAC_1"}]),
        "production_shift_tiers": pd.DataFrame(tiers or [_shift_tier()]),
        "warehouse_capacities": pd.DataFrame(
            warehouses if warehouses is not None else [_warehouse("FAC_1"), _warehouse(mid_id)]
        ),
        "transport_capacity_pools": pd.DataFrame(
            [
                _pool("POOL_TRUNK", "INTERPLANT_TRUNK", "FAC_1", mid_id),
                _pool("POOL_LM", "LASTMILE_REGION", mid_id, "*"),
            ]
        ),
    }
    if firm_orders is not None:
        bundle["firm_work_orders"] = firm_orders
    if baseline is not None:
        bundle["previous_plan_baseline"] = baseline
    return bundle


def _run(bundle: dict[str, Any], config: NoRunConfig | None = None):
    config = config or NoRunConfig(period_days=30, num_periods=2, start_date=START)
    l0 = compile_no_model_input(bundle, config)
    model_input = attach_no_l1(l0, bundle)
    return model_input, run_no_plan(model_input, config)


def _production(result, period: str, sku: str = "FG_1", line: str = "LINE_1") -> float:
    frame = result.tables["production"]
    row = frame[(frame["line_id"] == line) & (frame["sku_id"] == sku) & (frame["period"] == period)]
    return float(row["qty"].iloc[0])


def _purchase(result, period: str) -> float:
    frame = result.tables["purchase"]
    return float(frame[frame["period"] == period]["qty"].sum())


def _flow(result, lane_id: str, period: str, sku: str = "FG_1") -> float:
    frame = result.tables["flows"]
    row = frame[(frame["lane_id"] == lane_id) & (frame["period"] == period) & (frame["sku_id"] == sku)]
    return float(row["qty"].iloc[0])


def _inventory(result, site: str, period: str, sku: str = "FG_1") -> float:
    frame = result.tables["inventory"]
    row = frame[(frame["site_id"] == site) & (frame["period"] == period) & (frame["sku_id"] == sku)]
    return float(row["ending_qty"].iloc[0])


def _holding_unit_cost(result, site: str, sku: str = "FG_1") -> float:
    frame = result.tables["inventory"]
    row = frame[(frame["site_id"] == site) & (frame["sku_id"] == sku)]
    return float(row["holding_cost_cny_per_unit"].iloc[0])


# ---------------------------------------------------------------- 制造与采购


def test_l1_base_case_matches_hand_computed_objective() -> None:
    """基准案例：目标值与成本分解逐项手算一致（误差 < 1e-4）。"""
    model_input, result = _run(_l1_bundle())

    assert result.status == "OPTIMAL"
    assert result.objective_check_delta < TOLERANCE
    assert result.kpi_publishable is True
    assert result.kpi_gate_reason == ""
    assert result.modules == (
        "flow_balance",
        "demand_fulfillment",
        "inventory_carry",
        "bom_production",
        "shift_capacity",
        "warehouse_capacity",
        "transport_pools",
        "rolling_stability",
    )

    assert _production(result, "P1") == pytest.approx(100.0, abs=TOLERANCE)
    assert _production(result, "P2") == pytest.approx(80.0, abs=TOLERANCE)
    assert _purchase(result, "P1") == pytest.approx(200.0, abs=TOLERANCE)
    assert _purchase(result, "P2") == pytest.approx(160.0, abs=TOLERANCE)
    assert _flow(result, "L_FAC_MID", "P1") == pytest.approx(100.0, abs=TOLERANCE)
    assert _flow(result, "L_MID_CUST", "P2") == pytest.approx(80.0, abs=TOLERANCE)

    trunk_pallets = (100.0 + 80.0) / (20.0 * 0.85)
    breakdown = result.cost_breakdown
    assert breakdown["生产成本"] == pytest.approx(900.0, abs=1e-6)
    assert breakdown["采购成本"] == pytest.approx(1080.0, abs=1e-6)
    assert breakdown["运输成本"] == pytest.approx(0.0, abs=1e-6)
    # 长协运力成本 = 厂际干线池（180 元/托）+ 末端区域池（120 元/托），同一批货在两段各计一次
    assert breakdown["长协运力成本"] == pytest.approx(
        trunk_pallets * 180.0 + trunk_pallets * 120.0, abs=1e-4
    )
    assert breakdown["现货外协运力成本"] == pytest.approx(0.0, abs=1e-6)
    assert breakdown["入库装卸成本"] == pytest.approx(7.2 * 12.0 + 9.0 * 12.0, abs=1e-4)
    assert breakdown["出库装卸成本"] == pytest.approx(9.0 * 15.0 + 9.0 * 15.0, abs=1e-4)
    assert breakdown["持货成本"] == pytest.approx(0.0, abs=1e-6)
    assert result.objective_total == pytest.approx(5620.87058824, abs=1e-4)

    assert any("Deny by Default" in line for line in model_input.assumptions)
    assert any("POOL_BASED" in line for line in model_input.assumptions)


def test_l1_bom_consumption_and_raw_material_balance() -> None:
    """原料守恒：采购 − BOM 耗用 = 期末 − 期初；无供应边则不可生产。"""
    _, result = _run(_l1_bundle())
    production_total = float(result.tables["production"]["qty"].sum())
    purchase_total = float(result.tables["purchase"]["qty"].sum())
    assert purchase_total == pytest.approx(2.0 * production_total, abs=1e-6)
    assert float(result.tables["inventory"]["ending_qty"].sum()) == pytest.approx(0.0, abs=TOLERANCE)

    bundle = _l1_bundle()
    bundle["supply_edges"] = pd.DataFrame(
        columns=["supplier_id", "factory_id", "raw_sku_id", "unit_cost_cny"]
    )
    _, starved = _run(bundle)
    assert starved.status == "INFEASIBLE"
    assert starved.kpi_publishable is False
    assert any("不可行" in line for line in starved.diagnostics)


def test_l1_deny_by_default_without_manufacturing_edge() -> None:
    """没有制造资质边的 SKU 不可生产：需求无法满足时模型不可行并给出中文诊断。"""
    extra_products = [
        {
            "sku_id": "FG_2",
            "sku_name": "成品2",
            "base_unit": "pcs",
            "unit_weight_kg": 8.0,
            "unit_volume_m3": 0.08,
            "units_per_pallet": 25.0,
            "unit_value": 80.0,
        }
    ]
    bundle = _l1_bundle(
        extra_products=extra_products,
        extra_edges=[
            {
                "factory_id": "FAC_1",
                "line_id": "LINE_1",
                "sku_id": "FG_2",
                "rate_units_per_hour": 10.0,
                "processing_cost_cny_per_unit": 5.0,
                "yield_rate": 1.0,
                "role": "PRIMARY",
                "priority_rank": 1,
            }
        ],
    )
    bundle["manufacturing_edges"] = bundle["manufacturing_edges"][
        bundle["manufacturing_edges"]["sku_id"] != "FG_1"
    ]
    _, result = _run(bundle)
    assert result.status == "INFEASIBLE"
    assert result.diagnostics
    assert result.kpi_gate_reason


def test_l1_multi_level_semi_finished_self_production() -> None:
    """两级 BOM：半成品在同一工厂自产，原料采购量按两级单耗累加。"""
    extra_products = [
        {
            "sku_id": "RM_2",
            "sku_name": "原料2",
            "base_unit": "pcs",
            "unit_weight_kg": 2.0,
            "unit_volume_m3": 0.02,
            "units_per_pallet": 100.0,
            "unit_value": 5.0,
        },
        {
            "sku_id": "SEMI_1",
            "sku_name": "半成品",
            "base_unit": "pcs",
            "unit_weight_kg": 6.0,
            "unit_volume_m3": 0.06,
            "units_per_pallet": 25.0,
            "unit_value": 40.0,
        },
    ]
    bundle = _l1_bundle(
        extra_products=extra_products,
        extra_bom=[
            {"finished_sku_id": "FG_1", "component_sku_id": "SEMI_1", "component_qty": 1.0},
            {"finished_sku_id": "SEMI_1", "component_sku_id": "RM_2", "component_qty": 3.0},
        ],
        extra_edges=[
            {
                "factory_id": "FAC_1",
                "line_id": "LINE_1",
                "sku_id": "SEMI_1",
                "rate_units_per_hour": 20.0,
                "processing_cost_cny_per_unit": 2.0,
                "yield_rate": 1.0,
                "role": "PRIMARY",
                "priority_rank": 1,
            }
        ],
    )
    bundle["bom"] = bundle["bom"][bundle["bom"]["component_sku_id"] != "RM_1"]
    bundle["supply_edges"] = pd.DataFrame(
        [
            {
                "supplier_id": "SUP_1",
                "factory_id": "FAC_1",
                "raw_sku_id": "RM_2",
                "unit_cost_cny": 1.0,
                "role": "PRIMARY",
                "priority_rank": 1,
            }
        ]
    )
    _, result = _run(bundle)

    assert result.status == "OPTIMAL"
    assert _production(result, "P1", sku="SEMI_1") == pytest.approx(100.0, abs=TOLERANCE)
    assert _production(result, "P2", sku="SEMI_1") == pytest.approx(80.0, abs=TOLERANCE)
    assert _purchase(result, "P1") == pytest.approx(300.0, abs=TOLERANCE)
    assert _purchase(result, "P2") == pytest.approx(240.0, abs=TOLERANCE)


# ---------------------------------------------------------------- 产能弹性


def test_l1_extra_shift_used_when_capacity_short_and_overtime_expensive() -> None:
    """基础产能不足且加班昂贵时，模型选择增开班次。"""
    tiers = [_shift_tier(hours_per_shift_month=5.0, overtime_cost_cny_per_hour=500.0)]
    _, result = _run(_l1_bundle(tiers=tiers))

    load = result.tables["production_load"].set_index(["line_id", "period"])
    assert result.status == "OPTIMAL"
    assert load.loc[("LINE_1", "P1"), "extra_shifts"] == pytest.approx(1.0, abs=TOLERANCE)
    assert load.loc[("LINE_1", "P1"), "overtime_hours"] == pytest.approx(0.0, abs=TOLERANCE)
    assert load.loc[("LINE_1", "P1"), "used_hours"] == pytest.approx(10.0, abs=TOLERANCE)
    assert load.loc[("LINE_1", "P1"), "effective_total_cap_hours"] == pytest.approx(10.0, abs=TOLERANCE)
    # 默认 integer_shifts=False：增开班次为连续变量，P2 只需 3 小时即 0.6 班
    assert load.loc[("LINE_1", "P2"), "extra_shifts"] == pytest.approx(0.6, abs=TOLERANCE)
    assert result.cost_breakdown["增开班次成本"] == pytest.approx(1600.0, abs=1e-6)
    assert result.cost_breakdown["加班成本"] == pytest.approx(0.0, abs=1e-6)


def test_l1_overtime_and_subcontract_fill_remaining_capacity() -> None:
    """无增班空间时，先用满加班，剩余缺口由委外承接。"""
    tiers = [
        _shift_tier(
            hours_per_shift_month=5.0,
            max_shifts=1,
            max_overtime_hours_per_month=4.0,
            subcontract_max_units_per_month=100.0,
            subcontract_premium_cny_per_unit=20.0,
        )
    ]
    _, result = _run(_l1_bundle(tiers=tiers))

    load = result.tables["production_load"].set_index(["line_id", "period"])
    subcontract = result.tables["subcontract"].set_index(["sku_id", "period"])
    assert result.status == "OPTIMAL"
    assert load.loc[("LINE_1", "P1"), "extra_shifts"] == pytest.approx(0.0, abs=TOLERANCE)
    assert load.loc[("LINE_1", "P1"), "overtime_hours"] == pytest.approx(4.0, abs=TOLERANCE)
    assert _production(result, "P1") == pytest.approx(90.0, abs=TOLERANCE)
    assert subcontract.loc[("FG_1", "P1"), "qty"] == pytest.approx(10.0, abs=TOLERANCE)
    # 委外单件成本 = 平均加工 5 + 平均溢价 20 + 物料 2 ×（采购 3 + 入库装卸 12/50）
    assert subcontract.loc[("FG_1", "P1"), "unit_cost_cny"] == pytest.approx(31.48, abs=1e-6)
    # P2 需求 80 件：基础 50 + 加班 3 小时 30 件即可满足，无需委外
    assert load.loc[("LINE_1", "P2"), "overtime_hours"] == pytest.approx(3.0, abs=TOLERANCE)
    assert subcontract.loc[("FG_1", "P2"), "qty"] == pytest.approx(0.0, abs=TOLERANCE)
    assert result.cost_breakdown["加班成本"] == pytest.approx(350.0, abs=1e-6)
    assert result.cost_breakdown["委外加工成本"] == pytest.approx(314.8, abs=1e-4)


def test_l1_period_specific_effective_cap_ratio_overrides_default() -> None:
    """期间专属有效产能系数覆盖默认行，并回退到默认行用于其他期间。"""
    tiers = [
        _shift_tier(calibrated_effective_cap_ratio=1.0),
        _shift_tier(period_id="P1", calibrated_effective_cap_ratio=0.5),
    ]
    _, result = _run(_l1_bundle(tiers=tiers))

    load = result.tables["production_load"].set_index(["line_id", "period"])
    assert load.loc[("LINE_1", "P1"), "base_cap_hours"] == pytest.approx(80.0, abs=TOLERANCE)
    assert load.loc[("LINE_1", "P2"), "base_cap_hours"] == pytest.approx(160.0, abs=TOLERANCE)
    assert result.status == "OPTIMAL"


def test_l1_five_day_week_hours_derivation_when_shift_hours_missing() -> None:
    """班次阶梯缺 hours_per_shift_month 时按 5 天工作制推导每班月工时。"""
    tier = _shift_tier()
    tier["hours_per_shift_month"] = None
    bundle = _l1_bundle(tiers=[tier])
    bundle["production_lines"] = pd.DataFrame(
        [{"line_id": "LINE_1", "factory_id": "FAC_1", "daily_shift_hours": 8.0, "workdays_per_week": 5.0}]
    )
    _, result = _run(bundle)

    load = result.tables["production_load"].set_index(["line_id", "period"])
    expected_hours_per_shift = 8.0 * 5.0 * (30.0 / 7.0)
    assert load.loc[("LINE_1", "P1"), "base_cap_hours"] == pytest.approx(
        expected_hours_per_shift, abs=1e-6
    )
    assert result.status == "OPTIMAL"


# ---------------------------------------------------------------- 仓储与运力


def test_l1_storage_peak_forces_overflow_rent() -> None:
    """库容峰值不足且溢流仓可用时，模型支付外租溢流仓费用。"""
    demand = [
        _order("D1", "CUST_1", "FG_1", 40.0, "2027-01-15"),
        _order("D2", "CUST_1", "FG_1", 60.0, "2027-02-10"),
    ]
    tiers = [
        _shift_tier(
            hours_per_shift_month=5.0,
            max_shifts=1,
            max_overtime_hours_per_month=0.0,
            subcontract_allowed=False,
        )
    ]
    warehouses = [
        _warehouse("FAC_1", max_storage_pallets=0.0, overflow_rental_max_pallets=10.0),
        _warehouse("DC_1", max_storage_pallets=0.0, overflow_rental_max_pallets=0.0),
    ]
    _, result = _run(_l1_bundle(demand=demand, tiers=tiers, warehouses=warehouses))

    assert result.status == "OPTIMAL"
    assert _production(result, "P1") == pytest.approx(50.0, abs=TOLERANCE)
    assert _production(result, "P2") == pytest.approx(50.0, abs=TOLERANCE)
    assert _inventory(result, "FAC_1", "P1") == pytest.approx(10.0, abs=TOLERANCE)
    assert _inventory(result, "DC_1", "P1") == pytest.approx(0.0, abs=TOLERANCE)
    load = result.tables["warehouse_load"].set_index(["site_id", "period"])
    peak = 10.0 * 1.15 / 20.0
    assert load.loc[("FAC_1", "P1"), "peak_pallets"] == pytest.approx(peak, abs=1e-6)
    assert load.loc[("FAC_1", "P1"), "overflow_pallets"] == pytest.approx(peak, abs=1e-6)
    assert result.cost_breakdown["外租溢流仓成本"] == pytest.approx(peak * 45.0, abs=1e-4)


def test_l1_cross_dock_forbids_carry_over() -> None:
    """越库站点期末库存恒为 0：预生产库存只能留在上游工厂。"""
    demand = [
        _order("D1", "CUST_1", "FG_1", 40.0, "2027-01-15"),
        _order("D2", "CUST_1", "FG_1", 60.0, "2027-02-10"),
    ]
    tiers = [
        _shift_tier(
            hours_per_shift_month=5.0,
            max_shifts=1,
            max_overtime_hours_per_month=0.0,
            subcontract_allowed=False,
        )
    ]
    _, result = _run(
        _l1_bundle(demand=demand, tiers=tiers, mid_site=("XD_1", "CROSS_DOCK"))
    )

    assert result.status == "OPTIMAL"
    assert _inventory(result, "XD_1", "P1") == pytest.approx(0.0, abs=TOLERANCE)
    assert _inventory(result, "XD_1", "P2") == pytest.approx(0.0, abs=TOLERANCE)
    assert _inventory(result, "FAC_1", "P1") == pytest.approx(10.0, abs=TOLERANCE)


def test_l1_transport_pool_pallets_and_pool_based_cost_basis() -> None:
    """运力池托盘需求 = 流量 ÷（每托件数 × 装载率），被覆盖车道单件成本置 0。"""
    model_input, result = _run(_l1_bundle())

    covered = {arc.lane_id: arc.cost_basis for arc in model_input.arcs}
    assert covered["L_FAC_MID"] == "POOL_BASED"
    assert covered["L_MID_CUST"] == "POOL_BASED"

    pools = result.tables["transport_load"].set_index(["pool_id", "period"])
    expected_p1 = 100.0 / (20.0 * 0.85)
    assert pools.loc[("POOL_TRUNK", "P1"), "required_pallets"] == pytest.approx(expected_p1, abs=1e-6)
    assert pools.loc[("POOL_TRUNK", "P1"), "contract_pallets"] == pytest.approx(
        expected_p1, abs=1e-6
    )
    assert pools.loc[("POOL_TRUNK", "P1"), "spot_pallets"] == pytest.approx(0.0, abs=TOLERANCE)
    assert pools.loc[("POOL_LM", "P2"), "required_pallets"] == pytest.approx(
        80.0 / (20.0 * 0.85), abs=1e-6
    )

    flows = result.tables["flows"]
    assert float(flows["unit_cost_cny"].abs().max()) == pytest.approx(0.0, abs=TOLERANCE)


def test_l1_spot_transport_used_when_contract_pool_exhausted() -> None:
    """长协运力不足时启用现货外协运力。"""
    bundle = _l1_bundle()
    bundle["transport_capacity_pools"] = bundle["transport_capacity_pools"].copy()
    bundle["transport_capacity_pools"].loc[
        bundle["transport_capacity_pools"]["pool_id"] == "POOL_TRUNK",
        ["contract_capacity_pallets_per_month", "spot_overflow_max_pallets_per_month"],
    ] = [2.0, 50.0]
    _, result = _run(bundle)

    pools = result.tables["transport_load"].set_index(["pool_id", "period"])
    assert result.status == "OPTIMAL"
    assert pools.loc[("POOL_TRUNK", "P1"), "contract_pallets"] == pytest.approx(2.0, abs=TOLERANCE)
    assert pools.loc[("POOL_TRUNK", "P1"), "spot_pallets"] == pytest.approx(
        100.0 / (20.0 * 0.85) - 2.0, abs=1e-6
    )
    assert result.cost_breakdown["现货外协运力成本"] > 0


# ---------------------------------------------------------------- 滚动稳定性


def test_l1_firm_order_lock_is_enforced() -> None:
    """锁定工单：产量不低于已确认工单量。"""
    demand = [
        _order("D1", "CUST_1", "FG_1", 20.0, "2027-01-15"),
        _order("D2", "CUST_1", "FG_1", 20.0, "2027-02-10"),
    ]
    firm = [{"line_id": "LINE_1", "sku_id": "FG_1", "period_id": "P1", "firm_qty": 30.0, "hard_lock": True}]
    _, result = _run(_l1_bundle(demand=demand, firm_orders=firm))

    assert result.status == "OPTIMAL"
    assert _production(result, "P1") == pytest.approx(30.0, abs=TOLERANCE)
    assert _inventory(result, "FAC_1", "P1") + _inventory(result, "DC_1", "P1") == pytest.approx(
        10.0, abs=TOLERANCE
    )
    assert result.cost_breakdown["锁定工单缺口惩罚"] == pytest.approx(0.0, abs=1e-6)


def test_l1_frozen_zone_pins_production_to_baseline() -> None:
    """冻结区：产量等于上期基线，偏离惩罚为 0。"""
    baseline = {
        "plan_id": "prev",
        "production_qty": {"LINE_1|FG_1|P1": 120.0},
        "trunk_shipment_qty": {},
    }
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START, frozen_periods=1)
    _, result = _run(_l1_bundle(baseline=baseline), config)

    assert result.status == "OPTIMAL"
    assert _production(result, "P1") == pytest.approx(120.0, abs=TOLERANCE)
    assert result.cost_breakdown["冻结区偏离惩罚"] == pytest.approx(0.0, abs=1e-6)


def test_l1_churn_penalty_tradeoff_between_baseline_and_cost() -> None:
    """防抖动：高惩罚时保持上期基线，低惩罚时按成本最优偏离基线。"""
    baseline = {
        "plan_id": "prev",
        "production_qty": {"LINE_1|FG_1|P2": 120.0},
        "trunk_shipment_qty": {},
    }
    high = NoRunConfig(
        period_days=30,
        num_periods=2,
        start_date=START,
        slushy_periods=2,
        churn_penalty_cny_per_unit=50.0,
    )
    _, kept = _run(_l1_bundle(baseline=baseline), high)
    assert _production(kept, "P2") == pytest.approx(120.0, abs=TOLERANCE)
    assert kept.cost_breakdown["防抖动惩罚"] == pytest.approx(0.0, abs=1e-6)

    low = NoRunConfig(
        period_days=30,
        num_periods=2,
        start_date=START,
        slushy_periods=2,
        churn_penalty_cny_per_unit=1.0,
    )
    _, moved = _run(_l1_bundle(baseline=baseline), low)
    assert _production(moved, "P2") == pytest.approx(80.0, abs=TOLERANCE)
    assert moved.cost_breakdown["防抖动惩罚"] == pytest.approx(40.0, abs=1e-6)


def test_l1_capacity_damping_smooths_production() -> None:
    """产能调整阻尼：相邻期间产量大幅波动时改为平滑排产（提前生产并持货）。"""
    demand = [
        _order("D1", "CUST_1", "FG_1", 20.0, "2027-01-15"),
        _order("D2", "CUST_1", "FG_1", 100.0, "2027-02-10"),
    ]
    config = NoRunConfig(
        period_days=30,
        num_periods=2,
        start_date=START,
        capacity_adjust_penalty_cny_per_hour=180.0,
    )
    _, result = _run(_l1_bundle(demand=demand), config)

    assert result.status == "OPTIMAL"
    assert _production(result, "P1") == pytest.approx(60.0, abs=TOLERANCE)
    assert _production(result, "P2") == pytest.approx(60.0, abs=TOLERANCE)
    assert result.cost_breakdown["产能调整阻尼"] == pytest.approx(0.0, abs=1e-6)


# ---------------------------------------------------------------- 门禁与口径


def test_l1_kpi_gate_blocks_on_relaxation() -> None:
    """非严格模式下库容松弛被触发时，KPI 不可发布并给出原因。"""
    demand = [
        _order("D1", "CUST_1", "FG_1", 40.0, "2027-01-15"),
        _order("D2", "CUST_1", "FG_1", 60.0, "2027-02-10"),
    ]
    tiers = [
        _shift_tier(
            hours_per_shift_month=5.0,
            max_shifts=1,
            max_overtime_hours_per_month=0.0,
            subcontract_allowed=False,
        )
    ]
    warehouses = [
        _warehouse("FAC_1", max_storage_pallets=0.0, overflow_rental_max_pallets=0.0),
        _warehouse("DC_1", max_storage_pallets=0.0, overflow_rental_max_pallets=0.0),
    ]
    config = NoRunConfig(
        period_days=30, num_periods=2, start_date=START, strict_hard_constraints=False
    )
    _, result = _run(_l1_bundle(demand=demand, tiers=tiers, warehouses=warehouses), config)

    assert result.status == "OPTIMAL"
    assert result.kpi_publishable is False
    assert "松弛" in result.kpi_gate_reason
    assert not result.tables["relaxations"].empty


def test_l1_kpi_gate_blocks_on_material_without_supply_info() -> None:
    """存在既无期初库存也无供应边、且不可自制的 BOM 组件时，KPI 不可发布。"""
    extra_products = [
        {
            "sku_id": "RM_2",
            "sku_name": "缺口原料",
            "base_unit": "pcs",
            "unit_weight_kg": 1.0,
            "unit_volume_m3": 0.01,
            "units_per_pallet": 100.0,
            "unit_value": 5.0,
        },
        {
            "sku_id": "FG_2",
            "sku_name": "成品2",
            "base_unit": "pcs",
            "unit_weight_kg": 8.0,
            "unit_volume_m3": 0.08,
            "units_per_pallet": 25.0,
            "unit_value": 80.0,
        },
    ]
    bundle = _l1_bundle(
        extra_products=extra_products,
        extra_bom=[{"finished_sku_id": "FG_2", "component_sku_id": "RM_2", "component_qty": 1.0}],
        extra_edges=[
            {
                "factory_id": "FAC_1",
                "line_id": "LINE_1",
                "sku_id": "FG_2",
                "rate_units_per_hour": 10.0,
                "processing_cost_cny_per_unit": 5.0,
                "yield_rate": 1.0,
                "role": "PRIMARY",
                "priority_rank": 1,
            }
        ],
    )
    _, result = _run(bundle)

    assert result.status == "OPTIMAL"
    assert _production(result, "P1", sku="FG_2") == pytest.approx(0.0, abs=TOLERANCE)
    assert result.kpi_publishable is False
    assert "RM_2" in result.kpi_gate_reason


def test_l1_holding_day_count_basis_matches_legacy_monthly_formula() -> None:
    """持货口径：默认 ÷365；显式传 360 时与旧链 ÷12 完全等价（核对因子 = 期天数 × 12 / 365）。"""
    demand = [
        _order("D1", "CUST_1", "FG_1", 40.0, "2027-01-15"),
        _order("D2", "CUST_1", "FG_1", 60.0, "2027-02-10"),
    ]
    tiers = [
        _shift_tier(
            hours_per_shift_month=5.0,
            max_shifts=1,
            max_overtime_hours_per_month=0.0,
            subcontract_allowed=False,
        )
    ]
    bundle = _l1_bundle(demand=demand, tiers=tiers)

    _, exact = _run(bundle, NoRunConfig(period_days=30, num_periods=2, start_date=START))
    _, legacy = _run(
        bundle,
        NoRunConfig(period_days=30, num_periods=2, start_date=START, holding_day_count_basis=360.0),
    )

    per_unit_exact = _holding_unit_cost(exact, "FAC_1")
    per_unit_legacy = _holding_unit_cost(legacy, "FAC_1")
    assert per_unit_exact == pytest.approx(HOLDING_RATE * UNIT_VALUE_FG * 30.0 / 365.0, abs=1e-9)
    assert per_unit_legacy == pytest.approx(HOLDING_RATE * UNIT_VALUE_FG / 12.0, abs=1e-9)
    assert per_unit_exact / per_unit_legacy == pytest.approx(360.0 / 365.0, abs=1e-9)
    assert any("360" in line for line in _assumptions_of(bundle))


def _assumptions_of(bundle: dict[str, Any]) -> tuple[str, ...]:
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START, holding_day_count_basis=360.0)
    model_input = attach_no_l1(compile_no_model_input(bundle, config), bundle)
    return model_input.assumptions


def test_l1_zero_holding_pairs_are_disclosed_in_assumptions_and_warnings() -> None:
    """没有库存策略的持货组合必须在 assumptions 与 warnings 中显式列出 (site, sku)，不静默按 0 计费。"""
    _, result = _run(_l1_bundle())

    assert result.status == "OPTIMAL"
    listed = "(DC_1, RM_1)"
    assert any(listed in line for line in result.assumptions)
    assert any(listed in line for line in result.warnings)
    assert not any("(FAC_1, FG_1)" in line for line in result.warnings)
    assert _holding_unit_cost(result, "DC_1", "RM_1") == pytest.approx(0.0, abs=TOLERANCE)


# ---------------------------------------------------------------- 内核与编译器


def test_l1_default_module_selection_keeps_l0_behaviour() -> None:
    """无 L1 要素时仍走 L0 三模块（纯 LP）；有 L1 要素时走 L1 八模块。"""
    l0_bundle = {
        "sites": pd.DataFrame(
            [
                {"site_id": "SUP_1", "site_name": "供应商", "site_type": "SUPPLIER"},
                {"site_id": "CUST_1", "site_name": "客户", "site_type": "CUSTOMER"},
            ]
        ),
        "products": pd.DataFrame(
            [
                {
                    "sku_id": "FG_1",
                    "sku_name": "成品",
                    "base_unit": "pcs",
                    "unit_weight_kg": 10.0,
                    "unit_volume_m3": 0.1,
                    "units_per_pallet": 20.0,
                    "unit_value": 100.0,
                }
            ]
        ),
        "transport_lanes": pd.DataFrame([_lane("L_SUP_CUST", "SUP_1", "CUST_1", rate_per_kg_cny=0.2)]),
        "demand_orders": pd.DataFrame([_order("D1", "CUST_1", "FG_1", 50.0, "2027-01-15")]),
        "inventory_policies": pd.DataFrame(),
    }
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    l0_input = compile_no_model_input(l0_bundle, config)
    l0_result = run_no_plan(l0_input, config)
    assert l0_result.modules == tuple(module.name for module in default_l0_modules())
    assert l0_result.is_mip is False

    _, l1_result = _run(_l1_bundle())
    assert l1_result.modules == tuple(module.name for module in default_l1_modules(config))
    assert l1_result.is_mip is False


def test_l1_integer_shifts_upgrade_to_mip() -> None:
    """integer_shifts=True 时增开班次为整数变量，整体升级为 MIP。"""
    tiers = [_shift_tier(hours_per_shift_month=5.0, overtime_cost_cny_per_hour=500.0)]
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START, integer_shifts=True)
    _, result = _run(_l1_bundle(tiers=tiers), config)

    load = result.tables["production_load"].set_index(["line_id", "period"])
    assert result.status in ("OPTIMAL", "FEASIBLE")
    assert result.is_mip is True
    assert load.loc[("LINE_1", "P1"), "extra_shifts"] == pytest.approx(1.0, abs=TOLERANCE)


def test_l1_compiler_fails_closed_on_invalid_inputs() -> None:
    """编译器口径不符时显式失败。"""
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)

    missing_tiers = _l1_bundle()
    missing_tiers["production_shift_tiers"] = pd.DataFrame()
    with pytest.raises(ValueError, match="production_shift_tiers"):
        attach_no_l1(compile_no_model_input(missing_tiers, config), missing_tiers)

    unknown_factory = _l1_bundle()
    unknown_factory["supply_edges"] = unknown_factory["supply_edges"].copy()
    unknown_factory["supply_edges"].loc[0, "factory_id"] = "FAC_9"
    with pytest.raises(ValueError, match="FAC_9"):
        attach_no_l1(compile_no_model_input(unknown_factory, config), unknown_factory)

    bad_period = _l1_bundle(
        firm_orders=[{"line_id": "LINE_1", "sku_id": "FG_1", "period_id": "M01", "firm_qty": 10.0}]
    )
    with pytest.raises(ValueError, match="无法映射"):
        attach_no_l1(compile_no_model_input(bad_period, config), bad_period)

    mapped = attach_no_l1(
        compile_no_model_input(bad_period, config), bad_period, period_id_map={"M01": "P1"}
    )
    assert mapped.firm_orders[0].period_label == "P1"


def test_l1_kernel_stays_under_400_lines() -> None:
    lines = Path(kernel_module.__file__).read_text(encoding="utf-8").splitlines()
    assert len(lines) < 400
