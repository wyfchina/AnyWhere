"""NO-L3 停线 / 停供事件窗口（``requires_mip=False``）。

在期间范围内按 ``capacity_factor`` 折减目标对象的可用能力（0 表示完全停线/停供）：

* ``LINE``：该产线当期产量合计 ≤ 系数 × 产线物理上限（可用工时 × 最快速率）；
* ``SUPPLIER``：该供应边当期采购量 ≤ 系数 × 采购上界（供应边期间上限与站点采购紧界取小）；
* ``SITE``：该站点当期入向、出向流量合计分别 ≤ 系数 × 对应紧界；
* ``LANE``：该车道各 SKU 流量 ≤ 系数 × 车道紧界。

能力上界全部来自 :class:`engine.no.tightener.NoTightener`，不写全局大 M；
``LINE`` 只汇总该产线已登记产量变量的 SKU（产线不可能生产 IR 内的每个 SKU），
仅当该产线没有任何已登记 SKU 时显式失败；供应边 / 车道引用未登记变量时同样显式失败
（不凭空创建无人约束的变量）。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import (
    OUTAGE_TARGET_LANE,
    OUTAGE_TARGET_LINE,
    OUTAGE_TARGET_SITE,
    OUTAGE_TARGET_SUPPLIER,
    NoOutageWindow,
)
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.no.modules.scope_utils import period_indices
from engine.no.tightener import NoTightener
from engine.sop.solver_backend import MipVar

OUTAGE_COLUMNS = [
    "event_id",
    "target_type",
    "target_id",
    "period",
    "capacity_factor",
    "cap_qty",
    "lhs_qty",
    "satisfied",
    "note",
]

_TOLERANCE = 1e-6


class OutageWindowsModule:
    """NO-L3 事件窗口：按系数折减产线 / 供应边 / 站点 / 车道的可用能力。"""

    name = "outage_windows"
    requires_mip = False

    def __init__(self) -> None:
        self._tightener: NoTightener | None = None
        self._records: list[tuple[str, str, str, str, float, float, tuple[tuple[MipVar, float], ...], str]] = []

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._records = []
        if not ctx.ir.outage_windows:
            return
        self._tightener = NoTightener(ctx.ir, ctx.config)

    def register_constraints(self, ctx: NoBuildContext) -> None:
        if not ctx.ir.outage_windows:
            return
        assert self._tightener is not None
        arcs = {arc.lane_id: arc for arc in ctx.ir.arcs}
        edges = {edge.edge_id: edge for edge in ctx.ir.supply_edges}
        for window in ctx.ir.outage_windows:
            periods = period_indices(
                ctx.ir, window.period_from, window.period_to, f"事件窗口 {window.event_id}"
            )
            factor = float(window.capacity_factor)
            for period in periods:
                label = ctx.period_label(period)
                if window.target_type == OUTAGE_TARGET_LINE:
                    terms = self._production_terms(ctx, window.target_id, label)
                    bound = self._tightener.line_production_bound(window.target_id, period)
                    self._add(ctx, window, label, factor, bound.value, terms, bound.basis)
                elif window.target_type == OUTAGE_TARGET_SUPPLIER:
                    edge = edges.get(window.target_id)
                    if edge is None:
                        raise ValueError(
                            f"事件窗口 {window.event_id} 引用了未登记的供应边 {window.target_id}"
                        )
                    var = ctx.peek("BUY", edge.edge_id, label)
                    if var is None:
                        raise ValueError(
                            f"事件窗口 {window.event_id} 的供应边 {edge.edge_id} 在 {label} "
                            "没有采购变量（需 L1 采购模块）"
                        )
                    bound = self._tightener.site_purchase_bound(edge.factory_id, period)
                    cap = bound.value
                    if edge.max_period_capacity_qty is not None:
                        cap = min(cap, float(edge.max_period_capacity_qty))
                    self._add(ctx, window, label, factor, cap, [(var, 1.0)], bound.basis)
                elif window.target_type == OUTAGE_TARGET_SITE:
                    inbound = [
                        (ctx.flow(arc.lane_id, sku, period), 1.0)
                        for arc in ctx.inbound_arcs(window.target_id)
                        for sku in ctx.arc_skus(arc)
                    ]
                    outbound = [
                        (ctx.flow(arc.lane_id, sku, period), 1.0)
                        for arc in ctx.outbound_arcs(window.target_id)
                        for sku in ctx.arc_skus(arc)
                    ]
                    if inbound:
                        bound = self._tightener.site_inbound_bound(window.target_id, period)
                        self._add(
                            ctx, window, label, factor, bound.value, inbound, f"入向｜{bound.basis}"
                        )
                    if outbound:
                        bound = self._tightener.site_outbound_bound(window.target_id, period)
                        self._add(
                            ctx, window, label, factor, bound.value, outbound, f"出向｜{bound.basis}"
                        )
                elif window.target_type == OUTAGE_TARGET_LANE:
                    arc = arcs.get(window.target_id)
                    if arc is None:
                        raise ValueError(
                            f"事件窗口 {window.event_id} 引用了未登记的车道 {window.target_id}"
                        )
                    lane_skus = ctx.arc_skus(arc)
                    if not lane_skus:
                        raise ValueError(
                            f"事件窗口 {window.event_id} 的车道 {window.target_id} 未登记任何承运 SKU，"
                            "无法施加能力折减（请核对车道承运范围）"
                        )
                    for sku in lane_skus:
                        bound = self._tightener.arc_bound(arc, sku, period)
                        self._add(
                            ctx,
                            window,
                            label,
                            factor,
                            bound.value,
                            [(ctx.flow(arc.lane_id, sku, period), 1.0)],
                            f"{sku}｜{bound.basis}",
                        )
                else:
                    raise ValueError(
                        f"事件窗口 {window.event_id} 的作用对象类型 {window.target_type} 不受支持"
                    )

    @staticmethod
    def _production_terms(
        ctx: NoBuildContext, line_id: str, label: str
    ) -> list[tuple[MipVar, float]]:
        """该产线当期已登记产量变量的 SKU 合计。

        ``bom_production`` 只为制造资质边登记「产线 × SKU」产量变量，产线不可能生产 IR 内的每个 SKU；
        因此只汇总该产线已登记的 SKU，仅当该产线没有任何已登记 SKU 时才显式失败。
        """
        terms: list[tuple[MipVar, float]] = []
        unregistered: list[str] = []
        for sku in ctx.skus:
            var = ctx.peek("P", line_id, sku, label)
            if var is None:
                unregistered.append(sku)
                continue
            terms.append((var, 1.0))
        if not terms:
            raise ValueError(
                f"停线事件引用了未登记的产量变量：产线 {line_id} 在 {label} 没有任何已登记的产量变量"
                f"（需 L1 制造模块登记该产线×SKU；未登记 SKU：{', '.join(unregistered)}）"
            )
        return terms

    def _add(
        self,
        ctx: NoBuildContext,
        window: NoOutageWindow,
        label: str,
        factor: float,
        bound_value: float,
        terms: list[tuple[MipVar, float]],
        basis: str,
    ) -> None:
        cap = factor * bound_value
        name = f"OUTAGE|{window.event_id}|{window.target_id}|{label}|{len(self._records)}"
        ctx.add_constraint(
            name,
            lb=None,
            ub=cap,
            terms=terms,
            category="OUTAGE",
            period_id=label,
            entity_id=str(window.target_id),
            description_zh=(
                f"{label} 期 {window.target_type} {window.target_id} 的可用能力按系数 "
                f"{factor:g} 折减（上限 {cap:,.0f} 件）"
            ),
            suggested_action_zh="核对事件窗口的期间范围与可用系数",
        )
        self._records.append(
            (
                str(window.event_id),
                str(window.target_type),
                str(window.target_id),
                label,
                factor,
                cap,
                tuple(terms),
                basis,
            )
        )

    def register_objective(self, ctx: NoBuildContext) -> None:
        """事件窗口只加能力上限，不贡献目标函数。"""

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        if not self._records:
            return NoModuleResult()
        rows: list[dict[str, object]] = []
        for event_id, target_type, target_id, label, factor, cap, terms, basis in self._records:
            lhs = sum(float(var.solution_value()) * coefficient for var, coefficient in terms)
            rows.append(
                {
                    "event_id": event_id,
                    "target_type": target_type,
                    "target_id": target_id,
                    "period": label,
                    "capacity_factor": factor,
                    "cap_qty": cap,
                    "lhs_qty": lhs,
                    "satisfied": bool(lhs <= cap + _TOLERANCE),
                    "note": basis,
                }
            )
        return NoModuleResult(
            tables={"outage_windows": pd.DataFrame(rows, columns=OUTAGE_COLUMNS)}
        )
