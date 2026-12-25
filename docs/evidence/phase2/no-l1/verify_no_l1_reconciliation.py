"""NO-L1 与旧 S&OP 求解链（engine/sop/planner.py）的双引擎并行对账。

同一套输入（同一个 ``CaseBundle``）分别喂给：

* 旧链：``build_sop_data_package`` + ``solve_sop_plan``（策略 D · MIP 联合全局最优）；
* NO-L1：``compile_no_model_input`` + ``attach_no_l1`` + ``run_no_plan``。

对账口径：

* 期间：旧链按自然月（M01..M03），NO 按 30 天桶（P1..P3）；需求统一落在各月 15 日，
  使两条链的期间一一对应。
* 持货：NO 默认 ÷365（精确日历年口径）；另跑一次 ``holding_day_count_basis=360``
  与旧链「年费率 × 货值 ÷ 12」逐项等价，用于验证显式口径配置。
* 结构性差异（旧链独有或口径不同）在报告中逐项标注，不做静默抹平。

运行：``python docs/evidence/phase2/no-l1/verify_no_l1_reconciliation.py``
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from engine.no.compiler import compile_no_model_input
from engine.no.compiler_l1 import attach_no_l1
from engine.no.contracts import NoRunConfig
from engine.no.kernel import run_no_plan
from engine.scenario_loader import load_case_scenario
from engine.sop import SopRunConfig, build_sop_data_package, solve_sop_plan

EVIDENCE_DIR = Path(__file__).resolve().parent
CASE_DIR = EVIDENCE_DIR / "case"
HORIZON_MONTHS = 3
START_DATE = date(2027, 1, 1)
PERIOD_MAP = {"M01": "P1", "M02": "P2", "M03": "P3"}
REVERSE_PERIOD_MAP = {v: k for k, v in PERIOD_MAP.items()}

# 旧链采购单价在 supply_edges.unit_cost_cny 之上固定叠加的入厂物流附加（元/件）
LEGACY_INBOUND_SURCHARGE_CNY = 1.5


# ---------------------------------------------------------------- 案例构造


def _write_case() -> None:
    base = CASE_DIR / "base"
    base.mkdir(parents=True, exist_ok=True)
    (CASE_DIR / "scenarios").mkdir(parents=True, exist_ok=True)

    manifest = {
        "case_id": "no_l1_reconciliation_3m",
        "description": "NO-L1 与旧 S&OP 双引擎并行对账受控案例（3 个月 / 1 厂 1 线 1 仓 1 客户）",
        "scenario_version": "3.4.3",
        "scenario_type": "NO",
        "horizon_start": "2027-01-01T00:00:00",
        "horizon_weeks": 13,
        "timezone": "Asia/Shanghai",
        "currency": "CNY",
        "default_country": "China",
        "strict_graph_mode": False,
    }
    (CASE_DIR / "case.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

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

    pd.DataFrame(
        [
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
    ).to_csv(base / "supply_edges.csv", index=False)

    pd.DataFrame(
        [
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
    ).to_csv(base / "manufacturing_edges.csv", index=False)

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

    demand_rows = [
        {"trace_id": "T1", "customer_id": "CUST_1", "sku_id": "FG_1", "order_qty": 80.0, "order_created_at": "2027-01-01", "customer_due_at": "2027-01-15"},
        {"trace_id": "T2", "customer_id": "CUST_1", "sku_id": "FG_1", "order_qty": 140.0, "order_created_at": "2027-01-01", "customer_due_at": "2027-02-15"},
        {"trace_id": "T3", "customer_id": "CUST_1", "sku_id": "FG_1", "order_qty": 100.0, "order_created_at": "2027-01-01", "customer_due_at": "2027-03-15"},
    ]
    pd.DataFrame(demand_rows).to_csv(base / "customer_demand_orders.csv", index=False)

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
            {"demand_version": "CONSENSUS", "period_id": "M01", "customer_or_region_id": "CUST_1", "dc_id": "DC_1", "sku_id": "FG_1", "forecast_qty": 80.0, "locked_qty": 0.0, "unit_selling_price_cny": 0.0},
            {"demand_version": "CONSENSUS", "period_id": "M02", "customer_or_region_id": "CUST_1", "dc_id": "DC_1", "sku_id": "FG_1", "forecast_qty": 140.0, "locked_qty": 0.0, "unit_selling_price_cny": 0.0},
            {"demand_version": "CONSENSUS", "period_id": "M03", "customer_or_region_id": "CUST_1", "dc_id": "DC_1", "sku_id": "FG_1", "forecast_qty": 100.0, "locked_qty": 0.0, "unit_selling_price_cny": 0.0},
        ]
    ).to_csv(base / "monthly_demand_plan.csv", index=False)


# ---------------------------------------------------------------- 运行


def _run_legacy(bundle: Any) -> Any:
    pkg = build_sop_data_package(bundle, horizon_months=HORIZON_MONTHS, demand_version="CONSENSUS")
    config = SopRunConfig(
        horizon_months=HORIZON_MONTHS,
        granularity="monthly_18",
        strategy="mip_optimal",
        allow_relax_integer_shifts=True,
        strict_hard_constraints=True,
        require_full_demand_fulfillment=True,
    )
    return solve_sop_plan(bundle, config=config, sop_package=pkg)


def _run_no(bundle: Any, *, holding_day_count_basis: float) -> tuple[Any, Any]:
    config = NoRunConfig(
        period_days=30,
        num_periods=HORIZON_MONTHS,
        start_date=START_DATE,
        integer_shifts=False,
        holding_day_count_basis=holding_day_count_basis,
    )
    model_input = attach_no_l1(
        compile_no_model_input(bundle, config), bundle, period_id_map=PERIOD_MAP
    )
    return model_input, run_no_plan(model_input, config)


# ---------------------------------------------------------------- 提取


def _records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    if frame is None or frame.empty:
        return []
    return json.loads(frame.to_json(orient="records"))


def _legacy_payload(result: Any) -> dict[str, Any]:
    return {
        "solver": result.solver_name,
        "status": result.solver_status,
        "elapsed_seconds": result.elapsed_seconds,
        "summary": {
            key: result.summary.get(key)
            for key in (
                "total_demand_qty",
                "total_delivered_qty",
                "total_shortage_qty",
                "fill_rate",
                "total_cost_cny",
                "gross_margin_cny",
            )
        },
        "cost_breakdown_cny": result.cost_breakdown_cny,
        "production": _records(result.plan_production_df),
        "shipment": _records(result.plan_shipment_df),
        "production_load": _records(result.production_load_df),
        "warehouse_load": _records(result.warehouse_load_df),
        "transport_load": _records(result.transport_load_df),
        "monthly_pnl": _records(result.monthly_pnl_df),
    }


def _no_payload(result: Any) -> dict[str, Any]:
    return {
        "solver": result.solver,
        "status": result.status,
        "is_mip": result.is_mip,
        "elapsed_seconds": result.elapsed_seconds,
        "objective_total": result.objective_total,
        "objective_check_delta": result.objective_check_delta,
        "cost_breakdown": result.cost_breakdown,
        "kpi_publishable": result.kpi_publishable,
        "kpi_gate_reason": result.kpi_gate_reason,
        "modules": list(result.modules),
        "assumptions": list(result.assumptions),
        "warnings": list(result.warnings),
        "input_fingerprint": result.input_fingerprint,
        "output_fingerprint": result.output_fingerprint,
        "tables": {name: _records(frame) for name, frame in sorted(result.tables.items())},
    }


def _no_table(result: Any, name: str) -> pd.DataFrame:
    frame = result.tables.get(name)
    return frame if frame is not None else pd.DataFrame()


def _legacy_production_by_period(result: Any) -> dict[str, float]:
    frame = result.plan_production_df
    if frame.empty:
        return {}
    grouped = frame.groupby("period_id")["planned_qty"].sum()
    return {str(k): float(v) for k, v in grouped.items()}


def _no_production_by_period(result: Any) -> dict[str, float]:
    frame = _no_table(result, "production")
    if frame.empty:
        return {}
    grouped = frame.groupby("period")["qty"].sum()
    return {REVERSE_PERIOD_MAP.get(str(k), str(k)): float(v) for k, v in grouped.items()}


def _legacy_trunk_by_period(result: Any) -> dict[str, float]:
    frame = result.plan_shipment_df
    if frame.empty:
        return {}
    grouped = frame.groupby("period_id")["planned_qty"].sum()
    return {str(k): float(v) for k, v in grouped.items()}


def _no_trunk_by_period(result: Any) -> dict[str, float]:
    frame = _no_table(result, "flows")
    if frame.empty:
        return {}
    trunk = frame[(frame["origin_site_id"] == "FAC_1") & (frame["dest_site_id"] == "DC_1")]
    grouped = trunk.groupby("period")["qty"].sum()
    return {REVERSE_PERIOD_MAP.get(str(k), str(k)): float(v) for k, v in grouped.items()}


def _legacy_delivered_by_period(result: Any) -> dict[str, float]:
    frame = result.monthly_pnl_df
    if frame.empty:
        return {}
    return {str(r["period_id"]): float(r["delivered_qty"]) for _, r in frame.iterrows()}


def _no_delivered_by_period(result: Any) -> dict[str, float]:
    frame = _no_table(result, "demand")
    if frame.empty:
        return {}
    grouped = frame.groupby("period")["delivered_qty"].sum()
    return {REVERSE_PERIOD_MAP.get(str(k), str(k)): float(v) for k, v in grouped.items()}


def _legacy_pool_by_period(result: Any) -> dict[str, dict[str, float]]:
    frame = result.transport_load_df
    if frame.empty:
        return {}
    out: dict[str, dict[str, float]] = {}
    for _, row in frame.iterrows():
        key = f"{row['pool_id']}|{row['period_id']}"
        out[key] = {
            "contract": float(row["contract_used_pallets"]),
            "spot": float(row["spot_used_pallets"]),
        }
    return out


def _no_pool_by_period(result: Any) -> dict[str, dict[str, float]]:
    frame = _no_table(result, "transport_load")
    if frame.empty:
        return {}
    out: dict[str, dict[str, float]] = {}
    for _, row in frame.iterrows():
        key = f"{row['pool_id']}|{REVERSE_PERIOD_MAP.get(str(row['period']), str(row['period']))}"
        out[key] = {
            "contract": float(row["contract_pallets"]),
            "spot": float(row["spot_pallets"]),
        }
    return out


def _legacy_peak_by_period(result: Any) -> dict[str, float]:
    frame = result.warehouse_load_df
    if frame.empty:
        return {}
    return {
        f"{row['site_id']}|{row['period_id']}": float(row["peak_stored_pallets"])
        for _, row in frame.iterrows()
    }


def _no_peak_by_period(result: Any) -> dict[str, float]:
    frame = _no_table(result, "warehouse_load")
    if frame.empty:
        return {}
    return {
        f"{row['site_id']}|{REVERSE_PERIOD_MAP.get(str(row['period']), str(row['period']))}": float(
            row["peak_pallets"]
        )
        for _, row in frame.iterrows()
    }


def _legacy_line_load(result: Any) -> dict[str, dict[str, float]]:
    frame = result.production_load_df
    if frame.empty:
        return {}
    return {
        f"{row['line_id']}|{row['period_id']}": {
            "base_cap_hours": float(row["base_cap_hours"]),
            "used_hours": float(row["used_hours"]),
            "extra_shifts": float(row["extra_shifts"]),
            "overtime_hours": float(row["overtime_hours"]),
            "subcontract_qty": float(row["subcontract_qty"]),
        }
        for _, row in frame.iterrows()
    }


def _no_line_load(result: Any) -> dict[str, dict[str, float]]:
    frame = _no_table(result, "production_load")
    if frame.empty:
        return {}
    return {
        f"{row['line_id']}|{REVERSE_PERIOD_MAP.get(str(row['period']), str(row['period']))}": {
            "base_cap_hours": float(row["base_cap_hours"]),
            "used_hours": float(row["used_hours"]),
            "extra_shifts": float(row["extra_shifts"]),
            "overtime_hours": float(row["overtime_hours"]),
            "subcontract_qty": 0.0,
        }
        for _, row in frame.iterrows()
    }


def _no_subcontract_by_period(result: Any) -> dict[str, float]:
    frame = _no_table(result, "subcontract")
    if frame.empty:
        return {}
    grouped = frame.groupby("period")["qty"].sum()
    return {REVERSE_PERIOD_MAP.get(str(k), str(k)): float(v) for k, v in grouped.items()}


def _holding_unit_costs(result: Any) -> dict[str, float]:
    frame = _no_table(result, "inventory")
    if frame.empty:
        return {}
    first = frame.drop_duplicates(subset=["site_id", "sku_id"])
    return {
        f"{row['site_id']}|{row['sku_id']}": float(row["holding_cost_cny_per_unit"])
        for _, row in first.iterrows()
    }


def _no_purchase_qty(result: Any) -> float:
    frame = _no_table(result, "purchase")
    return float(frame["qty"].sum()) if not frame.empty else 0.0


def _no_factory_outbound_handling(result: Any) -> float:
    frame = _no_table(result, "warehouse_load")
    if frame.empty:
        return 0.0
    fac = frame[frame["site_id"] == "FAC_1"]
    return float(fac["outbound_cost_cny"].sum())


def _compare(legacy: Any, no360: Any, no365: Any) -> dict[str, Any]:
    legacy_cost = legacy.cost_breakdown_cny
    no360_cost = no360.cost_breakdown
    no365_cost = no365.cost_breakdown

    purchase_qty = _no_purchase_qty(no360)
    legacy_procurement_adjustment = purchase_qty * LEGACY_INBOUND_SURCHARGE_CNY
    factory_outbound = _no_factory_outbound_handling(no360)

    def _sum(cost: dict[str, float], *keys: str) -> float:
        return sum(float(cost.get(key, 0.0)) for key in keys)

    cost_rows = [
        {
            "item": "采购成本",
            "legacy": float(legacy_cost["procurement_cost_cny"]),
            "no_360": float(no360_cost.get("采购成本", 0.0)),
            "no_365": float(no365_cost.get("采购成本", 0.0)),
            "note": f"旧链在供应边单价之上固定叠加 {LEGACY_INBOUND_SURCHARGE_CNY} 元/件入厂物流附加；"
            f"本次采购量 {purchase_qty:g} 件，对应差额 {legacy_procurement_adjustment:,.2f} 元。",
        },
        {
            "item": "生产成本",
            "legacy": float(legacy_cost["manufacturing_cost_cny"]),
            "no_360": float(no360_cost.get("生产成本", 0.0)),
            "no_365": float(no365_cost.get("生产成本", 0.0)),
            "note": "同为制造资质边 × 加工单价；旧链 BACKUP 边另加 0.01×priority_rank 优先序微调（本例无 BACKUP）。",
        },
        {
            "item": "增开班次 + 加班",
            "legacy": float(legacy_cost["extra_shift_and_overtime_cny"]),
            "no_360": _sum(no360_cost, "增开班次成本", "加班成本"),
            "no_365": _sum(no365_cost, "增开班次成本", "加班成本"),
            "note": "旧链把增班固定费与加班费合并为一个科目；NO 分列。",
        },
        {
            "item": "委外加工",
            "legacy": float(legacy_cost["subcontract_cost_cny"]),
            "no_360": float(no360_cost.get("委外加工成本", 0.0)),
            "no_365": float(no365_cost.get("委外加工成本", 0.0)),
            "note": "单件成本口径相同（工厂平均加工 + 平均溢价 + BOM 物料估算），"
            f"仅物料估算中旧链多计 {LEGACY_INBOUND_SURCHARGE_CNY} 元/件的入厂物流附加。",
        },
        {
            "item": "持货 + 装卸",
            "legacy": float(legacy_cost["holding_and_handling_cny"]),
            "no_360": _sum(no360_cost, "持货成本", "入库装卸成本", "出库装卸成本"),
            "no_365": _sum(no365_cost, "持货成本", "入库装卸成本", "出库装卸成本"),
            "note": f"旧链不计提工厂出库装卸费（NO 本例计 {factory_outbound:,.2f} 元）；"
            "旧链持货按「年费率×货值÷12」并带下限（工厂成品 0.2 / 原料 0.08 / 仓成品 0.3 元/件·月），"
            "NO 按显式年化口径且不设下限。",
        },
        {
            "item": "外租溢流仓",
            "legacy": float(legacy_cost["overflow_warehouse_rent_cny"]),
            "no_360": float(no360_cost.get("外租溢流仓成本", 0.0)),
            "no_365": float(no365_cost.get("外租溢流仓成本", 0.0)),
            "note": "同为「托盘 × 月」计价；本例自有库容未触发溢流。",
        },
        {
            "item": "长协运力",
            "legacy": float(legacy_cost["contract_transport_cny"]),
            "no_360": float(no360_cost.get("长协运力成本", 0.0)),
            "no_365": float(no365_cost.get("长协运力成本", 0.0)),
            "note": "同为「流量 ÷（每托件数 × 装载率）」折算托盘后按池单价计价。",
        },
        {
            "item": "现货外协运力",
            "legacy": float(legacy_cost["spot_transport_cny"]),
            "no_360": float(no360_cost.get("现货外协运力成本", 0.0)),
            "no_365": float(no365_cost.get("现货外协运力成本", 0.0)),
            "note": "同口径。",
        },
    ]
    legacy_total = float(sum(legacy_cost.values()))
    no360_total = float(no360.objective_total)
    no365_total = float(no365.objective_total)

    holding_legacy_unit = {
        "FAC_1|RM_1": 0.20 * 25.0 / 12.0,
        "FAC_1|FG_1": 0.20 * 120.0 / 12.0,
        "DC_1|FG_1": 0.20 * 120.0 / 12.0,
    }
    holding_no360 = _holding_unit_costs(no360)
    holding_no365 = _holding_unit_costs(no365)

    no360_holding = float(no360_cost.get("持货成本", 0.0))
    no365_holding = float(no365_cost.get("持货成本", 0.0))
    no360_handling = _sum(no360_cost, "入库装卸成本", "出库装卸成本")
    legacy_holding_and_handling = float(legacy_cost["holding_and_handling_cny"])

    def _max_abs_diff(left: dict[str, float], right: dict[str, float]) -> float:
        keys = set(left) | set(right)
        return max((abs(float(left.get(k, 0.0)) - float(right.get(k, 0.0))) for k in keys), default=0.0)

    checks = {
        "production_by_period_max_abs_diff": _max_abs_diff(
            _legacy_production_by_period(legacy), _no_production_by_period(no360)
        ),
        "delivered_by_period_max_abs_diff": _max_abs_diff(
            _legacy_delivered_by_period(legacy), _no_delivered_by_period(no360)
        ),
        "trunk_total_abs_diff": abs(
            sum(_legacy_trunk_by_period(legacy).values()) - sum(_no_trunk_by_period(no360).values())
        ),
        "line_used_hours_max_abs_diff": max(
            (
                abs(
                    float(_legacy_line_load(legacy).get(key, {}).get("used_hours", 0.0))
                    - float(_no_line_load(no360).get(key, {}).get("used_hours", 0.0))
                )
                for key in set(_legacy_line_load(legacy)) | set(_no_line_load(no360))
            ),
            default=0.0,
        ),
        "pool_contract_total_abs_diff": abs(
            sum(v["contract"] for v in _legacy_pool_by_period(legacy).values())
            - sum(v["contract"] for v in _no_pool_by_period(no360).values())
        ),
        "pool_spot_total_abs_diff": abs(
            sum(v["spot"] for v in _legacy_pool_by_period(legacy).values())
            - sum(v["spot"] for v in _no_pool_by_period(no360).values())
        ),
        "holding_plus_handling_excl_factory_outbound_abs_diff": abs(
            (no360_holding + no360_handling - factory_outbound) - legacy_holding_and_handling
        ),
        "holding_unit_cost_basis360_vs_legacy_monthly_max_abs_diff": max(
            abs(float(holding_no360.get(key, 0.0)) - value) for key, value in holding_legacy_unit.items()
        ),
        "holding_basis365_vs_360_factor_abs_diff": abs(
            no365_holding - no360_holding * (360.0 / 365.0)
        ),
    }

    return {
        "cost": cost_rows,
        "total": {
            "legacy_total_cost_cny": legacy_total,
            "no_360_objective": no360_total,
            "no_365_objective": no365_total,
            "delta_no360_vs_legacy": no360_total - legacy_total,
            "explained_legacy_procurement_surcharge": legacy_procurement_adjustment,
            "explained_no_factory_outbound_handling": factory_outbound,
            "residual_after_explanations": (
                (no360_total - legacy_total) + legacy_procurement_adjustment - factory_outbound
            ),
        },
        "checks": checks,
        "production": {
            "legacy": _legacy_production_by_period(legacy),
            "no_360": _no_production_by_period(no360),
            "no_365": _no_production_by_period(no365),
        },
        "trunk_shipment": {
            "legacy": _legacy_trunk_by_period(legacy),
            "no_360": _no_trunk_by_period(no360),
            "no_365": _no_trunk_by_period(no365),
        },
        "delivered": {
            "legacy": _legacy_delivered_by_period(legacy),
            "no_360": _no_delivered_by_period(no360),
            "no_365": _no_delivered_by_period(no365),
        },
        "line_load": {
            "legacy": _legacy_line_load(legacy),
            "no_360": _no_line_load(no360),
            "subcontract_no_360": _no_subcontract_by_period(no360),
        },
        "warehouse_peak_pallets": {
            "legacy": _legacy_peak_by_period(legacy),
            "no_360": _no_peak_by_period(no360),
            "no_365": _no_peak_by_period(no365),
        },
        "transport_pools": {
            "legacy": _legacy_pool_by_period(legacy),
            "no_360": _no_pool_by_period(no360),
            "no_365": _no_pool_by_period(no365),
        },
        "holding_unit_cost": {
            "legacy_monthly_formula": holding_legacy_unit,
            "no_360": holding_no360,
            "no_365": holding_no365,
            "basis_ratio_365_vs_360": 360.0 / 365.0,
        },
    }


def main() -> None:
    _write_case()
    bundle = load_case_scenario(CASE_DIR, "baseline")

    legacy = _run_legacy(bundle)
    _model_input, no360 = _run_no(bundle, holding_day_count_basis=360.0)
    _model_input365, no365 = _run_no(bundle, holding_day_count_basis=365.0)

    payload = {
        "case_dir": str(CASE_DIR),
        "period_map": PERIOD_MAP,
        "legacy": _legacy_payload(legacy),
        "no_360": _no_payload(no360),
        "no_365": _no_payload(no365),
        "comparison": _compare(legacy, no360, no365),
    }
    out_path = EVIDENCE_DIR / "reconciliation.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"legacy status={legacy.solver_status} total_cost={sum(legacy.cost_breakdown_cny.values()):,.2f}")
    print(f"no(360) status={no360.status} objective={no360.objective_total:,.2f} publishable={no360.kpi_publishable}")
    print(f"no(365) status={no365.status} objective={no365.objective_total:,.2f} publishable={no365.kpi_publishable}")
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
