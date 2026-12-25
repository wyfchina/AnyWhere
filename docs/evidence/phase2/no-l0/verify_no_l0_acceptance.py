"""NO-First Phase 2 / 2.1：NO-L0 独立验收取证脚本。

运行方式（仓库根目录，依赖完整的 Python 环境）：

    PYTHONPATH=. python docs/evidence/phase2/no-l0/verify_no_l0_acceptance.py

产出（与本脚本同目录）：
    - input-<场景>.json / output-<场景>.json：输入 IR 与结果包（含指纹与明细）
    - handcalc-baseline.xlsx：3 节点 × 2 周期 Excel 手算基线与模型输出对照
    - summary.md：验收项逐条结论

任何一项不通过时以非零状态码退出。
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.no.compiler import compile_no_model_input  # noqa: E402
from engine.no.contracts import NoPlanResult, NoRunConfig  # noqa: E402
from engine.no.kernel import run_no_plan  # noqa: E402

OUT_DIR = Path(__file__).resolve().parent
TOLERANCE = 1e-6
START = date(2027, 1, 1)
HOLDING_UNIT_COST = 0.2 * 100.0 * 30.0 / 365.0


# ------------------------------------------------------------------ 场景定义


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


def _bundle(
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


def _product() -> dict[str, Any]:
    return {"sku_id": "SKU_A", "sku_name": "A", "unit_weight_kg": 10.0, "unit_value": 100.0}


def _baseline() -> dict[str, Any]:
    return {
        "title": "3 节点 × 2 周期手算守恒基线",
        "bundle": _bundle(
            sites=[
                {"site_id": "SUP_1", "site_type": "SUPPLIER"},
                {"site_id": "DC_1", "site_type": "DC"},
                {"site_id": "CUST_1", "site_type": "CUSTOMER"},
            ],
            products=[_product()],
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
                    "annual_holding_rate": 0.2,
                    "stockout_penalty_cny_per_unit": 0.0,
                }
            ],
        ),
        "config": NoRunConfig(period_days=30, num_periods=2, start_date=START),
        "flows": {
            ("L_SUP_DC", "P1"): 0.0,
            ("L_SUP_DC", "P2"): 30.0,
            ("L_DC_CUST", "P1"): 50.0,
            ("L_DC_CUST", "P2"): 40.0,
            ("L_SUP_CUST", "P1"): 0.0,
            ("L_SUP_CUST", "P2"): 0.0,
        },
        "inventory": {("DC_1", "SKU_A", "P1"): 10.0, ("DC_1", "SKU_A", "P2"): 0.0},
        "demand": {("CUST_1", "SKU_A", "P1"): 50.0, ("CUST_1", "SKU_A", "P2"): 40.0},
        "objective": 150.0 + 10.0 * HOLDING_UNIT_COST,
    }


def _interplant() -> dict[str, Any]:
    return {
        "title": "厂际直发",
        "bundle": _bundle(
            sites=[
                {"site_id": "F1", "site_type": "FACTORY"},
                {"site_id": "F2", "site_type": "FACTORY"},
                {"site_id": "DC_1", "site_type": "DC"},
                {"site_id": "CUST_1", "site_type": "CUSTOMER"},
            ],
            products=[_product()],
            lanes=[
                _lane("L_F1_DC", "F1", "DC_1", rate_per_kg_cny=0.1),
                _lane("L_DC_F2", "DC_1", "F2", rate_per_kg_cny=0.1),
                _lane("L_F1_F2", "F1", "F2", rate_per_kg_cny=0.15),
                _lane("L_F2_CUST", "F2", "CUST_1", rate_per_kg_cny=0.1),
            ],
            demand=[_order("D1", "CUST_1", 100.0, "2027-01-15")],
        ),
        "config": NoRunConfig(period_days=30, num_periods=1, start_date=START),
        "flows": {
            ("L_F1_F2", "P1"): 100.0,
            ("L_F2_CUST", "P1"): 100.0,
            ("L_F1_DC", "P1"): 0.0,
            ("L_DC_F2", "P1"): 0.0,
        },
        "inventory": {},
        "demand": {("CUST_1", "SKU_A", "P1"): 100.0},
        "objective": 250.0,
    }


def _multihop() -> dict[str, Any]:
    return {
        "title": "总仓 → 分仓 → 客户多跳",
        "bundle": _bundle(
            sites=[
                {"site_id": "SUP_1", "site_type": "SUPPLIER"},
                {"site_id": "DC_MAIN", "site_type": "DC"},
                {"site_id": "WH_EAST", "site_type": "DC"},
                {"site_id": "CUST_1", "site_type": "CUSTOMER"},
            ],
            products=[_product()],
            lanes=[
                _lane("L_SUP_MAIN", "SUP_1", "DC_MAIN", rate_per_kg_cny=0.2),
                _lane("L_MAIN_EAST", "DC_MAIN", "WH_EAST", rate_per_kg_cny=0.1),
                _lane("L_EAST_CUST", "WH_EAST", "CUST_1", rate_per_kg_cny=0.05),
                _lane("L_SUP_CUST", "SUP_1", "CUST_1", rate_per_kg_cny=0.5),
            ],
            demand=[_order("D1", "CUST_1", 100.0, "2027-01-15"), _order("D2", "CUST_1", 60.0, "2027-02-10")],
        ),
        "config": NoRunConfig(period_days=30, num_periods=2, start_date=START),
        "flows": {
            ("L_SUP_MAIN", "P1"): 100.0,
            ("L_MAIN_EAST", "P1"): 100.0,
            ("L_EAST_CUST", "P1"): 100.0,
            ("L_SUP_CUST", "P1"): 0.0,
            ("L_SUP_MAIN", "P2"): 60.0,
            ("L_MAIN_EAST", "P2"): 60.0,
            ("L_EAST_CUST", "P2"): 60.0,
            ("L_SUP_CUST", "P2"): 0.0,
        },
        "inventory": {},
        "demand": {("CUST_1", "SKU_A", "P1"): 100.0, ("CUST_1", "SKU_A", "P2"): 60.0},
        "objective": 160.0 * 3.5,
    }


def _crossdock() -> dict[str, Any]:
    return {
        "title": "越库",
        "bundle": _bundle(
            sites=[
                {"site_id": "SUP_1", "site_type": "SUPPLIER"},
                {"site_id": "XD_1", "site_type": "CROSS_DOCK"},
                {"site_id": "CUST_1", "site_type": "CUSTOMER"},
            ],
            products=[_product()],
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
        ),
        "config": NoRunConfig(period_days=30, num_periods=2, start_date=START),
        "flows": {
            ("L_SUP_XD", "P1"): 80.0,
            ("L_XD_CUST", "P1"): 80.0,
            ("L_SUP_XD", "P2"): 60.0,
            ("L_XD_CUST", "P2"): 60.0,
        },
        "inventory": {("XD_1", "SKU_A", "P1"): 0.0, ("XD_1", "SKU_A", "P2"): 0.0},
        "demand": {("CUST_1", "SKU_A", "P1"): 80.0, ("CUST_1", "SKU_A", "P2"): 60.0},
        "objective": 280.0,
    }


def _infeasible() -> dict[str, Any]:
    return {
        "title": "不可行诊断",
        "bundle": _bundle(
            sites=[
                {"site_id": "SUP_1", "site_type": "SUPPLIER"},
                {"site_id": "CUST_1", "site_type": "CUSTOMER"},
            ],
            products=[_product()],
            lanes=[],
            demand=[_order("D1", "CUST_1", 10.0, "2027-01-15")],
        ),
        "config": NoRunConfig(period_days=30, num_periods=1, start_date=START),
    }


# ------------------------------------------------------------------ 核对


def _inflow(flows: pd.DataFrame, site: str, sku: str, period: str) -> float:
    mask = (flows["dest_site_id"] == site) & (flows["sku_id"] == sku) & (flows["period"] == period)
    return float(flows.loc[mask, "qty"].sum())


def _outflow(flows: pd.DataFrame, site: str, sku: str, period: str) -> float:
    mask = (flows["origin_site_id"] == site) & (flows["sku_id"] == sku) & (flows["period"] == period)
    return float(flows.loc[mask, "qty"].sum())


def _conservation_problems(result: NoPlanResult) -> list[str]:
    problems: list[str] = []
    flows = result.flows
    supply = result.tables["supply"]
    for row in result.inventory.itertuples(index=False):
        supplied = float(
            supply.loc[
                (supply["site_id"] == row.site_id)
                & (supply["sku_id"] == row.sku_id)
                & (supply["period"] == row.period),
                "qty",
            ].sum()
        )
        lhs = (
            row.beginning_qty
            + _inflow(flows, row.site_id, row.sku_id, row.period)
            + supplied
            - _outflow(flows, row.site_id, row.sku_id, row.period)
        )
        if abs(lhs - row.ending_qty) > TOLERANCE:
            problems.append(
                f"{row.site_id}/{row.sku_id}/{row.period} 守恒偏差 {lhs - row.ending_qty:.3e}"
            )
    for row in result.demand.itertuples(index=False):
        inflow = _inflow(flows, row.customer_id, row.sku_id, row.period)
        if abs(inflow - row.delivered_qty) > TOLERANCE:
            problems.append(f"{row.customer_id}/{row.sku_id}/{row.period} 到达量≠送达量")
        if abs(row.delivered_qty + row.unmet_qty - row.demand_qty) > TOLERANCE:
            problems.append(f"{row.customer_id}/{row.sku_id}/{row.period} 送达+未满足≠需求")
    return problems


def _close(actual: float, expected: float) -> bool:
    return abs(float(actual) - float(expected)) <= TOLERANCE


def _check_scenario(name: str, spec: dict[str, Any]) -> tuple[list[tuple[str, bool, str]], NoPlanResult]:
    checks: list[tuple[str, bool, str]] = []
    model_input = compile_no_model_input(spec["bundle"], spec["config"])
    result = run_no_plan(model_input, spec["config"])

    payload = {
        "scenario": name,
        "title": spec["title"],
        "config": {
            "period_days": spec["config"].period_days,
            "num_periods": spec["config"].num_periods,
            "start_date": str(spec["config"].start_date),
            "allow_unmet_demand": spec["config"].allow_unmet_demand,
            "solver_preference": spec["config"].solver_preference,
        },
        "input_fingerprint": result.input_fingerprint,
        "config_fingerprint": result.config_fingerprint,
        "output_fingerprint": result.output_fingerprint,
        "input": model_input.to_dict(),
        "result": result.summary_dict(),
        "tables": {key: frame.to_dict(orient="records") for key, frame in sorted(result.tables.items())},
    }
    (OUT_DIR / f"input-{name}.json").write_text(
        json.dumps(payload["input"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUT_DIR / f"output-{name}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    checks.append((f"{spec['title']}：求解状态 OPTIMAL", result.status == "OPTIMAL", result.status))
    checks.append(
        (
            f"{spec['title']}：目标函数与手算一致",
            _close(result.objective_total, spec["objective"]),
            f"模型 {result.objective_total:.9f} / 手算 {spec['objective']:.9f}",
        )
    )
    checks.append(
        (
            f"{spec['title']}：目标分解自洽",
            result.objective_check_delta <= TOLERANCE,
            f"差值 {result.objective_check_delta:.3e}",
        )
    )

    flows = result.flows.set_index(["lane_id", "period"])["qty"]
    flow_problems = [
        f"{lane}/{period}: 模型 {flows.get((lane, period), float('nan')):.6f} / 手算 {qty:.6f}"
        for (lane, period), qty in spec["flows"].items()
        if not _close(flows.get((lane, period), float("nan")), qty)
    ]
    checks.append((f"{spec['title']}：车道流量与手算一致", not flow_problems, "; ".join(flow_problems)))

    inventory = result.inventory.set_index(["site_id", "sku_id", "period"])["ending_qty"]
    inventory_problems = [
        f"{site}/{sku}/{period}: 模型 {inventory.get((site, sku, period), float('nan')):.6f} / 手算 {qty:.6f}"
        for (site, sku, period), qty in spec["inventory"].items()
        if not _close(inventory.get((site, sku, period), float("nan")), qty)
    ]
    checks.append((f"{spec['title']}：期末库存与手算一致", not inventory_problems, "; ".join(inventory_problems)))

    demand = result.demand.set_index(["customer_id", "sku_id", "period"])["delivered_qty"]
    demand_problems = [
        f"{customer}/{sku}/{period}: 模型 {demand.get((customer, sku, period), float('nan')):.6f} / 手算 {qty:.6f}"
        for (customer, sku, period), qty in spec["demand"].items()
        if not _close(demand.get((customer, sku, period), float("nan")), qty)
    ]
    checks.append((f"{spec['title']}：送达量与手算一致", not demand_problems, "; ".join(demand_problems)))

    conservation = _conservation_problems(result)
    checks.append((f"{spec['title']}：逐点守恒（误差 < 1e-6）", not conservation, "; ".join(conservation)))
    return checks, result


def _write_handcalc_workbook(result: NoPlanResult, path: Path) -> str:
    """写出 Excel 手算基线（公式活表）与模型输出对照。"""
    try:
        from openpyxl import Workbook
    except ImportError:
        return "未安装 openpyxl，已跳过 Excel 手算工作簿"

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "手算基线"
    rows: list[list[Any]] = [
        ["参数", "值", "说明"],
        ["单件重量(kg)", 10, "products.unit_weight_kg"],
        ["货值(元/件)", 100, "products.unit_value"],
        ["年持货率", 0.2, "inventory_policies.annual_holding_rate"],
        ["计划期天数", 30, "NoRunConfig.period_days"],
        ["L_SUP_DC 单件成本", "=0.2*B2", "0.2 元/kg × 10 kg"],
        ["L_DC_CUST 单件成本", "=500/(5000/B2)", "500 元 ÷ (5000 kg ÷ 10 kg)"],
        ["L_SUP_CUST 单件成本", "=0.4*B2", "0.4 元/kg × 10 kg"],
        ["单件单期持货成本", "=B4*B3*B5/365", "年费率 × 货值 × 期天数 ÷ 365"],
        ["DC_1 期初库存", 60, "inventory_policies.initial_on_hand"],
        ["需求 P1", 50, "demand_orders"],
        ["需求 P2", 40, "demand_orders"],
        [],
        ["逐期手算", "期初", "源点供给", "出库(→客户)", "期末", "运输成本", "持货成本"],
        ["P1", "=B10", 0, "=B11", "=B15+C15-D15", "=D15*B7", "=E15*B9"],
        ["P2", "=E15", "=B12-B16", "=B12", "=B16+C16-D16", "=D16*B7+C16*B6", "=E16*B9"],
        ["合计", "", "=SUM(C15:C16)", "=SUM(D15:D16)", "", "=SUM(F15:F16)", "=SUM(G15:G16)"],
        ["目标函数", "=F17+G17"],
    ]
    for row in rows:
        sheet.append(row)

    model_sheet = workbook.create_sheet("模型输出")
    model_sheet.append(["表", "记录"])
    for table_name, frame in sorted(result.tables.items()):
        for record in frame.to_dict(orient="records"):
            model_sheet.append([table_name, json.dumps(record, ensure_ascii=False)])
    model_sheet.append(["cost_breakdown", json.dumps(result.cost_breakdown, ensure_ascii=False)])
    model_sheet.append(["objective_total", result.objective_total])

    diff_sheet = workbook.create_sheet("差异")
    diff_sheet.append(["核对项", "手算", "模型", "绝对差", "结论"])
    diff_rows = [
        ("运输成本", "=手算基线!F17", result.cost_breakdown.get("运输成本", 0.0)),
        ("持货成本", "=手算基线!G17", result.cost_breakdown.get("持货成本", 0.0)),
        ("目标函数", "=手算基线!B18", result.objective_total),
        ("P1 期末库存", "=手算基线!E15", float(result.inventory.set_index(["site_id", "sku_id", "period"]).loc[("DC_1", "SKU_A", "P1"), "ending_qty"])),
        ("P2 源点供给", "=手算基线!C16", float(result.tables["supply"].set_index(["site_id", "sku_id", "period"]).loc[("SUP_1", "SKU_A", "P2"), "qty"])),
        ("P1 出库量", "=手算基线!D15", float(result.flows.set_index(["lane_id", "period"]).loc[("L_DC_CUST", "P1"), "qty"])),
        ("P2 出库量", "=手算基线!D16", float(result.flows.set_index(["lane_id", "period"]).loc[("L_DC_CUST", "P2"), "qty"])),
    ]
    for index, (label, handcalc, model_value) in enumerate(diff_rows, start=2):
        diff_sheet.append([label, handcalc, float(model_value), f"=ABS(C{index}-B{index})", f'=IF(D{index}<1E-6,"PASS","FAIL")'])

    workbook.save(path)
    return f"已写出 {path.name}（公式活表，打开后自动重算）"


# ------------------------------------------------------------------ 主流程


def main() -> int:
    checks: list[tuple[str, bool, str]] = []
    results: dict[str, NoPlanResult] = {}

    for name, spec in (
        ("baseline", _baseline()),
        ("interplant", _interplant()),
        ("multihop", _multihop()),
        ("crossdock", _crossdock()),
    ):
        scenario_checks, result = _check_scenario(name, spec)
        checks.extend(scenario_checks)
        results[name] = result

    # 结果可重复：同一输入两次运行指纹一致
    baseline_spec = _baseline()
    first = run_no_plan(compile_no_model_input(baseline_spec["bundle"], baseline_spec["config"]), baseline_spec["config"])
    second = run_no_plan(compile_no_model_input(baseline_spec["bundle"], baseline_spec["config"]), baseline_spec["config"])
    checks.append(
        (
            "结果可重复：两次运行输入/输出指纹一致",
            first.input_fingerprint == second.input_fingerprint
            and first.output_fingerprint == second.output_fingerprint,
            f"input={first.input_fingerprint[:12]}… output={first.output_fingerprint[:12]}…",
        )
    )

    # 输入/输出证据绑定：指纹随输入变化
    changed = _baseline()
    changed["bundle"]["demand_orders"].loc[0, "order_qty"] = 55.0
    changed_result = run_no_plan(compile_no_model_input(changed["bundle"], changed["config"]), changed["config"])
    checks.append(
        (
            "证据绑定：输入变化后输入/输出指纹同步变化",
            changed_result.input_fingerprint != first.input_fingerprint
            and changed_result.output_fingerprint != first.output_fingerprint,
            f"改动后 input={changed_result.input_fingerprint[:12]}…",
        )
    )

    # kernel 行数红线
    kernel_lines = len((REPO_ROOT / "engine" / "no" / "kernel.py").read_text(encoding="utf-8").splitlines())
    checks.append(("kernel.py 行数 < 400", kernel_lines < 400, f"{kernel_lines} 行"))

    # 不可行诊断
    infeasible_spec = _infeasible()
    infeasible_input = compile_no_model_input(infeasible_spec["bundle"], infeasible_spec["config"])
    infeasible_result = run_no_plan(infeasible_input, infeasible_spec["config"])
    checks.append(
        (
            "不可行时输出中文 IIS 诊断",
            infeasible_result.status == "INFEASIBLE"
            and any("不可行" in line for line in infeasible_result.diagnostics)
            and any("需求" in line for line in infeasible_result.diagnostics),
            infeasible_result.diagnostics[0] if infeasible_result.diagnostics else "无诊断",
        )
    )
    (OUT_DIR / "output-infeasible.json").write_text(
        json.dumps(
            {
                "scenario": "infeasible",
                "title": infeasible_spec["title"],
                "input": infeasible_input.to_dict(),
                "result": infeasible_result.summary_dict(),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    workbook_note = _write_handcalc_workbook(results["baseline"], OUT_DIR / "handcalc-baseline.xlsx")
    checks.append(("Excel 手算基线工作簿", "已写出" in workbook_note, workbook_note))

    passed = sum(1 for _, ok, _ in checks if ok)
    lines = [
        "# NO-L0 独立验收证据（2.1）",
        "",
        f"- 求解器：{results['baseline'].solver}（纯 LP，is_mip={results['baseline'].is_mip}）",
        f"- 基线输入指纹：`{results['baseline'].input_fingerprint}`",
        f"- 基线输出指纹：`{results['baseline'].output_fingerprint}`",
        f"- 结论：{passed}/{len(checks)} 项通过",
        "",
        "| 验收项 | 结论 | 说明 |",
        "| --- | --- | --- |",
    ]
    for label, ok, detail in checks:
        lines.append(f"| {label} | {'PASS' if ok else 'FAIL'} | {detail} |")
    lines.extend(
        [
            "",
            "## 证据文件",
            "",
            "- `input-<场景>.json`：编译器输出的不可变 IR（含建模假设与告警）",
            "- `output-<场景>.json`：结果包摘要（状态、成本分解、诊断、指纹）与四张明细表",
            "- `handcalc-baseline.xlsx`：3 节点 × 2 周期手算基线（公式活表）与模型输出差异核对",
            "- `pytest-2.1-full-no-routing.xml`：全量回归 JUnit",
            "",
            "## 手算基线口径",
            "",
            "- 单件成本：L_SUP_DC = 0.2 × 10 = 2.0；L_DC_CUST = 500 ÷ (5000 ÷ 10) = 1.0；"
            "L_SUP_CUST = 0.4 × 10 = 4.0",
            "- 单件单期持货 = 0.2 × 100 × 30 ÷ 365 = 1.6438356164",
            "- P1：期初 60，需求 50，出库 50，期末 10；P2：期初 10，源点供给 30，出库 40，期末 0",
            "- 运输 = 90 × 1.0 + 30 × 2.0 = 150；持货 = 10 × 1.6438356164 = 16.438356164；"
            "合计 166.438356164",
        ]
    )
    (OUT_DIR / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    for label, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {label} :: {detail}")
    print(f"\n{passed}/{len(checks)} 项通过；证据目录：{OUT_DIR}")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
