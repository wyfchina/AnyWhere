"""L1 制造与采购模块：制造资质边（Deny by Default）、BOM 耗用、多级自产半成品与显式采购。

口径：

* **制造资质边**：只有 ``manufacturing_edges`` 登记的「产线 × SKU」才创建生产变量，
  未登记的组合一律不可生产（默认拒绝，不做隐式兜底）。
* **BOM 耗用**：每生产 1 件父项，按 ``component_qty / yield_rate`` 扣减组件；
  组件本身若也是制造资质边上的 SKU，则在同一工厂内自产并再次进入守恒方程，天然支持多级半成品。
* **采购**：只按 ``supply_edges`` 创建采购变量，单件成本 = 供应边单价，
  上限取 ``max_period_capacity_qty``（缺省为无上限）。采购直接注入工厂原料守恒方程，
  不经过车道（与旧 ``planner.py`` 一致），入库装卸费由 ``warehouse_capacity`` 按托盘计价。
* **优先序微调**：BACKUP 角色按 ``0.01 × priority_rank`` 元/件追加极小成本，用于在成本等价时优先主源。

生产、耗用与采购一律通过上下文的节点平衡项登记机制注入 ``(site, sku, period)`` 守恒方程，
本模块不直接创建任何守恒约束。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import NoManufacturingEdge, NoSupplyEdge
from engine.no.module_base import NoBuildContext, NoModuleResult

PRODUCTION_COLUMNS = [
    "factory_id",
    "line_id",
    "sku_id",
    "period",
    "qty",
    "hours",
    "unit_cost_cny",
    "cost_cny",
]
PURCHASE_COLUMNS = [
    "edge_id",
    "supplier_id",
    "factory_id",
    "raw_sku_id",
    "period",
    "qty",
    "unit_cost_cny",
    "cost_cny",
]


def _tie_cost(role: str, priority_rank: int) -> float:
    """BACKUP 角色的优先序微调成本（元/件）；PRIMARY 恒为 0。"""
    return 0.01 * int(priority_rank) if str(role).upper() == "BACKUP" else 0.0


class BomProductionModule:
    """L1 制造与采购：生产/采购变量、BOM 耗用注入与加工/采购成本。"""

    name = "bom_production"
    requires_mip = False

    def __init__(self) -> None:
        self._edges: dict[tuple[str, str], NoManufacturingEdge] = {}
        self._bom: dict[str, dict[str, float]] = {}
        self._supply: dict[str, NoSupplyEdge] = {}

    def register_variables(self, ctx: NoBuildContext) -> None:
        ir = ctx.ir
        self._edges = {(edge.line_id, edge.sku_id): edge for edge in ir.manufacturing_edges}
        self._supply = {edge.edge_id: edge for edge in ir.supply_edges}
        self._bom = {}
        for link in ir.bom_links:
            self._bom.setdefault(link.parent_sku, {})[link.component_sku] = float(link.qty_per_parent)

        for line_id, sku_id in sorted(self._edges):
            for period in ctx.periods:
                ctx.production(line_id, sku_id, period)
        for edge in ir.supply_edges:
            for period in ctx.periods:
                ctx.purchase(edge.edge_id, period, ub=edge.max_period_capacity_qty)

        for edge in ir.manufacturing_edges:
            ctx.require_holding(edge.factory_id, edge.sku_id)
            for component in self._bom.get(edge.sku_id, {}):
                ctx.require_holding(edge.factory_id, component)
        for edge in ir.supply_edges:
            ctx.require_holding(edge.factory_id, edge.raw_sku_id)

    def register_constraints(self, ctx: NoBuildContext) -> None:
        for (line_id, sku_id), edge in sorted(self._edges.items()):
            yield_rate = max(0.05, min(1.0, float(edge.yield_rate)))
            for period in ctx.periods:
                production = ctx.production(line_id, sku_id, period)
                ctx.add_balance_term(edge.factory_id, sku_id, period, production, 1.0)
                for component, qty in sorted(self._bom.get(sku_id, {}).items()):
                    # 组件为流出项：守恒方程口径为「期初 + 流入 + 供给 + 注入 − 流出 = 期末」
                    ctx.add_balance_term(
                        edge.factory_id, component, period, production, -qty / yield_rate
                    )
        for edge in ctx.ir.supply_edges:
            for period in ctx.periods:
                ctx.add_balance_term(
                    edge.factory_id,
                    edge.raw_sku_id,
                    period,
                    ctx.purchase(edge.edge_id, period),
                    1.0,
                )

    def register_objective(self, ctx: NoBuildContext) -> None:
        for (line_id, sku_id), edge in sorted(self._edges.items()):
            unit_cost = float(edge.processing_cost_cny_per_unit) + _tie_cost(
                edge.role, edge.priority_rank
            )
            for period in ctx.periods:
                ctx.add_objective(ctx.production(line_id, sku_id, period), unit_cost)
        for edge in ctx.ir.supply_edges:
            unit_cost = float(edge.unit_cost_cny) + _tie_cost(edge.role, edge.priority_rank)
            for period in ctx.periods:
                ctx.add_objective(ctx.purchase(edge.edge_id, period), unit_cost)

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        production_rows: list[dict[str, object]] = []
        production_cost = 0.0
        for (line_id, sku_id), edge in sorted(self._edges.items()):
            unit_cost = float(edge.processing_cost_cny_per_unit) + _tie_cost(
                edge.role, edge.priority_rank
            )
            rate = max(1.0, float(edge.rate_units_per_hour))
            for period in ctx.periods:
                qty = ctx.production(line_id, sku_id, period).solution_value()
                cost = qty * unit_cost
                production_cost += cost
                production_rows.append(
                    {
                        "factory_id": edge.factory_id,
                        "line_id": line_id,
                        "sku_id": sku_id,
                        "period": ctx.period_label(period),
                        "qty": qty,
                        "hours": qty / rate,
                        "unit_cost_cny": unit_cost,
                        "cost_cny": cost,
                    }
                )

        purchase_rows: list[dict[str, object]] = []
        purchase_cost = 0.0
        for edge_id, edge in sorted(self._supply.items()):
            unit_cost = float(edge.unit_cost_cny) + _tie_cost(edge.role, edge.priority_rank)
            for period in ctx.periods:
                qty = ctx.purchase(edge_id, period).solution_value()
                cost = qty * unit_cost
                purchase_cost += cost
                purchase_rows.append(
                    {
                        "edge_id": edge_id,
                        "supplier_id": edge.supplier_id,
                        "factory_id": edge.factory_id,
                        "raw_sku_id": edge.raw_sku_id,
                        "period": ctx.period_label(period),
                        "qty": qty,
                        "unit_cost_cny": unit_cost,
                        "cost_cny": cost,
                    }
                )

        return NoModuleResult(
            tables={
                "production": pd.DataFrame(production_rows, columns=PRODUCTION_COLUMNS),
                "purchase": pd.DataFrame(purchase_rows, columns=PURCHASE_COLUMNS),
            },
            costs={"生产成本": production_cost, "采购成本": purchase_cost},
        )
