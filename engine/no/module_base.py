"""NO 模块协议与 L0/L1 建模上下文。

L0 的三个业务模块共享同一批决策变量族（车道流量 / 源点供给 / 期末库存 / 送达 / 未满足）。
变量由上下文按确定命名惰性创建，模块只负责登记约束、目标项与结果提取，
因此模块之间不存在隐式执行顺序依赖。

两条跨模块扩展约定（NO-L1 起生效）：

* **目标系数累加**：``add_objective`` 只在上下文内按变量累加系数，由内核在全部模块登记后
  统一写入求解器目标函数，避免多模块对同一变量设系数时互相覆写。
* **节点平衡项登记**：``add_balance_term`` 向 ``(site, sku, period)`` 守恒方程注入线性项并按变量累加，
  ``declare_balance_row`` 声明该行的边界与业务元数据；内核在全部模块登记约束后调用
  ``finalize_balance_rows`` 统一建行。生产、委外等 L1 能力由此注入，不写进 ``flow_balance.py``。
"""

from __future__ import annotations

from collections.abc import Sequence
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
    NoPeriod,
    period_capacity_scale,
    period_days_of,
)
from engine.sop.solver_backend import ConstraintMeta, MipModel, MipVar


@dataclass
class NoModuleResult:
    """单个模块的结果载荷：明细表 + 目标函数贡献。

    ``cost``/``cost_label`` 为单一成本项；``costs`` 用于一个模块贡献多个成本科目（如生产成本与采购成本）。
    """

    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    cost: float = 0.0
    cost_label: str = ""
    costs: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class NoBalanceRowSpec:
    """节点守恒行的边界与业务元数据（由守恒责任模块声明）。"""

    name: str
    lb: float | None
    ub: float | None
    category: str
    description_zh: str
    suggested_action_zh: str = ""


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
        self._arcs: dict[str, NoArc] = {arc.lane_id: arc for arc in ir.arcs}

        self._inventory = {(inv.site_id, inv.sku_id): inv for inv in ir.inventories}
        self._demand = {(d.customer_id, d.sku_id, d.period): d for d in ir.demands}
        self._period_by_index = {period.index: period for period in ir.periods}
        self._vars: dict[tuple[str, ...], MipVar] = {}
        self._objective_terms: dict[int, tuple[MipVar, float]] = {}
        self._balance_terms: dict[tuple[str, str, int], dict[int, tuple[MipVar, float]]] = {}
        self._balance_rows: dict[tuple[str, str, int], NoBalanceRowSpec] = {}
        self._required_holding: set[tuple[str, str]] = set()

    # ---- IR 派生索引 ----

    def node(self, site_id: str) -> NoNode:
        return self._nodes[site_id]

    def inbound_arcs(self, site_id: str) -> tuple[NoArc, ...]:
        return self._inbound.get(site_id, ())

    def outbound_arcs(self, site_id: str) -> tuple[NoArc, ...]:
        return self._outbound.get(site_id, ())

    def arc(self, lane_id: str) -> NoArc | None:
        """按车道编码取 IR 车道；未登记时返回 ``None``。"""
        return self._arcs.get(lane_id)

    def arc_skus(self, arc: NoArc) -> tuple[str, ...]:
        """该车道实际登记的承运 SKU（2.5c 稀疏化：未登记的组合不建变量）。

        IR 未做稀疏化时（``unit_costs`` 覆盖全部 SKU）与 ``ctx.skus`` 完全一致，既有行为不变。
        """
        return arc.sku_scope()

    def arc_carries(self, arc: NoArc, sku_id: str) -> bool:
        """该车道是否登记了 ``sku_id`` 的承运资格。"""
        return arc.carries(sku_id)

    def arcs_sku_scope(self, arcs: Sequence[NoArc]) -> tuple[str, ...]:
        """一组车道登记承运 SKU 的并集（升序）；空车道组返回空元组。"""
        scope: set[str] = set()
        for arc in arcs:
            scope.update(arc.sku_scope())
        return tuple(sorted(scope))

    def inventory(self, site_id: str, sku_id: str) -> NoInventory | None:
        return self._inventory.get((site_id, sku_id))

    def demand(self, customer_id: str, sku_id: str, period: int) -> NoDemand | None:
        return self._demand.get((customer_id, sku_id, period))

    def source_sites(self) -> tuple[str, ...]:
        return tuple(site for site, node in self._nodes.items() if node.role == SOURCE_ROLE)

    def holding_pairs(self) -> tuple[tuple[str, str], ...]:
        """需要建立期末库存变量的 (站点, SKU) 组合：有入向车道的非需求站点、存在期初库存的站点，或 L1 模块显式登记的组合。

        2.5c 稀疏化：有入向车道的站点只为其**入向车道实际登记承运的 SKU** 建库存变量
        （不再对全部 SKU 建），避免「原料在成品分销线上、成品在原料采购线上」这类无效变量；
        IR 未稀疏化时与既有行为逐位一致。
        """
        pairs: set[tuple[str, str]] = {
            (site, sku) for (site, sku) in self._inventory if self._nodes[site].role != SINK_ROLE
        }
        for site, node in self._nodes.items():
            if node.role != SINK_ROLE and self._inbound.get(site):
                for arc in self._inbound[site]:
                    pairs.update((site, sku) for sku in self.arc_skus(arc))
        pairs.update(self._required_holding)
        return tuple(sorted(pairs))

    def require_holding(self, site_id: str, sku_id: str) -> None:
        """登记需要期末库存变量的 (站点, SKU) 组合（L1 生产/仓储模块使用）。

        需求站点（sink）不持货；重复登记同一组合是幂等的。
        """
        node = self._nodes.get(site_id)
        if node is None:
            raise ValueError(f"require_holding 引用了未登记站点：{site_id}")
        if node.role == SINK_ROLE:
            raise ValueError(f"需求站点 {site_id} 不持货，不能登记期末库存")
        self._required_holding.add((site_id, sku_id))

    def zero_holding_pairs(self) -> tuple[tuple[str, str], ...]:
        """已登记持货但没有库存策略的 (站点, SKU) 组合：其期末库存的持货成本按 0 计价。

        供内核在结果包的 ``assumptions`` 与 ``warnings`` 中显式披露，不静默按 0 计费。
        """
        return tuple(pair for pair in self.holding_pairs() if self._inventory.get(pair) is None)

    def period_label(self, period: int) -> str:
        """期间标签：等长网格下与 ``P{序号+1}`` 完全一致；混合计划桶下取 IR 真实桶标签。

        越界期间（如首期的 ``period - 1``）保持历史行为 ``P{序号+1}``，
        保证「上一期」探测键不会误命中任何期间。
        """
        found = self._period_by_index.get(period)
        return found.label if found is not None else f"P{period + 1}"

    def period_of(self, period: int) -> NoPeriod:
        """按序号取 IR 期间；未登记时显式失败。"""
        found = self._period_by_index.get(period)
        if found is None:
            raise ValueError(f"期间序号 {period} 未在 IR 中登记")
        return found

    def period_days(self, period: int) -> int:
        """该期真实天数（含首尾）；显式 ``days`` 优先，否则按起止日期推导。"""
        return period_days_of(self.period_of(period))

    def period_scale(self, period: int) -> float:
        """该期相对基准期（``config.period_days``）的折算系数；等长网格恒为 1.0。"""
        return period_capacity_scale(self.period_of(period), float(self.config.period_days))

    # ---- 决策变量族（惰性创建、命名确定）----

    def variable(
        self,
        family: str,
        key: tuple[str, ...],
        *,
        category: str,
        description_zh: str,
        lb: float = 0.0,
        ub: float | None = None,
        integer: bool = False,
    ) -> MipVar:
        """模块自有决策变量族（惰性创建、命名确定）；``ub=None`` 表示无上界。

        首次创建决定变量类型与上界；后续对同一键传入不同上界会显式失败，避免静默改界。
        """
        cache_key = (family, *key)
        var = self._vars.get(cache_key)
        if var is None:
            upper = self._inf if ub is None else float(ub)
            if integer:
                var = self.model.IntVar(float(lb), upper, "|".join(cache_key))
            else:
                var = self.model.NumVar(float(lb), upper, "|".join(cache_key))
            self._vars[cache_key] = var
            self.model.register_var_meta(
                ConstraintMeta(name=var.name, category=category, description_zh=description_zh)
            )
        elif ub is not None and abs(float(ub) - float(var.ub)) > 1e-9:
            raise ValueError(f"变量 {var.name} 已按上界 {var.ub} 创建，不能改按 {ub} 重建")
        return var

    def _var(self, family: str, key: tuple[str, ...], category: str, description_zh: str) -> MipVar:
        return self.variable(family, key, category=category, description_zh=description_zh)

    def peek(self, family: str, *key: str) -> MipVar | None:
        """按「族 + 键」取回已登记变量；不存在时返回 ``None``（不惰性创建）。

        供 NO-L2 模块在约束阶段引用其他模块已建好的变量（流量、库存、产量等），
        避免凭空创建无人约束的变量。
        """
        return self._vars.get((family, *key))

    def variable_keys(self, family: str) -> tuple[tuple[str, ...], ...]:
        """某变量族已登记的全部键（不含族名），按登记顺序返回。"""
        return tuple(key[1:] for key in self._vars if key[0] == family)

    def binary_variables(self) -> tuple[tuple[tuple[str, ...], MipVar], ...]:
        """全部 0-1 变量（整数且界为 [0, 1]），按登记顺序返回 ``(族+键, 变量)``。

        供 NO-L2 的 Top-K 解池生成 No-Good Cut。
        """
        return tuple(
            (key, var)
            for key, var in self._vars.items()
            if var.is_int and float(var.lb) == 0.0 and float(var.ub) == 1.0
        )

    def flow(self, lane_id: str, sku_id: str, period: int) -> MipVar:
        arc = self._arcs.get(lane_id)
        if arc is not None and not arc.carries(sku_id):
            raise ValueError(
                f"车道 {lane_id} 未登记 SKU {sku_id} 的承运资格，不能创建该组合的流量变量"
                f"（该车道登记的 SKU：{', '.join(arc.sku_scope()) or '无'}）"
            )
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

    # ---- NO-L1 变量族（制造/采购/产能/运力/滚动稳定性）----
    # 约定：上界与整数性只在首次创建（模块的 register_variables）时给出；
    # 其他阶段只按「键」取回变量，不得再传上界，否则会触发改界保护。

    def production(self, line_id: str, sku_id: str, period: int) -> MipVar:
        label = self.period_label(period)
        return self.variable(
            "P",
            (line_id, sku_id, label),
            category="PRODUCTION",
            description_zh=f"产线 {line_id} 在 {label} 生产 {sku_id} 的数量（件）",
        )

    def purchase(self, edge_id: str, period: int, *, ub: float | None = None) -> MipVar:
        label = self.period_label(period)
        return self.variable(
            "BUY",
            (edge_id, label),
            category="PURCHASE",
            description_zh=f"供应边 {edge_id} 在 {label} 的采购量（件）",
            ub=ub,
        )

    def extra_shifts(
        self, line_id: str, period: int, *, ub: float | None = None, integer: bool = False
    ) -> MipVar:
        label = self.period_label(period)
        return self.variable(
            "ES",
            (line_id, label),
            category="SHIFT",
            description_zh=f"产线 {line_id} 在 {label} 增开班次数（班）",
            ub=ub,
            integer=integer,
        )

    def overtime(self, line_id: str, period: int, *, ub: float | None = None) -> MipVar:
        label = self.period_label(period)
        return self.variable(
            "OT",
            (line_id, label),
            category="OVERTIME",
            description_zh=f"产线 {line_id} 在 {label} 加班工时（小时）",
            ub=ub,
        )

    def subcontract(
        self, site_id: str, sku_id: str, period: int, *, ub: float | None = None
    ) -> MipVar:
        label = self.period_label(period)
        return self.variable(
            "SUB",
            (site_id, sku_id, label),
            category="SUBCONTRACT",
            description_zh=f"工厂 {site_id} 在 {label} 委外加工 {sku_id} 的数量（件）",
            ub=ub,
        )

    def overflow_rent(self, site_id: str, period: int, *, ub: float | None = None) -> MipVar:
        label = self.period_label(period)
        return self.variable(
            "RENT",
            (site_id, label),
            category="WAREHOUSE_OVERFLOW",
            description_zh=f"仓库 {site_id} 在 {label} 外租溢流仓托盘数（托）",
            ub=ub,
        )

    def pool_contract(self, pool_id: str, period: int, *, ub: float | None = None) -> MipVar:
        label = self.period_label(period)
        return self.variable(
            "TC",
            (pool_id, label),
            category="TRANSPORT_POOL",
            description_zh=f"运力池 {pool_id} 在 {label} 长协运力托盘数（托）",
            ub=ub,
        )

    def pool_spot(self, pool_id: str, period: int, *, ub: float | None = None) -> MipVar:
        label = self.period_label(period)
        return self.variable(
            "TS",
            (pool_id, label),
            category="TRANSPORT_POOL",
            description_zh=f"运力池 {pool_id} 在 {label} 现货外协托盘数（托）",
            ub=ub,
        )

    def slack(self, family: str, key: tuple[str, ...], *, ub: float | None = None) -> MipVar:
        """诊断松弛变量（仅在 ``strict_hard_constraints=False`` 时使用）。"""
        return self.variable(
            family,
            key,
            category="RELAXATION",
            description_zh=f"诊断松弛 {family}|{'|'.join(key)}",
            ub=ub,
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
        """累加目标系数；同一变量被多个模块登记时按系数相加，由内核统一写入求解器。"""
        if abs(coefficient) <= 1e-15:
            return
        current = self._objective_terms.get(var.index)
        total = float(coefficient) + (current[1] if current is not None else 0.0)
        self._objective_terms[var.index] = (var, total)

    def objective_terms(self) -> tuple[tuple[MipVar, float], ...]:
        """按变量登记顺序返回累加后的目标项，供内核写入求解器目标函数。"""
        return tuple(self._objective_terms.values())

    # ---- 节点平衡项登记（L1 模块注入点）----

    def add_balance_term(
        self, site_id: str, sku_id: str, period: int, var: MipVar, coefficient: float
    ) -> None:
        """向 ``(site, sku, period)`` 节点守恒方程注入线性项；同一变量多次注入按系数累加。"""
        if abs(coefficient) <= 1e-15:
            return
        terms = self._balance_terms.setdefault((site_id, sku_id, period), {})
        current = terms.get(var.index)
        terms[var.index] = (var, float(coefficient) + (current[1] if current is not None else 0.0))

    def balance_keys(self) -> tuple[tuple[str, str, int], ...]:
        """已登记平衡项的 ``(site, sku, period)`` 键（升序）。"""
        return tuple(sorted(self._balance_terms))

    def balance_terms(self, site_id: str, sku_id: str, period: int) -> tuple[tuple[MipVar, float], ...]:
        return tuple(self._balance_terms.get((site_id, sku_id, period), {}).values())

    def declare_balance_row(
        self,
        site_id: str,
        sku_id: str,
        period: int,
        *,
        name: str,
        lb: float | None,
        ub: float | None,
        category: str,
        description_zh: str,
        suggested_action_zh: str = "",
    ) -> None:
        """声明某节点守恒行的边界与业务元数据；实际约束在 ``finalize_balance_rows`` 时创建。"""
        key = (site_id, sku_id, period)
        if key in self._balance_rows:
            raise RuntimeError(f"节点守恒行重复声明：{site_id}/{sku_id}/{self.period_label(period)}")
        self._balance_rows[key] = NoBalanceRowSpec(
            name=name,
            lb=lb,
            ub=ub,
            category=category,
            description_zh=description_zh,
            suggested_action_zh=suggested_action_zh,
        )

    def finalize_balance_rows(self) -> None:
        """按累加后的平衡项创建节点守恒约束；由内核在全部模块登记约束后调用一次。"""
        for site_id, sku_id, period in self.balance_keys():
            terms = list(self.balance_terms(site_id, sku_id, period))
            if not terms:
                continue
            label = self.period_label(period)
            spec = self._balance_rows.get((site_id, sku_id, period))
            if spec is None:
                spec = NoBalanceRowSpec(
                    name=f"BAL|{site_id}|{sku_id}|{label}",
                    lb=0.0,
                    ub=0.0,
                    category="FLOW_BALANCE",
                    description_zh=f"{site_id} 在 {label} 的节点守恒（注入项合计为 0）",
                    suggested_action_zh="核对该站点的生产、采购与流量项是否完整",
                )
            self.add_constraint(
                spec.name,
                lb=spec.lb,
                ub=spec.ub,
                terms=terms,
                category=spec.category,
                period_id=label,
                entity_id=site_id,
                sku_id=sku_id,
                description_zh=spec.description_zh,
                suggested_action_zh=spec.suggested_action_zh,
            )
