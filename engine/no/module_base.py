"""NO 模块协议与 L0 建模上下文。

L0 的三个业务模块共享同一批决策变量族（车道流量 / 源点供给 / 期末库存 / 送达 / 未满足）。
变量由上下文按确定命名惰性创建，模块只负责登记约束、目标项与结果提取，
因此模块之间不存在隐式执行顺序依赖。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

import pandas as pd

from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    SINK_ROLE,
    SOURCE_ROLE,
    NoArc,
    NoDemand,
    NoInventory,
    NoModelInput,
    NoNode,
)
from engine.sop.solver_backend import ConstraintMeta, MipModel, MipVar


@dataclass
class NoModuleResult:
    """单个模块的结果载荷：明细表 + 目标函数贡献。"""

    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    cost: float = 0.0
    cost_label: str = ""


@runtime_checkable
class NoModelModule(Protocol):
    """NO 可插拔业务模块协议。"""

    name: str
    requires_mip: bool

    def register_variables(self, ctx: NoBuildContext) -> None: ...

    def register_constraints(self, ctx: NoBuildContext) -> None: ...

    def register_objective(self, ctx: NoBuildContext) -> None: ...

    def extract(self, ctx: NoBuildContext) -> NoModuleResult: ...


class NoBuildContext:
    """L0 建模上下文：持有 IR 派生索引与决策变量族。"""

    def __init__(self, model: MipModel, ir: NoModelInput, config: NoRunConfig) -> None:
        self.model = model
        self.ir = ir
        self.config = config
        self.periods: tuple[int, ...] = tuple(period.index for period in ir.periods)
        self.skus: tuple[str, ...] = ir.skus
        self._inf = model.infinity()
        self._nodes: dict[str, NoNode] = {node.site_id: node for node in ir.nodes}

        inbound: dict[str, list[NoArc]] = {site: [] for site in self._nodes}
        outbound: dict[str, list[NoArc]] = {site: [] for site in self._nodes}
        for arc in ir.arcs:
            if arc.origin in outbound:
                outbound[arc.origin].append(arc)
            if arc.dest in inbound:
                inbound[arc.dest].append(arc)
        self._inbound = {site: tuple(items) for site, items in inbound.items()}
        self._outbound = {site: tuple(items) for site, items in outbound.items()}

        self._inventory = {(inv.site_id, inv.sku_id): inv for inv in ir.inventories}
        self._demand = {(d.customer_id, d.sku_id, d.period): d for d in ir.demands}
        self._vars: dict[tuple[str, ...], MipVar] = {}

    # ---- IR 派生索引 ----

    def node(self, site_id: str) -> NoNode:
        return self._nodes[site_id]

    def inbound_arcs(self, site_id: str) -> tuple[NoArc, ...]:
        return self._inbound.get(site_id, ())

    def outbound_arcs(self, site_id: str) -> tuple[NoArc, ...]:
        return self._outbound.get(site_id, ())

    def inventory(self, site_id: str, sku_id: str) -> NoInventory | None:
        return self._inventory.get((site_id, sku_id))

    def demand(self, customer_id: str, sku_id: str, period: int) -> NoDemand | None:
        return self._demand.get((customer_id, sku_id, period))

    def source_sites(self) -> tuple[str, ...]:
        return tuple(site for site, node in self._nodes.items() if node.role == SOURCE_ROLE)

    def holding_pairs(self) -> tuple[tuple[str, str], ...]:
        """需要建立期末库存变量的 (站点, SKU) 组合：有入向车道的非需求站点，或存在期初库存的站点。"""
        pairs: set[tuple[str, str]] = {
            (site, sku) for (site, sku) in self._inventory if self._nodes[site].role != SINK_ROLE
        }
        for site, node in self._nodes.items():
            if node.role != SINK_ROLE and self._inbound.get(site):
                pairs.update((site, sku) for sku in self.skus)
        return tuple(sorted(pairs))

    @staticmethod
    def period_label(period: int) -> str:
        return f"P{period + 1}"

    # ---- 决策变量族（惰性创建、命名确定）----

    def _var(self, family: str, key: tuple[str, ...], category: str, description_zh: str) -> MipVar:
        cache_key = (family, *key)
        var = self._vars.get(cache_key)
        if var is None:
            var = self.model.NumVar(0.0, self._inf, "|".join(cache_key))
            self._vars[cache_key] = var
            self.model.register_var_meta(
                ConstraintMeta(name=var.name, category=category, description_zh=description_zh)
            )
        return var

    def flow(self, lane_id: str, sku_id: str, period: int) -> MipVar:
        label = self.period_label(period)
        return self._var(
            "F",
            (lane_id, sku_id, label),
            "FLOW",
            f"车道 {lane_id} 在 {label} 运输 {sku_id} 的数量（件）",
        )

    def supply(self, site_id: str, sku_id: str, period: int) -> MipVar:
        label = self.period_label(period)
        return self._var(
            "S",
            (site_id, sku_id, label),
            "SUPPLY",
            f"供给源 {site_id} 在 {label} 供给 {sku_id} 的数量（件）",
        )

    def ending_inventory(self, site_id: str, sku_id: str, period: int) -> MipVar:
        label = self.period_label(period)
        return self._var(
            "I",
            (site_id, sku_id, label),
            "INVENTORY",
            f"{site_id} 在 {label} 期末持有 {sku_id} 的数量（件）",
        )

    def delivered(self, customer_id: str, sku_id: str, period: int) -> MipVar:
        label = self.period_label(period)
        return self._var(
            "D",
            (customer_id, sku_id, label),
            "DELIVERED",
            f"{customer_id} 在 {label} 收到 {sku_id} 的数量（件）",
        )

    def unmet(self, customer_id: str, sku_id: str, period: int) -> MipVar:
        if not self.config.allow_unmet_demand:
            raise RuntimeError("当前运行配置不允许缺货，不能创建未满足需求变量")
        label = self.period_label(period)
        return self._var(
            "U",
            (customer_id, sku_id, label),
            "UNMET",
            f"{customer_id} 在 {label} 未满足的 {sku_id} 数量（件）",
        )

    # ---- 建模辅助 ----

    def add_constraint(
        self,
        name: str,
        *,
        lb: float | None,
        ub: float | None,
        terms: list[tuple[MipVar, float]],
        category: str,
        period_id: str = "ALL",
        entity_id: str = "",
        sku_id: str = "",
        description_zh: str = "",
        suggested_action_zh: str = "",
    ) -> None:
        """登记一条线性约束及其业务元数据；``lb``/``ub`` 为 None 表示无界。"""
        lower = -self._inf if lb is None else float(lb)
        upper = self._inf if ub is None else float(ub)
        constraint = self.model.Constraint(lower, upper, name)
        for var, coefficient in terms:
            if abs(coefficient) > 1e-15:
                constraint.SetCoefficient(var, float(coefficient))
        self.model.register_constraint_meta(
            ConstraintMeta(
                name=constraint.name,
                category=category,
                period_id=period_id,
                entity_id=entity_id,
                sku_id=sku_id,
                description_zh=description_zh,
                suggested_action_zh=suggested_action_zh,
            )
        )

    def add_objective(self, var: MipVar, coefficient: float) -> None:
        if abs(coefficient) > 1e-15:
            self.model.Objective().SetCoefficient(var, float(coefficient))
