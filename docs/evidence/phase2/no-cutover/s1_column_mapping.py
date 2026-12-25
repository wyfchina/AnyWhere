"""2.5c-S1：旧 S&OP 链（planner.py）与 NO（engine/no）输出契约的列级对照取数。

只读勘查，不改任何生产代码：复用 2.2 双引擎对账脚本的受控案例与两侧运行函数，
把 ``SopPlanResult`` 的 6 张 DataFrame / summary / cost_breakdown / stability_metrics
与 ``NoPlanResult.tables`` / ``cost_breakdown`` / ``modules`` 的**列名、dtype、行数、首行样例**
落盘为 ``s1-column-mapping.json``，供适配层逐列映射使用。

运行：``python docs/evidence/phase2/no-cutover/s1_column_mapping.py``
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[4]
V21 = ROOT / "docs" / "evidence" / "phase2" / "no-l1" / "verify_no_l1_reconciliation.py"
OUT = Path(__file__).resolve().parent / "s1-column-mapping.json"

LEGACY_FRAMES = (
    "production_load_df",
    "warehouse_load_df",
    "transport_load_df",
    "monthly_pnl_df",
    "plan_production_df",
    "plan_shipment_df",
)


def _load_v21() -> Any:
    spec = importlib.util.spec_from_file_location("v21_reconciliation", V21)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _frame_schema(frame: pd.DataFrame) -> dict[str, Any]:
    if frame is None or frame.empty:
        return {"rows": 0, "columns": [], "dtypes": {}, "first_row": None}
    first = frame.head(1).to_dict("records")[0]
    return {
        "rows": int(len(frame)),
        "columns": [str(c) for c in frame.columns],
        "dtypes": {str(c): str(frame[c].dtype) for c in frame.columns},
        "first_row": {str(k): (None if pd.isna(v) else v) for k, v in first.items()},
    }


def _scalar_map(payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in payload.items():
        if isinstance(value, (int, float, str, bool)) or value is None:
            out[str(key)] = value
        else:
            out[str(key)] = f"<{type(value).__name__}>"
    return out


def main() -> None:
    v21 = _load_v21()
    if not hasattr(v21, "_run_legacy"):
        raise SystemExit(
            "2.5c-S4：legacy 求解链（engine/sop/planner.py）已退场，"
            "verify_no_l1_reconciliation.py 已改为 NO-only，本 S1 列级对照取数脚本不再可运行；"
            "其历史产出 s1-column-mapping.json 保留为 S1 过程证据。"
        )
    v21._write_case()
    bundle = v21.load_case_scenario(v21.CASE_DIR, "baseline")

    legacy = v21._run_legacy(bundle)
    _model_input, no_result = v21._run_no(bundle, holding_day_count_basis=365.0)

    payload: dict[str, Any] = {
        "case": {
            "case_dir": str(v21.CASE_DIR.relative_to(ROOT)).replace("\\", "/"),
            "horizon_months": v21.HORIZON_MONTHS,
            "note": "复用 2.2 双引擎对账受控案例（1 厂 1 线 1 仓 1 客户 / 3 个月）",
        },
        "legacy": {
            "solver_name": legacy.solver_name,
            "solver_status": legacy.solver_status,
            "strategy": legacy.strategy,
            "granularity": legacy.granularity,
            "summary": _scalar_map(legacy.summary),
            "cost_breakdown_cny": _scalar_map(legacy.cost_breakdown_cny),
            "stability_metrics": _scalar_map(legacy.stability_metrics),
            "warnings": list(legacy.warnings),
            "diagnostics_count": len(legacy.diagnostics),
            "diagnostics_sample": legacy.diagnostics[:2],
            "iis_report_type": type(legacy.iis_report).__name__,
            "frames": {name: _frame_schema(getattr(legacy, name)) for name in LEGACY_FRAMES},
        },
        "no": {
            "status": no_result.status,
            "solver": no_result.solver,
            "is_mip": no_result.is_mip,
            "modules": list(no_result.modules),
            "objective_total": no_result.objective_total,
            "objective_check_delta": no_result.objective_check_delta,
            "cost_breakdown": _scalar_map(no_result.cost_breakdown),
            "assumptions": list(no_result.assumptions),
            "warnings": list(no_result.warnings),
            "diagnostics": list(no_result.diagnostics),
            "kpi_publishable": no_result.kpi_publishable,
            "kpi_gate_reason": no_result.kpi_gate_reason,
            "tables": {name: _frame_schema(frame) for name, frame in sorted(no_result.tables.items())},
        },
    }

    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"legacy frames: {sorted(payload['legacy']['frames'])}")
    print(f"no tables: {sorted(payload['no']['tables'])}")
    print(f"written: {OUT}")


if __name__ == "__main__":
    main()
