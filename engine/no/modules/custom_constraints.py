"""NO-L3 声明式约束引擎（``requires_mip=True``）。

把 ``no_business_rules`` 表的每一行按 ``rule_type`` 解释成线性约束，**不写任何 Python 钩子**：
增减 MOQ / 单源 / 份额 / 碳排 / 营运资金 / 共享运力约束只需增删表行，无需改代码。

支持的规则类型（与 :data:`engine.no.ir.NO_L3_RULE_TYPES` 同源）：

* ``MOQ``：站点当期对外供给量要么为 0，要么不低于 ``min_qty``（0-1 开关 + 自动紧界 Big-M）；
  给出 ``edge_ids`` 时改为按供应边逐条约束采购变量（``BUY``），每条边各自满足起订量；
  站点口径下若该站点既无出向车道、也不是供给源、也没有已登记的采购变量，则显式失败；
* ``SINGLE_SOURCE``：单客单品当期最多由一个上游站点供货（每条入向车道一个 0-1 开关）；
* ``SHARE_BOUNDS``：站点组占同物料当期全网供给量的份额落在 ``[min_share, max_share]``（纯线性）；
* ``CARBON_CAP``：作用域内碳排总量不超过 ``max_value``（按 ``no_carbon_factors`` 折算）；
* ``WORKING_CAPITAL_CAP``：作用域内期末库存货值（营运资金）不超过 ``max_value``；
* ``SHARED_CAPACITY_CAP``：运力池关联车道的当期流量合计落在 ``[min_qty, max_qty]``（件）。

紧界口径：所有 Big-M 由 :class:`engine.no.tightener.NoTightener` 按「需求上界 + 物理上限」推导，
禁止全局 ``1e9``；每条约束的取值、方向与满足情况写入 ``custom_constraints`` 明细表供证据核对。
明细表中的 ``lhs`` / ``rhs`` 是**已登记约束本身**的左端与边界（含 0-1 开关项），业务阈值写在 ``note`` 中。
被禁用（``enabled=False``）的规则不进入模型，但仍在明细表中显式留痕，不静默消失。
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from engine.no.ir import (
    RULE_TYPE_CARBON_CAP,
    RULE_TYPE_MOQ,
    RULE_TYPE_SHARE_BOUNDS,
    RULE_TYPE_SHARED_CAPACITY_CAP,
    RULE_TYPE_SINGLE_SOURCE,
    RULE_TYPE_WORKING_CAPITAL_CAP,
    SOURCE_ROLE,
    NoBusinessRule,
    NoCarbonFactor,
    NoSupplyEdge,
)
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.no.modules.scope_utils import resolve_pool_lanes
from engine.no.tightener import NoTightener, TightBound
from engine.sop.solver_backend import MipVar

CUSTOM_CONSTRAINT_COLUMNS = [
    "rule_id",
    "rule_type",
    "period",
    "scope",
    "sense",
    "lhs",
    "rhs",
    "satisfied",
    "note",
]

_TOLERANCE = 1e-6
_KNOWN_RULE_TYPES = (
    RULE_TYPE_MOQ,
    RULE_TYPE_SINGLE_SOURCE,
    RULE_TYPE_SHARE_BOUNDS,
    RULE_TYPE_CARBON_CAP,
    RULE_TYPE_WORKING_CAPITAL_CAP,
    RULE_TYPE_SHARED_CAPACITY_CAP,
)


@dataclass
class _Row:
    """一条已登记约束的留痕记录（``lhs`` 在 extract 阶段按解取值回填）。"""

    rule_id: str
    rule_type: str
    period: str
    scope: str
    sense: str
    rhs: float
    terms: tuple[tuple[MipVar, float], ...]
    note: str = ""


class CustomConstraintsModule:
    """NO-L3 表驱动业务规则：MOQ / 单源 / 份额 / 碳排 / 营运资金 / 共享运力。"""

    name = "custom_constraints"
    requires_mip = True

    def __init__(self) -> None:
        self._rules: tuple[NoBusinessRule, ...] = ()
        self._periods: dict[str, tuple[int, ...]] = {}
        self._rows: list[_Row] = []
        self._skipped: list[tuple[NoBusinessRule, str]] = []
        self._tightener: NoTightener | None = None

    # ---- 变量与校验 ----

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._rules = tuple(ctx.ir.business_rules)
        self._rows = []
        self._skipped = []
        self._periods = {}
        if not self._rules:
            return
        labels = {period.label: period.index for period in ctx.ir.periods}
        self._tightener = NoTightener(ctx.ir, ctx.config)
        for rule in self._rules:
            if rule.rule_type not in _KNOWN_RULE_TYPES:
                raise ValueError(
                    f"业务规则 {rule.rule_id} 的类型 {rule.rule_type} 不受支持"
                    f"（支持：{', '.join(_KNOWN_RULE_TYPES)}）"
                )
            if not rule.enabled:
                self._skipped.append((rule, "规则被禁用（enabled=False），未进入模型"))
                continue
            self._validate(rule)
            self._periods[rule.rule_id] = self._period_range(rule, labels)

    @staticmethod
    def _validate(rule: NoBusinessRule) -> None:
        if rule.edge_ids and rule.rule_type != RULE_TYPE_MOQ:
            raise ValueError(
                f"业务规则 {rule.rule_id} 的 edge_ids 只对 MOQ 规则有效（当前为 {rule.rule_type}）"
            )
        if rule.rule_type == RULE_TYPE_MOQ:
            if not rule.site_ids:
                raise ValueError(f"MOQ 规则 {rule.rule_id} 未登记作用域站点")
            if rule.min_qty is None or rule.min_qty <= 0:
                raise ValueError(f"MOQ 规则 {rule.rule_id} 必须给出大于 0 的 min_qty")
        elif rule.rule_type == RULE_TYPE_SINGLE_SOURCE:
            if not rule.customer_ids:
                raise ValueError(f"单源规则 {rule.rule_id} 未登记作用域客户")
        elif rule.rule_type == RULE_TYPE_SHARE_BOUNDS:
            if not rule.site_ids:
                raise ValueError(f"份额规则 {rule.rule_id} 未登记分子站点组")
            if rule.min_share is None and rule.max_share is None:
                raise ValueError(f"份额规则 {rule.rule_id} 必须给出 min_share 或 max_share")
            if (
                rule.min_share is not None
                and rule.max_share is not None
                and rule.min_share > rule.max_share
            ):
                raise ValueError(f"份额规则 {rule.rule_id} 的 min_share 大于 max_share")
        elif rule.rule_type in (RULE_TYPE_CARBON_CAP, RULE_TYPE_WORKING_CAPITAL_CAP):
            if rule.max_value is None or rule.max_value <= 0:
                raise ValueError(f"总量上限规则 {rule.rule_id} 必须给出大于 0 的 max_value")
        elif rule.rule_type == RULE_TYPE_SHARED_CAPACITY_CAP:
            if not rule.pool_id:
                raise ValueError(f"共享运力规则 {rule.rule_id} 未登记 pool_id")
            if rule.max_qty is None or rule.max_qty <= 0:
                raise ValueError(f"共享运力规则 {rule.rule_id} 必须给出大于 0 的 max_qty")
            if rule.min_qty is not None and rule.min_qty > rule.max_qty:
                raise ValueError(f"共享运力规则 {rule.rule_id} 的 min_qty 大于 max_qty")

    @staticmethod
    def _period_range(rule: NoBusinessRule, labels: dict[str, int]) -> tuple[int, ...]:
        def resolve(label: str | None, default: int) -> int:
            if label is None or str(label).strip() == "":
                return default
            text = str(label).strip()
            if text not in labels:
                raise ValueError(
                    f"业务规则 {rule.rule_id} 的期间 {text} 无法映射到 NO 期间标签"
                )
            return labels[text]

        start = resolve(rule.period_from, min(labels.values()))
        end = resolve(rule.period_to, max(labels.values()))
        if start > end:
            raise ValueError(
                f"业务规则 {rule.rule_id} 的期间范围非法：{rule.period_from} ~ {rule.period_to}"
            )
        return tuple(range(start, end + 1))

    # ---- 建模辅助 ----

    def _site_outflow_terms(
        self, ctx: NoBuildContext, site: str, sku: str, period: int
    ) -> list[tuple[MipVar, float]]:
        """站点当期对外供给量。

        优先取「出向车道流量之和」；源点在流量守恒下供给量恒等于出向流量，
        两者同时计入会重复计量，因此只在没有出向车道时才回退到供给量。
        """
        terms: list[tuple[MipVar, float]] = [
            (ctx.flow(arc.lane_id, sku, period), 1.0)
            for arc in ctx.outbound_arcs(site)
            if ctx.arc_carries(arc, sku)
        ]
        if not terms and ctx.node(site).role == SOURCE_ROLE:
            terms.append((ctx.supply(site, sku, period), 1.0))
        return terms

    def _site_moq_scope(
        self, ctx: NoBuildContext, site: str, sku: str, period: int
    ) -> tuple[list[tuple[MipVar, float]], TightBound]:
        """MOQ 专用的「站点当期对外供给量 + 对应紧界」。

        优先级：出向车道流量 → 该站点作为供应商的采购变量（``BUY``）→ 源点供给量。
        采购不经车道（``bom_production`` 把采购直接注入工厂守恒方程），供应商站点没有出向车道时
        必须改用采购变量，否则 MOQ 会退化为对恒零变量的空约束；
        同一站点同一 SKU 同时存在车道与采购变量时口径不可判定，显式失败（改用 ``edge_ids``）。
        """
        assert self._tightener is not None
        label = ctx.period_label(period)
        lanes: list[tuple[MipVar, float]] = [
            (ctx.flow(arc.lane_id, sku, period), 1.0)
            for arc in ctx.outbound_arcs(site)
            if ctx.arc_carries(arc, sku)
        ]
        purchase: list[tuple[MipVar, float]] = []
        registered: list[NoSupplyEdge] = []
        for edge in ctx.ir.supply_edges:
            if edge.supplier_id != site or str(edge.raw_sku_id) != sku:
                continue
            var = ctx.peek("BUY", edge.edge_id, label)
            if var is None:
                continue
            purchase.append((var, 1.0))
            registered.append(edge)
        if lanes and purchase:
            raise ValueError(
                f"MOQ 规则站点 {site} 对 {sku} 同时存在出向车道与采购变量，起订量口径不可判定："
                "请改用 edge_ids 按供应边逐条约束"
            )
        if lanes:
            return lanes, self._tightener.site_outbound_bound(site, period)
        if purchase:
            return purchase, self._tightener.supply_edges_bound(registered, period)
        if ctx.node(site).role == SOURCE_ROLE:
            return (
                [(ctx.supply(site, sku, period), 1.0)],
                self._tightener.site_outbound_bound(site, period),
            )
        return [], self._tightener.site_outbound_bound(site, period)

    @staticmethod
    def _merge(terms: list[tuple[MipVar, float]]) -> list[tuple[MipVar, float]]:
        """按变量合并系数：``SetCoefficient`` 是覆写语义，重复变量必须先累加。"""
        merged: dict[int, tuple[MipVar, float]] = {}
        for var, coefficient in terms:
            if abs(coefficient) <= 1e-15:
                continue
            current = merged.get(var.index)
            merged[var.index] = (var, coefficient + (current[1] if current is not None else 0.0))
        return list(merged.values())

    def _add(
        self,
        ctx: NoBuildContext,
        *,
        name: str,
        lb: float | None,
        ub: float | None,
        terms: list[tuple[MipVar, float]],
        rule: NoBusinessRule,
        period: str,
        scope: str,
        sense: str,
        rhs: float,
        description_zh: str,
        note: str = "",
    ) -> None:
        terms = self._merge(terms)
        ctx.add_constraint(
            name,
            lb=lb,
            ub=ub,
            terms=terms,
            category="CUSTOM_RULE",
            period_id=period,
            entity_id=rule.rule_id,
            sku_id="",
            description_zh=description_zh,
            suggested_action_zh="调整该规则的作用域或阈值，或放宽对应上限",
        )
        self._rows.append(
            _Row(
                rule_id=rule.rule_id,
                rule_type=rule.rule_type,
                period=period,
                scope=scope,
                sense=sense,
                rhs=rhs,
                terms=tuple(terms),
                note=note,
            )
        )

    # ---- 约束 ----

    def register_constraints(self, ctx: NoBuildContext) -> None:
        for rule in self._rules:
            if not rule.enabled:
                continue
            periods = self._periods[rule.rule_id]
            if rule.rule_type == RULE_TYPE_MOQ:
                self._register_moq(ctx, rule, periods)
            elif rule.rule_type == RULE_TYPE_SINGLE_SOURCE:
                self._register_single_source(ctx, rule, periods)
            elif rule.rule_type == RULE_TYPE_SHARE_BOUNDS:
                self._register_share_bounds(ctx, rule, periods)
            elif rule.rule_type == RULE_TYPE_CARBON_CAP:
                self._register_carbon_cap(ctx, rule, periods)
            elif rule.rule_type == RULE_TYPE_WORKING_CAPITAL_CAP:
                self._register_working_capital(ctx, rule, periods)
            elif rule.rule_type == RULE_TYPE_SHARED_CAPACITY_CAP:
                self._register_shared_capacity(ctx, rule, periods)

    def _register_moq(
        self, ctx: NoBuildContext, rule: NoBusinessRule, periods: tuple[int, ...]
    ) -> None:
        min_qty = float(rule.min_qty or 0.0)
        if rule.edge_ids:
            self._register_edge_moq(ctx, rule, periods, min_qty)
            return
        for site in rule.site_ids:
            for sku in rule.sku_ids or ctx.skus:
                for period in periods:
                    label = ctx.period_label(period)
                    terms, bound = self._site_moq_scope(ctx, site, sku, period)
                    if not terms:
                        raise ValueError(
                            f"MOQ 规则 {rule.rule_id} 的站点 {site} 没有出向车道也不是供给源，"
                            "也没有已登记的采购变量，无法约束起订量"
                        )
                    self._add_moq_pair(
                        ctx,
                        rule,
                        scope_key=site,
                        subject_zh=site,
                        sku=sku,
                        label=label,
                        terms=terms,
                        bound=bound,
                        min_qty=min_qty,
                    )

    def _register_edge_moq(
        self,
        ctx: NoBuildContext,
        rule: NoBusinessRule,
        periods: tuple[int, ...],
        min_qty: float,
    ) -> None:
        """按供应边逐条施加起订量（与旧链 ``SupplierMoqHook`` 的逐边口径一致）。"""
        assert self._tightener is not None
        edges = {edge.edge_id: edge for edge in ctx.ir.supply_edges}
        for edge_id in rule.edge_ids:
            edge = edges.get(edge_id)
            if edge is None:
                raise ValueError(f"MOQ 规则 {rule.rule_id} 引用了未登记的供应边 {edge_id}")
            if edge.supplier_id not in rule.site_ids:
                raise ValueError(
                    f"MOQ 规则 {rule.rule_id} 的供应边 {edge_id} 属于供应商 {edge.supplier_id}，"
                    f"不在规则站点（{', '.join(rule.site_ids)}）内"
                )
            sku = str(edge.raw_sku_id)
            if rule.sku_ids and sku not in rule.sku_ids:
                raise ValueError(
                    f"MOQ 规则 {rule.rule_id} 的供应边 {edge_id} 采购的原料 {sku} "
                    f"不在规则 SKU（{', '.join(rule.sku_ids)}）内"
                )
            for period in periods:
                label = ctx.period_label(period)
                var = ctx.peek("BUY", edge.edge_id, label)
                if var is None:
                    raise ValueError(
                        f"MOQ 规则 {rule.rule_id} 的供应边 {edge.edge_id} 在 {label} 没有采购变量"
                        "（需 L1 制造/采购模块登记该供应边）"
                    )
                self._add_moq_pair(
                    ctx,
                    rule,
                    scope_key=edge.edge_id,
                    subject_zh=f"供应边 {edge.edge_id}",
                    sku=sku,
                    label=label,
                    terms=[(var, 1.0)],
                    bound=self._tightener.supply_edge_bound(edge, period),
                    min_qty=min_qty,
                )

    def _add_moq_pair(
        self,
        ctx: NoBuildContext,
        rule: NoBusinessRule,
        *,
        scope_key: str,
        subject_zh: str,
        sku: str,
        label: str,
        terms: list[tuple[MipVar, float]],
        bound: TightBound,
        min_qty: float,
    ) -> None:
        """登记一条 MOQ 的「起订下限 + 开关联动上界」约束对。"""
        switch = ctx.variable(
            "MOQON",
            (rule.rule_id, scope_key, sku, label),
            category="CUSTOM_RULE",
            description_zh=(f"MOQ 规则 {rule.rule_id}：{subject_zh} 在 {label} 是否起订 {sku}"),
            integer=True,
            ub=1.0,
        )
        self._add(
            ctx,
            name=f"MOQ_MIN|{rule.rule_id}|{scope_key}|{sku}|{label}",
            lb=0.0,
            ub=None,
            terms=[*terms, (switch, -min_qty)],
            rule=rule,
            period=label,
            scope=f"{scope_key}|{sku}",
            sense=">=",
            rhs=0.0,
            description_zh=(
                f"{label} 期 {subject_zh} 对 {sku} 的供给量不低于起订量 {min_qty:,.0f} 件"
                "（起订开关打开时）"
            ),
            note=f"起订量 {min_qty:,.0f} 件（开关打开时生效）",
        )
        self._add(
            ctx,
            name=f"MOQ_MAX|{rule.rule_id}|{scope_key}|{sku}|{label}",
            lb=None,
            ub=0.0,
            terms=[*terms, (switch, -bound.value)],
            rule=rule,
            period=label,
            scope=f"{scope_key}|{sku}",
            sense="<=",
            rhs=0.0,
            description_zh=(
                f"{label} 期 {subject_zh} 对 {sku} 的供给量受起订开关约束"
                f"（Big-M = {bound.value:,.0f} 件，{bound.basis}）"
            ),
            note=f"紧界 {bound.value:,.0f} 件｜{bound.basis}",
        )

    def _register_single_source(
        self, ctx: NoBuildContext, rule: NoBusinessRule, periods: tuple[int, ...]
    ) -> None:
        assert self._tightener is not None
        for customer in rule.customer_ids:
            inbound = ctx.inbound_arcs(customer)
            if not inbound:
                raise ValueError(f"单源规则 {rule.rule_id} 的客户 {customer} 没有入向车道")
            for sku in rule.sku_ids or ctx.skus:
                for period in periods:
                    label = ctx.period_label(period)
                    candidates = [arc for arc in inbound if ctx.arc_carries(arc, sku)]
                    if not candidates:
                        # 稀疏化后该客户没有任何入向车道登记承运该 SKU：无候选上游，单源约束无对象
                        continue
                    switches: list[tuple[MipVar, float]] = []
                    for arc in candidates:
                        bound = self._tightener.arc_bound(arc, sku, period)
                        switch = ctx.variable(
                            "SRCON",
                            (rule.rule_id, customer, sku, label, arc.origin),
                            category="CUSTOM_RULE",
                            description_zh=(
                                f"单源规则 {rule.rule_id}：{label} 期 {customer} 的 {sku} "
                                f"是否由 {arc.origin} 供货"
                            ),
                            integer=True,
                            ub=1.0,
                        )
                        self._add(
                            ctx,
                            name=f"SRC_FLOW|{rule.rule_id}|{customer}|{sku}|{label}|{arc.lane_id}",
                            lb=None,
                            ub=0.0,
                            terms=[(ctx.flow(arc.lane_id, sku, period), 1.0), (switch, -bound.value)],
                            rule=rule,
                            period=label,
                            scope=f"{customer}|{sku}|{arc.origin}",
                            sense="<=",
                            rhs=0.0,
                            description_zh=(
                                f"{label} 期 {arc.origin}→{customer} 的 {sku} 流量受单源开关约束"
                                f"（Big-M = {bound.value:,.0f} 件，{bound.basis}）"
                            ),
                            note=f"紧界 {bound.value:,.0f} 件｜{bound.basis}",
                        )
                        switches.append((switch, 1.0))
                    self._add(
                        ctx,
                        name=f"SRC_ONE|{rule.rule_id}|{customer}|{sku}|{label}",
                        lb=None,
                        ub=1.0,
                        terms=switches,
                        rule=rule,
                        period=label,
                        scope=f"{customer}|{sku}",
                        sense="<=",
                        rhs=1.0,
                        description_zh=(
                            f"{label} 期 {customer} 的 {sku} 最多由一个上游站点供货"
                            f"（候选 {len(candidates)} 个）"
                        ),
                    )

    def _register_share_bounds(
        self, ctx: NoBuildContext, rule: NoBusinessRule, periods: tuple[int, ...]
    ) -> None:
        denominator_sites = tuple(node.site_id for node in ctx.ir.nodes)
        for sku in rule.sku_ids or ctx.skus:
            for period in periods:
                label = ctx.period_label(period)
                numerator: list[tuple[MipVar, float]] = []
                for site in rule.site_ids:
                    numerator.extend(self._site_outflow_terms(ctx, site, sku, period))
                denominator: list[tuple[MipVar, float]] = []
                for site in denominator_sites:
                    denominator.extend(self._site_outflow_terms(ctx, site, sku, period))
                if not numerator:
                    raise ValueError(
                        f"份额规则 {rule.rule_id} 的分子站点组在 {label} 期对 {sku} 无任何供给项"
                    )
                if rule.max_share is not None:
                    self._add(
                        ctx,
                        name=f"SHARE_MAX|{rule.rule_id}|{sku}|{label}",
                        lb=None,
                        ub=0.0,
                        terms=[*numerator, *((var, -float(rule.max_share)) for var, _ in denominator)],
                        rule=rule,
                        period=label,
                        scope=f"{'|'.join(rule.site_ids)}|{sku}",
                        sense="<=",
                        rhs=0.0,
                        description_zh=(
                            f"{label} 期 {sku} 由 {'/'.join(rule.site_ids)} 供给的份额"
                            f"不超过 {rule.max_share:.2%}"
                        ),
                    )
                if rule.min_share is not None:
                    self._add(
                        ctx,
                        name=f"SHARE_MIN|{rule.rule_id}|{sku}|{label}",
                        lb=0.0,
                        ub=None,
                        terms=[*numerator, *((var, -float(rule.min_share)) for var, _ in denominator)],
                        rule=rule,
                        period=label,
                        scope=f"{'|'.join(rule.site_ids)}|{sku}",
                        sense=">=",
                        rhs=0.0,
                        description_zh=(
                            f"{label} 期 {sku} 由 {'/'.join(rule.site_ids)} 供给的份额"
                            f"不低于 {rule.min_share:.2%}"
                        ),
                    )

    def _register_carbon_cap(
        self, ctx: NoBuildContext, rule: NoBusinessRule, periods: tuple[int, ...]
    ) -> None:
        factors = self._carbon_factors(ctx)
        if not factors:
            raise ValueError(
                f"碳排上限规则 {rule.rule_id} 需要 no_carbon_factors 提供碳排因子，当前为空"
            )
        skus = tuple(rule.sku_ids) or ctx.skus
        for period in periods:
            label = ctx.period_label(period)
            terms: list[tuple[MipVar, float]] = []
            for arc in ctx.ir.arcs:
                if rule.site_ids and arc.origin not in rule.site_ids:
                    continue
                for sku in skus:
                    if not ctx.arc_carries(arc, sku):
                        continue
                    factor = factors.get((arc.lane_id, sku)) or factors.get((arc.lane_id, None))
                    if factor is None:
                        continue
                    coefficient = self._carbon_coefficient(rule, factor)
                    if coefficient > 0:
                        terms.append((ctx.flow(arc.lane_id, sku, period), coefficient))
            if not terms:
                raise ValueError(
                    f"碳排上限规则 {rule.rule_id} 在 {label} 期没有任何可计量的碳排项"
                )
            self._add(
                ctx,
                name=f"CARBON|{rule.rule_id}|{label}",
                lb=None,
                ub=float(rule.max_value or 0.0),
                terms=terms,
                rule=rule,
                period=label,
                scope="|".join(rule.site_ids) if rule.site_ids else "全网",
                sense="<=",
                rhs=float(rule.max_value or 0.0),
                description_zh=(
                    f"{label} 期碳排总量不超过 {float(rule.max_value or 0.0):,.2f} kg CO2e"
                ),
            )

    @staticmethod
    def _carbon_factors(ctx: NoBuildContext) -> dict[tuple[str, str | None], NoCarbonFactor]:
        return {(factor.lane_id, factor.sku_id): factor for factor in ctx.ir.carbon_factors}

    @staticmethod
    def _carbon_coefficient(rule: NoBusinessRule, factor: NoCarbonFactor) -> float:
        if factor.kg_co2e_per_unit_km > 0 and factor.distance_km is None:
            raise ValueError(
                f"碳排因子 {factor.factor_id} 登记了每件每公里排放但缺少 distance_km，"
                f"无法为规则 {rule.rule_id} 折算（不静默按 0 计）"
            )
        return float(factor.kg_co2e_per_unit) + float(factor.kg_co2e_per_unit_km) * float(
            factor.distance_km or 0.0
        )

    def _register_working_capital(
        self, ctx: NoBuildContext, rule: NoBusinessRule, periods: tuple[int, ...]
    ) -> None:
        unit_values = {spec.sku_id: float(spec.unit_value_cny) for spec in ctx.ir.sku_specs}
        holding = set(ctx.holding_pairs())
        pairs = [
            (site, sku)
            for site, sku in sorted(holding)
            if (not rule.site_ids or site in rule.site_ids)
            and (not rule.sku_ids or sku in rule.sku_ids)
        ]
        if not pairs:
            raise ValueError(f"营运资金上限规则 {rule.rule_id} 的作用域内没有可持货的 (站点, SKU)")
        missing = sorted({sku for _, sku in pairs if sku not in unit_values})
        if missing:
            raise ValueError(
                f"营运资金上限规则 {rule.rule_id} 引用了缺少货值的 SKU：{', '.join(missing)}"
                "（不静默按 0 计）"
            )
        cap = float(rule.max_value or 0.0)
        for period in periods:
            label = ctx.period_label(period)
            terms = [
                (ctx.ending_inventory(site, sku, period), unit_values[sku]) for site, sku in pairs
            ]
            self._add(
                ctx,
                name=f"WORKCAP|{rule.rule_id}|{label}",
                lb=None,
                ub=cap,
                terms=terms,
                rule=rule,
                period=label,
                scope="|".join(rule.site_ids) if rule.site_ids else "全网",
                sense="<=",
                rhs=cap,
                description_zh=(
                    f"{label} 期期末库存货值（营运资金）不超过 {cap:,.2f} 元"
                    f"（覆盖 {len(pairs)} 个站点×SKU）"
                ),
            )

    def _register_shared_capacity(
        self, ctx: NoBuildContext, rule: NoBusinessRule, periods: tuple[int, ...]
    ) -> None:
        lanes = self._pool_lanes(ctx, rule)
        skus = tuple(rule.sku_ids) or ctx.skus
        upper = float(rule.max_qty or 0.0)
        lower = float(rule.min_qty) if rule.min_qty is not None else None
        lane_arcs = tuple(arc for arc in (ctx.arc(lane) for lane in lanes) if arc is not None)
        for period in periods:
            label = ctx.period_label(period)
            terms = [
                (ctx.flow(arc.lane_id, sku, period), 1.0)
                for arc in lane_arcs
                for sku in skus
                if ctx.arc_carries(arc, sku)
            ]
            self._add(
                ctx,
                name=f"SHAREDCAP_MAX|{rule.rule_id}|{label}",
                lb=None,
                ub=upper,
                terms=terms,
                rule=rule,
                period=label,
                scope=f"{rule.pool_id}|{'|'.join(lanes)}",
                sense="<=",
                rhs=upper,
                description_zh=(
                    f"{label} 期运力池 {rule.pool_id} 关联车道（{len(lanes)} 条）流量合计"
                    f"不超过 {upper:,.0f} 件"
                ),
            )
            if lower is not None:
                self._add(
                    ctx,
                    name=f"SHAREDCAP_MIN|{rule.rule_id}|{label}",
                    lb=lower,
                    ub=None,
                    terms=terms,
                    rule=rule,
                    period=label,
                    scope=f"{rule.pool_id}|{'|'.join(lanes)}",
                    sense=">=",
                    rhs=lower,
                    description_zh=(
                        f"{label} 期运力池 {rule.pool_id} 关联车道（{len(lanes)} 条）流量合计"
                        f"不低于 {lower:,.0f} 件"
                    ),
                )

    @staticmethod
    def _pool_lanes(ctx: NoBuildContext, rule: NoBusinessRule) -> tuple[str, ...]:
        return resolve_pool_lanes(ctx.ir, str(rule.pool_id), f"共享运力规则 {rule.rule_id}")

    def register_objective(self, ctx: NoBuildContext) -> None:
        """声明式规则只加约束，不贡献目标函数。"""

    # ---- 结果 ----

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows: list[dict[str, object]] = []
        for row in self._rows:
            lhs = sum(float(var.solution_value()) * coefficient for var, coefficient in row.terms)
            if row.sense == ">=":
                satisfied = lhs >= row.rhs - _TOLERANCE
            elif row.sense == "<=":
                satisfied = lhs <= row.rhs + _TOLERANCE
            else:
                satisfied = True
            rows.append(
                {
                    "rule_id": row.rule_id,
                    "rule_type": row.rule_type,
                    "period": row.period,
                    "scope": row.scope,
                    "sense": row.sense,
                    "lhs": lhs,
                    "rhs": row.rhs,
                    "satisfied": bool(satisfied),
                    "note": row.note,
                }
            )
        for rule, note in self._skipped:
            rows.append(
                {
                    "rule_id": rule.rule_id,
                    "rule_type": rule.rule_type,
                    "period": "",
                    "scope": "",
                    "sense": "SKIPPED",
                    "lhs": 0.0,
                    "rhs": 0.0,
                    "satisfied": True,
                    "note": note,
                }
            )
        return NoModuleResult(
            tables={"custom_constraints": pd.DataFrame(rows, columns=CUSTOM_CONSTRAINT_COLUMNS)}
        )
