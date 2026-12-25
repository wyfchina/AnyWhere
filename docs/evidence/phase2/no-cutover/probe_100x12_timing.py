"""2.5c-S3/S4 性能探针：100×12×18M 压测下 NO 适配层的耗时分解。

用法：
    PYTHONPATH=C:\\AI\\Anylo python docs/evidence/phase2/no-cutover/probe_100x12_timing.py

口径：与 tests/test_graph_edges_universality.py::test_100x12_enterprise_network_sop_solve_performance_and_constraints
完全一致的案例与配置（seed=42、horizon 18 月、granularity=monthly_18、strategy=mip_optimal、无 hook）。

2.5c-S4：`engine/sop/planner.py` 已退场，本探针只跑 NO 侧；legacy planner 的耗时保留在
同目录历史证据 `perf-100x12-timing-presparse.json` / `perf-100x12-timing-sparse-preb1.json` /
`perf-100x12-timing.json`（双引擎最后一次实跑）中，本次输出另存为
`perf-100x12-timing-s4-no-only.json`，不覆盖历史证据。
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.no.compiler import compile_no_model_input  # noqa: E402
from engine.no.compiler_l1 import attach_no_l1  # noqa: E402
from engine.no.kernel import run_no_plan  # noqa: E402
from engine.no.module_registry import default_l1_modules  # noqa: E402
from engine.scenario_loader import load_case_scenario  # noqa: E402
from engine.sop import SopRunConfig, build_sop_data_package  # noqa: E402
from engine.sop.no_adapter import (  # noqa: E402
    _STRATEGY_PRESETS,
    _build_demand_orders,
    _build_no_config,
    _build_period_plan,
    _build_view,
    _sku_sets,
    _translate_events,
    solve_sop_plan_via_no,
)
from scripts.generate_network_100x12_case import generate_network_100x12_case  # noqa: E402

# 2.5c-S4：legacy planner 已退场；历史双引擎耗时从同目录已落盘证据中读取，仅作参考，不重跑。
_ARCHIVED_DUAL_ENGINE_EVIDENCE = (
    "perf-100x12-timing-presparse.json",
    "perf-100x12-timing-sparse-preb1.json",
    "perf-100x12-timing.json",
)


def _archived_legacy_timings() -> dict[str, object]:
    out: dict[str, object] = {}
    for name in _ARCHIVED_DUAL_ENGINE_EVIDENCE:
        path = Path(__file__).with_name(name)
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if "legacy_planner_seconds" in data:
            out[name] = {
                "legacy_planner_seconds": data["legacy_planner_seconds"],
                "no_adapter_seconds": data.get("no_adapter_seconds"),
            }
    return out


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="anylo_perf_"))
    cdir = generate_network_100x12_case(tmp / "enterprise_100x12", seed=42)
    bundle = load_case_scenario(cdir, "baseline")
    cfg = SopRunConfig(horizon_months=18, granularity="monthly_18", strategy="mip_optimal")

    t0 = time.monotonic()
    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")
    pkg_seconds = time.monotonic() - t0

    t0 = time.monotonic()
    no_res = solve_sop_plan_via_no(bundle, config=cfg, sop_package=pkg)
    adapter_seconds = time.monotonic() - t0

    # NO 内部耗时分解（与适配层同一流水线，仅用于定位瓶颈）
    months = list(pkg.periods_monthly)
    fg_skus, rm_skus = _sku_sets(bundle, pkg)
    sku_val = {str(r["sku_id"]): float(r["unit_value"]) for _, r in bundle.products.iterrows()}
    periods, _bucket_month, buckets_by_month = _build_period_plan(months, cfg.granularity)

    t0 = time.monotonic()
    demand_orders, _dw, price_by_sku = _build_demand_orders(bundle, pkg, months)
    no_config, _cw = _build_no_config(
        cfg, _STRATEGY_PRESETS[cfg.strategy], periods, price_by_sku, sku_val
    )
    outage_windows, _ew = _translate_events(bundle, months)
    view = _build_view(bundle, pkg, cfg, demand_orders, None)
    translate_seconds = time.monotonic() - t0

    t0 = time.monotonic()
    model_input = compile_no_model_input(view, no_config, periods=periods)
    compile_seconds = time.monotonic() - t0

    t0 = time.monotonic()
    model_input = attach_no_l1(model_input, view)
    attach_seconds = time.monotonic() - t0

    t0 = time.monotonic()
    modules = list(default_l1_modules(no_config, model_input))
    result = run_no_plan(model_input, no_config, tuple(modules))
    kernel_seconds = time.monotonic() - t0

    payload = {
        "case": "enterprise_100x12 (100 供应商 × 12 工厂 × 3 DC × 12 客户 × 18 月, seed=42)",
        "config": "horizon=18, granularity=monthly_18, strategy=mip_optimal, hooks=无",
        "engine": "NO-only（2.5c-S4：engine/sop/planner.py 已退场）",
        "build_sop_data_package_seconds": round(pkg_seconds, 3),
        "no_adapter_seconds": round(adapter_seconds, 3),
        "no_adapter_reported_elapsed_seconds": no_res.elapsed_seconds,
        "no_adapter_solver": no_res.solver_name,
        "no_adapter_status": no_res.solver_status,
        "no_breakdown_seconds": {
            "translate": round(translate_seconds, 3),
            "compile_no_model_input": round(compile_seconds, 3),
            "attach_no_l1": round(attach_seconds, 3),
            "kernel_run_no_plan": round(kernel_seconds, 3),
        },
        "no_kernel_solver": getattr(result, "solver_name", None),
        "no_kernel_status": getattr(result, "status", None),
        "assert_threshold_seconds": 15.0,
        "archived_dual_engine_timings": _archived_legacy_timings(),
    }
    out = Path(__file__).with_name("perf-100x12-timing-s4-no-only.json")
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
