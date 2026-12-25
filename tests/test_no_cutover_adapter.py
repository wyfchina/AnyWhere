"""2.5c-S2：NO 适配层（``engine/sop/no_adapter.py``）单元测试。

覆盖：parity（策略预设 / 负载分级）、月桶端到端、台账形状与 legacy 对齐、成本自洽、
锁定工单与上期基线、hooks 与 events 的翻译 / fail-closed 边界。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest
import yaml

from engine.no.ir import RULE_TYPE_MOQ, NoSupplyEdge, period_days_of
from engine.scenario_loader import load_case_scenario
from engine.sop import SopRunConfig, build_sop_data_package
from engine.sop.contracts import (
    STRATEGY_PRESETS,
    FirmWorkOrderLock,
    PreviousPlanBaseline,
)
from engine.sop.hooks import SingleSourceCustomerHook, SupplierMoqHook
from engine.sop.no_adapter import (
    _STRATEGY_PRESETS,
    _build_demand_orders_hybrid,
    _build_period_plan,
    _classify_load_level,
    _expand_firm_orders,
    _expand_shift_tiers,
    _rollup_frame,
    _translate_events,
    _translate_supplier_moq,
    solve_sop_plan_via_no,
)

# S4（2026-12-26）：`engine/sop/planner.py` 已退场，原「与 legacy 逐字对照」的三组守护
# 改为对照**冻结基线**（删除前由 legacy planner 实测导出，见
# docs/evidence/phase2/no-cutover/2.5c-s4-retire-planner.md）。
_LEGACY_CLASSIFY_LOAD_LEVEL: dict[tuple[float, bool], str] = {
    (0.0, False): "OK",
    (0.0, True): "OVERFLOW",
    (0.5, False): "OK",
    (0.5, True): "OVERFLOW",
    (0.75, False): "WARN",
    (0.75, True): "OVERFLOW",
    (0.9, False): "CRITICAL",
    (0.9, True): "OVERFLOW",
    (0.95, False): "CRITICAL",
    (0.95, True): "OVERFLOW",
    (1.0, False): "CRITICAL",
    (1.0, True): "OVERFLOW",
    (1.001, False): "CRITICAL",
    (1.001, True): "OVERFLOW",
    (1.2, False): "OVERFLOW",
    (1.2, True): "OVERFLOW",
    (2.0, False): "OVERFLOW",
    (2.0, True): "OVERFLOW",
}
_LEGACY_LEDGER_COLUMNS: dict[str, list[str]] = {
    "production_load_df": [
        "factory_id",
        "line_id",
        "period_id",
        "base_cap_hours",
        "effective_total_cap_hours",
        "used_hours",
        "extra_shifts",
        "overtime_hours",
        "subcontract_qty",
        "utilization_ratio",
        "status_level",
    ],
    "warehouse_load_df": [
        "site_id",
        "site_type",
        "period_id",
        "own_capacity_pallets",
        "peak_stored_pallets",
        "overflow_rented_pallets",
        "storage_utilization_ratio",
        "inbound_pallets",
        "outbound_pallets",
        "inbound_utilization_ratio",
        "outbound_utilization_ratio",
        "status_level",
    ],
    "transport_load_df": [
        "pool_id",
        "scope",
        "origin_site_id",
        "dest_site_or_region",
        "period_id",
        "contract_cap_pallets",
        "contract_used_pallets",
        "spot_used_pallets",
        "utilization_ratio",
        "status_level",
    ],
    "monthly_pnl_df": [
        "period_id",
        "demand_qty",
        "delivered_qty",
        "shortage_qty",
        "fill_rate",
        "revenue_cny",
        "total_cost_cny",
        "gross_margin_cny",
        "working_capital_cny",
        "overflow_rent_cny",
        "flex_mfg_cny",
        "spot_transport_cny",
    ],
    "plan_production_df": [
        "period_id",
        "factory_id",
        "line_id",
        "sku_id",
        "planned_qty",
        "prev_planned_qty",
        "firm_locked_qty",
        "is_frozen",
        "delta_vs_prev",
    ],
    "plan_shipment_df": [
        "period_id",
        "origin_site_id",
        "dest_site_id",
        "sku_id",
        "planned_qty",
        "prev_planned_qty",
        "is_frozen",
        "delta_vs_prev",
    ],
}

HORIZON_MONTHS = 3


# --------------------------------------------------------------------------- 案例


def _write_case(
    case_dir: Path,
    *,
    events: list[dict[str, Any]] | None = None,
    raw_on_line: bool = False,
    min_order_qty: float | None = None,
    months: int = 3,
) -> Path:
    """1 供应商 / 1 工厂 1 线 / 1 DC / 1 客户 / ``months`` 个月的受控案例。"""
    base = case_dir / "base"
    base.mkdir(parents=True, exist_ok=True)
    (case_dir / "scenarios").mkdir(parents=True, exist_ok=True)

    manifest = {
        "case_id": "no_adapter_case_3m",
        "description": "NO 适配层单元测试受控案例",
        "scenario_version": "3.4.3",
        "scenario_type": "NO",
        "horizon_start": "2027-01-01T00:00:00",
        "horizon_weeks": 13,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "default_country": "China",
        "strict_graph_mode": False,
    }
    (case_dir / "case.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    pd.DataFrame(
        [
            {"site_id": "SUP_1", "site_name": "供应商", "site_type": "SUPPLIER", "latitude": 31.2, "longitude": 121.4, "timezone": "Asia/Shanghai", "city": "上海", "region": "SH", "country": "China"},
            {"site_id": "FAC_1", "site_name": "工厂", "site_type": "FACTORY", "latitude": 31.3, "longitude": 121.5, "timezone": "Asia/Shanghai", "city": "上海", "region": "SH", "country": "China"},
            {"site_id": "DC_1", "site_name": "总仓", "site_type": "DC", "latitude": 31.4, "longitude": 121.6, "timezone": "Asia/Shanghai", "city": "上海", "region": "SH", "country": "China"},
            {"site_id": "CUST_1", "site_name": "客户", "site_type": "CUSTOMER", "latitude": 31.5, "longitude": 121.7, "timezone": "Asia/Shanghai", "city": "上海", "region": "SH", "country": "China"},
        ]
    ).to_csv(base / "sites.csv", index=False)

    pd.DataFrame(
        [
            {"sku_id": "RM_1", "sku_name": "原料", "product_family": "RAW_MAT", "base_unit": "pcs", "unit_weight_kg": 2.0, "unit_volume_m3": 0.01, "units_per_pallet": 50.0, "unit_value": 25.0},
            {"sku_id": "FG_1", "sku_name": "成品", "product_family": "FAM_FG", "base_unit": "pcs", "unit_weight_kg": 10.0, "unit_volume_m3": 0.05, "units_per_pallet": 20.0, "unit_value": 120.0},
        ]
    ).to_csv(base / "products.csv", index=False)

    pd.DataFrame(
        [{"bom_id": "BOM_FG1", "finished_sku_id": "FG_1", "component_sku_id": "RM_1", "component_qty": 2.0}]
    ).to_csv(base / "bom.csv", index=False)

    supply_rows = [
        {
            "edge_id": "SE_SUP1_FAC1_RM1",
            "supplier_id": "SUP_1",
            "factory_id": "FAC_1",
            "raw_sku_id": "RM_1",
            "role": "PRIMARY",
            "priority_rank": 1,
            "unit_cost_cny": 25.0,
            "lead_time_hours": 0.0,
            "reliability_pct": 100.0,
            "max_monthly_capacity_qty": 400.0,
        }
    ]
    if min_order_qty is not None:
        supply_rows[0]["min_order_qty"] = float(min_order_qty)
    pd.DataFrame(supply_rows).to_csv(base / "supply_edges.csv", index=False)

    mfg_rows = [
        {
            "edge_id": "ME_FAC1_L1_FG1",
            "factory_id": "FAC_1",
            "line_id": "LINE_1",
            "sku_id": "FG_1",
            "bom_id": "BOM_FG1",
            "role": "PRIMARY",
            "priority_rank": 1,
            "rate_units_per_hour": 10.0,
            "processing_cost_cny_per_unit": 15.0,
            "yield_rate": 1.0,
        }
    ]
    if raw_on_line:
        # 让产线登记 IR 内全部 SKU，使 NO 的 LINE 停线窗口可翻译
        mfg_rows.append(
            {
                "edge_id": "ME_FAC1_L1_RM1",
                "factory_id": "FAC_1",
                "line_id": "LINE_1",
                "sku_id": "RM_1",
                "bom_id": "",
                "role": "PRIMARY",
                "priority_rank": 1,
                "rate_units_per_hour": 10.0,
                "processing_cost_cny_per_unit": 1.0,
                "yield_rate": 1.0,
            }
        )
    pd.DataFrame(mfg_rows).to_csv(base / "manufacturing_edges.csv", index=False)

    pd.DataFrame(
        [
            {
                "edge_id": "DE_FAC1_DC1",
                "origin_site_id": "FAC_1",
                "dest_site_id": "DC_1",
                "sku_id": "FG_1",
                "role": "PRIMARY",
                "priority_rank": 1,
                "sourcing_policy": "PRIORITY",
                "lane_id": "L_FAC_DC",
            }
        ]
    ).to_csv(base / "distribution_edges.csv", index=False)

    pd.DataFrame(
        [
            {
                "line_id": "LINE_1",
                "factory_id": "FAC_1",
                "line_name": "产线 1",
                "supported_families": "FAM_FG",
                "daily_shift_hours": 8.0,
                "rate_units_per_hour": 10.0,
                "processing_cost_cny_per_unit": 15.0,
            }
        ]
    ).to_csv(base / "production_lines.csv", index=False)

    pd.DataFrame(
        [{"from_sku_id": "FG_1", "to_sku_id": "FG_1", "changeover_minutes": 0.0, "changeover_cost_cny": 0.0}]
    ).to_csv(base / "changeover_matrix.csv", index=False)

    pd.DataFrame(
        [
            {
                "lane_id": "L_FAC_DC",
                "origin_site_id": "FAC_1",
                "dest_site_id": "DC_1",
                "transport_mode": "FTL",
                "vehicle_type": "TRUCK_10T",
                "rate_type": "PER_KG_WITH_MIN",
                "distance_km": 300.0,
                "capacity_weight_kg": 10000.0,
                "capacity_volume_m3": 30.0,
                "capacity_pallets": 20.0,
                "min_charge_cny": 0.0,
                "fixed_trip_cost_cny": 0.0,
                "rate_per_km_cny": 0.0,
                "rate_per_kg_cny": 0.5,
                "transit_hours": 8.0,
                "cutoff_time_hhmm": "17:00",
            },
            {
                "lane_id": "L_DC_CUST",
                "origin_site_id": "DC_1",
                "dest_site_id": "CUST_1",
                "transport_mode": "FTL",
                "vehicle_type": "VAN_5T",
                "rate_type": "FIXED_PER_TRIP",
                "distance_km": 120.0,
                "capacity_weight_kg": 5000.0,
                "capacity_volume_m3": 15.0,
                "capacity_pallets": 10.0,
                "min_charge_cny": 0.0,
                "fixed_trip_cost_cny": 600.0,
                "rate_per_km_cny": 0.0,
                "rate_per_kg_cny": 0.0,
                "transit_hours": 4.0,
                "cutoff_time_hhmm": "17:00",
            },
        ]
    ).to_csv(base / "transport_lanes_and_rates.csv", index=False)

    pd.DataFrame(
        [
            {"facility_id": "FAC_1", "sku_id": "RM_1", "initial_on_hand": 0.0, "safety_stock_s": 0.0, "target_max_S": 0.0, "annual_holding_rate": 0.20, "stockout_penalty_cny_per_unit": 0.0},
            {"facility_id": "FAC_1", "sku_id": "FG_1", "initial_on_hand": 0.0, "safety_stock_s": 0.0, "target_max_S": 0.0, "annual_holding_rate": 0.20, "stockout_penalty_cny_per_unit": 0.0},
            {"facility_id": "DC_1", "sku_id": "FG_1", "initial_on_hand": 0.0, "safety_stock_s": 0.0, "target_max_S": 0.0, "annual_holding_rate": 0.20, "stockout_penalty_cny_per_unit": 0.0},
        ]
    ).to_csv(base / "inventory_policies.csv", index=False)

    monthly_qty = [80.0, 140.0, 100.0, 90.0, 110.0, 120.0]
    pd.DataFrame(
        [
            {"trace_id": f"T{index}", "customer_id": "CUST_1", "sku_id": "FG_1", "order_qty": monthly_qty[index - 1], "order_created_at": "2027-01-01", "customer_due_at": f"2027-{index:02d}-15"}
            for index in range(1, months + 1)
        ]
    ).to_csv(base / "customer_demand_orders.csv", index=False)

    pd.DataFrame(
        [
            {
                "site_id": "FAC_1",
                "effective_from_period": "M01",
                "max_storage_pallets": 100.0,
                "intra_month_peak_factor": 1.15,
                "max_monthly_inbound_pallets": 200.0,
                "max_monthly_outbound_pallets": 200.0,
                "inbound_handling_cost_cny_per_pallet": 10.0,
                "outbound_handling_cost_cny_per_pallet": 12.0,
                "overflow_rental_max_pallets": 50.0,
                "overflow_rental_cost_cny_per_pallet_month": 40.0,
            },
            {
                "site_id": "DC_1",
                "effective_from_period": "M01",
                "max_storage_pallets": 100.0,
                "intra_month_peak_factor": 1.15,
                "max_monthly_inbound_pallets": 200.0,
                "max_monthly_outbound_pallets": 200.0,
                "inbound_handling_cost_cny_per_pallet": 12.0,
                "outbound_handling_cost_cny_per_pallet": 15.0,
                "overflow_rental_max_pallets": 50.0,
                "overflow_rental_cost_cny_per_pallet_month": 45.0,
            },
        ]
    ).to_csv(base / "warehouse_capacities.csv", index=False)

    pd.DataFrame(
        [
            {
                "line_id": "LINE_1",
                "period_id": "DEFAULT",
                "base_shifts": 1,
                "max_shifts": 2,
                "hours_per_shift_month": 10.0,
                "calibrated_effective_cap_ratio": 1.0,
                "extra_shift_fixed_cost_cny_per_month": 1200.0,
                "max_overtime_hours_per_month": 4.0,
                "overtime_cost_cny_per_hour": 60.0,
                "subcontract_allowed": True,
                "subcontract_max_units_per_month": 60.0,
                "subcontract_premium_cny_per_unit": 20.0,
            }
        ]
    ).to_csv(base / "production_shift_tiers.csv", index=False)

    pd.DataFrame(
        [
            {
                "pool_id": "POOL_TRUNK",
                "scope": "INTERPLANT_TRUNK",
                "origin_site_id": "FAC_1",
                "dest_site_or_region": "DC_1",
                "contract_capacity_pallets_per_month": 4.0,
                "contract_cost_cny_per_pallet": 120.0,
                "spot_overflow_max_pallets_per_month": 10.0,
                "spot_overflow_cost_cny_per_pallet": 210.0,
                "avg_pallet_utilization": 0.90,
            },
            {
                "pool_id": "POOL_LM",
                "scope": "LASTMILE_REGION",
                "origin_site_id": "DC_1",
                "dest_site_or_region": "*",
                "contract_capacity_pallets_per_month": 6.0,
                "contract_cost_cny_per_pallet": 95.0,
                "spot_overflow_max_pallets_per_month": 10.0,
                "spot_overflow_cost_cny_per_pallet": 165.0,
                "avg_pallet_utilization": 0.90,
            },
        ]
    ).to_csv(base / "transport_capacity_pools.csv", index=False)

    pd.DataFrame(
        [
            {"demand_version": "CONSENSUS", "period_id": f"M{index:02d}", "customer_or_region_id": "CUST_1", "dc_id": "DC_1", "sku_id": "FG_1", "forecast_qty": monthly_qty[index - 1], "locked_qty": 0.0, "unit_selling_price_cny": 0.0}
            for index in range(1, months + 1)
        ]
    ).to_csv(base / "monthly_demand_plan.csv", index=False)

    if events:
        pd.DataFrame(events).to_csv(base / "events.csv", index=False)
    return case_dir


def _closed_open_pair(target: str, *, name: str = "EVT_1") -> list[dict[str, Any]]:
    return [
        {
            "event_id": f"{name}_CLOSE",
            "name": name,
            "event_type": "FacilityStateChange",
            "target_kind": "FACILITY",
            "target_object": target,
            "new_state": "closed",
            "coefficient": 1.0,
            "occurrence_type": "Date",
            "occurrence_at": "2027-01-06T00:00:00",
            "end_at": "",
            "delay_days": 0.0,
            "trigger": "",
            "probability": 1.0,
        },
        {
            "event_id": f"{name}_OPEN",
            "name": name,
            "event_type": "FacilityStateChange",
            "target_kind": "FACILITY",
            "target_object": target,
            "new_state": "open",
            "coefficient": 1.0,
            "occurrence_type": "Date",
            "occurrence_at": "2027-01-11T00:00:00",
            "end_at": "",
            "delay_days": 0.0,
            "trigger": name,
            "probability": 1.0,
        },
    ]


@pytest.fixture(scope="module")
def case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _write_case(tmp_path_factory.mktemp("no_adapter_case"))


@pytest.fixture(scope="module")
def bundle(case_dir: Path) -> Any:
    return load_case_scenario(case_dir, "baseline")


@pytest.fixture(scope="module")
def pkg(bundle: Any) -> Any:
    return build_sop_data_package(bundle, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS")


@pytest.fixture(scope="module")
def config() -> SopRunConfig:
    return SopRunConfig(
        horizon_months=HORIZON_MONTHS,
        demand_version="CONSENSUS",
        strategy="mip_optimal",
        allow_relax_integer_shifts=True,
        strict_hard_constraints=True,
        require_full_demand_fulfillment=True,
    )


@pytest.fixture(scope="module")
def adapted(bundle: Any, config: SopRunConfig, pkg: Any) -> Any:
    return solve_sop_plan_via_no(bundle, config=config, sop_package=pkg)


# --------------------------------------------------------------------------- parity


def test_strategy_presets_parity() -> None:
    """适配层策略预设必须与共享契约 ``engine.sop.contracts.STRATEGY_PRESETS`` 逐字一致。

    S4 前本测试对照 ``engine.sop.planner.STRATEGY_PRESETS``；planner 退场后改为对照
    拍板⑧迁入 ``contracts`` 的同一份定义（删除前已实测两者逐字相等）。
    """
    assert _STRATEGY_PRESETS == STRATEGY_PRESETS


def test_classify_load_level_matches_frozen_legacy_baseline() -> None:
    """负载分级必须与 planner 退场前实测导出的冻结基线逐项一致。"""
    for (util, overflow), expected in _LEGACY_CLASSIFY_LOAD_LEVEL.items():
        assert _classify_load_level(util, overflow) == expected, (util, overflow)


# --------------------------------------------------------------------------- 端到端


def test_monthly_18_end_to_end(adapted: Any, pkg: Any) -> None:
    assert adapted.solver_status in ("OPTIMAL", "FEASIBLE")
    assert adapted.granularity == "monthly_18"
    forecast = float(pkg.monthly_demand_plan["forecast_qty"].sum())
    assert adapted.summary["total_demand_qty"] == pytest.approx(forecast, abs=1e-6)
    assert adapted.summary["fill_rate"] == pytest.approx(1.0, abs=1e-6)
    assert adapted.summary["no_objective_total_cny"] > 0


def test_ledger_shapes_match_frozen_legacy_baseline(adapted: Any) -> None:
    """六张台账的列集合必须与 planner 退场前实测导出的冻结基线完全一致（值允许因口径差异不同）。"""
    for attr, expected in _LEGACY_LEDGER_COLUMNS.items():
        assert list(getattr(adapted, attr).columns) == expected, attr


def test_cost_breakdown_self_consistent(adapted: Any) -> None:
    breakdown = adapted.cost_breakdown_cny
    assert set(breakdown) >= {
        "procurement_cost_cny",
        "manufacturing_cost_cny",
        "extra_shift_and_overtime_cny",
        "subcontract_cost_cny",
        "holding_and_handling_cny",
        "overflow_warehouse_rent_cny",
        "contract_transport_cny",
        "spot_transport_cny",
    }
    assert sum(breakdown.values()) == pytest.approx(
        adapted.summary["no_objective_total_cny"], abs=1e-2
    )
    monthly = adapted.monthly_pnl_df
    # S3 差异清单登记（2026-12-26）：月度 total_cost_cny 是「按月 round(2) 后再求和」，
    # summary.total_cost_cny 是「按 8 个科目 round(2) 后再求和」（与 legacy planner 同口径），
    # 两者口径差的上界为 月数 × 0.005。车道稀疏化后本夹具取到另一个等价最优解
    # （目标值与 8 项科目金额完全一致，仅月度分配不同），实际差 0.01，超出原 1e-2 容差。
    # 容差按口径上界取值，不放宽对成本自洽的约束。
    monthly_rounding_bound = len(monthly) * 0.005 + 1e-9
    assert monthly["total_cost_cny"].sum() == pytest.approx(
        adapted.summary["total_cost_cny"], abs=monthly_rounding_bound
    )


def test_warnings_disclose_caliber_changes(adapted: Any) -> None:
    joined = "\n".join(adapted.warnings)
    assert "需求口径" in joined
    assert "持货口径" in joined
    assert "solver_threads" in joined
    # 与 legacy 的静态口径差异必须每次披露（S3 差异清单据此逐项量化）
    assert "1.5 元/件" in joined
    assert "装卸口径" in joined
    assert "安全库存口径" in joined


def test_firm_orders_and_baseline(bundle: Any, pkg: Any) -> None:
    cfg = SopRunConfig(
        horizon_months=HORIZON_MONTHS,
        demand_version="CONSENSUS",
        strategy="mip_optimal",
        allow_relax_integer_shifts=True,
        strict_hard_constraints=True,
        require_full_demand_fulfillment=True,
        frozen_months=1,
        firm_work_orders=[
            FirmWorkOrderLock(line_id="LINE_1", sku_id="FG_1", period_id="M01", firm_qty=60.0)
        ],
        previous_plan_baseline=PreviousPlanBaseline(
            plan_id="prev_approved",
            production_qty={"LINE_1|FG_1|M01": 90.0},
            trunk_shipment_qty={"FAC_1|DC_1|FG_1|M01": 90.0},
        ),
    )
    result = solve_sop_plan_via_no(bundle, config=cfg, sop_package=pkg)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")

    prod = result.plan_production_df
    row = prod[(prod["line_id"] == "LINE_1") & (prod["period_id"] == "M01")].iloc[0]
    assert row["firm_locked_qty"] == pytest.approx(60.0)
    assert row["planned_qty"] >= 60.0 - 1e-6
    assert row["prev_planned_qty"] == pytest.approx(90.0)
    assert bool(row["is_frozen"]) is True

    ship = result.plan_shipment_df
    ship_row = ship[(ship["period_id"] == "M01") & (ship["sku_id"] == "FG_1")].iloc[0]
    assert bool(ship_row["is_frozen"]) is True
    assert ship_row["prev_planned_qty"] == pytest.approx(90.0)

    metrics = result.stability_metrics
    assert metrics["has_previous_baseline"] is True
    assert metrics["previous_plan_id"] == "prev_approved"
    assert metrics["firm_work_orders_count"] == 1


# --------------------------------------------------------------------------- fail-closed


def test_unsupported_granularity_fail_closed(bundle: Any, pkg: Any) -> None:
    """不支持的粒度一律 fail-closed（不静默退化）。"""
    with pytest.raises(ValueError) as excinfo:
        cfg = SopRunConfig(
            horizon_months=HORIZON_MONTHS,
            granularity="weekly_52",
            strategy="mip_optimal",
        )
        solve_sop_plan_via_no(bundle, config=cfg, sop_package=pkg)
    assert "granularity" in str(excinfo.value)


def test_hybrid_with_baseline_fail_closed(bundle: Any, pkg: Any) -> None:
    """拍板⑤：hybrid 下上期基线 / 冻结区 / 防抖动 fail-closed（legacy 月合计 vs NO 逐期）。"""
    cfg = SopRunConfig(
        horizon_months=HORIZON_MONTHS,
        demand_version="CONSENSUS",
        granularity="hybrid_12w_15m",
        strategy="mip_optimal",
        frozen_months=1,
        previous_plan_baseline=PreviousPlanBaseline(
            plan_id="prev_approved",
            production_qty={"LINE_1|FG_1|M01": 90.0},
            trunk_shipment_qty={"FAC_1|DC_1|FG_1|M01": 90.0},
        ),
    )
    with pytest.raises(ValueError, match="上期基线"):
        solve_sop_plan_via_no(bundle, config=cfg, sop_package=pkg)


def test_supplier_moq_hook_translates_per_edge() -> None:
    """拍板①：SupplierMoqHook 按供应边逐条翻译为 NO 的 MOQ 规则（edge_ids 作用域）。"""
    frame = pd.DataFrame(
        [
            {
                "edge_id": "SE_1",
                "supplier_id": "SUP_1",
                "factory_id": "FAC_1",
                "raw_sku_id": "RM_1",
                "min_order_qty": 120.0,
            },
            {
                "edge_id": "SE_2",
                "supplier_id": "SUP_1",
                "factory_id": "FAC_2",
                "raw_sku_id": "RM_1",
                "min_order_qty": None,
            },
        ]
    )
    edges = (
        NoSupplyEdge("SE_1", "SUP_1", "FAC_1", "RM_1", 25.0),
        NoSupplyEdge("SE_2", "SUP_1", "FAC_2", "RM_1", 26.0),
    )
    warnings: list[str] = []
    rules = _translate_supplier_moq(frame, edges, warnings)

    assert len(rules) == 1
    rule = rules[0]
    assert rule.rule_type == RULE_TYPE_MOQ
    assert rule.edge_ids == ("SE_1",)
    assert rule.site_ids == ("SUP_1",)
    assert rule.sku_ids == ("RM_1",)
    assert rule.min_qty == pytest.approx(120.0)
    assert any("采购起订量口径" in item for item in warnings)


def test_supplier_moq_hook_without_moq_adds_no_rule() -> None:
    """没有任何 min_order_qty > 0 的边时不加约束（与 legacy 行为一致），只留 warning。"""
    frame = pd.DataFrame(
        [
            {
                "edge_id": "SE_1",
                "supplier_id": "SUP_1",
                "factory_id": "FAC_1",
                "raw_sku_id": "RM_1",
                "min_order_qty": 0.0,
            }
        ]
    )
    edges = (NoSupplyEdge("SE_1", "SUP_1", "FAC_1", "RM_1", 25.0),)
    warnings: list[str] = []
    assert _translate_supplier_moq(frame, edges, warnings) == []
    assert any("没有任何 min_order_qty" in item for item in warnings)


def test_supplier_moq_hook_rejects_duplicated_edge_key() -> None:
    """同一 (供应商, 工厂, 原料) 在 NO 侧有多条边时无法忠实翻译，显式失败。"""
    frame = pd.DataFrame(
        [
            {
                "edge_id": "SE_1",
                "supplier_id": "SUP_1",
                "factory_id": "FAC_1",
                "raw_sku_id": "RM_1",
                "min_order_qty": 120.0,
            }
        ]
    )
    edges = (
        NoSupplyEdge("SE_1", "SUP_1", "FAC_1", "RM_1", 25.0),
        NoSupplyEdge("SE_1B", "SUP_1", "FAC_1", "RM_1", 26.0),
    )
    with pytest.raises(ValueError, match="无法忠实翻译"):
        _translate_supplier_moq(frame, edges, [])


def test_supplier_moq_hook_end_to_end(tmp_path: Path) -> None:
    """带起订量的案例端到端可解，且 hook 被记录为已应用。"""
    case = _write_case(tmp_path / "moq_case", min_order_qty=100.0)
    moq_bundle = load_case_scenario(case, "baseline")
    moq_pkg = build_sop_data_package(
        moq_bundle, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS"
    )
    cfg = SopRunConfig(
        horizon_months=HORIZON_MONTHS,
        demand_version="CONSENSUS",
        strategy="mip_optimal",
        allow_relax_integer_shifts=True,
        strict_hard_constraints=True,
        require_full_demand_fulfillment=True,
    )
    result = solve_sop_plan_via_no(
        moq_bundle, config=cfg, sop_package=moq_pkg, constraint_hooks=(SupplierMoqHook(),)
    )
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    # 2.5c-S3 切流：applied_hooks 改为 legacy 兼容的 dict（name = hook.name），type 保留类名
    assert [h["type"] for h in result.summary["applied_hooks"]] == ["SupplierMoqHook"]
    assert result.summary["applied_hooks"][0]["name"] == "supplier_moq_hook"
    assert any("采购起订量口径" in item for item in result.warnings)


def test_unknown_hook_fail_closed(bundle: Any, config: SopRunConfig, pkg: Any) -> None:
    class _CustomHook:
        name = "custom_hook"
        requires_mip = False

        def apply(self, ctx: Any) -> dict[str, Any]:  # pragma: no cover - 不应被调用
            return {}

    with pytest.raises(ValueError, match="未知 constraint_hook"):
        solve_sop_plan_via_no(
            bundle, config=config, sop_package=pkg, constraint_hooks=(_CustomHook(),)
        )


def test_single_source_hook_translated(bundle: Any, config: SopRunConfig, pkg: Any) -> None:
    result = solve_sop_plan_via_no(
        bundle,
        config=config,
        sop_package=pkg,
        constraint_hooks=(SingleSourceCustomerHook(sku_ids={"FG_1"}),),
    )
    assert [h["type"] for h in result.summary["applied_hooks"]] == ["SingleSourceCustomerHook"]
    assert result.summary["applied_hooks"][0]["name"] == "single_source_customer_hook"
    assert any("单源口径" in w for w in result.warnings)


def test_unknown_event_type_fail_closed(tmp_path: Path, config: SopRunConfig) -> None:
    case_dir = _write_case(
        tmp_path / "evt_unknown_type",
        events=[
            {
                "event_id": "E1",
                "name": "EVT_1",
                "event_type": "DemandSpike",
                "target_kind": "FACILITY",
                "target_object": "LINE_1",
                "new_state": "closed",
                "coefficient": 1.0,
                "occurrence_type": "Date",
                "occurrence_at": "2027-01-06T00:00:00",
                "end_at": "",
                "delay_days": 0.0,
                "trigger": "",
                "probability": 1.0,
            }
        ],
    )
    b = load_case_scenario(case_dir, "baseline")
    p = build_sop_data_package(b, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS")
    with pytest.raises(ValueError, match="未翻译的事件类型"):
        solve_sop_plan_via_no(b, config=config, sop_package=p)


def test_unknown_event_target_fail_closed(tmp_path: Path, config: SopRunConfig) -> None:
    case_dir = _write_case(tmp_path / "evt_unknown_target", events=_closed_open_pair("GHOST_1"))
    b = load_case_scenario(case_dir, "baseline")
    p = build_sop_data_package(b, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS")
    with pytest.raises(ValueError, match="无法翻译"):
        solve_sop_plan_via_no(b, config=config, sop_package=p)


def test_line_outage_translated_with_partial_sku_registration(
    tmp_path: Path, config: SopRunConfig
) -> None:
    """2.5c 拍板②：产线只登记部分 SKU 时不再 fail-closed（NO 只汇总该产线已登记 SKU）。

    断言变更登记：原 ``test_line_outage_blocked_by_no_module`` 断言「未登记 IR 全部 SKU 即
    fail-closed」，与拍板②（仅当无任何已登记 SKU 才报错）冲突，已按拍板改写。
    """
    case_dir = _write_case(tmp_path / "evt_line", events=_closed_open_pair("LINE_1"))
    b = load_case_scenario(case_dir, "baseline")
    p = build_sop_data_package(b, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS")
    result = solve_sop_plan_via_no(b, config=config, sop_package=p)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert any("停线口径" in w for w in result.warnings)


def test_line_outage_fail_closed_when_no_registered_sku(tmp_path: Path) -> None:
    """拍板②的另一半：产线无任何已登记 SKU（无产量变量）时仍 fail-closed。"""
    case_dir = _write_case(tmp_path / "evt_line_none", events=_closed_open_pair("LINE_2"))
    b = load_case_scenario(case_dir, "baseline")
    p = build_sop_data_package(b, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS")
    b.production_lines = pd.concat(
        [
            b.production_lines,
            pd.DataFrame(
                [
                    {
                        "line_id": "LINE_2",
                        "factory_id": "FAC_1",
                        "line_name": "产线 2",
                        "supported_families": "FAM_FG",
                        "daily_shift_hours": 8.0,
                        "rate_units_per_hour": 10.0,
                        "processing_cost_cny_per_unit": 15.0,
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    with pytest.raises(ValueError, match="未登记任何制造边"):
        _translate_events(b, list(p.periods_monthly))


def test_line_outage_translated_when_all_skus_registered(
    tmp_path: Path, config: SopRunConfig
) -> None:
    case_dir = _write_case(
        tmp_path / "evt_line_ok", events=_closed_open_pair("LINE_1"), raw_on_line=True
    )
    b = load_case_scenario(case_dir, "baseline")
    p = build_sop_data_package(b, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS")
    result = solve_sop_plan_via_no(b, config=config, sop_package=p)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert any("停线口径" in w for w in result.warnings)


def test_supplier_outage_translated(tmp_path: Path, config: SopRunConfig) -> None:
    case_dir = _write_case(tmp_path / "evt_sup", events=_closed_open_pair("SUP_1"))
    b = load_case_scenario(case_dir, "baseline")
    p = build_sop_data_package(b, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS")
    result = solve_sop_plan_via_no(b, config=config, sop_package=p)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")


def test_dc_closure_translated_with_stricter_warning(
    tmp_path: Path, config: SopRunConfig
) -> None:
    case_dir = _write_case(tmp_path / "evt_dc", events=_closed_open_pair("DC_1"))
    b = load_case_scenario(case_dir, "baseline")
    p = build_sop_data_package(b, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS")
    result = solve_sop_plan_via_no(b, config=config, sop_package=p)
    assert any("比 legacy 更严" in w for w in result.warnings)


# --------------------------------------------------------------------------- hybrid_12w_15m（拍板⑤）

HYBRID_MONTHS = 5


@pytest.fixture(scope="module")
def hybrid_case_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _write_case(tmp_path_factory.mktemp("no_adapter_hybrid"), months=HYBRID_MONTHS)


@pytest.fixture(scope="module")
def hybrid_bundle(hybrid_case_dir: Path) -> Any:
    return load_case_scenario(hybrid_case_dir, "baseline")


@pytest.fixture(scope="module")
def hybrid_pkg(hybrid_bundle: Any) -> Any:
    return build_sop_data_package(
        hybrid_bundle, horizon_months=HYBRID_MONTHS, demand_version="CONSENSUS"
    )


def _hybrid_config(**overrides: Any) -> SopRunConfig:
    base: dict[str, Any] = {
        "horizon_months": HYBRID_MONTHS,
        "demand_version": "CONSENSUS",
        "strategy": "mip_optimal",
        "allow_relax_integer_shifts": True,
        "strict_hard_constraints": True,
        "require_full_demand_fulfillment": True,
        "granularity": "hybrid_12w_15m",
    }
    base.update(overrides)
    return SopRunConfig(**base)


def test_hybrid_period_plan_shape(hybrid_pkg: Any) -> None:
    months = list(hybrid_pkg.periods_monthly)
    periods, bucket_month, buckets_by_month = _build_period_plan(months, "hybrid_12w_15m")
    assert [period.label for period in periods] == [
        *(f"W{index:02d}" for index in range(1, 13)),
        "M04",
        "M05",
    ]
    assert all(
        period.bucket_type == "WEEK" and period.capacity_scale == 0.25 for period in periods[:12]
    )
    assert all(
        period.bucket_type == "MONTH" and period.capacity_scale == 1.0 for period in periods[12:]
    )
    assert bucket_month["W01"] == "M01"
    assert bucket_month["W12"] == "M03"
    assert len(buckets_by_month["M01"]) == 4
    assert len(buckets_by_month["M04"]) == 1

    monthly, monthly_map, monthly_buckets = _build_period_plan(months, "monthly_18")
    assert [period.label for period in monthly] == ["M01", "M02", "M03", "M04", "M05"]
    assert monthly_map == {period.label: period.label for period in monthly}
    assert all(len(buckets) == 1 for buckets in monthly_buckets.values())


def test_hybrid_demand_uses_monthly_plan_as_truth_source(hybrid_bundle: Any, hybrid_pkg: Any) -> None:
    """2026-12-26 拍板 B2：hybrid 需求总量只取月度需求计划，明细订单不作为需求来源。

    旧断言（已登记入 S3 差异清单）：存在明细订单时逐单落桶，``len(frame) == HYBRID_MONTHS``、
    交期 ``2027-01-15..2027-05-15``、warning 含「明细订单」按真实交期落桶。
    新口径：前 3 个月按周桶天数占比拆进 W01..W12，其余月份保持月桶，全期总量守恒。
    """
    months = list(hybrid_pkg.periods_monthly)
    _, _, buckets_by_month = _build_period_plan(months, "hybrid_12w_15m")
    frame, warnings, _ = _build_demand_orders_hybrid(
        hybrid_bundle, hybrid_pkg, months, buckets_by_month
    )
    assert len(frame) == 12 + (HYBRID_MONTHS - 3)
    assert list(frame["trace_id"].str.split("|").str[1])[:12] == [
        f"W{index:02d}" for index in range(1, 13)
    ]
    plan_total = float(hybrid_pkg.monthly_demand_plan["forecast_qty"].sum())
    assert float(frame["order_qty"].sum()) == pytest.approx(plan_total, abs=1e-9)
    assert any("月度需求计划" in warning for warning in warnings)
    assert any("不作为需求来源" in warning for warning in warnings)
    assert not any("按真实交期" in warning for warning in warnings)


def test_hybrid_demand_pro_rata_by_bucket_days(hybrid_pkg: Any) -> None:
    months = list(hybrid_pkg.periods_monthly)
    _, _, buckets_by_month = _build_period_plan(months, "hybrid_12w_15m")
    fake_bundle = SimpleNamespace(sites=hybrid_pkg.bundle.sites, demand_orders=pd.DataFrame())
    frame, warnings, _ = _build_demand_orders_hybrid(
        fake_bundle, hybrid_pkg, months, buckets_by_month
    )
    assert len(frame) == 12 + (HYBRID_MONTHS - 3)
    january = frame[frame["customer_due_at"].str.startswith("2027-01")]
    assert len(january) == 4
    assert float(january["order_qty"].sum()) == pytest.approx(80.0, abs=1e-9)
    days = [period_days_of(bucket) for bucket in buckets_by_month["M01"]]
    total_days = float(sum(days))
    for qty, day_count in zip(january["order_qty"], days, strict=True):
        assert float(qty) == pytest.approx(80.0 * day_count / total_days, abs=1e-9)
    assert any("周桶天数" in warning for warning in warnings)


def test_hybrid_firm_orders_expanded_per_bucket(hybrid_pkg: Any) -> None:
    months = list(hybrid_pkg.periods_monthly)
    _, _, buckets_by_month = _build_period_plan(months, "hybrid_12w_15m")
    cfg = _hybrid_config(
        firm_work_orders=[
            FirmWorkOrderLock(line_id="LINE_1", sku_id="FG_1", period_id="M01", firm_qty=60.0)
        ]
    )
    rows = _expand_firm_orders(cfg, buckets_by_month)
    assert [row["period_id"] for row in rows] == ["W01", "W02", "W03", "W04"]
    assert all(row["firm_qty"] == pytest.approx(15.0) for row in rows)

    cfg_month = _hybrid_config(
        firm_work_orders=[
            FirmWorkOrderLock(line_id="LINE_1", sku_id="FG_1", period_id="M04", firm_qty=60.0)
        ]
    )
    rows_month = _expand_firm_orders(cfg_month, buckets_by_month)
    assert len(rows_month) == 1
    assert rows_month[0]["firm_qty"] == pytest.approx(60.0)

    cfg_unknown = _hybrid_config(
        firm_work_orders=[
            FirmWorkOrderLock(line_id="LINE_1", sku_id="FG_1", period_id="M09", firm_qty=60.0)
        ]
    )
    with pytest.raises(ValueError, match="不在规划期内"):
        _expand_firm_orders(cfg_unknown, buckets_by_month)


def test_hybrid_shift_tiers_expanded_to_week_labels(hybrid_pkg: Any) -> None:
    months = list(hybrid_pkg.periods_monthly)
    _, _, buckets_by_month = _build_period_plan(months, "hybrid_12w_15m")
    tiers = pd.DataFrame(
        [
            {"line_id": "LINE_1", "period_id": "DEFAULT", "calibrated_effective_cap_ratio": 0.94},
            {"line_id": "LINE_1", "period_id": "M01", "calibrated_effective_cap_ratio": 0.80},
            {"line_id": "LINE_1", "period_id": "M04", "calibrated_effective_cap_ratio": 0.70},
        ]
    )
    expanded = _expand_shift_tiers(tiers, buckets_by_month)
    labels = list(expanded["period_id"])
    assert labels.count("DEFAULT") == 1
    assert [label for label in labels if label.startswith("W")] == [
        f"W{index:02d}" for index in range(1, 5)
    ]
    assert "M04" in labels
    week_ratio = expanded[expanded["period_id"] == "W01"]["calibrated_effective_cap_ratio"].iloc[0]
    assert week_ratio == pytest.approx(0.80)


def test_rollup_frame_monthly_semantics() -> None:
    bucket_month = {"W01": "M01", "W02": "M01", "M02": "M02"}
    bucket_order = {"W01": 0, "W02": 1, "M02": 2}
    scales = {"W01": 0.25, "W02": 0.25, "M02": 1.0}
    warnings: list[str] = []

    inventory = pd.DataFrame(
        [
            {"site_id": "DC_1", "sku_id": "FG_1", "period": "W01", "beginning_qty": 0.0, "ending_qty": 10.0, "holding_cost_cny_per_unit": 1.0, "holding_cost_cny": 2.0},
            {"site_id": "DC_1", "sku_id": "FG_1", "period": "W02", "beginning_qty": 10.0, "ending_qty": 25.0, "holding_cost_cny_per_unit": 1.0, "holding_cost_cny": 3.0},
        ]
    )
    rolled_inventory = _rollup_frame(
        "inventory", inventory, bucket_month, bucket_order, scales, warnings
    )
    row = rolled_inventory.iloc[0]
    assert row["period"] == "M01"
    assert row["beginning_qty"] == pytest.approx(0.0)
    assert row["ending_qty"] == pytest.approx(25.0)
    assert row["holding_cost_cny"] == pytest.approx(5.0)

    production_load = pd.DataFrame(
        [
            {"factory_id": "FAC_1", "line_id": "LINE_1", "period": "W01", "base_cap_hours": 10.0, "effective_total_cap_hours": 12.0, "used_hours": 8.0, "extra_shifts": 1.0, "overtime_hours": 2.0, "utilization_ratio": 0.8},
            {"factory_id": "FAC_1", "line_id": "LINE_1", "period": "W02", "base_cap_hours": 10.0, "effective_total_cap_hours": 12.0, "used_hours": 6.0, "extra_shifts": 0.0, "overtime_hours": 1.0, "utilization_ratio": 0.6},
        ]
    )
    rolled_load = _rollup_frame(
        "production_load", production_load, bucket_month, bucket_order, scales, warnings
    )
    load_row = rolled_load.iloc[0]
    assert load_row["period"] == "M01"
    assert load_row["base_cap_hours"] == pytest.approx(20.0)
    assert load_row["used_hours"] == pytest.approx(14.0)
    assert load_row["overtime_hours"] == pytest.approx(3.0)
    # 增班按桶 capacity_scale 折算后求和（与 NO 目标项口径一致）
    assert load_row["extra_shifts"] == pytest.approx(0.25)
    assert load_row["utilization_ratio"] == pytest.approx(14.0 / 20.0)

    warehouse_load = pd.DataFrame(
        [
            {"site_id": "DC_1", "period": "W01", "own_cap_pallets": 100.0, "peak_factor": 1.15, "peak_pallets": 40.0, "overflow_pallets": 4.0, "inbound_pallets": 10.0, "outbound_pallets": 8.0, "inbound_cost_cny": 1.0, "outbound_cost_cny": 2.0},
            {"site_id": "DC_1", "period": "W02", "own_cap_pallets": 100.0, "peak_factor": 1.15, "peak_pallets": 55.0, "overflow_pallets": 8.0, "inbound_pallets": 6.0, "outbound_pallets": 5.0, "inbound_cost_cny": 3.0, "outbound_cost_cny": 4.0},
        ]
    )
    rolled_warehouse = _rollup_frame(
        "warehouse_load", warehouse_load, bucket_month, bucket_order, scales, warnings
    )
    warehouse_row = rolled_warehouse.iloc[0]
    assert warehouse_row["peak_pallets"] == pytest.approx(55.0)
    assert warehouse_row["overflow_pallets"] == pytest.approx(3.0)
    assert warehouse_row["inbound_pallets"] == pytest.approx(16.0)
    assert warehouse_row["outbound_pallets"] == pytest.approx(13.0)
    assert warehouse_row["inbound_cost_cny"] == pytest.approx(4.0)
    assert warehouse_row["own_cap_pallets"] == pytest.approx(100.0)


def test_hybrid_end_to_end_monthly_ledgers(hybrid_bundle: Any, hybrid_pkg: Any) -> None:
    result = solve_sop_plan_via_no(hybrid_bundle, config=_hybrid_config(), sop_package=hybrid_pkg)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert result.granularity == "hybrid_12w_15m"

    pnl = result.monthly_pnl_df
    assert list(pnl["period_id"]) == ["M01", "M02", "M03", "M04", "M05"]
    plan_total = float(hybrid_pkg.monthly_demand_plan["forecast_qty"].sum())
    assert float(pnl["demand_qty"].sum()) == pytest.approx(plan_total, abs=1e-6)

    detail = result.summary["weekly_bucket_detail"]
    assert len(detail) == 12
    assert {row["month_id"] for row in detail} == {"M01", "M02", "M03"}
    weekly_demand = sum(float(row["demand_qty"]) for row in detail)
    first_quarter = float(pnl[pnl["period_id"].isin(["M01", "M02", "M03"])]["demand_qty"].sum())
    assert weekly_demand == pytest.approx(first_quarter, abs=1e-3)

    joined = "\n".join(result.warnings)
    assert "hybrid 口径" in joined
    assert "weekly_bucket_detail" in joined


def test_monthly_granularity_has_empty_weekly_detail(adapted: Any) -> None:
    assert adapted.summary["weekly_bucket_detail"] == []
