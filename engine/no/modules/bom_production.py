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
* **最小产量下限（2.5b）**：制造边可选登记 ``min_throughput_qty > 0``，此时该边每期产量
  只能是「0」或「不小于下限」：由 0-1 变量 ``PROD_ON`` 联动
  （``产量 ≥ 下限 × 启用`` 且 ``产量 ≤ M × 启用``）。联动上界 ``M`` 取「全期毛需求（BOM 展开后）
  + 期初库存 + 下限本身」——任何期间产量超过该值都只会增加持货成本，不可能出现在最优解中，
  因此不会切掉任何有意义的解；无需求时 ``M`` 退化为下限本身（要么按下限生产，要么不生产）。
  登记了下限即需要 0-1 变量，模块自动 ``requires_mip=True``（由 module_registry 在建 backend 前传入）；
  缺省 ``min_throughput_qty = 0`` 不建任何变量，既有行为与指纹逐位不变。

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

    def __init__(self, *, min_throughput: bool = False) -> None:
        # 登记了最小产量下限的制造边需要 0-1 变量：必须在建 backend 之前声明需要 MIP
        self.requires_mip = bool(min_throughput)
        self._min_throughput = bool(min_throughput)
        self._edges: dict[tuple[str, str], NoManufacturingEdge] = {}
        self._bom: dict[str, dict[str, float]] = {}
        self._supply: dict[str, NoSupplyEdge] = {}
        self._big_m: dict[tuple[str, str], float] = {}

    def _horizon_need(self, ctx: NoBuildContext) -> dict[str, float]:
        """各 SKU 的全期毛需求（含 BOM 展开到父项）。"""
        parents: dict[str, list[tuple[str, float]]] = {}
        for link in ctx.ir.bom_links:
            parents.setdefault(link.component_sku, []).append(
                (link.parent_sku, float(link.qty_per_parent))
            )
        direct: dict[str, float] = {}
        for demand in ctx.ir.demands:
            direct[demand.sku_id] = direct.get(demand.sku_id, 0.0) + float(demand.qty)

        def need_of(sku: str, stack: set[str]) -> float:
            if sku in stack:
                # BOM 环：退化为「直接需求 + 全部单耗之和」的保守上界
                return direct.get(sku, 0.0) + sum(qty for items in parents.values() for _, qty in items)
            total = direct.get(sku, 0.0)
            for parent, qty in parents.get(sku, ()):
                total += qty * need_of(parent, stack | {sku})
            return total

        return {sku: need_of(sku, set()) for sku in ctx.skus}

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

        # 最小产量下限：0-1 启用变量 + 联动上界 M
        self._big_m = {}
        min_edges = [edge for edge in ir.manufacturing_edges if float(edge.min_throughput_qty) > 0]
        if min_edges:
            if not self._min_throughput:
                raise ValueError(
                    "制造边登记了 min_throughput_qty（最小产量下限），需要 MIP 0-1 变量："
                    "请由 module_registry 以 min_throughput=True 构造 BomProductionModule"
                )
            need = self._horizon_need(ctx)
            initial: dict[str, float] = {}
            for inventory in ir.inventories:
                initial[inventory.sku_id] = initial.get(inventory.sku_id, 0.0) + float(
                    inventory.initial_on_hand
                )
            for edge in min_edges:
                key = (edge.line_id, edge.sku_id)
                min_qty = float(edge.min_throughput_qty)
                self._big_m[key] = max(
                    min_qty, need.get(edge.sku_id, 0.0) + initial.get(edge.sku_id, 0.0) + min_qty
                )
                for period in ctx.periods:
                    ctx.variable(
                        "PROD_ON",
                        (edge.line_id, edge.sku_id, ctx.period_label(period)),
                        category="PRODUCTION_MIN_THROUGHPUT",
                        description_zh=(
                            f"{ctx.period_label(period)} 期产线 {edge.line_id} 是否生产 {edge.sku_id}"
                            f"（最小产量下限 {min_qty:,.0f} 件）"
                        ),
                        lb=0.0,
                        ub=1.0,
                        integer=True,
                    )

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
                min_qty = float(edge.min_throughput_qty)
                if min_qty > 0:
                    label = ctx.period_label(period)
                    enabled = ctx.variable(
                        "PROD_ON",
                        (line_id, sku_id, label),
                        category="PRODUCTION_MIN_THROUGHPUT",
                        description_zh=f"{label} 期产线 {line_id} 是否生产 {sku_id}",
                        lb=0.0,
                        ub=1.0,
                        integer=True,
                    )
                    ctx.add_constraint(
                        f"MINPROD|{line_id}|{sku_id}|{label}",
                        lb=0.0,
                        ub=None,
                        terms=[(production, 1.0), (enabled, -min_qty)],
                        category="PRODUCTION_MIN_THROUGHPUT",
                        period_id=label,
                        entity_id=line_id,
                        sku_id=sku_id,
                        description_zh=(
                            f"{label} 期产线 {line_id} 生产 {sku_id} 时产量不得低于 "
                            f"{min_qty:,.0f} 件（最小产量下限）"
                        ),
                        suggested_action_zh="下调最小产量下限，或把该期需求合并到满足下限的期间生产",
                    )
                    ctx.add_constraint(
                        f"MAXPROD|{line_id}|{sku_id}|{label}",
                        lb=None,
                        ub=0.0,
                        terms=[(production, 1.0), (enabled, -self._big_m[(line_id, sku_id)])],
                        category="PRODUCTION_MIN_THROUGHPUT",
                        period_id=label,
                        entity_id=line_id,
                        sku_id=sku_id,
                        description_zh=(
                            f"{label} 期产线 {line_id} 未启用生产 {sku_id} 时产量必须为 0"
                            f"（联动上界 M={self._big_m[(line_id, sku_id)]:,.0f} 件）"
                        ),
                        suggested_action_zh="核对全期毛需求与期初库存口径，确认联动上界未误切有效解",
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
