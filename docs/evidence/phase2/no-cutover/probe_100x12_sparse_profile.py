"""临时剖析（稀疏化后）：100x12 案例经适配层稀疏化后的 NO 模型规模与阶段耗时。

与 prof_no_phases.py（稀疏化前）同口径，差异仅在于 model_input 经适配层
``_lane_sku_scope`` / ``_apply_lane_sparsification`` / ``_share_bounds`` 处理。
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

from engine.no.module_base import NoBuildContext  # noqa: E402
from engine.scenario_loader import load_case_scenario  # noqa: E402
from engine.sop import SopRunConfig, build_sop_data_package  # noqa: E402
from engine.sop.solver_backend import MipModel, SolverOptions, resolve_solver_backend  # noqa: E402
import engine.sop.no_adapter as adapter  # noqa: E402
from scripts.generate_network_100x12_case import generate_network_100x12_case  # noqa: E402

captured: dict[str, object] = {}
original_run = adapter.run_no_plan


def _capture(model_input, config, modules):  # type: ignore[no-untyped-def]
    captured["model_input"] = model_input
    captured["modules"] = modules
    captured["config"] = config
    return original_run(model_input, config, modules)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="anylo_prof_sparse_"))
    cdir = generate_network_100x12_case(tmp / "enterprise_100x12", seed=42)
    bundle = load_case_scenario(cdir, "baseline")
    cfg = SopRunConfig(horizon_months=18, granularity="monthly_18", strategy="mip_optimal")
    pkg = build_sop_data_package(bundle, horizon_months=18, demand_version="CONSENSUS")

    adapter.run_no_plan = _capture
    t0 = time.monotonic()
    res = adapter.solve_sop_plan_via_no(bundle, config=cfg, sop_package=pkg)
    adapter_seconds = round(time.monotonic() - t0, 3)
    adapter.run_no_plan = original_run

    model_input = captured["model_input"]
    modules = tuple(captured["modules"])
    no_config = captured["config"]

    backend, is_mip, _w = resolve_solver_backend(
        no_config.solver_preference, any(m.requires_mip for m in modules)
    )
    model = MipModel(backend, is_mip, SolverOptions(time_limit_seconds=no_config.time_limit_seconds))
    ctx = NoBuildContext(model, model_input, no_config)

    timings: dict[str, float] = {}
    t0 = time.monotonic()
    for module in modules:
        module.register_variables(ctx)
    timings["register_variables"] = round(time.monotonic() - t0, 3)
    vars_after_register = len(ctx._vars)

    t0 = time.monotonic()
    for module in modules:
        module.register_constraints(ctx)
    ctx.finalize_balance_rows()
    timings["register_constraints"] = round(time.monotonic() - t0, 3)

    t0 = time.monotonic()
    model.Objective().SetMinimization()
    for module in modules:
        module.register_objective(ctx)
    objective = model.Objective()
    for var, coefficient in ctx.objective_terms():
        objective.SetCoefficient(var, coefficient)
    timings["objective"] = round(time.monotonic() - t0, 3)

    t0 = time.monotonic()
    status = model.Solve()
    timings["solve"] = round(time.monotonic() - t0, 3)

    t0 = time.monotonic()
    for module in modules:
        module.extract(ctx)
    timings["extract"] = round(time.monotonic() - t0, 3)

    families: dict[str, int] = {}
    for key in ctx._vars:
        families[key[0]] = families.get(key[0], 0) + 1

    arc_kinds: dict[str, int] = {}
    arc_sku_pairs = 0
    for arc in model_input.arcs:
        kind = f"{arc.origin.split('_')[0]}->{arc.dest.split('_')[0]}"
        arc_kinds[kind] = arc_kinds.get(kind, 0) + 1
        arc_sku_pairs += len(arc.sku_scope())

    payload = {
        "adapter_seconds": adapter_seconds,
        "adapter_reported_elapsed_seconds": res.elapsed_seconds,
        "status": status,
        "arcs": len(model_input.arcs),
        "arc_sku_pairs": arc_sku_pairs,
        "skus": len(model_input.skus),
        "periods": len(model_input.periods),
        "nodes": len(model_input.nodes),
        "supply_edges": len(model_input.supply_edges),
        "mfg_edges": len(model_input.manufacturing_edges),
        "share_bounds": len(model_input.share_bounds),
        "arc_kinds": arc_kinds,
        "modules": [m.name for m in modules],
        "vars_after_register_variables": vars_after_register,
        "vars_total": len(ctx._vars),
        "var_families": families,
        "balance_rows": len(ctx._balance_rows),
        "balance_keys": len(ctx._balance_terms),
        "holding_pairs": len(ctx.holding_pairs()),
        "timings": timings,
        "total": round(sum(timings.values()), 3),
        "scope_warnings": [w for w in res.warnings if "稀疏化" in w or "份额" in w or "微调" in w],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    model.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
