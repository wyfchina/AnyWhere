"""L0 流量守恒模块：车道流量、源点供给与节点流量平衡。

节点守恒口径：期初库存 + 期内流入 + 源点供给 − 期内流出 = 期末库存；
需求站点（sink）不持货，期内流入全部计为送达量。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import SINK_ROLE
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.sop.solver_backend import MipVar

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
        for node in ctx.ir.nodes:
            if node.role == SINK_ROLE:
                self._register_sink_rows(ctx, node.site_id)
            else:
                self._register_node_rows(ctx, node.site_id)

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

    def _register_node_rows(self, ctx: NoBuildContext, site: str) -> None:
        inbound = ctx.inbound_arcs(site)
        outbound = ctx.outbound_arcs(site)
        is_source = not inbound
        for sku in ctx.skus:
            inventory = ctx.inventory(site, sku)
            holds = bool(inbound) or inventory is not None
            if not holds and not outbound:
                continue
            for period in ctx.periods:
                label = ctx.period_label(period)
                terms: list[tuple[MipVar, float]] = []
                for arc in inbound:
                    terms.append((ctx.flow(arc.lane_id, sku, period), 1.0))
                if is_source:
                    terms.append((ctx.supply(site, sku, period), 1.0))
                for arc in outbound:
                    terms.append((ctx.flow(arc.lane_id, sku, period), -1.0))
                if holds:
                    terms.append((ctx.ending_inventory(site, sku, period), -1.0))
                rhs = 0.0
                if period == 0:
                    rhs = -(inventory.initial_on_hand if inventory else 0.0)
                elif holds:
                    terms.append((ctx.ending_inventory(site, sku, period - 1), 1.0))
                ctx.add_constraint(
                    f"BAL|{site}|{sku}|{label}",
                    lb=rhs,
                    ub=rhs,
                    terms=terms,
                    category="FLOW_BALANCE",
                    period_id=label,
                    entity_id=site,
                    sku_id=sku,
                    description_zh=f"{site} 在 {label} 的流量守恒（期初 + 流入 + 供给 − 流出 = 期末）",
                    suggested_action_zh="核对该站点的入向/出向车道、期初库存与需求是否完整",
                )

    def _register_sink_rows(self, ctx: NoBuildContext, site: str) -> None:
        inbound = ctx.inbound_arcs(site)
        for sku in ctx.skus:
            for period in ctx.periods:
                demand = ctx.demand(site, sku, period)
                if demand is None and not inbound:
                    continue
                label = ctx.period_label(period)
                terms: list[tuple[MipVar, float]] = [
                    (ctx.flow(arc.lane_id, sku, period), 1.0) for arc in inbound
                ]
                if demand is not None:
                    terms.append((ctx.delivered(site, sku, period), -1.0))
                ctx.add_constraint(
                    f"SNK|{site}|{sku}|{label}",
                    lb=0.0,
                    ub=0.0,
                    terms=terms,
                    category="SINK_BALANCE",
                    period_id=label,
                    entity_id=site,
                    sku_id=sku,
                    description_zh=f"需求站点 {site} 在 {label} 的到达量与送达量一致",
                    suggested_action_zh="核对该站点的入向车道是否可供给该 SKU",
                )
