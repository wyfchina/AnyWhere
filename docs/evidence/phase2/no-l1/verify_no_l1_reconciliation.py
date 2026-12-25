"""NO-L1 只跑 NO 侧、对照已锁定 ``reconciliation.json`` 基线的回归核对。

2.5c-S4 起 ``engine/sop/planner.py`` 已退场，本脚本不再跑双引擎：

* 只跑 NO-L1：``compile_no_model_input`` + ``attach_no_l1`` + ``run_no_plan``，
  分别以 ``holding_day_count_basis=360`` 与 ``365`` 各跑一次；
* 对照**已锁定**的 ``reconciliation.json``（含 legacy 侧与 comparison 段，只读、不重写）
  中 ``no_360`` / ``no_365`` 两段，逐项核对数值零漂移；
* 结构漂移（指纹 / 假设 / warnings）单独披露：B1 封堵 L0 免费无限供给后供应商站点
  由 SOURCE 降级为中转并追加一条假设行，属**预期**漂移；
* 核对结果另存为 ``reconciliation-no-only-verify.json``；数值超容差时退出码为 1。

对账口径（沿用锁定基线）：

* 期间：NO 按 30 天桶（P1..P3），与旧链自然月（M01..M03）一一对应；
* 持货：默认 ÷365（精确日历年口径），另跑一次 ÷360 验证显式口径配置。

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

EVIDENCE_DIR = Path(__file__).resolve().parent
CASE_DIR = EVIDENCE_DIR / "case"
HORIZON_MONTHS = 3
START_DATE = date(2027, 1, 1)
PERIOD_MAP = {"M01": "P1", "M02": "P2", "M03": "P3"}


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
#
# 2.5c-S4：`engine/sop/planner.py` 已退场，本脚本不再跑双引擎，改为
# 「只跑 NO 侧 + 对照已锁定的 reconciliation.json 基线」。
# 锁定基线（含 legacy 侧与 comparison 段）**只读、不重写**；本次核对结果另存为
# reconciliation-no-only-verify.json。

LOCKED_BASELINE = EVIDENCE_DIR / "reconciliation.json"
VERIFY_OUT = EVIDENCE_DIR / "reconciliation-no-only-verify.json"
NUMERIC_TOL = 1e-6

STRUCTURAL_DRIFT_NOTE = (
    "B1（封堵 L0 免费无限供给）会在供应商站点以 SOURCE 节点出现在 IR 中时改动其角色并追加一条"
    "假设行，因此指纹 / 假设相对锁定基线可能出现**预期**漂移。本脚本对数值（目标值、成本科目、"
    "各表数值）做零漂移核对，并把指纹 / 假设 / warnings / modules 的实际差异如实披露；"
    "本案例供应商 SUP_1 无任何出向车道、未触发降级，故锁定基线被逐字复现。"
)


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


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _row_identity(row: dict[str, Any]) -> str:
    return json.dumps(
        {k: v for k, v in row.items() if not _is_number(v)},
        sort_keys=True,
        ensure_ascii=False,
    )


def _rows_diff(locked_rows: list[dict[str, Any]], current_rows: list[dict[str, Any]]) -> dict[str, Any]:
    left = sorted(locked_rows or [], key=_row_identity)
    right = sorted(current_rows or [], key=_row_identity)
    if len(left) != len(right):
        return {
            "ok": False,
            "reason": "row_count",
            "locked_rows": len(left),
            "current_rows": len(right),
        }
    max_abs_diff = 0.0
    text_mismatch: list[dict[str, Any]] = []
    for lrow, crow in zip(left, right):
        for key in sorted(set(lrow) | set(crow)):
            lvalue, cvalue = lrow.get(key), crow.get(key)
            if _is_number(lvalue) and _is_number(cvalue):
                max_abs_diff = max(max_abs_diff, abs(float(lvalue) - float(cvalue)))
            elif lvalue != cvalue:
                text_mismatch.append({"key": key, "locked": lvalue, "current": cvalue})
    return {
        "ok": max_abs_diff <= NUMERIC_TOL and not text_mismatch,
        "max_abs_diff": max_abs_diff,
        "text_mismatch": text_mismatch[:20],
    }


def _scalar_diff(locked_value: Any, current_value: Any) -> dict[str, Any]:
    if _is_number(locked_value) and _is_number(current_value):
        diff = abs(float(locked_value) - float(current_value))
        return {
            "locked": locked_value,
            "current": current_value,
            "abs_diff": diff,
            "ok": diff <= NUMERIC_TOL,
        }
    return {
        "locked": locked_value,
        "current": current_value,
        "ok": locked_value == current_value,
    }


def _numeric_checks(locked: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    checks: dict[str, Any] = {
        "status": _scalar_diff(locked.get("status"), current.get("status")),
        "is_mip": _scalar_diff(locked.get("is_mip"), current.get("is_mip")),
        "kpi_publishable": _scalar_diff(
            locked.get("kpi_publishable"), current.get("kpi_publishable")
        ),
        "objective_total": _scalar_diff(
            locked.get("objective_total"), current.get("objective_total")
        ),
        "objective_check_delta": _scalar_diff(
            locked.get("objective_check_delta"), current.get("objective_check_delta")
        ),
    }

    locked_cost = locked.get("cost_breakdown") or {}
    current_cost = current.get("cost_breakdown") or {}
    checks["cost_breakdown"] = {
        key: _scalar_diff(locked_cost.get(key, 0.0), current_cost.get(key, 0.0))
        for key in sorted(set(locked_cost) | set(current_cost))
    }

    locked_tables = locked.get("tables") or {}
    current_tables = current.get("tables") or {}
    checks["tables"] = {
        name: _rows_diff(locked_tables.get(name, []), current_tables.get(name, []))
        for name in sorted(set(locked_tables) | set(current_tables))
    }
    return checks


def _all_ok(node: Any) -> bool:
    if isinstance(node, dict):
        if "ok" in node and not isinstance(node["ok"], dict):
            if not node["ok"]:
                return False
        return all(_all_ok(value) for key, value in node.items() if key != "ok")
    return True


def _line_diff(locked_lines: list[str], current_lines: list[str]) -> dict[str, list[str]]:
    locked_set = list(locked_lines or [])
    current_set = list(current_lines or [])
    return {
        "added": [line for line in current_set if line not in locked_set],
        "removed": [line for line in locked_set if line not in current_set],
    }


def _structural_drift(locked: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    return {
        "note": STRUCTURAL_DRIFT_NOTE,
        "solver": {"locked": locked.get("solver"), "current": current.get("solver")},
        "input_fingerprint": {
            "locked": locked.get("input_fingerprint"),
            "current": current.get("input_fingerprint"),
            "identical": locked.get("input_fingerprint") == current.get("input_fingerprint"),
        },
        "output_fingerprint": {
            "locked": locked.get("output_fingerprint"),
            "current": current.get("output_fingerprint"),
            "identical": locked.get("output_fingerprint") == current.get("output_fingerprint"),
        },
        "modules": _line_diff(locked.get("modules", []), current.get("modules", [])),
        "assumptions": _line_diff(locked.get("assumptions", []), current.get("assumptions", [])),
        "warnings": _line_diff(locked.get("warnings", []), current.get("warnings", [])),
    }


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    _write_case()
    bundle = load_case_scenario(CASE_DIR, "baseline")
    locked = json.loads(LOCKED_BASELINE.read_text(encoding="utf-8"))

    _model_input360, no360 = _run_no(bundle, holding_day_count_basis=360.0)
    _model_input365, no365 = _run_no(bundle, holding_day_count_basis=365.0)
    current360 = _no_payload(no360)
    current365 = _no_payload(no365)

    numeric360 = _numeric_checks(locked["no_360"], current360)
    numeric365 = _numeric_checks(locked["no_365"], current365)
    ok360 = _all_ok(numeric360)
    ok365 = _all_ok(numeric365)

    report = {
        "mode": "NO-only（2.5c-S4：engine/sop/planner.py 已退场）",
        "locked_baseline": LOCKED_BASELINE.name,
        "locked_baseline_sha256": _sha256(LOCKED_BASELINE),
        "numeric_tolerance": NUMERIC_TOL,
        "case_dir": str(CASE_DIR),
        "period_map": PERIOD_MAP,
        "no_360": {
            "numeric": numeric360,
            "structural_drift": _structural_drift(locked["no_360"], current360),
            "numeric_all_ok": ok360,
        },
        "no_365": {
            "numeric": numeric365,
            "structural_drift": _structural_drift(locked["no_365"], current365),
            "numeric_all_ok": ok365,
        },
        "numeric_all_ok": ok360 and ok365,
    }
    VERIFY_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"no(360) status={no360.status} objective={no360.objective_total:,.2f} "
        f"numeric_ok={ok360}"
    )
    print(
        f"no(365) status={no365.status} objective={no365.objective_total:,.2f} "
        f"numeric_ok={ok365}"
    )
    print(f"wrote {VERIFY_OUT}")
    return 0 if report["numeric_all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
