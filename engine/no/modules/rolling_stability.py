"""L1 滚动稳定性模块：锁定期已确认工单、冻结区、防抖动惩罚与产能调整阻尼。

口径（与旧 ``planner.py`` 对齐）：

* **锁定工单（FIRM）**：``P + FSLK ≥ 目标量``；``hard_lock`` 且 ``strict_hard_constraints=True`` 时
  不建松弛（硬约束），否则按 25000 元/件惩罚缺口。
* **冻结区（FRZ）**：冻结期内的产量与干线发运量必须等于上期基线，偏离按 4000 元/件双向惩罚；
  ``strict_hard_constraints=True`` 时偏离变量上界为 0（硬约束）。
* **防抖动（CHN）**：冻结区之后的期间，相对上期基线的增减按 ``churn_penalty_cny_per_unit`` 惩罚，
  黏性期权重 1.0、自由期权重 0.3，干线发运再乘 0.5。
* **产能调整阻尼（DAMP）**：相邻期间产量变化按 ``capacity_adjust_penalty_cny_per_unit``
  （复用 ``capacity_damping``，按 1/产线速率 折算工时）惩罚。

冻结区偏离与锁定工单缺口的松弛用量写入 ``relaxations`` 表，供 KPI 门禁判定是否可发布。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import NoArc, NoManufacturingEdge
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.no.modules.capacity_damping import capacity_adjust_penalty_cny_per_unit
from engine.sop.solver_backend import MipVar

STABILITY_COLUMNS = ["kind", "key", "period", "value", "baseline", "deviation"]
RELAXATION_COLUMNS = ["kind", "key", "period", "qty"]

FIRM_SLACK_PENALTY_CNY = 25000.0
FROZEN_DEVIATION_PENALTY_CNY = 4000.0
SLUSHY_CHURN_WEIGHT = 1.0
FREE_CHURN_WEIGHT = 0.3
SHIPMENT_CHURN_WEIGHT_FACTOR = 0.5


class RollingStabilityModule:
    """L1 滚动稳定性：锁定工单、冻结区、防抖动与产能调整阻尼。"""

    name = "rolling_stability"
    requires_mip = False

    def __init__(self) -> None:
        self._label_to_index: dict[str, int] = {}
        self._edges: dict[tuple[str, str], NoManufacturingEdge] = {}
        self._ship_groups: dict[tuple[str, str], tuple[NoArc, ...]] = {}
        self._firm: dict[tuple[str, str, int], float] = {}
        self._firm_hard: dict[tuple[str, str, int], bool] = {}
        self._baseline_prod: dict[tuple[str, str, int], float] = {}
        self._baseline_ship: dict[tuple[str, str, str, int], float] = {}

    # ---- 派生参数 ----

    def _prepare(self, ctx: NoBuildContext) -> None:
        self._label_to_index = {period.label: period.index for period in ctx.ir.periods}
        self._edges = {(edge.line_id, edge.sku_id): edge for edge in ctx.ir.manufacturing_edges}

        groups: dict[tuple[str, str], list[NoArc]] = {}
        for arc in ctx.ir.arcs:
            groups.setdefault((arc.origin, arc.dest), []).append(arc)
        self._ship_groups = {key: tuple(items) for key, items in groups.items()}

        self._firm = {}
        self._firm_hard = {}
        for order in ctx.ir.firm_orders:
            index = self._label_to_index.get(order.period_label)
            if index is None:
                raise ValueError(f"锁定工单引用了不存在的期间：{order.period_label}")
            if (order.line_id, order.sku_id) not in self._edges:
                raise ValueError(
                    f"锁定工单引用了没有制造资质边的组合：{order.line_id} × {order.sku_id}"
                )
            key = (order.line_id, order.sku_id, index)
            self._firm[key] = self._firm.get(key, 0.0) + float(order.qty)
            self._firm_hard[key] = self._firm_hard.get(key, False) or bool(order.hard_lock)

        baseline = ctx.ir.previous_baseline
        self._baseline_prod = {}
        self._baseline_ship = {}
        if baseline is not None:
            for raw_key, qty in baseline.production_qty:
                parts = raw_key.split("|")
                if len(parts) != 3 or parts[2] not in self._label_to_index:
                    continue
                line_id, sku_id, label = parts
                if (line_id, sku_id) not in self._edges:
                    continue
                self._baseline_prod[(line_id, sku_id, self._label_to_index[label])] = float(qty)
            for raw_key, qty in baseline.shipment_qty:
                parts = raw_key.split("|")
                if len(parts) != 4 or parts[3] not in self._label_to_index:
                    continue
                origin, dest, sku_id, label = parts
                if (origin, dest) not in self._ship_groups or sku_id not in ctx.skus:
                    continue
                self._baseline_ship[(origin, dest, sku_id, self._label_to_index[label])] = float(qty)

    def _zone(self, ctx: NoBuildContext, period: int) -> str:
        frozen = int(ctx.config.frozen_periods)
        slushy = int(ctx.config.slushy_periods)
        if period < frozen:
            return "FROZEN"
        if period < frozen + slushy:
            return "SLUSHY"
        return "FREE"

    def _shipment_vars(self, ctx: NoBuildContext, origin: str, dest: str, sku: str, period: int) -> list[MipVar]:
        return [
            ctx.flow(arc.lane_id, sku, period)
            for arc in self._ship_groups.get((origin, dest), ())
            if ctx.arc_carries(arc, sku)
        ]

    # ---- 模块协议 ----

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._prepare(ctx)
        strict = ctx.config.strict_hard_constraints
        for key, hard in sorted(self._firm_hard.items()):
            if hard and strict:
                continue
            line_id, sku_id, index = key
            ctx.slack("FSLK", (line_id, sku_id, ctx.period_label(index)))

        for (line_id, sku_id, index) in sorted(self._baseline_prod):
            zone = self._zone(ctx, index)
            if zone == "FROZEN":
                ub = 0.0 if strict else None
                label = ctx.period_label(index)
                ctx.slack("FUP", (line_id, sku_id, label), ub=ub)
                ctx.slack("FDN", (line_id, sku_id, label), ub=ub)
            elif ctx.config.churn_penalty_cny_per_unit > 0:
                label = ctx.period_label(index)
                ctx.slack("CP", (line_id, sku_id, label))
                ctx.slack("CN", (line_id, sku_id, label))

        for (origin, dest, sku, index) in sorted(self._baseline_ship):
            zone = self._zone(ctx, index)
            label = ctx.period_label(index)
            if zone == "FROZEN":
                ub = 0.0 if strict else None
                ctx.slack("SFUP", (origin, dest, sku, label), ub=ub)
                ctx.slack("SFDN", (origin, dest, sku, label), ub=ub)
            elif ctx.config.churn_penalty_cny_per_unit > 0:
                ctx.slack("SCP", (origin, dest, sku, label))
                ctx.slack("SCN", (origin, dest, sku, label))

        if ctx.config.capacity_adjust_penalty_cny_per_hour > 0:
            for (line_id, sku_id) in sorted(self._edges):
                for period in ctx.periods:
                    if period == 0:
                        continue
                    label = ctx.period_label(period)
                    ctx.slack("DUP", (line_id, sku_id, label))
                    ctx.slack("DDN", (line_id, sku_id, label))

    def register_constraints(self, ctx: NoBuildContext) -> None:
        strict = ctx.config.strict_hard_constraints
        for (line_id, sku_id, index), qty in sorted(self._firm.items()):
            label = ctx.period_label(index)
            terms: list[tuple[MipVar, float]] = [(ctx.production(line_id, sku_id, index), 1.0)]
            if not (self._firm_hard.get((line_id, sku_id, index), False) and strict):
                terms.append((ctx.slack("FSLK", (line_id, sku_id, label)), 1.0))
            ctx.add_constraint(
                f"FIRM|{line_id}|{sku_id}|{label}",
                lb=qty,
                ub=None,
                terms=terms,
                category="FIRM_ORDER",
                period_id=label,
                entity_id=line_id,
                sku_id=sku_id,
                description_zh=f"{label} 期产线 {line_id} 已确认工单 {sku_id} 不少于 {qty:,.0f} 件",
                suggested_action_zh="调整锁定期工单或释放该产线产能",
            )

        for (line_id, sku_id, index), prev in sorted(self._baseline_prod.items()):
            label = ctx.period_label(index)
            zone = self._zone(ctx, index)
            if zone == "FROZEN":
                terms = [
                    (ctx.production(line_id, sku_id, index), 1.0),
                    (ctx.slack("FUP", (line_id, sku_id, label)), -1.0),
                    (ctx.slack("FDN", (line_id, sku_id, label)), 1.0),
                ]
                ctx.add_constraint(
                    f"FRZP|{line_id}|{sku_id}|{label}",
                    lb=prev,
                    ub=prev,
                    terms=terms,
                    category="FROZEN_ZONE",
                    period_id=label,
                    entity_id=line_id,
                    sku_id=sku_id,
                    description_zh=f"冻结期 {label} 产线 {line_id} 的 {sku_id} 产量须等于上期基线 {prev:,.0f} 件",
                    suggested_action_zh="解除冻结或与计划员确认基线调整",
                )
            elif ctx.config.churn_penalty_cny_per_unit > 0:
                terms = [
                    (ctx.production(line_id, sku_id, index), 1.0),
                    (ctx.slack("CP", (line_id, sku_id, label)), -1.0),
                    (ctx.slack("CN", (line_id, sku_id, label)), 1.0),
                ]
                ctx.add_constraint(
                    f"CHNP|{line_id}|{sku_id}|{label}",
                    lb=prev,
                    ub=prev,
                    terms=terms,
                    category="CHURN_PENALTY",
                    period_id=label,
                    entity_id=line_id,
                    sku_id=sku_id,
                    description_zh=f"{label} 期产线 {line_id} 的 {sku_id} 产量相对上期基线 {prev:,.0f} 件的增减受防抖动惩罚",
                    suggested_action_zh="降低排产波动或与计划员确认基线调整",
                )

        for (origin, dest, sku, index), prev in sorted(self._baseline_ship.items()):
            label = ctx.period_label(index)
            zone = self._zone(ctx, index)
            flow_terms = [(var, 1.0) for var in self._shipment_vars(ctx, origin, dest, sku, index)]
            if zone == "FROZEN":
                terms = flow_terms + [
                    (ctx.slack("SFUP", (origin, dest, sku, label)), -1.0),
                    (ctx.slack("SFDN", (origin, dest, sku, label)), 1.0),
                ]
                ctx.add_constraint(
                    f"FRZS|{origin}|{dest}|{sku}|{label}",
                    lb=prev,
                    ub=prev,
                    terms=terms,
                    category="FROZEN_ZONE",
                    period_id=label,
                    entity_id=f"{origin}->{dest}",
                    sku_id=sku,
                    description_zh=f"冻结期 {label} {origin}→{dest} 的 {sku} 发运量须等于上期基线 {prev:,.0f} 件",
                    suggested_action_zh="解除冻结或与计划员确认基线调整",
                )
            elif ctx.config.churn_penalty_cny_per_unit > 0:
                terms = flow_terms + [
                    (ctx.slack("SCP", (origin, dest, sku, label)), -1.0),
                    (ctx.slack("SCN", (origin, dest, sku, label)), 1.0),
                ]
                ctx.add_constraint(
                    f"CHNS|{origin}|{dest}|{sku}|{label}",
                    lb=prev,
                    ub=prev,
                    terms=terms,
                    category="CHURN_PENALTY",
                    period_id=label,
                    entity_id=f"{origin}->{dest}",
                    sku_id=sku,
                    description_zh=f"{label} 期 {origin}→{dest} 的 {sku} 发运量相对上期基线 {prev:,.0f} 件的增减受防抖动惩罚",
                    suggested_action_zh="降低发运波动或与计划员确认基线调整",
                )

        if ctx.config.capacity_adjust_penalty_cny_per_hour > 0:
            for (line_id, sku_id), edge in sorted(self._edges.items()):
                for period in ctx.periods:
                    if period == 0:
                        continue
                    label = ctx.period_label(period)
                    terms = [
                        (ctx.production(line_id, sku_id, period), 1.0),
                        (ctx.production(line_id, sku_id, period - 1), -1.0),
                        (ctx.slack("DUP", (line_id, sku_id, label)), -1.0),
                        (ctx.slack("DDN", (line_id, sku_id, label)), 1.0),
                    ]
                    ctx.add_constraint(
                        f"DAMP|{line_id}|{sku_id}|{label}",
                        lb=0.0,
                        ub=0.0,
                        terms=terms,
                        category="CAPACITY_DAMPING",
                        period_id=label,
                        entity_id=line_id,
                        sku_id=sku_id,
                        description_zh=f"{label} 期产线 {line_id} 的 {sku_id} 产量变化受产能调整阻尼惩罚",
                        suggested_action_zh="平滑相邻期间排产，降低产能调整成本",
                    )

    def register_objective(self, ctx: NoBuildContext) -> None:
        churn = float(ctx.config.churn_penalty_cny_per_unit)
        for (line_id, sku_id, index), _prev in sorted(self._baseline_prod.items()):
            label = ctx.period_label(index)
            zone = self._zone(ctx, index)
            if zone == "FROZEN":
                ctx.add_objective(ctx.slack("FUP", (line_id, sku_id, label)), FROZEN_DEVIATION_PENALTY_CNY)
                ctx.add_objective(ctx.slack("FDN", (line_id, sku_id, label)), FROZEN_DEVIATION_PENALTY_CNY)
            elif churn > 0:
                weight = SLUSHY_CHURN_WEIGHT if zone == "SLUSHY" else FREE_CHURN_WEIGHT
                ctx.add_objective(ctx.slack("CP", (line_id, sku_id, label)), churn * weight)
                ctx.add_objective(ctx.slack("CN", (line_id, sku_id, label)), churn * weight)

        for (origin, dest, sku, index), _prev in sorted(self._baseline_ship.items()):
            label = ctx.period_label(index)
            zone = self._zone(ctx, index)
            if zone == "FROZEN":
                ctx.add_objective(
                    ctx.slack("SFUP", (origin, dest, sku, label)), FROZEN_DEVIATION_PENALTY_CNY
                )
                ctx.add_objective(
                    ctx.slack("SFDN", (origin, dest, sku, label)), FROZEN_DEVIATION_PENALTY_CNY
                )
            elif churn > 0:
                weight = SLUSHY_CHURN_WEIGHT if zone == "SLUSHY" else FREE_CHURN_WEIGHT
                ctx.add_objective(
                    ctx.slack("SCP", (origin, dest, sku, label)),
                    churn * weight * SHIPMENT_CHURN_WEIGHT_FACTOR,
                )
                ctx.add_objective(
                    ctx.slack("SCN", (origin, dest, sku, label)),
                    churn * weight * SHIPMENT_CHURN_WEIGHT_FACTOR,
                )

        for (line_id, sku_id, index), _qty in sorted(self._firm.items()):
            if self._firm_hard.get((line_id, sku_id, index), False) and ctx.config.strict_hard_constraints:
                continue
            ctx.add_objective(
                ctx.slack("FSLK", (line_id, sku_id, ctx.period_label(index))),
                FIRM_SLACK_PENALTY_CNY,
            )

        if ctx.config.capacity_adjust_penalty_cny_per_hour > 0:
            for (line_id, sku_id), edge in sorted(self._edges.items()):
                rate = max(1.0, float(edge.rate_units_per_hour))
                unit_penalty = capacity_adjust_penalty_cny_per_unit(
                    float(ctx.config.capacity_adjust_penalty_cny_per_hour), 1.0 / rate
                )
                for period in ctx.periods:
                    if period == 0:
                        continue
                    label = ctx.period_label(period)
                    ctx.add_objective(ctx.slack("DUP", (line_id, sku_id, label)), unit_penalty)
                    ctx.add_objective(ctx.slack("DDN", (line_id, sku_id, label)), unit_penalty)

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows: list[dict[str, object]] = []
        relaxations: list[dict[str, object]] = []
        firm_cost = 0.0
        frozen_cost = 0.0
        churn_cost = 0.0
        damping_cost = 0.0

        for (line_id, sku_id, index), qty in sorted(self._firm.items()):
            label = ctx.period_label(index)
            value = ctx.production(line_id, sku_id, index).solution_value()
            rows.append(
                {
                    "kind": "FIRM",
                    "key": f"{line_id}|{sku_id}",
                    "period": label,
                    "value": value,
                    "baseline": qty,
                    "deviation": value - qty,
                }
            )
            if not (self._firm_hard.get((line_id, sku_id, index), False) and ctx.config.strict_hard_constraints):
                slack_qty = ctx.slack("FSLK", (line_id, sku_id, label)).solution_value()
                if slack_qty > 0:
                    firm_cost += slack_qty * FIRM_SLACK_PENALTY_CNY
                    relaxations.append(
                        {"kind": "FSLK", "key": f"{line_id}|{sku_id}", "period": label, "qty": slack_qty}
                    )

        for (line_id, sku_id, index), prev in sorted(self._baseline_prod.items()):
            label = ctx.period_label(index)
            zone = self._zone(ctx, index)
            value = ctx.production(line_id, sku_id, index).solution_value()
            rows.append(
                {
                    "kind": f"{zone}_PRODUCTION",
                    "key": f"{line_id}|{sku_id}",
                    "period": label,
                    "value": value,
                    "baseline": prev,
                    "deviation": value - prev,
                }
            )
            if zone == "FROZEN":
                up = ctx.slack("FUP", (line_id, sku_id, label)).solution_value()
                down = ctx.slack("FDN", (line_id, sku_id, label)).solution_value()
                frozen_cost += (up + down) * FROZEN_DEVIATION_PENALTY_CNY
                for kind, qty in (("FUP", up), ("FDN", down)):
                    if qty > 0:
                        relaxations.append(
                            {"kind": kind, "key": f"{line_id}|{sku_id}", "period": label, "qty": qty}
                        )
            elif ctx.config.churn_penalty_cny_per_unit > 0:
                weight = SLUSHY_CHURN_WEIGHT if zone == "SLUSHY" else FREE_CHURN_WEIGHT
                churn_cost += (
                    ctx.slack("CP", (line_id, sku_id, label)).solution_value()
                    + ctx.slack("CN", (line_id, sku_id, label)).solution_value()
                ) * float(ctx.config.churn_penalty_cny_per_unit) * weight

        for (origin, dest, sku, index), prev in sorted(self._baseline_ship.items()):
            label = ctx.period_label(index)
            zone = self._zone(ctx, index)
            value = sum(var.solution_value() for var in self._shipment_vars(ctx, origin, dest, sku, index))
            rows.append(
                {
                    "kind": f"{zone}_SHIPMENT",
                    "key": f"{origin}|{dest}|{sku}",
                    "period": label,
                    "value": value,
                    "baseline": prev,
                    "deviation": value - prev,
                }
            )
            if zone == "FROZEN":
                up = ctx.slack("SFUP", (origin, dest, sku, label)).solution_value()
                down = ctx.slack("SFDN", (origin, dest, sku, label)).solution_value()
                frozen_cost += (up + down) * FROZEN_DEVIATION_PENALTY_CNY
                for kind, qty in (("SFUP", up), ("SFDN", down)):
                    if qty > 0:
                        relaxations.append(
                            {"kind": kind, "key": f"{origin}|{dest}|{sku}", "period": label, "qty": qty}
                        )
            elif ctx.config.churn_penalty_cny_per_unit > 0:
                weight = SLUSHY_CHURN_WEIGHT if zone == "SLUSHY" else FREE_CHURN_WEIGHT
                churn_cost += (
                    ctx.slack("SCP", (origin, dest, sku, label)).solution_value()
                    + ctx.slack("SCN", (origin, dest, sku, label)).solution_value()
                ) * float(ctx.config.churn_penalty_cny_per_unit) * weight * SHIPMENT_CHURN_WEIGHT_FACTOR

        if ctx.config.capacity_adjust_penalty_cny_per_hour > 0:
            for (line_id, sku_id), edge in sorted(self._edges.items()):
                rate = max(1.0, float(edge.rate_units_per_hour))
                unit_penalty = capacity_adjust_penalty_cny_per_unit(
                    float(ctx.config.capacity_adjust_penalty_cny_per_hour), 1.0 / rate
                )
                for period in ctx.periods:
                    if period == 0:
                        continue
                    label = ctx.period_label(period)
                    up = ctx.slack("DUP", (line_id, sku_id, label)).solution_value()
                    down = ctx.slack("DDN", (line_id, sku_id, label)).solution_value()
                    damping_cost += (up + down) * unit_penalty
                    rows.append(
                        {
                            "kind": "DAMPING",
                            "key": f"{line_id}|{sku_id}",
                            "period": label,
                            "value": ctx.production(line_id, sku_id, period).solution_value()
                            - ctx.production(line_id, sku_id, period - 1).solution_value(),
                            "baseline": 0.0,
                            "deviation": up + down,
                        }
                    )

        return NoModuleResult(
            tables={
                "stability": pd.DataFrame(rows, columns=STABILITY_COLUMNS),
                "relaxations": pd.DataFrame(relaxations, columns=RELAXATION_COLUMNS),
            },
            costs={
                "锁定工单缺口惩罚": firm_cost,
                "冻结区偏离惩罚": frozen_cost,
                "防抖动惩罚": churn_cost,
                "产能调整阻尼": damping_cost,
            },
        )
