"""L0 流量守恒模块：车道流量、源点供给与节点流量平衡。

节点守恒口径：期初库存 + 期内流入 + 源点供给 + 其他模块注入项 − 期内流出 = 期末库存；
需求站点（sink）不持货，期内流入全部计为送达量。

本模块只负责登记车道流量、源点供给与期末库存三类平衡项并声明守恒行边界；
L1 模块（如 ``bom_production``）通过上下文向同一 ``(site, sku, period)`` 守恒方程注入线性项，
实际约束由内核在全部模块登记后统一创建。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import SINK_ROLE, SOURCE_ROLE
from engine.no.module_base import NoBuildContext, NoModuleResult

FLOW_COLUMNS = [
    "lane_id",
    "origin_site_id",
    "dest_site_id",
    "sku_id",
    "period",
    "qty",
    "unit_cost_cny",
    "cost_cny",
]
SUPPLY_COLUMNS = ["site_id", "sku_id", "period", "qty"]


class FlowBalanceModule:
    """L0 流量守恒：车道流量、源点供给与节点流量平衡。"""

    name = "flow_balance"
    requires_mip = False

    def register_variables(self, ctx: NoBuildContext) -> None:
        for arc in ctx.ir.arcs:
            for sku in ctx.skus:
                for period in ctx.periods:
                    ctx.flow(arc.lane_id, sku, period)
        for site in ctx.source_sites():
            for sku in ctx.skus:
                for period in ctx.periods:
                    ctx.supply(site, sku, period)

    def register_constraints(self, ctx: NoBuildContext) -> None:
        holding = set(ctx.holding_pairs())
        for node in ctx.ir.nodes:
            if node.role == SINK_ROLE:
                self._declare_sink_rows(ctx, node.site_id)
            else:
                self._declare_node_rows(ctx, node.site_id, holding)

    def register_objective(self, ctx: NoBuildContext) -> None:
        for arc in ctx.ir.arcs:
            for sku in ctx.skus:
                unit_cost = arc.unit_cost(sku)
                for period in ctx.periods:
                    ctx.add_objective(ctx.flow(arc.lane_id, sku, period), unit_cost)

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        flow_rows: list[dict[str, object]] = []
        transport_cost = 0.0
        for arc in ctx.ir.arcs:
            for sku in ctx.skus:
                unit_cost = arc.unit_cost(sku)
                for period in ctx.periods:
                    qty = ctx.flow(arc.lane_id, sku, period).solution_value()
                    cost = qty * unit_cost
                    transport_cost += cost
                    flow_rows.append(
                        {
                            "lane_id": arc.lane_id,
                            "origin_site_id": arc.origin,
                            "dest_site_id": arc.dest,
                            "sku_id": sku,
                            "period": ctx.period_label(period),
                            "qty": qty,
                            "unit_cost_cny": unit_cost,
                            "cost_cny": cost,
                        }
                    )

        supply_rows: list[dict[str, object]] = []
        for site in ctx.source_sites():
            for sku in ctx.skus:
                for period in ctx.periods:
                    supply_rows.append(
                        {
                            "site_id": site,
                            "sku_id": sku,
                            "period": ctx.period_label(period),
                            "qty": ctx.supply(site, sku, period).solution_value(),
                        }
                    )

        return NoModuleResult(
            tables={
                "flows": pd.DataFrame(flow_rows, columns=FLOW_COLUMNS),
                "supply": pd.DataFrame(supply_rows, columns=SUPPLY_COLUMNS),
            },
            cost=transport_cost,
            cost_label="运输成本",
        )

    def _declare_node_rows(self, ctx: NoBuildContext, site: str, holding: set[tuple[str, str]]) -> None:
        inbound = ctx.inbound_arcs(site)
        outbound = ctx.outbound_arcs(site)
        # 以节点角色判定是否为免费供给源：L1 编译器会把制造/采购工厂从 source 降级为 transit，
        # 使其供给完全由生产、采购与期初库存决定（L0 角色判定与「无入向车道」等价）。
        is_source = ctx.node(site).role == SOURCE_ROLE
        in_scope = set(ctx.skus)
        skus = sorted({sku for (holder, sku) in holding if holder == site} | in_scope)
        for sku in skus:
            inventory = ctx.inventory(site, sku)
            holds = (site, sku) in holding
            priced = sku in in_scope
            if not holds and not (outbound and priced):
                continue
            for period in ctx.periods:
                label = ctx.period_label(period)
                if priced:
                    for arc in inbound:
                        ctx.add_balance_term(site, sku, period, ctx.flow(arc.lane_id, sku, period), 1.0)
                    if is_source:
                        ctx.add_balance_term(site, sku, period, ctx.supply(site, sku, period), 1.0)
                    for arc in outbound:
                        ctx.add_balance_term(site, sku, period, ctx.flow(arc.lane_id, sku, period), -1.0)
                if holds:
                    ctx.add_balance_term(site, sku, period, ctx.ending_inventory(site, sku, period), -1.0)
                rhs = 0.0
                if period == 0:
                    rhs = -(inventory.initial_on_hand if inventory else 0.0)
                elif holds:
                    ctx.add_balance_term(site, sku, period, ctx.ending_inventory(site, sku, period - 1), 1.0)
                ctx.declare_balance_row(
                    site,
                    sku,
                    period,
                    name=f"BAL|{site}|{sku}|{label}",
                    lb=rhs,
                    ub=rhs,
                    category="FLOW_BALANCE",
                    description_zh=f"{site} 在 {label} 的流量守恒（期初 + 流入 + 供给 + 注入 − 流出 = 期末）",
                    suggested_action_zh="核对该站点的入向/出向车道、期初库存与需求是否完整",
                )

    def _declare_sink_rows(self, ctx: NoBuildContext, site: str) -> None:
        inbound = ctx.inbound_arcs(site)
        for sku in ctx.skus:
            for period in ctx.periods:
                demand = ctx.demand(site, sku, period)
                if demand is None and not inbound:
                    continue
                label = ctx.period_label(period)
                for arc in inbound:
                    ctx.add_balance_term(site, sku, period, ctx.flow(arc.lane_id, sku, period), 1.0)
                if demand is not None:
                    ctx.add_balance_term(site, sku, period, ctx.delivered(site, sku, period), -1.0)
                ctx.declare_balance_row(
                    site,
                    sku,
                    period,
                    name=f"SNK|{site}|{sku}|{label}",
                    lb=0.0,
                    ub=0.0,
                    category="SINK_BALANCE",
                    description_zh=f"需求站点 {site} 在 {label} 的到达量与送达量一致",
                    suggested_action_zh="核对该站点的入向车道是否可供给该 SKU",
                )
