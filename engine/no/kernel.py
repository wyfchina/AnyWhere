"""NO 内核：统一的「建变量 → 建约束 → 建目标 → 求解 → 提取」管线。

内核只负责编排与结果装配，不含任何具体业务数学公式；
业务规则全部由 ``engine/no/modules`` 下的可插拔模块提供。
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import replace

import pandas as pd

from engine.no.contracts import NoPlanResult, NoRunConfig
from engine.no.ir import NoModelInput, canonical_sha256
from engine.no.module_base import NoBuildContext, NoModelModule
from engine.no.modules.assets_constraints import AssetsConstraintsModule
from engine.no.modules.bom_production import BomProductionModule
from engine.no.modules.demand_fulfillment import DemandFulfillmentModule
from engine.no.modules.facility_open_close import FacilityOpenCloseModule
from engine.no.modules.flow_balance import FlowBalanceModule
from engine.no.modules.inventory_carry import InventoryCarryModule
from engine.no.modules.rolling_stability import RollingStabilityModule
from engine.no.modules.shift_capacity import ShiftCapacityModule
from engine.no.modules.transport_pools import TransportPoolsModule
from engine.no.modules.warehouse_capacity import WarehouseCapacityModule
from engine.no.postprocess.kpi_gate import evaluate_no_kpi_gate
from engine.sop.solver_backend import MipModel, MipVar, SolverOptions, resolve_solver_backend

_OBJECTIVE_CHECK_TOLERANCE = 1e-6
_OUTPUT_ROUND_DIGITS = 9
_MAX_IIS_ITEMS = 40

#: 单轮已得 0-1 解的取值集合 ``(变量族, 变量键, 0/1)``
BinaryAssignment = tuple[tuple[str, tuple[str, ...], int], ...]


def default_l0_modules() -> tuple[NoModelModule, ...]:
    """NO-L0 默认模块组合（纯 LP）。"""
    return (FlowBalanceModule(), DemandFulfillmentModule(), InventoryCarryModule())


def default_l1_modules(config: NoRunConfig) -> tuple[NoModelModule, ...]:
    """NO-L1 默认模块组合：L0 三模块 + 制造/产能/仓储/运力/滚动稳定性。"""
    return (
        FlowBalanceModule(),
        DemandFulfillmentModule(),
        InventoryCarryModule(),
        BomProductionModule(),
        ShiftCapacityModule(integer_shifts=config.integer_shifts),
        WarehouseCapacityModule(),
        TransportPoolsModule(),
        RollingStabilityModule(),
    )


def default_l2_modules(config: NoRunConfig) -> tuple[NoModelModule, ...]:
    """NO-L2 默认模块组合：L1 八模块 + 站点开闭/仓容分档 + 资产数量约束。"""
    return (
        *default_l1_modules(config),
        FacilityOpenCloseModule(),
        AssetsConstraintsModule(),
    )


def default_modules_for(model_input: NoModelInput, config: NoRunConfig) -> tuple[NoModelModule, ...]:
    """按 IR 是否携带 L1/L2 要素选择默认模块组合（无 L1 要素时与 L0 完全一致）。"""
    has_l2 = bool(
        model_input.facilities or model_input.assets_constraints or model_input.capacity_tiers
    )
    if has_l2:
        return default_l2_modules(config)
    has_l1 = bool(
        model_input.manufacturing_edges
        or model_input.supply_edges
        or model_input.lines
        or model_input.warehouses
        or model_input.transport_pools
        or model_input.firm_orders
        or model_input.previous_baseline is not None
    )
    return default_l1_modules(config) if has_l1 else default_l0_modules()


def _zero_holding_notes(ctx: NoBuildContext) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """没有库存策略却登记持货的 (site, sku)：返回（附加假设, 警告），在结果包中显式披露。"""
    pairs = ctx.zero_holding_pairs()
    if not pairs:
        return (), ()
    listed = "、".join(f"({site}, {sku})" for site, sku in pairs)
    return (
        (f"L1 持货：以下 (site, sku) 没有库存策略，其期末库存的持货成本按 0 计价：{listed}",),
        (
            "以下 (site, sku) 没有库存策略，持货成本按 0 计价；如需计费请补充 inventory_policies："
            f"{listed}",
        ),
    )


def run_no_plan(
    model_input: NoModelInput,
    config: NoRunConfig,
    modules: Sequence[NoModelModule] | None = None,
) -> NoPlanResult:
    """运行一次 NO 计划：编译后的 IR 进，不可变结果包出。

    ``config.solution_pool_size > 1`` 时改走 Top-K 候选解池（见 :mod:`engine.no.solution_pool`）。
    """
    if config.solution_pool_size > 1:
        from engine.no.solution_pool import run_no_plan_pool  # 局部导入，避免循环依赖

        return run_no_plan_pool(model_input, config, modules)
    return _run_single(model_input, config, modules, (), None)


def _run_single(
    model_input: NoModelInput,
    config: NoRunConfig,
    modules: Sequence[NoModelModule] | None,
    no_good_cuts: tuple[BinaryAssignment, ...],
    min_objective: float | None,
    mip_gap: float | None = None,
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

    options = SolverOptions(time_limit_seconds=config.time_limit_seconds)
    if mip_gap is not None:
        options = replace(options, mip_gap=mip_gap)
    model = MipModel(backend, is_mip, options)
    try:
        ctx = NoBuildContext(model, model_input, config)
        for module in active_modules:
            module.register_variables(ctx)
        extra_assumptions, holding_warnings = _zero_holding_notes(ctx)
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
        _register_pool_constraints(ctx, no_good_cuts, min_objective)

        status = model.Solve()
        if status in ("OPTIMAL", "FEASIBLE"):
            return _build_solved_result(
                ctx, model, active_modules, status, backend, is_mip, warnings, started, extra_assumptions
            )
        diagnostics = _diagnose(model, config, status)
        return _build_unsolved_result(
            ctx, status, backend, is_mip, warnings, diagnostics, started, extra_assumptions
        )
    finally:
        model.close()


def _register_pool_constraints(
    ctx: NoBuildContext,
    no_good_cuts: tuple[BinaryAssignment, ...],
    min_objective: float | None,
) -> None:
    """Top-K 解池的附加约束：逐轮排除已得到的 0-1 组合，并要求目标严格劣于上一轮。"""
    for index, cut in enumerate(no_good_cuts, start=1):
        terms: list[tuple[MipVar, float]] = []
        ones = 0
        for family, key, value in cut:
            var = ctx.peek(family, *key)
            if var is None:
                continue
            if int(value) == 1:
                terms.append((var, 1.0))
                ones += 1
            else:
                terms.append((var, -1.0))
        if not terms:
            continue
        ctx.add_constraint(
            f"NOGOOD|{index}",
            lb=None,
            ub=float(ones - 1),
            terms=terms,
            category="SOLUTION_POOL",
            description_zh=f"Top-K 解池：排除第 {index} 轮已得到的 0-1 组合",
            suggested_action_zh="如需更多备选网络，请调大 solution_pool_size",
        )
    if min_objective is not None:
        ctx.add_constraint(
            "POOL|STRICT_IMPROVE",
            lb=float(min_objective),
            ub=None,
            terms=list(ctx.objective_terms()),
            category="SOLUTION_POOL",
            description_zh=f"Top-K 解池：目标函数须严格劣于上一轮（≥ {min_objective:.6f}）",
            suggested_action_zh="如需保留目标相同的并列最优解，请改用单轮求解（solution_pool_size=1）",
        )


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
        output_fingerprint=_output_fingerprint(status, objective_total, tables),
        kpi_publishable=gate.publishable,
        kpi_gate_reason=gate.reason,
        binary_assignment=_binary_assignment(ctx),
    )


def _binary_assignment(ctx: NoBuildContext) -> BinaryAssignment:
    """已求解时导出全部 0-1 变量的取值，供 Top-K 解池生成 No-Good Cut。"""
    return tuple(
        (key[0], tuple(key[1:]), int(round(float(var.solution_value()))))
        for key, var in ctx.binary_variables()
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
        output_fingerprint=_output_fingerprint(status, 0.0, {}),
        kpi_publishable=False,
        kpi_gate_reason=f"求解未取得可行解（状态：{status}），本轮 KPI 不可发布",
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
