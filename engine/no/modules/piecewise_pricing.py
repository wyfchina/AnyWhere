"""NO-L3 分段阶梯费率 / 量价折扣与帕累托前沿扫描（``requires_mip=True``）。

两种费率语义（口径不同，公式也不同）：

* **TIERED_RATE（阶梯费率）**：量落在哪个区间，该区间的量按该区间单价计价（边际分段）；
  进入某区间时一次性计提该区间的 ``fixed_fee``。区间必须首尾相接，最多最后一个区间无上限。
* **VOLUME_DISCOUNT（全量折扣）**：总量达到某区间时，**全部量**按「基准单价 × (1 − 折扣率)」计价；
  仅支持 LANE 作用域（基准单价取车道单件成本），其他作用域没有基准单价，显式失败。

与 L0 运输成本的关系：``flow_balance`` 已按车道单件成本对流量计价，因此本模块只登记
**调整项** = 分段费用 − 车道基准费用（LANE 作用域），净效果即分段费率本身，不会重复计价；
非 LANE 作用域没有基准费用，分段费用按绝对值计入。调整额写入 ``cost_breakdown["分段费率调整"]``，
明细见 ``piecewise_pricing`` 表。

:func:`pareto_sweep` 在同一输入上按参数（碳排上限 / 服务下限 / WACC）逐点重跑，
返回成本或利润与该参数的权衡前沿。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

import pandas as pd

from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    RATE_KIND_TIERED,
    RATE_KIND_VOLUME_DISCOUNT,
    RATE_SCOPE_LANE,
    RATE_SCOPE_POOL,
    RATE_SCOPE_SITE,
    RULE_TYPE_CARBON_CAP,
    SOURCE_ROLE,
    NoArc,
    NoModelInput,
    NoPiecewiseRate,
)
from engine.no.module_base import NoBuildContext, NoModelModule, NoModuleResult
from engine.no.modules.scope_utils import period_indices, resolve_pool_lanes
from engine.no.tightener import NoTightener
from engine.sop.solver_backend import MipVar

PIECEWISE_COLUMNS = [
    "rate_id",
    "rate_kind",
    "scope_type",
    "scope_id",
    "sku_id",
    "period",
    "tier_index",
    "tier_from",
    "tier_to",
    "qty_in_tier",
    "unit_rate_cny",
    "discount_rate",
    "fixed_fee_cny",
    "tier_cost_cny",
    "base_cost_cny",
    "adjustment_cny",
]

ADJUSTMENT_LABEL = "分段费率调整"


def _merge(terms: Sequence[tuple[MipVar, float]]) -> list[tuple[MipVar, float]]:
    """按变量合并系数（``SetCoefficient`` 是覆写语义，重复变量必须先累加）。"""
    merged: dict[int, tuple[MipVar, float]] = {}
    for var, coefficient in terms:
        if abs(coefficient) <= 1e-15:
            continue
        current = merged.get(var.index)
        merged[var.index] = (var, coefficient + (current[1] if current is not None else 0.0))
    return list(merged.values())


@dataclass(frozen=True)
class _Group:
    """同一作用域、同一 SKU、同一期间范围的一组区间（按 ``tier_from`` 升序）。"""

    key: str
    rate_kind: str
    scope_type: str
    scope_id: str
    sku_id: str | None
    period_from: str | None
    period_to: str | None
    tiers: tuple[NoPiecewiseRate, ...]


@dataclass
class _TierRecord:
    """单个区间在单个期间的登记记录（extract 阶段回填解值）。"""

    rate: NoPiecewiseRate
    group: _Group
    period_label: str
    tier_index: int
    qty_var: MipVar
    switch_var: MipVar
    unit_coefficient: float
    base_unit_rate: float


class PiecewisePricingModule:
    """NO-L3 分段阶梯费率与量价折扣。"""

    name = "piecewise_pricing"
    requires_mip = True

    def __init__(self) -> None:
        self._groups: tuple[_Group, ...] = ()
        self._arcs: dict[str, NoArc] = {}
        self._tightener: NoTightener | None = None
        self._records: list[_TierRecord] = []

    # ---- 变量与校验 ----

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._records = []
        self._groups = ()
        if not ctx.ir.piecewise_rates:
            return
        self._arcs = {arc.lane_id: arc for arc in ctx.ir.arcs}
        self._tightener = NoTightener(ctx.ir, ctx.config)
        self._groups = self._build_groups(ctx.ir)

    @staticmethod
    def _build_groups(ir: NoModelInput) -> tuple[_Group, ...]:
        buckets: dict[tuple[str, str, str, str | None, str | None, str | None], list[NoPiecewiseRate]] = {}
        for rate in ir.piecewise_rates:
            key = (
                rate.rate_kind,
                rate.scope_type,
                rate.scope_id,
                rate.sku_id,
                rate.period_from,
                rate.period_to,
            )
            buckets.setdefault(key, []).append(rate)

        groups: list[_Group] = []
        for key, tiers in buckets.items():
            rate_kind, scope_type, scope_id, sku_id, period_from, period_to = key
            ordered = tuple(sorted(tiers, key=lambda item: float(item.tier_from)))
            owner = f"分段费率 {ordered[0].rate_id}"
            if rate_kind not in (RATE_KIND_TIERED, RATE_KIND_VOLUME_DISCOUNT):
                raise ValueError(f"{owner} 的费率类型 {rate_kind} 不受支持")
            if rate_kind == RATE_KIND_VOLUME_DISCOUNT and scope_type != RATE_SCOPE_LANE:
                raise ValueError(
                    f"{owner} 为全量折扣，只支持 LANE 作用域（其他作用域没有基准单价）"
                )
            if scope_type == RATE_SCOPE_LANE and not sku_id:
                raise ValueError(f"{owner} 为 LANE 作用域，必须指定 sku_id（不同 SKU 基准单价不同）")
            for index, tier in enumerate(ordered):
                if rate_kind == RATE_KIND_TIERED and not tier.unit_rate:
                    raise ValueError(f"分段费率 {tier.rate_id} 必须给出大于 0 的区间单价")
                if rate_kind == RATE_KIND_VOLUME_DISCOUNT and not tier.discount_rate:
                    raise ValueError(f"分段费率 {tier.rate_id} 必须给出大于 0 的区间折扣率")
                if index == 0:
                    continue
                previous = ordered[index - 1]
                if previous.tier_to is None:
                    raise ValueError(
                        f"{owner} 的区间 {previous.rate_id} 无上限，其后不能再有区间"
                    )
                if abs(float(previous.tier_to) - float(tier.tier_from)) > 1e-9:
                    raise ValueError(
                        f"{owner} 的区间必须首尾相接：{previous.rate_id} 止于 "
                        f"{previous.tier_to}，{tier.rate_id} 起于 {tier.tier_from}"
                    )
            groups.append(
                _Group(
                    key="|".join(str(item) for item in key if item is not None),
                    rate_kind=rate_kind,
                    scope_type=scope_type,
                    scope_id=scope_id,
                    sku_id=sku_id,
                    period_from=period_from,
                    period_to=period_to,
                    tiers=ordered,
                )
            )
        return tuple(groups)

    def _quantity(
        self, ctx: NoBuildContext, group: _Group, period: int
    ) -> tuple[list[tuple[MipVar, float]], float]:
        """返回（量表达式项, 量上界）；上界来自自动紧界，不写全局大 M。"""
        assert self._tightener is not None
        if group.scope_type == RATE_SCOPE_LANE:
            arc = self._arcs[group.scope_id]
            sku = str(group.sku_id)
            if not ctx.arc_carries(arc, sku):
                raise ValueError(
                    f"分段费率 {group.key} 的车道 {arc.lane_id} 未登记 SKU {sku} 的承运资格"
                )
            return (
                [(ctx.flow(arc.lane_id, sku, period), 1.0)],
                self._tightener.arc_bound(arc, sku, period).value,
            )
        skus = (group.sku_id,) if group.sku_id else ctx.skus
        if group.scope_type == RATE_SCOPE_POOL:
            lanes = resolve_pool_lanes(ctx.ir, group.scope_id, f"分段费率 {group.key}")
            arcs = [self._arcs[lane] for lane in lanes]
            pairs = [(arc, sku) for arc in arcs for sku in skus if ctx.arc_carries(arc, sku)]
            terms = [(ctx.flow(arc.lane_id, sku, period), 1.0) for arc, sku in pairs]
            bound = sum(self._tightener.arc_bound(arc, sku, period).value for arc, sku in pairs)
            return terms, bound
        if group.scope_type == RATE_SCOPE_SITE:
            site = group.scope_id
            terms = [
                (ctx.flow(arc.lane_id, sku, period), 1.0)
                for arc in ctx.outbound_arcs(site)
                for sku in skus
                if ctx.arc_carries(arc, sku)
            ]
            if not terms and ctx.node(site).role == SOURCE_ROLE:
                terms.extend((ctx.supply(site, sku, period), 1.0) for sku in skus)
            return terms, self._tightener.site_outbound_bound(site, period).value
        arcs = ctx.inbound_arcs(group.scope_id)
        pairs = [(arc, sku) for arc in arcs for sku in skus if ctx.arc_carries(arc, sku)]
        terms = [(ctx.flow(arc.lane_id, sku, period), 1.0) for arc, sku in pairs]
        bound = sum(self._tightener.arc_bound(arc, sku, period).value for arc, sku in pairs)
        return terms, bound

    def _base_unit_rate(self, group: _Group) -> float:
        """LANE 作用域的基准单价（``flow_balance`` 已按它计价）；其他作用域为 0。"""
        if group.scope_type != RATE_SCOPE_LANE:
            return 0.0
        return float(self._arcs[group.scope_id].unit_cost(str(group.sku_id)))

    # ---- 约束 ----

    def register_constraints(self, ctx: NoBuildContext) -> None:
        for group in self._groups:
            periods = period_indices(
                ctx.ir, group.period_from, group.period_to, f"分段费率 {group.key}"
            )
            base_rate = self._base_unit_rate(group)
            for period in periods:
                label = ctx.period_label(period)
                terms, bound = self._quantity(ctx, group, period)
                if not terms:
                    raise ValueError(f"分段费率 {group.key} 在 {label} 期没有任何可计量的量")
                tier_vars: list[tuple[MipVar, float]] = []
                switches: list[tuple[MipVar, float]] = []
                widths: list[float] = []
                for index, tier in enumerate(group.tiers):
                    if group.rate_kind == RATE_KIND_TIERED:
                        # 边际分段：区间宽度 = 区间上下限之差（无上限时用紧界补齐）
                        width = (
                            float(tier.tier_to) - float(tier.tier_from)
                            if tier.tier_to is not None
                            else max(bound - float(tier.tier_from), 0.0)
                        )
                    else:
                        # 全量折扣：命中区间时全部量按该区间计价，区间上界即总量上界
                        width = float(tier.tier_to) if tier.tier_to is not None else bound
                    qty_var = ctx.variable(
                        "PWT",
                        (group.key, str(index), label),
                        category="PIECEWISE",
                        description_zh=(
                            f"分段费率 {group.key} 在 {label} 期落入第 {index + 1} 区间的量"
                        ),
                        ub=width,
                    )
                    switch = ctx.variable(
                        "PWY",
                        (group.key, str(index), label),
                        category="PIECEWISE",
                        description_zh=(
                            f"分段费率 {group.key} 在 {label} 期是否进入第 {index + 1} 区间"
                        ),
                        integer=True,
                        ub=1.0,
                    )
                    tier_vars.append((qty_var, 1.0))
                    switches.append((switch, 1.0))
                    widths.append(width)
                    unit_coefficient = (
                        float(tier.unit_rate or 0.0)
                        if group.rate_kind == RATE_KIND_TIERED
                        else (1.0 - float(tier.discount_rate or 0.0)) * base_rate
                    )
                    self._records.append(
                        _TierRecord(
                            rate=tier,
                            group=group,
                            period_label=label,
                            tier_index=index,
                            qty_var=qty_var,
                            switch_var=switch,
                            unit_coefficient=unit_coefficient,
                            base_unit_rate=base_rate,
                        )
                    )
                ctx.add_constraint(
                    f"PW_SUM|{group.key}|{label}",
                    lb=0.0,
                    ub=0.0,
                    terms=_merge([*tier_vars, *((var, -coef) for var, coef in terms)]),
                    category="PIECEWISE",
                    period_id=label,
                    entity_id=group.scope_id,
                    description_zh=f"{label} 期分段费率 {group.key}：各区间量之和等于总量",
                    suggested_action_zh="核对分段费率的区间划分与作用域",
                )
                for index, (qty_var, _) in enumerate(tier_vars):
                    switch = switches[index][0]
                    ctx.add_constraint(
                        f"PW_UP|{group.key}|{index}|{label}",
                        lb=None,
                        ub=0.0,
                        terms=[(qty_var, 1.0), (switch, -widths[index])],
                        category="PIECEWISE",
                        period_id=label,
                        entity_id=group.scope_id,
                        description_zh=(
                            f"{label} 期第 {index + 1} 区间量不超过区间宽度 {widths[index]:,.0f}"
                        ),
                        suggested_action_zh="核对区间宽度与紧界上界",
                    )
                if group.rate_kind == RATE_KIND_TIERED:
                    for index in range(len(tier_vars) - 1):
                        ctx.add_constraint(
                            f"PW_FILL|{group.key}|{index}|{label}",
                            lb=0.0,
                            ub=None,
                            terms=[
                                (tier_vars[index][0], 1.0),
                                (switches[index + 1][0], -widths[index]),
                            ],
                            category="PIECEWISE",
                            period_id=label,
                            entity_id=group.scope_id,
                            description_zh=(
                                f"{label} 期进入第 {index + 2} 区间前，第 {index + 1} 区间必须用满"
                            ),
                            suggested_action_zh="核对阶梯费率是否要求区间连续用满",
                        )
                else:
                    ctx.add_constraint(
                        f"PW_ONE|{group.key}|{label}",
                        lb=None,
                        ub=1.0,
                        terms=switches,
                        category="PIECEWISE",
                        period_id=label,
                        entity_id=group.scope_id,
                        description_zh=f"{label} 期全量折扣最多命中一个区间",
                        suggested_action_zh="核对折扣区间是否重叠",
                    )
                    for index, tier in enumerate(group.tiers):
                        ctx.add_constraint(
                            f"PW_LOW|{group.key}|{index}|{label}",
                            lb=0.0,
                            ub=None,
                            terms=[
                                (tier_vars[index][0], 1.0),
                                (switches[index][0], -float(tier.tier_from)),
                            ],
                            category="PIECEWISE",
                            period_id=label,
                            entity_id=group.scope_id,
                            description_zh=(
                                f"{label} 期命中第 {index + 1} 区间时总量不低于 {tier.tier_from:,.0f}"
                            ),
                            suggested_action_zh="核对折扣区间的起算量",
                        )

    # ---- 目标 ----

    def register_objective(self, ctx: NoBuildContext) -> None:
        for record in self._records:
            ctx.add_objective(record.qty_var, record.unit_coefficient)
            ctx.add_objective(record.switch_var, float(record.rate.fixed_fee))
        for group in self._groups:
            base_rate = self._base_unit_rate(group)
            if base_rate <= 0:
                continue
            periods = period_indices(
                ctx.ir, group.period_from, group.period_to, f"分段费率 {group.key}"
            )
            for period in periods:
                terms, _ = self._quantity(ctx, group, period)
                for var, coefficient in _merge(terms):
                    ctx.add_objective(var, -base_rate * coefficient)

    # ---- 结果 ----

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows: list[dict[str, object]] = []
        adjustment_total = 0.0
        for record in self._records:
            qty = float(record.qty_var.solution_value())
            active = float(record.switch_var.solution_value())
            tier_cost = qty * record.unit_coefficient + active * float(record.rate.fixed_fee)
            base_cost = qty * record.base_unit_rate
            adjustment = tier_cost - base_cost
            adjustment_total += adjustment
            rows.append(
                {
                    "rate_id": record.rate.rate_id,
                    "rate_kind": record.group.rate_kind,
                    "scope_type": record.group.scope_type,
                    "scope_id": record.group.scope_id,
                    "sku_id": record.group.sku_id or "",
                    "period": record.period_label,
                    "tier_index": record.tier_index + 1,
                    "tier_from": float(record.rate.tier_from),
                    "tier_to": record.rate.tier_to,
                    "qty_in_tier": qty,
                    "unit_rate_cny": record.unit_coefficient,
                    "discount_rate": record.rate.discount_rate,
                    "fixed_fee_cny": float(record.rate.fixed_fee),
                    "tier_cost_cny": tier_cost,
                    "base_cost_cny": base_cost,
                    "adjustment_cny": adjustment,
                }
            )
        tables = (
            {"piecewise_pricing": pd.DataFrame(rows, columns=PIECEWISE_COLUMNS)}
            if self._groups
            else {}
        )
        costs = {ADJUSTMENT_LABEL: adjustment_total} if self._groups else {}
        return NoModuleResult(tables=tables, costs=costs)


# ---------------------------------------------------------------------------
# 帕累托前沿扫描（纯引擎层：同一输入按参数逐点重跑）
# ---------------------------------------------------------------------------

PARETO_PARAMETERS: tuple[str, ...] = ("carbon_cap", "min_service_level", "wacc_annual_rate")


@dataclass(frozen=True)
class ParetoPoint:
    """前沿上的一个点：参数取值与对应的目标/成本分解。"""

    parameter: str
    value: float
    status: str
    objective_total: float
    cost_breakdown: dict[str, float]
    mip_gap: float | None


def pareto_sweep(
    model_input: NoModelInput,
    config: NoRunConfig,
    *,
    parameter: str,
    values: Sequence[float],
    modules: Sequence[NoModelModule] | None = None,
) -> tuple[ParetoPoint, ...]:
    """按参数逐点重跑 NO 计划，返回成本/利润与该参数的权衡前沿。

    支持的参数：``carbon_cap``（改写 IR 中全部碳排上限规则的 ``max_value``）、
    ``min_service_level``（服务下限，同时允许缺货）、``wacc_annual_rate``（营运资金成本年化率）。
    """
    from engine.no.kernel import run_no_plan  # 局部导入，避免循环依赖

    if parameter not in PARETO_PARAMETERS:
        raise ValueError(
            f"不支持的帕累托参数：{parameter}（支持：{', '.join(PARETO_PARAMETERS)}）"
        )
    if parameter == "carbon_cap" and not any(
        rule.rule_type == RULE_TYPE_CARBON_CAP for rule in model_input.business_rules
    ):
        raise ValueError("帕累托扫描 carbon_cap 需要 IR 中至少一条碳排上限规则")

    points: list[ParetoPoint] = []
    for value in values:
        ir = model_input
        run_config = config
        if parameter == "carbon_cap":
            rules = tuple(
                replace(rule, max_value=float(value))
                if rule.rule_type == RULE_TYPE_CARBON_CAP
                else rule
                for rule in model_input.business_rules
            )
            ir = replace(model_input, business_rules=rules)
        elif parameter == "min_service_level":
            run_config = replace(
                config, min_service_level=float(value), allow_unmet_demand=True
            )
        else:
            run_config = replace(config, wacc_annual_rate=float(value))
        result = run_no_plan(ir, run_config, modules)
        points.append(
            ParetoPoint(
                parameter=parameter,
                value=float(value),
                status=result.status,
                objective_total=result.objective_total,
                cost_breakdown=dict(result.cost_breakdown),
                mip_gap=result.mip_gap,
            )
        )
    return tuple(points)
