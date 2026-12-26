"""NO 内核：统一的「建变量 → 建约束 → 建目标 → 求解 → 提取」管线。

内核只负责编排与结果装配，不含任何具体业务数学公式；业务规则全部由 ``engine/no/modules``
下的可插拔模块提供。默认模块组合见 :mod:`engine.no.module_registry`，求解后诊断与披露装配见
:mod:`engine.no.diagnostics`，Top-K 解池附加约束见 :mod:`engine.no.solution_pool`。
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pandas as pd

from engine.no.contracts import BinaryAssignment, NoPlanResult, NoRunConfig
from engine.no.diagnostics import (
    binary_assignment,
    diagnose_unsolved,
    extract_iis,
    output_fingerprint,
    structured_iis_report,
    zero_holding_notes,
)
from engine.no.ir import NoModelInput
from engine.no.module_base import NoBuildContext, NoModelModule
from engine.no.module_registry import (
    default_l0_modules,
    default_l1_modules,
    default_l2_modules,
    default_l3_modules,
    default_modules_for,
)
from engine.no.postprocess.kpi_gate import evaluate_no_kpi_gate
from engine.sop.solver_backend import MipModel, SolverOptions, resolve_solver_backend

_OBJECTIVE_CHECK_TOLERANCE = 1e-6

#: 内核对外的稳定入口：默认模块组合保留在此再导出，既有导入路径不变
__all__ = [
    "BinaryAssignment",
    "default_l0_modules",
    "default_l1_modules",
    "default_l2_modules",
    "default_l3_modules",
    "default_modules_for",
    "run_no_plan",
]


def run_no_plan(
    model_input: NoModelInput,
    config: NoRunConfig,
    modules: Sequence[NoModelModule] | None = None,
    *,
    max_threads: int = 0,
) -> NoPlanResult:
    """运行一次 NO 计划：编译后的 IR 进，不可变结果包出。

    ``config.solution_pool_size > 1`` 时改走 Top-K 候选解池（见 :mod:`engine.no.solution_pool`）。

    ``max_threads`` 为求解器线程配额（``> 0`` 时透传到 ``SolverOptions.threads``），默认 0 表示
    沿用求解器默认；仅作为运行期资源配额，不进入 ``NoRunConfig``（不改变 config 指纹载荷）。
    """
    if config.solution_pool_size > 1:
        from engine.no.solution_pool import run_no_plan_pool  # 局部导入，避免循环依赖

        return run_no_plan_pool(model_input, config, modules, max_threads=max_threads)
    return _run_single(model_input, config, modules, (), None, max_threads=max_threads)


def _run_single(
    model_input: NoModelInput,
    config: NoRunConfig,
    modules: Sequence[NoModelModule] | None,
    no_good_cuts: tuple[BinaryAssignment, ...],
    min_objective: float | None,
    mip_gap: float | None = None,
    *,
    max_threads: int = 0,
) -> NoPlanResult:
    """建模型 → 求解 → 装配结果。

    ``no_good_cuts`` 与 ``min_objective`` 供 Top-K 解池使用；``mip_gap`` 为空时沿用
    ``SolverOptions`` 默认值（0.005），解池轮次会显式收紧到 0 以保证「次优」是严格意义上的。
    """
    started = time.monotonic()
    active_modules = (
        tuple(modules) if modules is not None else default_modules_for(model_input, config)
    )
    warnings: list[str] = list(model_input.warnings)
    require_mip = any(module.requires_mip for module in active_modules)
    backend, is_mip, backend_warnings = resolve_solver_backend(config.solver_preference, require_mip)
    warnings.extend(backend_warnings)

    options = SolverOptions(time_limit_seconds=config.time_limit_seconds, threads=int(max_threads))
    if mip_gap is not None:
        options = replace(options, mip_gap=mip_gap)
    model = MipModel(backend, is_mip, options)
    try:
        ctx = NoBuildContext(model, model_input, config)
        for module in active_modules:
            module.register_variables(ctx)
        extra_assumptions, holding_warnings = zero_holding_notes(ctx)
        warnings.extend(holding_warnings)
        for module in active_modules:
            module.register_constraints(ctx)
        ctx.finalize_balance_rows()
        model.Objective().SetMinimization()
        for module in active_modules:
            module.register_objective(ctx)
        objective = model.Objective()
        for var, coefficient in ctx.objective_terms():
            objective.SetCoefficient(var, coefficient)
        if no_good_cuts or min_objective is not None:
            from engine.no.solution_pool import register_pool_constraints  # 局部导入，避免循环依赖

            register_pool_constraints(ctx, no_good_cuts, min_objective)

        status = model.Solve()
        if status in ("OPTIMAL", "FEASIBLE"):
            return _build_solved_result(
                ctx, model, active_modules, status, backend, is_mip, warnings, started, extra_assumptions
            )
        iis_raw, iis_error = extract_iis(model, config, status)
        diagnostics = diagnose_unsolved(model, config, status, iis=iis_raw, iis_error=iis_error)
        return _build_unsolved_result(
            ctx,
            status,
            backend,
            is_mip,
            warnings,
            diagnostics,
            started,
            extra_assumptions,
            iis=structured_iis_report(model, iis_raw, iis_error),
        )
    finally:
        model.close()


def _build_solved_result(
    ctx: NoBuildContext,
    model: MipModel,
    active_modules: tuple[NoModelModule, ...],
    status: str,
    backend: str,
    is_mip: bool,
    warnings: list[str],
    started: float,
    extra_assumptions: tuple[str, ...] = (),
) -> NoPlanResult:
    tables: dict[str, pd.DataFrame] = {}
    cost_breakdown: dict[str, float] = {}
    for module in active_modules:
        payload = module.extract(ctx)
        for name, frame in payload.tables.items():
            existing = tables.get(name)
            if name == "relaxations" and existing is not None:
                # 多模块共用 relaxations 表：按模块顺序累加非空片段，避免后到的空表覆盖已有记录
                if frame.empty:
                    continue
                if existing.empty:
                    tables[name] = frame
                else:
                    tables[name] = pd.concat([existing, frame], ignore_index=True)
            else:
                tables[name] = frame
        if payload.cost_label:
            cost_breakdown[payload.cost_label] = (
                cost_breakdown.get(payload.cost_label, 0.0) + float(payload.cost)
            )
        for label, value in payload.costs.items():
            cost_breakdown[label] = cost_breakdown.get(label, 0.0) + float(value)

    objective_total = float(model.objective_value())
    delta = abs(sum(cost_breakdown.values()) - objective_total)
    if delta > _OBJECTIVE_CHECK_TOLERANCE:
        warnings.append(
            f"目标分解与求解器目标值不一致（差值 {delta:.6g}），请核对各模块目标项。"
        )

    gate = evaluate_no_kpi_gate(
        status=status,
        mip_gap=model.mip_gap(),
        max_mip_gap=ctx.config.kpi_max_mip_gap,
        ir=ctx.ir,
        production_df=tables.get("production"),
        relaxations_df=tables.get("relaxations"),
        relaxation_tolerance=ctx.config.kpi_relaxation_tolerance,
    )

    return NoPlanResult(
        status=status,
        solver=backend,
        is_mip=is_mip,
        elapsed_seconds=time.monotonic() - started,
        mip_gap=model.mip_gap(),
        objective_total=objective_total,
        cost_breakdown=cost_breakdown,
        objective_check_delta=delta,
        tables=tables,
        diagnostics=(),
        assumptions=ctx.ir.assumptions + extra_assumptions,
        warnings=tuple(warnings),
        modules=tuple(module.name for module in active_modules),
        config=ctx.config,
        input_fingerprint=ctx.ir.fingerprint(),
        config_fingerprint=ctx.config.fingerprint(),
        output_fingerprint=output_fingerprint(status, objective_total, tables),
        kpi_publishable=gate.publishable,
        kpi_gate_reason=gate.reason,
        binary_assignment=binary_assignment(ctx),
    )


def _build_unsolved_result(
    ctx: NoBuildContext,
    status: str,
    backend: str,
    is_mip: bool,
    warnings: list[str],
    diagnostics: tuple[str, ...],
    started: float,
    extra_assumptions: tuple[str, ...] = (),
    iis: dict[str, Any] | None = None,
) -> NoPlanResult:
    return NoPlanResult(
        status=status,
        solver=backend,
        is_mip=is_mip,
        elapsed_seconds=time.monotonic() - started,
        mip_gap=None,
        objective_total=0.0,
        cost_breakdown={},
        objective_check_delta=0.0,
        tables={},
        diagnostics=diagnostics,
        assumptions=ctx.ir.assumptions + extra_assumptions,
        warnings=tuple(warnings),
        modules=(),
        config=ctx.config,
        input_fingerprint=ctx.ir.fingerprint(),
        config_fingerprint=ctx.config.fingerprint(),
        output_fingerprint=output_fingerprint(status, 0.0, {}),
        kpi_publishable=False,
        kpi_gate_reason=f"求解未取得可行解（状态：{status}），本轮 KPI 不可发布",
        iis=iis,
    )
