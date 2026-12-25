"""2.5c 拍板 D：组内份额硬约束（**纯线性、无 0-1 变量**）。

与旧 ``planner.py`` 的 ``SUPPLIER_SHARE`` / ``DIST_SHARE`` 逐条对齐：

* 供应边组 ``(factory_id, raw_sku_id)``：成员 = 该工厂该原料的**全部**供应边采购变量（``BUY``）；
* 分销组 ``(dest_site_id, sku_id)``：成员 = 终到该站点且登记承运该 SKU 的**全部**车道流量变量（``F``）。

每条成员约束把「同组总量」按成员展开成一条线性不等式（自身系数 ``1 - 份额``，同组其他成员 ``- 份额``）：

* 下限 ``min_share > 0``：``成员 - min_share × Σ组 >= 0``；
* 上限 ``max_share < 1``：``成员 - max_share × Σ组 <= 0``。

组内可用成员数 <= 1 时不建任何行（与 legacy 一致：单成员组的份额约束恒成立）。
本模块不新建任何变量，只按 ``peek`` 引用既有 ``BUY`` / ``F`` 变量；引用未登记的供应边或车道时显式失败。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import (
    NO_SHARE_SCOPES,
    SHARE_SCOPE_DIST_LANE,
    SHARE_SCOPE_SUPPLY_EDGE,
    NoShareBound,
)
from engine.no.module_base import NoBuildContext, NoModuleResult
from engine.sop.solver_backend import MipVar

SHARE_COLUMNS = [
    "bound_id",
    "scope",
    "member_id",
    "group_site_id",
    "sku_id",
    "period",
    "sense",
    "share",
    "member_qty",
    "group_qty",
    "satisfied",
]

_TOLERANCE = 1e-6


class ShareBoundsModule:
    """组内份额硬约束：供应边组 ``SUPPLIER_SHARE`` 与分销组 ``DIST_SHARE``。"""

    name = "share_bounds"
    requires_mip = False

    def __init__(self) -> None:
        self._rows: list[tuple[NoShareBound, str, str, float, tuple[MipVar, float], tuple[MipVar, ...]]] = []
        self._names: set[str] = set()

    def register_variables(self, ctx: NoBuildContext) -> None:
        """不新建变量：份额约束只引用 ``bom_production`` 的 ``BUY`` 与 ``flow_balance`` 的 ``F``。"""

    def register_constraints(self, ctx: NoBuildContext) -> None:
        self._rows = []
        self._names = set()
        bounds = ctx.ir.share_bounds
        if not bounds:
            return
        groups: dict[tuple[str, str, str], list[NoShareBound]] = {}
        for bound in bounds:
            if bound.scope not in NO_SHARE_SCOPES:
                raise ValueError(
                    f"份额约束 {bound.bound_id} 的作用域 {bound.scope} 不受支持"
                    f"（{' / '.join(NO_SHARE_SCOPES)}）"
                )
            groups.setdefault((bound.scope, bound.group_site_id, bound.sku_id), []).append(bound)

        for (scope, group_site, sku), members in sorted(groups.items()):
            share_by_member = {bound.member_id: bound for bound in members}
            if len(share_by_member) != len(members):
                raise ValueError(
                    f"份额约束组 {scope}|{group_site}|{sku} 存在重复成员："
                    f"{', '.join(sorted(bound.bound_id for bound in members))}"
                )
            member_ids = self._group_member_ids(ctx, scope, group_site, sku)
            unknown = sorted(set(share_by_member) - member_ids)
            if unknown:
                raise ValueError(
                    f"份额约束组 {scope}|{group_site}|{sku} 的成员 {', '.join(unknown)} "
                    "不属于该组（既不是该组的供应边，也不是终到该站点并承运该 SKU 的车道）"
                )
            for period in ctx.periods:
                label = ctx.period_label(period)
                group_vars = self._group_vars(ctx, scope, group_site, sku, label)
                if len(group_vars) <= 1:
                    continue
                for member_id, bound in sorted(share_by_member.items()):
                    var = group_vars.get(member_id)
                    if var is None:
                        # 该成员当期没有可用变量（与 legacy「组内可用变量不足 2 条则跳过」一致）
                        continue
                    others = [other for key, other in group_vars.items() if key != member_id]
                    for sense, share in ((">=", bound.min_share), ("<=", bound.max_share)):
                        if share is None:
                            continue
                        value = float(share)
                        if sense == ">=" and value <= 0.0:
                            continue
                        if sense == "<=" and value >= 1.0:
                            continue
                        terms: list[tuple[MipVar, float]] = [(var, 1.0 - value)]
                        terms.extend((other, -value) for other in others)
                        self._add(ctx, bound, scope, group_site, sku, label, sense, value, terms, group_vars)

    def register_objective(self, ctx: NoBuildContext) -> None:
        """份额约束只加硬约束，不贡献目标函数。"""

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows: list[dict[str, object]] = []
        for bound, label, sense, share, terms, group_vars in self._rows:
            member_qty = float(terms[0][0].solution_value())
            group_qty = sum(float(var.solution_value()) for var in group_vars)
            lhs = member_qty - share * group_qty
            satisfied = lhs >= -_TOLERANCE if sense == ">=" else lhs <= _TOLERANCE
            rows.append(
                {
                    "bound_id": bound.bound_id,
                    "scope": bound.scope,
                    "member_id": bound.member_id,
                    "group_site_id": bound.group_site_id,
                    "sku_id": bound.sku_id,
                    "period": label,
                    "sense": sense,
                    "share": share,
                    "member_qty": member_qty,
                    "group_qty": group_qty,
                    "satisfied": bool(satisfied),
                }
            )
        return NoModuleResult(tables={"share_bounds": pd.DataFrame(rows, columns=SHARE_COLUMNS)})

    # ---- 内部 ----

    def _group_member_ids(
        self, ctx: NoBuildContext, scope: str, group_site: str, sku: str
    ) -> set[str]:
        """组内全部成员编码（按 IR 判定，与当期是否有变量无关）。"""
        if scope == SHARE_SCOPE_SUPPLY_EDGE:
            edges = [
                edge
                for edge in ctx.ir.supply_edges
                if edge.factory_id == group_site and str(edge.raw_sku_id) == sku
            ]
            if not edges:
                raise ValueError(
                    f"供应份额组 ({group_site}, {sku}) 在 IR 中没有任何供应边，无法施加份额约束"
                )
            return {edge.edge_id for edge in edges}
        if scope != SHARE_SCOPE_DIST_LANE:
            raise ValueError(f"份额约束作用域 {scope} 不受支持（{' / '.join(NO_SHARE_SCOPES)}）")
        arcs = [arc for arc in ctx.ir.arcs if arc.dest == group_site and arc.carries(sku)]
        if not arcs:
            raise ValueError(
                f"分销份额组 ({group_site}, {sku}) 在 IR 中没有任何登记承运该 SKU 的入向车道，"
                "无法施加份额约束"
            )
        return {arc.lane_id for arc in arcs}

    def _group_vars(
        self, ctx: NoBuildContext, scope: str, group_site: str, sku: str, label: str
    ) -> dict[str, MipVar]:
        """组内当期可用成员变量：``{成员编码: 变量}``（只取已登记变量，不凭空创建）。"""
        if scope == SHARE_SCOPE_SUPPLY_EDGE:
            found: dict[str, MipVar] = {}
            for member_id in sorted(self._group_member_ids(ctx, scope, group_site, sku)):
                var = ctx.peek("BUY", member_id, label)
                if var is not None:
                    found[member_id] = var
            return found
        found = {}
        for member_id in sorted(self._group_member_ids(ctx, scope, group_site, sku)):
            var = ctx.peek("F", member_id, sku, label)
            if var is not None:
                found[member_id] = var
        return found

    def _add(
        self,
        ctx: NoBuildContext,
        bound: NoShareBound,
        scope: str,
        group_site: str,
        sku: str,
        label: str,
        sense: str,
        share: float,
        terms: list[tuple[MipVar, float]],
        group_vars: dict[str, MipVar],
    ) -> None:
        if scope == SHARE_SCOPE_SUPPLY_EDGE:
            edge = next(
                (item for item in ctx.ir.supply_edges if item.edge_id == bound.member_id), None
            )
            if edge is None:
                raise ValueError(f"份额约束 {bound.bound_id} 引用了未登记的供应边 {bound.member_id}")
            prefix = "SSHRMIN" if sense == ">=" else "SSHRMAX"
            # 以 edge_id 命名：同一 (供应商, 工厂, 原料) 可能登记多条供应边，按 edge_id 才能保证约束名唯一
            name = f"{prefix}|{edge.edge_id}|{label}"
            entity_id = f"{edge.supplier_id}->{edge.factory_id}"
            category = "SUPPLIER_SHARE"
            if sense == ">=":
                description_zh = (
                    f"{label} 期工厂 {edge.factory_id} 物料 {sku} 要求供应商 {edge.supplier_id} "
                    f"采购份额不低于 {share * 100:.1f}%"
                )
                suggested_action_zh = (
                    "核查同组供应商 min_share_pct 之和是否大于 100% 或与单家供料上限冲突。"
                )
            else:
                description_zh = (
                    f"{label} 期工厂 {edge.factory_id} 物料 {sku} 限制供应商 {edge.supplier_id} "
                    f"采购份额不超过 {share * 100:.1f}%"
                )
                suggested_action_zh = "核查 max_share_pct 总和是否不足 100% 或与备选供应商停供冲突。"
        else:
            arc = ctx.arc(bound.member_id)
            if arc is None:
                raise ValueError(f"份额约束 {bound.bound_id} 引用了未登记的车道 {bound.member_id}")
            prefix = "DSHRMIN" if sense == ">=" else "DSHRMAX"
            # 以 lane_id 命名：同一 (起点, 终点) 可能登记多条车道，按 lane_id 才能保证约束名唯一
            name = f"{prefix}|{arc.lane_id}|{sku}|{label}"
            entity_id = f"{arc.origin}->{arc.dest}"
            category = "DIST_SHARE"
            if sense == ">=":
                description_zh = (
                    f"{label} 期 {arc.dest} 成品 {sku} 要求工厂 {arc.origin} 供货占比不低于 "
                    f"{share * 100:.1f}%"
                )
                suggested_action_zh = (
                    "核查各供应工厂 min_share_pct 总和是否超 100% 或与单厂产能/单源开关冲突。"
                )
            else:
                description_zh = (
                    f"{label} 期 {arc.dest} 成品 {sku} 限制工厂 {arc.origin} 供货占比不超过 "
                    f"{share * 100:.1f}%"
                )
                suggested_action_zh = "核查各供应工厂 max_share_pct 上限或放宽比例约束。"

        if name in self._names:
            raise ValueError(f"份额约束名重复：{name}（同组成员必须按 edge_id / lane_id 唯一）")
        self._names.add(name)
        ctx.add_constraint(
            name,
            lb=0.0 if sense == ">=" else None,
            ub=None if sense == ">=" else 0.0,
            terms=terms,
            category=category,
            period_id=label,
            entity_id=entity_id,
            sku_id=sku,
            description_zh=description_zh,
            suggested_action_zh=suggested_action_zh,
        )
        self._rows.append((bound, label, sense, share, tuple(terms), tuple(group_vars.values())))
