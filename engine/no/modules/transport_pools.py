"""L1 运力池模块：长协固定运力池与现货外协运力池，按托盘满载折算。

口径：

* **覆盖范围**：``scope`` 含 ``LAST`` 的池按「始发站点全部出向车道」覆盖（末端配送）；
  其余按「始发站点 → 目的站点」的干线车道对覆盖。
* **托盘折算**：所需托盘 = 流量 ÷（每托件数 × 平均装载率），装载率下限 0.2；
  所需托盘 = 长协托盘 + 现货托盘（等式约束，与旧 ``planner.py`` 的 ``TPOOL`` / ``LPOOL`` 一致）。
* **计价**：被运力池覆盖的车道，其单件运输成本由编译器置 0（``cost_basis="POOL_BASED"``），
  运输成本只按运力池的托盘单价计价，避免与车道单件成本重复计价。
"""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from engine.no.ir import NoArc, NoTransportPool
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.sop.solver_backend import MipVar

TRANSPORT_LOAD_COLUMNS = [
    "pool_id",
    "scope",
    "origin_site_id",
    "dest_site_or_region",
    "period",
    "required_pallets",
    "contract_pallets",
    "spot_pallets",
    "contract_cost_cny",
    "spot_cost_cny",
]
MIN_UTILIZATION = 0.2


def pool_covered_arcs(pool: NoTransportPool, outbound_arcs: Sequence[NoArc]) -> tuple[NoArc, ...]:
    """返回某个运力池覆盖的车道（编译器与模块共用同一覆盖规则）。

    ``scope`` 含 ``LAST`` 的末端池覆盖始发站点的全部出向车道；
    干线池在给出目的站点时只覆盖「始发 → 目的」车道对，否则覆盖全部出向车道。
    """
    if "LAST" in str(pool.scope).upper() or not pool.dest_site_or_region:
        return tuple(outbound_arcs)
    return tuple(arc for arc in outbound_arcs if arc.dest == pool.dest_site_or_region)


class TransportPoolsModule:
    """L1 运力池：长协与现货运力托盘变量及车道托盘折算等式。"""

    name = "transport_pools"
    requires_mip = False

    def __init__(self) -> None:
        self._pools: dict[str, NoTransportPool] = {}
        self._arcs: dict[str, tuple[NoArc, ...]] = {}
        self._upp: dict[str, float] = {}

    def _prepare(self, ctx: NoBuildContext) -> None:
        self._pools = {pool.pool_id: pool for pool in ctx.ir.transport_pools}
        self._upp = {spec.sku_id: float(spec.units_per_pallet) for spec in ctx.ir.sku_specs}
        for pool_id, pool in self._pools.items():
            self._arcs[pool_id] = pool_covered_arcs(pool, ctx.outbound_arcs(pool.origin_site_id))

    def _units_per_pallet(self, sku_id: str) -> float:
        upp = self._upp.get(sku_id)
        if upp is None:
            raise ValueError(f"运力池模块缺少 {sku_id} 的 units_per_pallet（products 表）")
        return upp

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._prepare(ctx)
        for pool_id, pool in sorted(self._pools.items()):
            spot_ub = float(pool.spot_max_pallets) if ctx.config.allow_spot_transport else 0.0
            for period in ctx.periods:
                ctx.pool_contract(pool_id, period, ub=float(pool.contract_capacity_pallets))
                ctx.pool_spot(pool_id, period, ub=spot_ub)

    def register_constraints(self, ctx: NoBuildContext) -> None:
        for pool_id, pool in sorted(self._pools.items()):
            arcs = self._arcs.get(pool_id, ())
            if not arcs:
                continue
            util = max(MIN_UTILIZATION, float(pool.avg_pallet_utilization))
            for period in ctx.periods:
                label = ctx.period_label(period)
                terms: list[tuple[MipVar, float]] = []
                for arc in arcs:
                    for sku in ctx.arc_skus(arc):
                        terms.append(
                            (
                                ctx.flow(arc.lane_id, sku, period),
                                1.0 / (self._units_per_pallet(sku) * util),
                            )
                        )
                terms.append((ctx.pool_contract(pool_id, period), -1.0))
                terms.append((ctx.pool_spot(pool_id, period), -1.0))
                ctx.add_constraint(
                    f"TPOOL|{pool_id}|{label}",
                    lb=0.0,
                    ub=0.0,
                    terms=terms,
                    category="TRANSPORT_POOL",
                    period_id=label,
                    entity_id=pool_id,
                    description_zh=f"{label} 期运力池 {pool_id} 托盘需求 = 长协 + 现货（装载率 {util:g}）",
                    suggested_action_zh="启用现货外协运力或上调长协运力池额度",
                )

    def register_objective(self, ctx: NoBuildContext) -> None:
        for pool_id, pool in sorted(self._pools.items()):
            for period in ctx.periods:
                ctx.add_objective(
                    ctx.pool_contract(pool_id, period), float(pool.contract_cost_cny_per_pallet)
                )
                ctx.add_objective(ctx.pool_spot(pool_id, period), float(pool.spot_cost_cny_per_pallet))

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows: list[dict[str, object]] = []
        contract_cost = 0.0
        spot_cost = 0.0
        for pool_id, pool in sorted(self._pools.items()):
            arcs = self._arcs.get(pool_id, ())
            util = max(MIN_UTILIZATION, float(pool.avg_pallet_utilization))
            for period in ctx.periods:
                label = ctx.period_label(period)
                required = 0.0
                for arc in arcs:
                    for sku in ctx.arc_skus(arc):
                        required += ctx.flow(arc.lane_id, sku, period).solution_value() / (
                            self._units_per_pallet(sku) * util
                        )
                contract = ctx.pool_contract(pool_id, period).solution_value()
                spot = ctx.pool_spot(pool_id, period).solution_value()
                period_contract_cost = contract * float(pool.contract_cost_cny_per_pallet)
                period_spot_cost = spot * float(pool.spot_cost_cny_per_pallet)
                contract_cost += period_contract_cost
                spot_cost += period_spot_cost
                rows.append(
                    {
                        "pool_id": pool_id,
                        "scope": pool.scope,
                        "origin_site_id": pool.origin_site_id,
                        "dest_site_or_region": pool.dest_site_or_region,
                        "period": label,
                        "required_pallets": required,
                        "contract_pallets": contract,
                        "spot_pallets": spot,
                        "contract_cost_cny": period_contract_cost,
                        "spot_cost_cny": period_spot_cost,
                    }
                )
        return NoModuleResult(
            tables={"transport_load": pd.DataFrame(rows, columns=TRANSPORT_LOAD_COLUMNS)},
            costs={"长协运力成本": contract_cost, "现货外协运力成本": spot_cost},
        )
