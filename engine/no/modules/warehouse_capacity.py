"""L1 仓储能力模块：自有库容峰值、出入库吞吐、溢流外租仓与越库零库存。

口径：

* **库容峰值**：期末库存按托盘折算后乘 ``intra_month_peak_factor``（月内峰值系数）占用自有库容，
  超出部分由外租溢流仓承接；溢流仓按「托盘 × 月」计价。
  站点若登记了 ``facility_capacity_tiers``（NO-L2 离散仓容分档），自有库容上限改由分档容量生效，
  本模块不再叠加该站点的自有库容行。
* **出入库吞吐**：入向流量与采购量按托盘折算后受 ``max_inbound_pallets`` 限制，
  出向流量与送达量受 ``max_outbound_pallets`` 限制；装卸费按托盘折算后计入目标函数。
* **期长折算（2.5b 混合计划桶）**：出入库吞吐上限是**期间型**能力，按当期 ``capacity_scale``
  折算（月度口径 × 真实天数 / 基准期天数）；溢流仓租金按「托盘 × 月」计价，同样按期折算。
  自有库容 ``max_storage_pallets``、溢流仓容量 ``overflow_max_pallets`` 是**水平量**，不随期长缩放；
  入库/出库装卸费是按托盘的**一次性**处理费，也不缩放；``intra_month_peak_factor`` 为月内峰值系数，
  对周桶沿用同一系数（不静默改口径）。等长网格下 ``capacity_scale`` 恒为 1.0，既有行为逐位不变。
* **越库（CROSS_DOCK）**：显式禁止跨期留存，期末库存恒为 0（硬约束）。
* **诊断松弛**：``strict_hard_constraints=False`` 时库容行允许 ``WSLK`` 松弛（惩罚 120000 元/托），
  松弛用量写入 ``relaxations`` 表，供 KPI 门禁判定是否可发布；``strict_hard_constraints=True`` 时不建松弛。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import NoWarehouse
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.sop.solver_backend import MipVar

WAREHOUSE_LOAD_COLUMNS = [
    "site_id",
    "period",
    "own_cap_pallets",
    "peak_factor",
    "peak_pallets",
    "overflow_pallets",
    "inbound_pallets",
    "outbound_pallets",
    "inbound_cost_cny",
    "outbound_cost_cny",
]
RELAXATION_COLUMNS = ["kind", "key", "period", "qty"]

CROSS_DOCK_SITE_TYPE = "CROSS_DOCK"
OVERFLOW_SLACK_PENALTY_CNY = 120000.0


class WarehouseCapacityModule:
    """L1 仓储能力：库容峰值、吞吐、溢流外租与越库零库存。"""

    name = "warehouse_capacity"
    requires_mip = False

    def __init__(self) -> None:
        self._warehouses: dict[str, NoWarehouse] = {}
        self._upp: dict[str, float] = {}

    def _prepare(self, ctx: NoBuildContext) -> None:
        self._warehouses = {wh.site_id: wh for wh in ctx.ir.warehouses}
        self._upp = {spec.sku_id: float(spec.units_per_pallet) for spec in ctx.ir.sku_specs}
        if any(value <= 0 for value in self._upp.values()):
            raise ValueError("sku_specs.units_per_pallet 必须为正数")

    def _units_per_pallet(self, sku_id: str) -> float:
        upp = self._upp.get(sku_id)
        if upp is None:
            raise ValueError(f"仓储模块缺少 {sku_id} 的 units_per_pallet（products 表）")
        return upp

    def _holding_skus(self, ctx: NoBuildContext, site_id: str) -> tuple[str, ...]:
        return tuple(sorted(sku for (holder, sku) in ctx.holding_pairs() if holder == site_id))

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._prepare(ctx)
        for site_id, wh in sorted(self._warehouses.items()):
            rent_ub = float(wh.overflow_max_pallets) if ctx.config.allow_overflow_warehouse else 0.0
            for period in ctx.periods:
                ctx.overflow_rent(site_id, period, ub=rent_ub)
                if not ctx.config.strict_hard_constraints:
                    ctx.slack("WSLK", (site_id, ctx.period_label(period)))

    def register_constraints(self, ctx: NoBuildContext) -> None:
        # 有离散仓容分档的站点由 facility_open_close 施加档位容量，不再叠加自有库容上限
        tiered_sites = {tier.site_id for tier in ctx.ir.capacity_tiers}
        for site_id, wh in sorted(self._warehouses.items()):
            node = ctx.node(site_id)
            holding_skus = self._holding_skus(ctx, site_id)
            purchase_edges = tuple(e for e in ctx.ir.supply_edges if e.factory_id == site_id)
            for period in ctx.periods:
                label = ctx.period_label(period)
                peak_factor = float(wh.intra_month_peak_factor)
                scale = ctx.period_scale(period)

                storage_terms: list[tuple[MipVar, float]] = [
                    (
                        ctx.ending_inventory(site_id, sku, period),
                        peak_factor / self._units_per_pallet(sku),
                    )
                    for sku in holding_skus
                ]
                storage_terms.append((ctx.overflow_rent(site_id, period), -1.0))
                if not ctx.config.strict_hard_constraints:
                    storage_terms.append((ctx.slack("WSLK", (site_id, label)), -1.0))
                if storage_terms and site_id not in tiered_sites:
                    ctx.add_constraint(
                        f"STO|{site_id}|{label}",
                        lb=None,
                        ub=float(wh.max_storage_pallets),
                        terms=storage_terms,
                        category="WAREHOUSE_STORAGE",
                        period_id=label,
                        entity_id=site_id,
                        description_zh=f"{label} 期仓库 {site_id} 自有库容 {wh.max_storage_pallets:,.0f} 托（月内峰值系数 {peak_factor:g}）",
                        suggested_action_zh="启用外租溢流仓、上调库容或提前发运降低期末库存",
                    )

                inbound_terms: list[tuple[MipVar, float]] = []
                for arc in ctx.inbound_arcs(site_id):
                    for sku in ctx.arc_skus(arc):
                        inbound_terms.append(
                            (ctx.flow(arc.lane_id, sku, period), 1.0 / self._units_per_pallet(sku))
                        )
                for edge in purchase_edges:
                    inbound_terms.append(
                        (ctx.purchase(edge.edge_id, period), 1.0 / self._units_per_pallet(edge.raw_sku_id))
                    )
                if inbound_terms:
                    inbound_cap = float(wh.max_inbound_pallets) * scale
                    ctx.add_constraint(
                        f"INCAP|{site_id}|{label}",
                        lb=None,
                        ub=inbound_cap,
                        terms=inbound_terms,
                        category="WAREHOUSE_THROUGHPUT",
                        period_id=label,
                        entity_id=site_id,
                        description_zh=f"{label} 期仓库 {site_id} 入库吞吐上限 {inbound_cap:,.0f} 托",
                        suggested_action_zh="分期到货、切换备选供应源或上调入库吞吐",
                    )

                outbound_terms: list[tuple[MipVar, float]] = []
                for arc in ctx.outbound_arcs(site_id):
                    for sku in ctx.arc_skus(arc):
                        outbound_terms.append(
                            (ctx.flow(arc.lane_id, sku, period), 1.0 / self._units_per_pallet(sku))
                        )
                for sku in ctx.skus:
                    if ctx.demand(site_id, sku, period) is not None:
                        outbound_terms.append(
                            (ctx.delivered(site_id, sku, period), 1.0 / self._units_per_pallet(sku))
                        )
                if outbound_terms:
                    outbound_cap = float(wh.max_outbound_pallets) * scale
                    ctx.add_constraint(
                        f"OUTCAP|{site_id}|{label}",
                        lb=None,
                        ub=outbound_cap,
                        terms=outbound_terms,
                        category="WAREHOUSE_THROUGHPUT",
                        period_id=label,
                        entity_id=site_id,
                        description_zh=f"{label} 期仓库 {site_id} 出库吞吐上限 {outbound_cap:,.0f} 托",
                        suggested_action_zh="错峰发运、启用越库或上调出库吞吐",
                    )

                if node.site_type.upper() == CROSS_DOCK_SITE_TYPE and holding_skus:
                    for sku in holding_skus:
                        ctx.add_constraint(
                            f"XDOCK|{site_id}|{sku}|{label}",
                            lb=0.0,
                            ub=0.0,
                            terms=[(ctx.ending_inventory(site_id, sku, period), 1.0)],
                            category="CROSS_DOCK_ZERO_INVENTORY",
                            period_id=label,
                            entity_id=site_id,
                            sku_id=sku,
                            description_zh=f"越库站点 {site_id} 在 {label} 禁止跨期留存 {sku}（期末库存 = 0）",
                            suggested_action_zh="把越库站点改为直发或提高下游吞吐，避免在越库站点留货",
                        )

    def register_objective(self, ctx: NoBuildContext) -> None:
        for site_id, wh in sorted(self._warehouses.items()):
            inbound_unit = float(wh.inbound_cost_cny_per_pallet)
            outbound_unit = float(wh.outbound_cost_cny_per_pallet)
            purchase_edges = tuple(e for e in ctx.ir.supply_edges if e.factory_id == site_id)
            for period in ctx.periods:
                ctx.add_objective(
                    ctx.overflow_rent(site_id, period),
                    float(wh.overflow_cost_cny_per_pallet) * ctx.period_scale(period),
                )
                if not ctx.config.strict_hard_constraints:
                    ctx.add_objective(
                        ctx.slack("WSLK", (site_id, ctx.period_label(period))),
                        OVERFLOW_SLACK_PENALTY_CNY,
                    )
                for arc in ctx.inbound_arcs(site_id):
                    for sku in ctx.arc_skus(arc):
                        ctx.add_objective(
                            ctx.flow(arc.lane_id, sku, period),
                            inbound_unit / self._units_per_pallet(sku),
                        )
                for edge in purchase_edges:
                    ctx.add_objective(
                        ctx.purchase(edge.edge_id, period),
                        inbound_unit / self._units_per_pallet(edge.raw_sku_id),
                    )
                for arc in ctx.outbound_arcs(site_id):
                    for sku in ctx.arc_skus(arc):
                        ctx.add_objective(
                            ctx.flow(arc.lane_id, sku, period),
                            outbound_unit / self._units_per_pallet(sku),
                        )
                for sku in ctx.skus:
                    if ctx.demand(site_id, sku, period) is not None:
                        ctx.add_objective(
                            ctx.delivered(site_id, sku, period),
                            outbound_unit / self._units_per_pallet(sku),
                        )

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows: list[dict[str, object]] = []
        relaxations: list[dict[str, object]] = []
        overflow_cost = 0.0
        inbound_cost = 0.0
        outbound_cost = 0.0
        slack_cost = 0.0
        for site_id, wh in sorted(self._warehouses.items()):
            holding_skus = self._holding_skus(ctx, site_id)
            purchase_edges = tuple(e for e in ctx.ir.supply_edges if e.factory_id == site_id)
            peak_factor = float(wh.intra_month_peak_factor)
            for period in ctx.periods:
                label = ctx.period_label(period)
                peak_pallets = sum(
                    ctx.ending_inventory(site_id, sku, period).solution_value()
                    * peak_factor
                    / self._units_per_pallet(sku)
                    for sku in holding_skus
                )
                overflow = ctx.overflow_rent(site_id, period).solution_value()
                overflow_cost += (
                    overflow * float(wh.overflow_cost_cny_per_pallet) * ctx.period_scale(period)
                )

                inbound_pallets = 0.0
                for arc in ctx.inbound_arcs(site_id):
                    for sku in ctx.arc_skus(arc):
                        inbound_pallets += ctx.flow(arc.lane_id, sku, period).solution_value() / self._units_per_pallet(sku)
                for edge in purchase_edges:
                    inbound_pallets += (
                        ctx.purchase(edge.edge_id, period).solution_value()
                        / self._units_per_pallet(edge.raw_sku_id)
                    )
                outbound_pallets = 0.0
                for arc in ctx.outbound_arcs(site_id):
                    for sku in ctx.arc_skus(arc):
                        outbound_pallets += ctx.flow(arc.lane_id, sku, period).solution_value() / self._units_per_pallet(sku)
                for sku in ctx.skus:
                    if ctx.demand(site_id, sku, period) is not None:
                        outbound_pallets += (
                            ctx.delivered(site_id, sku, period).solution_value()
                            / self._units_per_pallet(sku)
                        )
                period_inbound_cost = inbound_pallets * float(wh.inbound_cost_cny_per_pallet)
                period_outbound_cost = outbound_pallets * float(wh.outbound_cost_cny_per_pallet)
                inbound_cost += period_inbound_cost
                outbound_cost += period_outbound_cost

                if not ctx.config.strict_hard_constraints:
                    slack_qty = ctx.slack("WSLK", (site_id, label)).solution_value()
                    if slack_qty > 0:
                        slack_cost += slack_qty * OVERFLOW_SLACK_PENALTY_CNY
                        relaxations.append(
                            {"kind": "WSLK", "key": site_id, "period": label, "qty": slack_qty}
                        )

                rows.append(
                    {
                        "site_id": site_id,
                        "period": label,
                        "own_cap_pallets": float(wh.max_storage_pallets),
                        "peak_factor": peak_factor,
                        "peak_pallets": peak_pallets,
                        "overflow_pallets": overflow,
                        "inbound_pallets": inbound_pallets,
                        "outbound_pallets": outbound_pallets,
                        "inbound_cost_cny": period_inbound_cost,
                        "outbound_cost_cny": period_outbound_cost,
                    }
                )

        return NoModuleResult(
            tables={
                "warehouse_load": pd.DataFrame(rows, columns=WAREHOUSE_LOAD_COLUMNS),
                "relaxations": pd.DataFrame(relaxations, columns=RELAXATION_COLUMNS),
            },
            costs={
                "外租溢流仓成本": overflow_cost,
                "入库装卸成本": inbound_cost,
                "出库装卸成本": outbound_cost,
                "诊断松弛惩罚": slack_cost,
            },
        )
