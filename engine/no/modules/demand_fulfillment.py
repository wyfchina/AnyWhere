"""L0 需求满足模块：需求硬约束，或带惩罚的缺货与服务下限。"""

from __future__ import annotations

import pandas as pd

from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.sop.solver_backend import MipVar

DEMAND_COLUMNS = [
    "customer_id",
    "sku_id",
    "period",
    "demand_qty",
    "delivered_qty",
    "unmet_qty",
    "penalty_cny_per_unit",
    "penalty_cost_cny",
]


class DemandFulfillmentModule:
    """L0 需求满足：送达量 + 未满足量 = 需求；缺货按惩罚计价，可选服务下限。"""

    name = "demand_fulfillment"
    requires_mip = False

    def register_variables(self, ctx: NoBuildContext) -> None:
        for demand in ctx.ir.demands:
            ctx.delivered(demand.customer_id, demand.sku_id, demand.period)
            if ctx.config.allow_unmet_demand:
                ctx.unmet(demand.customer_id, demand.sku_id, demand.period)

    def register_constraints(self, ctx: NoBuildContext) -> None:
        allow_unmet = ctx.config.allow_unmet_demand
        floor = ctx.config.min_service_level
        for demand in ctx.ir.demands:
            label = ctx.period_label(demand.period)
            key = f"{demand.customer_id}|{demand.sku_id}|{label}"
            terms: list[tuple[MipVar, float]] = [
                (ctx.delivered(demand.customer_id, demand.sku_id, demand.period), 1.0)
            ]
            unmet: MipVar | None = None
            if allow_unmet:
                unmet = ctx.unmet(demand.customer_id, demand.sku_id, demand.period)
                terms.append((unmet, 1.0))
            ctx.add_constraint(
                f"DEM|{key}",
                lb=demand.qty,
                ub=demand.qty,
                terms=terms,
                category="DEMAND",
                period_id=label,
                entity_id=demand.customer_id,
                sku_id=demand.sku_id,
                description_zh=f"{demand.customer_id} 在 {label} 对 {demand.sku_id} 的需求 {demand.qty:g} 件必须由送达量满足",
                suggested_action_zh="补充可达该需求站点的供给或车道，或显式允许缺货并设置惩罚",
            )
            if unmet is not None and floor is not None:
                max_unmet = (1.0 - floor) * demand.qty
                ctx.add_constraint(
                    f"SVC|{key}",
                    lb=None,
                    ub=max_unmet,
                    terms=[(unmet, 1.0)],
                    category="SERVICE_FLOOR",
                    period_id=label,
                    entity_id=demand.customer_id,
                    sku_id=demand.sku_id,
                    description_zh=f"{demand.customer_id} 在 {label} 对 {demand.sku_id} 的未满足量不得超过 {max_unmet:g} 件（服务下限 {floor:.0%}）",
                    suggested_action_zh="提高供给能力或下调服务下限",
                )

    def register_objective(self, ctx: NoBuildContext) -> None:
        if not ctx.config.allow_unmet_demand:
            return
        for demand in ctx.ir.demands:
            penalty = float(demand.penalty_per_unit or 0.0)
            ctx.add_objective(ctx.unmet(demand.customer_id, demand.sku_id, demand.period), penalty)

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        allow_unmet = ctx.config.allow_unmet_demand
        rows: list[dict[str, object]] = []
        penalty_cost_total = 0.0
        for demand in ctx.ir.demands:
            delivered_qty = ctx.delivered(demand.customer_id, demand.sku_id, demand.period).solution_value()
            unmet_qty = (
                ctx.unmet(demand.customer_id, demand.sku_id, demand.period).solution_value()
                if allow_unmet
                else 0.0
            )
            penalty = float(demand.penalty_per_unit or 0.0)
            penalty_cost = unmet_qty * penalty
            penalty_cost_total += penalty_cost
            rows.append(
                {
                    "customer_id": demand.customer_id,
                    "sku_id": demand.sku_id,
                    "period": ctx.period_label(demand.period),
                    "demand_qty": demand.qty,
                    "delivered_qty": delivered_qty,
                    "unmet_qty": unmet_qty,
                    "penalty_cny_per_unit": penalty,
                    "penalty_cost_cny": penalty_cost,
                }
            )
        return NoModuleResult(
            tables={"demand": pd.DataFrame(rows, columns=DEMAND_COLUMNS)},
            cost=penalty_cost_total,
            cost_label="缺货惩罚",
        )
