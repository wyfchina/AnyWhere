"""NO-L3 安全库存软约束（``requires_mip=False``）。

期末库存低于目标时按缺口计提罚金（软约束，不硬性阻断），与 ``inventory_policies`` 的硬性策略并存。
缺口变量上界取目标库存本身（不会超过目标），不引入全局大 M。
"""

from __future__ import annotations

import pandas as pd

from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.no.modules.scope_utils import period_indices

SAFETY_STOCK_COLUMNS = [
    "target_id",
    "site_id",
    "sku_id",
    "period",
    "min_qty",
    "ending_qty",
    "shortfall_qty",
    "penalty_per_unit_cny",
    "penalty_cny",
]

PENALTY_LABEL = "安全库存罚金"


class SafetyStockModule:
    """NO-L3 安全库存软约束：期末库存缺口的罚金目标项与明细。"""

    name = "safety_stock"
    requires_mip = False

    def __init__(self) -> None:
        self._keys: list[tuple[str, str, str, int, float, float]] = []

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._keys = []
        if not ctx.ir.safety_stock_targets:
            return
        holding = set(ctx.holding_pairs())
        for target in ctx.ir.safety_stock_targets:
            if (target.site_id, target.sku_id) not in holding:
                raise ValueError(
                    f"安全库存目标 {target.target_id} 的 (站点, SKU) 不在持货范围内："
                    f"{target.site_id}/{target.sku_id}"
                )
            if target.period:
                periods = period_indices(
                    ctx.ir, target.period, target.period, f"安全库存目标 {target.target_id}"
                )
            else:
                periods = tuple(ctx.periods)
            for period in periods:
                ctx.variable(
                    "SSG",
                    (target.target_id, ctx.period_label(period)),
                    category="SAFETY_STOCK",
                    description_zh=(
                        f"安全库存目标 {target.target_id} 在 "
                        f"{ctx.period_label(period)} 的库存缺口（件）"
                    ),
                    ub=float(target.min_qty),
                )
                self._keys.append(
                    (
                        target.target_id,
                        target.site_id,
                        target.sku_id,
                        period,
                        float(target.min_qty),
                        float(target.penalty_per_unit),
                    )
                )

    def register_constraints(self, ctx: NoBuildContext) -> None:
        for target_id, site, sku, period, min_qty, _ in self._keys:
            label = ctx.period_label(period)
            ctx.add_constraint(
                f"SS|{target_id}|{label}",
                lb=min_qty,
                ub=None,
                terms=[
                    (ctx.ending_inventory(site, sku, period), 1.0),
                    (ctx.variable("SSG", (target_id, label), category="SAFETY_STOCK",
                                  description_zh="安全库存缺口"), 1.0),
                ],
                category="SAFETY_STOCK",
                period_id=label,
                entity_id=site,
                sku_id=sku,
                description_zh=(
                    f"{label} 期 {site} 的 {sku} 期末库存加缺口不低于目标 {min_qty:,.0f} 件"
                ),
                suggested_action_zh="补充安全库存目标或放宽目标量",
            )

    def register_objective(self, ctx: NoBuildContext) -> None:
        for target_id, _, _, period, _, penalty in self._keys:
            if penalty > 0:
                ctx.add_objective(
                    ctx.variable(
                        "SSG",
                        (target_id, ctx.period_label(period)),
                        category="SAFETY_STOCK",
                        description_zh="安全库存缺口",
                    ),
                    penalty,
                )

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows: list[dict[str, object]] = []
        total = 0.0
        for target_id, site, sku, period, min_qty, penalty in self._keys:
            label = ctx.period_label(period)
            ending = float(ctx.ending_inventory(site, sku, period).solution_value())
            shortfall = float(
                ctx.variable(
                    "SSG", (target_id, label), category="SAFETY_STOCK", description_zh="安全库存缺口"
                ).solution_value()
            )
            cost = shortfall * penalty
            total += cost
            rows.append(
                {
                    "target_id": target_id,
                    "site_id": site,
                    "sku_id": sku,
                    "period": label,
                    "min_qty": min_qty,
                    "ending_qty": ending,
                    "shortfall_qty": shortfall,
                    "penalty_per_unit_cny": penalty,
                    "penalty_cny": cost,
                }
            )
        if not self._keys:
            return NoModuleResult()
        return NoModuleResult(
            tables={"safety_stock": pd.DataFrame(rows, columns=SAFETY_STOCK_COLUMNS)},
            costs={PENALTY_LABEL: total},
        )
