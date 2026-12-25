"""L0 库存持有模块：期末库存变量、持货成本与库存视图。

跨期结转通过流量守恒方程中的「上期期末 = 本期期初」实现，本模块不重复登记结转约束。
持货成本按期末库存计价：年费率 × 货值 × 计划期天数 / 年化口径天数
（``NoRunConfig.holding_day_count_basis``，默认 365）。
"""

from __future__ import annotations

import pandas as pd

from engine.no.module_base import NoBuildContext, NoModuleResult

INVENTORY_COLUMNS = [
    "site_id",
    "sku_id",
    "period",
    "beginning_qty",
    "ending_qty",
    "holding_cost_cny_per_unit",
    "holding_cost_cny",
]


class InventoryCarryModule:
    """L0 库存持有：期末库存变量、持货成本目标项与期初/期末库存明细。"""

    name = "inventory_carry"
    requires_mip = False

    def register_variables(self, ctx: NoBuildContext) -> None:
        for site, sku in ctx.holding_pairs():
            for period in ctx.periods:
                ctx.ending_inventory(site, sku, period)

    def register_constraints(self, ctx: NoBuildContext) -> None:
        """结转关系已由流量守恒方程实现（见模块 docstring），此处无需重复登记。"""
        return None

    def register_objective(self, ctx: NoBuildContext) -> None:
        for site, sku in ctx.holding_pairs():
            inventory = ctx.inventory(site, sku)
            unit_cost = inventory.holding_cost_per_unit_period if inventory else 0.0
            for period in ctx.periods:
                # 基准期持货单价按当期 capacity_scale 折算；等长网格恒为 1.0（既有行为不变）
                ctx.add_objective(
                    ctx.ending_inventory(site, sku, period), unit_cost * ctx.period_scale(period)
                )

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows: list[dict[str, object]] = []
        holding_cost_total = 0.0
        for site, sku in ctx.holding_pairs():
            inventory = ctx.inventory(site, sku)
            base_unit_cost = inventory.holding_cost_per_unit_period if inventory else 0.0
            beginning = inventory.initial_on_hand if inventory else 0.0
            for period in ctx.periods:
                unit_cost = base_unit_cost * ctx.period_scale(period)
                ending = ctx.ending_inventory(site, sku, period).solution_value()
                holding_cost = ending * unit_cost
                holding_cost_total += holding_cost
                rows.append(
                    {
                        "site_id": site,
                        "sku_id": sku,
                        "period": ctx.period_label(period),
                        "beginning_qty": beginning,
                        "ending_qty": ending,
                        "holding_cost_cny_per_unit": unit_cost,
                        "holding_cost_cny": holding_cost,
                    }
                )
                beginning = ending
        return NoModuleResult(
            tables={"inventory": pd.DataFrame(rows, columns=INVENTORY_COLUMNS)},
            cost=holding_cost_total,
            cost_label="持货成本",
        )
