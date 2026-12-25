"""L0 流量守恒模块：车道流量、源点供给与节点流量平衡。

节点守恒口径：期初库存 + 期内流入 + 源点供给 + 其他模块注入项 − 期内流出 = 期末库存；
需求站点（sink）不持货，期内流入全部计为送达量。

本模块只负责登记车道流量、源点供给与期末库存三类平衡项并声明守恒行边界；
L1 模块（如 ``bom_production``）通过上下文向同一 ``(site, sku, period)`` 守恒方程注入线性项，
实际约束由内核在全部模块登记后统一创建。

2.5c 稀疏化：车道流量变量、源点供给变量与节点守恒行一律按**车道实际登记的承运 SKU**
（``NoArc.sku_scope()``）迭代，不再对「全部车道 × 全部 SKU」稠密建变量与建行；
IR 未稀疏化（``unit_costs`` 覆盖全部 SKU）时与既有行为逐位一致。

2.5c-S5：车道登记了 ``NoArc.supply_unit_costs``（供应商起点直供采购单价）时，该单价
**进目标函数**（多供应商比价优化准确），并在结果中独立归集为「采购成本」科目与
``direct_supply_procurement`` 明细表；未登记时行为与结果包逐字不变。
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

#: 供应商起点直供弧的采购明细表（2.5c-S5 拍板①）：只有登记了 ``NoArc.supply_unit_costs``
#: 的车道才会产出该表与对应科目，既有结果包（未登记时）逐字不变。
DIRECT_SUPPLY_COLUMNS = [
    "lane_id",
    "supplier_id",
    "dest_site_id",
    "sku_id",
    "period",
    "qty",
    "unit_cost_cny",
    "cost_cny",
]

#: 车道优先序微调（2.5c 拍板 E：BACKUP 分销边 0.01 × priority_rank）的独立成本科目。
#: 只进目标函数与本科目，不进 ``flows`` 表的运输成本，避免污染车道单价口径。
TIE_COST_LABEL = "优先序微调成本"

#: 直供采购成本科目（2.5c-S5 拍板①）：与 L1 供应边采购成本同科目汇总，
#: 独立于运输成本，不进 ``flows`` 表的 ``cost_cny``。
SUPPLY_PROCUREMENT_LABEL = "采购成本"


class FlowBalanceModule:
    """L0 流量守恒：车道流量、源点供给与节点流量平衡。"""

    name = "flow_balance"
    requires_mip = False

    def register_variables(self, ctx: NoBuildContext) -> None:
        for arc in ctx.ir.arcs:
            for sku in ctx.arc_skus(arc):
                for period in ctx.periods:
                    ctx.flow(arc.lane_id, sku, period)
        for site in ctx.source_sites():
            for sku in self._supply_skus(ctx, site):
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
            for sku in ctx.arc_skus(arc):
                unit_cost = arc.unit_cost(sku) + arc.tie_cost(sku)
                supply_unit_cost = arc.supply_unit_cost(sku)
                for period in ctx.periods:
                    var = ctx.flow(arc.lane_id, sku, period)
                    ctx.add_objective(var, unit_cost)
                    # 2.5c-S5：直供采购单价独立累加进目标函数（不与运输成本混算）
                    ctx.add_objective(var, supply_unit_cost)

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        flow_rows: list[dict[str, object]] = []
        direct_supply_rows: list[dict[str, object]] = []
        transport_cost = 0.0
        tie_cost = 0.0
        procurement_cost = 0.0
        for arc in ctx.ir.arcs:
            for sku in ctx.arc_skus(arc):
                unit_cost = arc.unit_cost(sku)
                tie = arc.tie_cost(sku)
                supply_unit_cost = arc.supply_unit_cost(sku)
                for period in ctx.periods:
                    qty = ctx.flow(arc.lane_id, sku, period).solution_value()
                    cost = qty * unit_cost
                    transport_cost += cost
                    tie_cost += qty * tie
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
                    if supply_unit_cost > 0:
                        procurement = qty * supply_unit_cost
                        procurement_cost += procurement
                        direct_supply_rows.append(
                            {
                                "lane_id": arc.lane_id,
                                "supplier_id": arc.origin,
                                "dest_site_id": arc.dest,
                                "sku_id": sku,
                                "period": ctx.period_label(period),
                                "qty": qty,
                                "unit_cost_cny": supply_unit_cost,
                                "cost_cny": procurement,
                            }
                        )

        supply_rows: list[dict[str, object]] = []
        for site in ctx.source_sites():
            for sku in self._supply_skus(ctx, site):
                for period in ctx.periods:
                    supply_rows.append(
                        {
                            "site_id": site,
                            "sku_id": sku,
                            "period": ctx.period_label(period),
                            "qty": ctx.supply(site, sku, period).solution_value(),
                        }
                    )

        tables: dict[str, pd.DataFrame] = {
            "flows": pd.DataFrame(flow_rows, columns=FLOW_COLUMNS),
            "supply": pd.DataFrame(supply_rows, columns=SUPPLY_COLUMNS),
        }
        costs: dict[str, float] = {TIE_COST_LABEL: tie_cost}
        if direct_supply_rows:
            # 只有登记了直供采购单价时才新增明细表与科目，既有结果包逐字不变
            tables["direct_supply_procurement"] = pd.DataFrame(
                direct_supply_rows, columns=DIRECT_SUPPLY_COLUMNS
            )
            costs[SUPPLY_PROCUREMENT_LABEL] = procurement_cost

        return NoModuleResult(
            tables=tables,
            cost=transport_cost,
            cost_label="运输成本",
            costs=costs,
        )

    @staticmethod
    def _supply_skus(ctx: NoBuildContext, site: str) -> tuple[str, ...]:
        """源点可供给的 SKU：其出向车道登记承运的 SKU；无出向车道时保持全量口径。"""
        outbound = ctx.outbound_arcs(site)
        if not outbound:
            return ctx.skus
        return ctx.arcs_sku_scope(outbound)

    def _declare_node_rows(self, ctx: NoBuildContext, site: str, holding: set[tuple[str, str]]) -> None:
        inbound = ctx.inbound_arcs(site)
        outbound = ctx.outbound_arcs(site)
        # 以节点角色判定是否为免费供给源：L1 编译器会把制造/采购工厂从 source 降级为 transit，
        # 使其供给完全由生产、采购与期初库存决定（L0 角色判定与「无入向车道」等价）。
        is_source = ctx.node(site).role == SOURCE_ROLE
        # 2.5c 稀疏化：只有该站点入向/出向车道登记承运的 SKU 才参与流量项；
        # 完全没有车道的站点（纯生产/采购/期初库存）保持既有全量口径。
        in_scope = set(ctx.arcs_sku_scope(inbound)) | set(ctx.arcs_sku_scope(outbound))
        if not inbound and not outbound:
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
                        if ctx.arc_carries(arc, sku):
                            ctx.add_balance_term(site, sku, period, ctx.flow(arc.lane_id, sku, period), 1.0)
                    if is_source:
                        ctx.add_balance_term(site, sku, period, ctx.supply(site, sku, period), 1.0)
                    for arc in outbound:
                        if ctx.arc_carries(arc, sku):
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
        # 2.5c 稀疏化：需求站点只为「入向车道登记承运的 SKU」与「该站点有需求的 SKU」建到达行。
        demand_skus = {
            sku for sku in ctx.skus if any(ctx.demand(site, sku, period) is not None for period in ctx.periods)
        }
        skus = sorted(set(ctx.arcs_sku_scope(inbound)) | demand_skus)
        for sku in skus:
            for period in ctx.periods:
                demand = ctx.demand(site, sku, period)
                if demand is None and not inbound:
                    continue
                label = ctx.period_label(period)
                for arc in inbound:
                    if ctx.arc_carries(arc, sku):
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
