"""NO 内核：统一的「建变量 → 建约束 → 建目标 → 求解 → 提取」管线。

内核只负责编排与结果装配，不含任何具体业务数学公式；
业务规则全部由 ``engine/no/modules`` 下的可插拔模块提供。
"""

from __future__ import annotations

import time
from collections.abc import Sequence

import pandas as pd

from engine.no.contracts import NoPlanResult, NoRunConfig
from engine.no.ir import NoModelInput, canonical_sha256
from engine.no.module_base import NoBuildContext, NoModelModule
from engine.no.modules.demand_fulfillment import DemandFulfillmentModule
from engine.no.modules.flow_balance import FlowBalanceModule
from engine.no.modules.inventory_carry import InventoryCarryModule
from engine.sop.solver_backend import MipModel, SolverOptions, resolve_solver_backend

_OBJECTIVE_CHECK_TOLERANCE = 1e-6
_OUTPUT_ROUND_DIGITS = 9
_MAX_IIS_ITEMS = 40


def default_l0_modules() -> tuple[NoModelModule, ...]:
    """NO-L0 默认模块组合（纯 LP）。"""
    return (FlowBalanceModule(), DemandFulfillmentModule(), InventoryCarryModule())


def run_no_plan(
    model_input: NoModelInput,
    config: NoRunConfig,
    modules: Sequence[NoModelModule] | None = None,
) -> NoPlanResult:
    """运行一次 NO 计划：编译后的 IR 进，不可变结果包出。"""
    started = time.monotonic()
    active_modules = tuple(modules) if modules is not None else default_l0_modules()
    warnings: list[str] = list(model_input.warnings)
    require_mip = any(module.requires_mip for module in active_modules)
    backend, is_mip, backend_warnings = resolve_solver_backend(config.solver_preference, require_mip)
    warnings.extend(backend_warnings)

    model = MipModel(backend, is_mip, SolverOptions(time_limit_seconds=config.time_limit_seconds))
    try:
        ctx = NoBuildContext(model, model_input, config)
        for module in active_modules:
            module.register_variables(ctx)
        for module in active_modules:
            module.register_constraints(ctx)
        model.Objective().SetMinimization()
        for module in active_modules:
            module.register_objective(ctx)

        status = model.Solve()
        if status in ("OPTIMAL", "FEASIBLE"):
            return _build_solved_result(
                ctx, model, active_modules, status, backend, is_mip, warnings, started
            )
        diagnostics = _diagnose(model, config, status)
        return _build_unsolved_result(
            ctx, status, backend, is_mip, warnings, diagnostics, started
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
) -> NoPlanResult:
    tables: dict[str, pd.DataFrame] = {}
    cost_breakdown: dict[str, float] = {}
    for module in active_modules:
        payload = module.extract(ctx)
        tables.update(payload.tables)
        if payload.cost_label:
            cost_breakdown[payload.cost_label] = (
                cost_breakdown.get(payload.cost_label, 0.0) + float(payload.cost)
            )

    objective_total = float(model.objective_value())
    delta = abs(sum(cost_breakdown.values()) - objective_total)
    if delta > _OBJECTIVE_CHECK_TOLERANCE:
        warnings.append(
            f"目标分解与求解器目标值不一致（差值 {delta:.6g}），请核对各模块目标项。"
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
        assumptions=ctx.ir.assumptions,
        warnings=tuple(warnings),
        modules=tuple(module.name for module in active_modules),
        config=ctx.config,
        input_fingerprint=ctx.ir.fingerprint(),
        config_fingerprint=ctx.config.fingerprint(),
        output_fingerprint=_output_fingerprint(status, objective_total, tables),
    )


def _build_unsolved_result(
    ctx: NoBuildContext,
    status: str,
    backend: str,
    is_mip: bool,
    warnings: list[str],
    diagnostics: tuple[str, ...],
    started: float,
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
        assumptions=ctx.ir.assumptions,
        warnings=tuple(warnings),
        modules=(),
        config=ctx.config,
        input_fingerprint=ctx.ir.fingerprint(),
        config_fingerprint=ctx.config.fingerprint(),
        output_fingerprint=_output_fingerprint(status, 0.0, {}),
    )


def _diagnose(model: MipModel, config: NoRunConfig, status: str) -> tuple[str, ...]:
    """把不可行状态翻译为中文诊断；不可行时提取极小冲突子系统（IIS）。"""
    if status != "INFEASIBLE":
        return (f"求解未取得可行解（状态：{status}）。",)

    lines = ["模型不可行：已提取极小冲突子系统（IIS），以下约束与界限互相冲突。"]
    try:
        iis = model.compute_iis(max_seconds=config.iis_max_seconds)
    except Exception as exc:  # noqa: BLE001
        lines.append(f"IIS 提取失败：{exc}")
        return tuple(lines)

    for name, side in iis.constraints[:_MAX_IIS_ITEMS]:
        meta = model.constraint_meta.get(name)
        if meta is None:
            lines.append(f"- 约束 {name}（{side}）：未登记业务元数据。")
            continue
        lines.append(
            f"- {meta.description_zh or name}"
            f"（类别 {meta.category}，期 {meta.period_id}，站点 {meta.entity_id}，"
            f"SKU {meta.sku_id}，边界 {side}）"
        )
        if meta.suggested_action_zh:
            lines.append(f"  建议：{meta.suggested_action_zh}")
    for var_name, bound, value in iis.var_bounds[:_MAX_IIS_ITEMS]:
        meta = model.var_meta.get(var_name)
        label = meta.description_zh if meta is not None else var_name
        lines.append(f"- 变量界限：{label}（{bound}={value:g}）")
    lines.extend(f"- 备注：{note}" for note in iis.notes)
    return tuple(lines)


def _output_fingerprint(status: str, objective_total: float, tables: dict[str, pd.DataFrame]) -> str:
    payload = {
        "status": status,
        "objective_total": round(objective_total, _OUTPUT_ROUND_DIGITS),
        "tables": {
            name: frame.round(_OUTPUT_ROUND_DIGITS).to_dict(orient="records")
            for name, frame in sorted(tables.items())
        },
    }
    return canonical_sha256(payload)
