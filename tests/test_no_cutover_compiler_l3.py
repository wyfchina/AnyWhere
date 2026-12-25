"""NO-First Phase 2 / 2.5b：``compiler_l3`` + 混合计划桶 + 最小产量下限的独立验收。

覆盖范围：

- ``compile_no_l3_model_input`` 从案例包 + 11 张 NO-L2/L3 表装配完整 IR；
- 站点作用域编译期展开（站点编码 / ``assets_constraints`` 站点组 / ``sites`` 位置编码 / ``*``）与 fail-closed；
- 期间标签映射（``period_id_map``）与 fail-closed；
- 周/月混合计划桶：期间、真实天数、``capacity_scale`` 与产能按期折算；桶间隙与超期需求 fail-closed；
- 制造边最小产量下限 ``min_throughput_qty``：需要 MIP、产量「0 或 ≥ 下限」、缺省行为不变、漏传标志 fail-closed；
- 2.5b 改动后既有 NO-L0/L1 输入指纹逐字节不变；
- ``OperationalSnapshot`` 单一契约定义 + ``engine/sop/contracts.py`` 兼容再导出。
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pandas as pd
import pytest

from engine.no.compiler import compile_no_model_input
from engine.no.compiler_l1 import attach_no_l1
from engine.no.compiler_l3 import compile_no_l3_model_input
from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    NoArc,
    NoDemand,
    NoInventory,
    NoManufacturingEdge,
    NoModelInput,
    NoNode,
    NoPeriod,
    NoSkuSpec,
    period_capacity_scale,
)
from engine.no.kernel import default_l1_modules, default_modules_for, run_no_plan
from engine.no.module_registry import default_l1_modules as registry_l1_modules
from engine.no.modules.bom_production import BomProductionModule

TOLERANCE = 1e-6
START = date(2027, 1, 1)
BASELINE_FINGERPRINT = "51e238a93c61a92beba541622ad455094284c0ea04e842ec71d5d5c7179327b9"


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
        "annual_holding_rate": 0.2,
        "stockout_penalty_cny_per_unit": 0.0,
    }


def _tier(**overrides: Any) -> dict[str, Any]:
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


def _warehouse(site: str) -> dict[str, Any]:
    return {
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


def _bundle(
    *,
    demand: list[dict[str, Any]] | None = None,
    min_throughput_qty: float = 0.0,
) -> dict[str, Any]:
    edge = {
        "factory_id": "FAC_1",
        "line_id": "LINE_1",
        "sku_id": "FG_1",
        "rate_units_per_hour": 10.0,
        "processing_cost_cny_per_unit": 5.0,
        "yield_rate": 1.0,
        "role": "PRIMARY",
        "priority_rank": 1,
    }
    if min_throughput_qty:
        edge["min_throughput_qty"] = min_throughput_qty
    return {
        "sites": pd.DataFrame(
            [
                {"site_id": "SUP_1", "site_type": "SUPPLIER", "city": "SUZHOU", "region": "EAST"},
                {"site_id": "FAC_1", "site_type": "FACTORY", "city": "SHENZHEN", "region": "SOUTH"},
                {"site_id": "DC_1", "site_type": "DC", "city": "SHENZHEN", "region": "SOUTH"},
                {"site_id": "CUST_1", "site_type": "CUSTOMER", "city": "BEIJING", "region": "NORTH"},
            ]
        ),
        "products": pd.DataFrame(
            [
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
                    "unit_value": 100.0,
                },
            ]
        ),
        "transport_lanes": pd.DataFrame(
            [
                _lane("L_FAC_DC", "FAC_1", "DC_1", rate_per_kg_cny=0.2),
                _lane(
                    "L_DC_CUST",
                    "DC_1",
                    "CUST_1",
                    rate_type="FIXED_PER_TRIP",
                    fixed_trip_cost_cny=500.0,
                ),
            ]
        ),
        "demand_orders": pd.DataFrame(
            demand
            if demand is not None
            else [
                _order("D1", "CUST_1", "FG_1", 100.0, "2027-01-15"),
                _order("D2", "CUST_1", "FG_1", 80.0, "2027-02-10"),
            ]
        ),
        "inventory_policies": pd.DataFrame(
            [_policy("FAC_1", "FG_1"), _policy("FAC_1", "RM_1"), _policy("DC_1", "FG_1")]
        ),
        "bom": pd.DataFrame(
            [{"finished_sku_id": "FG_1", "component_sku_id": "RM_1", "component_qty": 2.0}]
        ),
        "manufacturing_edges": pd.DataFrame([edge]),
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
        "production_shift_tiers": pd.DataFrame([_tier()]),
        "warehouse_capacities": pd.DataFrame([_warehouse("FAC_1"), _warehouse("DC_1")]),
        "transport_capacity_pools": pd.DataFrame(),
    }


def _no_tables(**overrides: pd.DataFrame) -> dict[str, pd.DataFrame]:
    tables: dict[str, pd.DataFrame] = {
        "site_facility_options": pd.DataFrame(
            [
                {
                    "site_id": "FAC_1",
                    "inclusion_type": "INCLUDE",
                    "initially_open": True,
                    "initial_cost": 0.0,
                    "closing_cost": 0.0,
                    "other_cost_per_day": 100.0,
                },
                {
                    "site_id": "DC_1",
                    "inclusion_type": "INCLUDE",
                    "initially_open": True,
                    "initial_cost": 0.0,
                    "closing_cost": 0.0,
                    "other_cost_per_day": 50.0,
                },
            ]
        ),
        "assets_constraints": pd.DataFrame(
            [
                {
                    "constraint_id": "AC_1",
                    "group_name": "PLANT_GROUP",
                    "site_ids": json.dumps(["FAC_1"]),
                    "period_from": None,
                    "period_to": None,
                    "min_open": 1,
                    "max_open": None,
                }
            ]
        ),
        "facility_capacity_tiers": pd.DataFrame(
            [
                {
                    "site_id": "DC_1",
                    "tier_name": "T_BASE",
                    "capacity_pallets": 500.0,
                    "capex": 0.0,
                    "maintenance_per_period": 300.0,
                }
            ]
        ),
        "no_business_rules": pd.DataFrame(
            [
                {
                    "rule_id": "R_MOQ",
                    "rule_type": "MOQ",
                    "enabled": True,
                    "period_from": None,
                    "period_to": None,
                    "site_ids": json.dumps(["PLANT_GROUP"]),
                    "sku_ids": json.dumps(["FG_1"]),
                    "customer_ids": None,
                    "pool_id": None,
                    "min_qty": 50.0,
                    "max_qty": None,
                    "min_share": None,
                    "max_share": None,
                    "max_value": None,
                    "cap_unit": None,
                    "description": "最小起订量",
                }
            ]
        ),
        "no_tariffs": pd.DataFrame(
            [
                {
                    "tariff_id": "T_1",
                    "from_scope": "SOUTH",
                    "to_scope": "NORTH",
                    "sku_id": "FG_1",
                    "tariff_type": "COMPOUND",
                    "ad_valorem": 0.05,
                    "fixed_per_unit": 1.0,
                    "tax_base": "AUTO",
                    "period_from": None,
                    "period_to": None,
                    "description": "关税",
                }
            ]
        ),
        "no_piecewise_rates": pd.DataFrame(
            [
                {
                    "rate_id": "PR_1",
                    "rate_kind": "TIERED_RATE",
                    "scope_type": "SITE",
                    "scope_id": "PLANT_GROUP",
                    "sku_id": None,
                    "period_from": None,
                    "period_to": None,
                    "tier_from": 0.0,
                    "tier_to": None,
                    "unit_rate": 2.0,
                    "discount_rate": None,
                    "fixed_fee": 0.0,
                    "description": "分段费率",
                }
            ]
        ),
        "no_revenue_rates": pd.DataFrame(
            [
                {
                    "rate_id": "RV_1",
                    "sku_id": "FG_1",
                    "customer_id": None,
                    "period_from": None,
                    "period_to": None,
                    "selling_price": 200.0,
                    "description": "售价",
                }
            ]
        ),
        "no_safety_stock_targets": pd.DataFrame(
            [
                {
                    "target_id": "SS_1",
                    "site_id": "DC_1",
                    "sku_id": "FG_1",
                    "period": None,
                    "min_qty": 10.0,
                    "penalty_per_unit": 5.0,
                    "description": "安全库存",
                }
            ]
        ),
        "no_outage_windows": pd.DataFrame(
            [
                {
                    "event_id": "EV_1",
                    "target_type": "LINE",
                    "target_id": "LINE_1",
                    "period_from": "P1",
                    "period_to": "P1",
                    "capacity_factor": 0.5,
                    "reason": "检修",
                }
            ]
        ),
        "no_planning_buckets": pd.DataFrame(),
        "no_carbon_factors": pd.DataFrame(
            [
                {
                    "factor_id": "CF_1",
                    "lane_id": "L_FAC_DC",
                    "sku_id": None,
                    "kg_co2e_per_unit": 1.0,
                    "kg_co2e_per_unit_km": 0.01,
                    "distance_km": 100.0,
                    "description": "碳排",
                }
            ]
        ),
    }
    tables.update(overrides)
    return tables


def _config(**overrides: Any) -> NoRunConfig:
    params: dict[str, Any] = {"period_days": 30, "num_periods": 2, "start_date": START}
    params.update(overrides)
    return NoRunConfig(**params)


# ---------------------------------------------------------------- 指纹与契约


def test_existing_fingerprint_is_byte_identical() -> None:
    """2.5b 新增字段在默认值下必须从指纹载荷剔除，既有证据指纹逐字节不变。"""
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
    assert model_input.fingerprint() == BASELINE_FINGERPRINT


def test_operational_snapshot_single_definition() -> None:
    import inspect

    import engine.no.contracts as no_contracts
    import engine.sop.contracts as sop_contracts

    assert sop_contracts.OperationalSnapshot is no_contracts.OperationalSnapshot
    assert "class OperationalSnapshot" in inspect.getsource(no_contracts)


# ---------------------------------------------------------------- compiler_l3 装配


def test_compile_l3_assembles_all_sections() -> None:
    model_input = compile_no_l3_model_input(_bundle(), _config(), no_tables=_no_tables())

    assert len(model_input.facilities) == 2
    assert len(model_input.assets_constraints) == 1
    assert len(model_input.capacity_tiers) == 1
    assert len(model_input.business_rules) == 1
    assert len(model_input.revenue_rates) == 1
    assert len(model_input.safety_stock_targets) == 1
    assert len(model_input.outage_windows) == 1
    assert len(model_input.carbon_factors) == 1
    assert model_input.planning_buckets == ()
    # 作用域已在编译期展开为站点编码
    assert model_input.business_rules[0].site_ids == ("FAC_1",)
    # 关税起点按 sites.region=SOUTH 展开（FAC_1 + DC_1），终点按 region=NORTH 展开
    assert {(item.from_scope, item.to_scope) for item in model_input.tariffs} == {
        ("FAC_1", "CUST_1"),
        ("DC_1", "CUST_1"),
    }
    # 分段费率按 assets_constraints 站点组展开
    assert {item.scope_id for item in model_input.piecewise_rates} == {"FAC_1"}
    assert any("L3 编译" in line for line in model_input.assumptions)


def test_compile_l3_plan_runs_with_l3_modules() -> None:
    """L3 组合可求解（停线事件要求该产线登记全部 SKU 的产量变量，本例不登记故置空）。"""
    tables = _no_tables(no_outage_windows=pd.DataFrame())
    model_input = compile_no_l3_model_input(_bundle(), _config(), no_tables=tables)
    result = run_no_plan(model_input, _config())
    assert result.status == "OPTIMAL"


def test_scope_expansion_supports_site_group_location_and_star() -> None:
    tables = _no_tables(
        no_tariffs=pd.DataFrame(
            [
                {
                    "tariff_id": "T_STAR",
                    "from_scope": "*",
                    "to_scope": "NORTH",
                    "sku_id": None,
                    "tariff_type": "COMPOUND",
                    "ad_valorem": 0.0,
                    "fixed_per_unit": 1.0,
                    "tax_base": "COST",
                    "period_from": None,
                    "period_to": None,
                    "description": "",
                }
            ]
        )
    )
    model_input = compile_no_l3_model_input(_bundle(), _config(), no_tables=tables)
    assert [(item.from_scope, item.to_scope) for item in model_input.tariffs] == [("*", "CUST_1")]


def test_unknown_scope_fails_closed() -> None:
    tables = _no_tables(
        no_tariffs=pd.DataFrame(
            [
                {
                    "tariff_id": "T_BAD",
                    "from_scope": "NO_SUCH_SCOPE",
                    "to_scope": "CUST_1",
                    "sku_id": None,
                    "tariff_type": "COMPOUND",
                    "ad_valorem": 0.0,
                    "fixed_per_unit": 1.0,
                    "tax_base": "COST",
                    "period_from": None,
                    "period_to": None,
                    "description": "",
                }
            ]
        )
    )
    with pytest.raises(ValueError, match="无法解析为站点编码"):
        compile_no_l3_model_input(_bundle(), _config(), no_tables=tables)


def test_period_label_mapping_and_fail_closed() -> None:
    tables = _no_tables(
        no_outage_windows=pd.DataFrame(
            [
                {
                    "event_id": "EV_M",
                    "target_type": "LINE",
                    "target_id": "LINE_1",
                    "period_from": "M01",
                    "period_to": "M01",
                    "capacity_factor": 0.5,
                    "reason": "",
                }
            ]
        )
    )
    with pytest.raises(ValueError, match="无法映射到 NO 期间标签"):
        compile_no_l3_model_input(_bundle(), _config(), no_tables=tables)

    model_input = compile_no_l3_model_input(
        _bundle(), _config(), no_tables=tables, period_id_map={"M01": "P1"}
    )
    assert model_input.outage_windows[0].period_from == "P1"


def test_no_tables_and_db_path_are_mutually_exclusive() -> None:
    with pytest.raises(ValueError, match="只能二选一"):
        compile_no_l3_model_input(
            _bundle(), _config(), no_tables=_no_tables(), db_url_or_path="x.sqlite"
        )
    with pytest.raises(ValueError, match="project_id 与 scenario_id"):
        compile_no_l3_model_input(_bundle(), _config(), db_url_or_path="x.sqlite")


# ---------------------------------------------------------------- 混合计划桶


def _hybrid_buckets() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "bucket_id": "W01",
                "bucket_type": "WEEK",
                "start_date": "2027-01-01",
                "end_date": "2027-01-07",
                "parent_bucket_id": None,
                "sequence": 1,
            },
            {
                "bucket_id": "W02",
                "bucket_type": "WEEK",
                "start_date": "2027-01-08",
                "end_date": "2027-01-14",
                "parent_bucket_id": None,
                "sequence": 2,
            },
            {
                "bucket_id": "M01",
                "bucket_type": "MONTH",
                "start_date": "2027-01-15",
                "end_date": "2027-02-13",
                "parent_bucket_id": None,
                "sequence": 3,
            },
        ]
    )


def _hybrid_demand() -> list[dict[str, Any]]:
    return [
        _order("D1", "CUST_1", "FG_1", 100.0, "2027-01-05"),
        _order("D2", "CUST_1", "FG_1", 80.0, "2027-01-20"),
    ]


def test_hybrid_buckets_build_periods_with_real_days() -> None:
    tables = _no_tables(no_planning_buckets=_hybrid_buckets(), no_outage_windows=pd.DataFrame())
    config = _config(num_periods=3)
    model_input = compile_no_l3_model_input(
        _bundle(demand=_hybrid_demand()), config, no_tables=tables
    )

    assert [period.label for period in model_input.periods] == ["W01", "W02", "M01"]
    assert [period.days for period in model_input.periods] == [7, 7, 30]
    assert [period.bucket_type for period in model_input.periods] == ["WEEK", "WEEK", "MONTH"]
    assert period_capacity_scale(model_input.periods[0], 30.0) == pytest.approx(7 / 30)
    assert period_capacity_scale(model_input.periods[2], 30.0) == pytest.approx(1.0)
    assert len(model_input.planning_buckets) == 3
    # 需求按交期落入真实桶
    assert {(d.customer_id, d.sku_id, d.period): d.qty for d in model_input.demands} == {
        ("CUST_1", "FG_1", 0): 100.0,
        ("CUST_1", "FG_1", 2): 80.0,
    }
    assert any("计划桶" in line for line in model_input.assumptions)


def test_hybrid_buckets_scale_period_capabilities() -> None:
    tables = _no_tables(no_planning_buckets=_hybrid_buckets(), no_outage_windows=pd.DataFrame())
    config = _config(num_periods=3)
    model_input = compile_no_l3_model_input(
        _bundle(demand=_hybrid_demand()), config, no_tables=tables
    )
    result = run_no_plan(model_input, config)
    assert result.status == "OPTIMAL"

    load = result.tables["production_load"].set_index(["line_id", "period"])
    # 每班月工时 160 × 1 班 × 系数 1.0：周桶按 7/30 折算，月桶保持 160
    assert load.loc[("LINE_1", "W01"), "base_cap_hours"] == pytest.approx(160.0 * 7 / 30)
    assert load.loc[("LINE_1", "M01"), "base_cap_hours"] == pytest.approx(160.0)

    warehouse = result.tables["warehouse_load"].set_index(["site_id", "period"])
    # 库容是水平量，不随期长缩放
    assert warehouse.loc[("FAC_1", "W01"), "own_cap_pallets"] == pytest.approx(1000.0)
    assert warehouse.loc[("FAC_1", "M01"), "own_cap_pallets"] == pytest.approx(1000.0)


def test_bucket_gap_and_overflow_fail_closed() -> None:
    gapped = _hybrid_buckets().drop(index=1).reset_index(drop=True)
    tables = _no_tables(no_planning_buckets=gapped)
    with pytest.raises(ValueError, match="落在计划桶之间的空隙"):
        compile_no_l3_model_input(
            _bundle(demand=[_order("D_GAP", "CUST_1", "FG_1", 10.0, "2027-01-10")]),
            _config(num_periods=2),
            no_tables=tables,
        )

    tables = _no_tables(no_planning_buckets=_hybrid_buckets())
    with pytest.raises(ValueError, match="超出计划期"):
        compile_no_l3_model_input(
            _bundle(demand=[_order("D_LATE", "CUST_1", "FG_1", 10.0, "2027-03-01")]),
            _config(num_periods=3),
            no_tables=tables,
        )


# ---------------------------------------------------------------- 最小产量下限


def test_min_throughput_requires_mip_and_respects_lower_bound() -> None:
    bundle = _bundle(
        demand=[_order("D1", "CUST_1", "FG_1", 100.0, "2027-01-15")],
        min_throughput_qty=60.0,
    )
    config = _config()
    l0 = compile_no_model_input(bundle, config)
    model_input = attach_no_l1(l0, bundle)

    assert model_input.manufacturing_edges[0].min_throughput_qty == 60.0
    modules = default_modules_for(model_input, config)
    bom_module = next(item for item in modules if isinstance(item, BomProductionModule))
    assert bom_module.requires_mip is True

    result = run_no_plan(model_input, config)
    assert result.status == "OPTIMAL"
    production = result.tables["production"]
    for qty in production["qty"]:
        assert qty <= TOLERANCE or qty >= 60.0 - TOLERANCE


def test_min_throughput_default_keeps_lp_behavior() -> None:
    bundle = _bundle()
    config = _config()
    model_input = attach_no_l1(compile_no_model_input(bundle, config), bundle)
    modules = default_modules_for(model_input, config)
    bom_module = next(item for item in modules if isinstance(item, BomProductionModule))
    assert bom_module.requires_mip is False


def test_min_throughput_without_flag_fails_closed() -> None:
    bundle = _bundle(min_throughput_qty=60.0)
    config = _config()
    model_input = attach_no_l1(compile_no_model_input(bundle, config), bundle)
    # 显式传入未声明需要 MIP 的模块组合：必须显式失败，不静默忽略下限
    with pytest.raises(ValueError, match="min_throughput_qty"):
        run_no_plan(model_input, config, modules=default_l1_modules(config))


def test_registry_passes_min_throughput_flag() -> None:
    bundle = _bundle(min_throughput_qty=60.0)
    config = _config()
    model_input = attach_no_l1(compile_no_model_input(bundle, config), bundle)
    modules = registry_l1_modules(config, model_input)
    bom_module = next(item for item in modules if isinstance(item, BomProductionModule))
    assert bom_module.requires_mip is True
