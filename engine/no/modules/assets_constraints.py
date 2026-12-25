"""NO-L2 资产数量约束模块（``requires_mip=True``）。

按站点组与期间范围约束「开启设施总数」落在 ``[min_open, max_open]``：

* 约束成员站点必须已在 ``ir.facilities`` 登记选址属性（否则显式失败，不静默跳过）；
* ``min_open`` / ``max_open`` 直接作用在 ``facility_open_close`` 的 ``open[s,t]`` 变量上，
  本模块不新建变量；
* ``period_from`` / ``period_to`` 为期间标签（含端点），留空表示首期 / 末期。
"""

from __future__ import annotations

import pandas as pd

from engine.no.ir import NoAssetsConstraint
from engine.no.module_base import NoBuildContext, NoModuleResult

ASSETS_COLUMNS = [
    "constraint_id",
    "group_name",
    "period",
    "site_count",
    "min_open",
    "max_open",
    "open_count",
    "satisfied",
]

_TOLERANCE = 1e-6


class AssetsConstraintsModule:
    """NO-L2 资产数量约束：站点组开启设施总数的上下限。"""

    name = "assets_constraints"
    requires_mip = True

    def __init__(self) -> None:
        self._constraints: tuple[NoAssetsConstraint, ...] = ()
        self._periods: dict[str, tuple[int, ...]] = {}

    def register_variables(self, ctx: NoBuildContext) -> None:
        self._constraints = tuple(ctx.ir.assets_constraints)
        if not self._constraints:
            return
        facilities = {item.site_id for item in ctx.ir.facilities}
        labels = {period.label: period.index for period in ctx.ir.periods}
        self._periods = {}
        for constraint in self._constraints:
            missing = sorted(set(constraint.site_ids) - facilities)
            if missing:
                raise ValueError(
                    f"资产数量约束 {constraint.constraint_id} 引用了未登记选址属性的站点："
                    f"{', '.join(missing)}"
                )
            if not constraint.site_ids:
                raise ValueError(f"资产数量约束 {constraint.constraint_id} 未登记任何站点")
            if constraint.max_open is not None and constraint.max_open < constraint.min_open:
                raise ValueError(
                    f"资产数量约束 {constraint.constraint_id} 的 max_open 小于 min_open"
                )
            start = self._period_index(constraint.period_from, labels, constraint, default=0)
            end = self._period_index(
                constraint.period_to, labels, constraint, default=max(labels.values())
            )
            if start > end:
                raise ValueError(
                    f"资产数量约束 {constraint.constraint_id} 的期间范围非法："
                    f"{constraint.period_from} ~ {constraint.period_to}"
                )
            self._periods[constraint.constraint_id] = tuple(range(start, end + 1))

    @staticmethod
    def _period_index(
        label: str | None,
        labels: dict[str, int],
        constraint: NoAssetsConstraint,
        *,
        default: int,
    ) -> int:
        if label is None or str(label).strip() == "":
            return default
        text = str(label).strip()
        if text not in labels:
            raise ValueError(
                f"资产数量约束 {constraint.constraint_id} 的期间 {text} 无法映射到 NO 期间标签"
            )
        return labels[text]

    def register_constraints(self, ctx: NoBuildContext) -> None:
        for constraint in self._constraints:
            for period in self._periods[constraint.constraint_id]:
                label = ctx.period_label(period)
                terms = []
                for site in constraint.site_ids:
                    var = ctx.peek("OPEN", site, label)
                    if var is None:
                        raise RuntimeError(
                            f"资产数量约束 {constraint.constraint_id} 引用了缺少开闭变量的站点 {site}"
                        )
                    terms.append((var, 1.0))
                upper = None if constraint.max_open is None else float(constraint.max_open)
                ctx.add_constraint(
                    f"ASSETS|{constraint.constraint_id}|{label}",
                    lb=float(constraint.min_open),
                    ub=upper,
                    terms=terms,
                    category="ASSETS_CONSTRAINT",
                    period_id=label,
                    entity_id=constraint.group_name,
                    description_zh=(
                        f"{label} 期站点组 {constraint.group_name} 开启设施总数须在 "
                        f"[{constraint.min_open}, "
                        f"{'不限' if constraint.max_open is None else constraint.max_open}] 内"
                        f"（成员 {len(constraint.site_ids)} 个站点）"
                    ),
                    suggested_action_zh="调整该组的开闭候选站点，或放宽上下限",
                )

    def register_objective(self, ctx: NoBuildContext) -> None:
        """资产数量约束只加约束，不贡献目标函数。"""

    def extract(self, ctx: NoBuildContext) -> NoModuleResult:
        rows: list[dict[str, object]] = []
        for constraint in self._constraints:
            for period in self._periods[constraint.constraint_id]:
                label = ctx.period_label(period)
                open_count = 0.0
                for site in constraint.site_ids:
                    var = ctx.peek("OPEN", site, label)
                    if var is not None:
                        open_count += float(var.solution_value())
                upper = constraint.max_open
                satisfied = open_count >= constraint.min_open - _TOLERANCE and (
                    upper is None or open_count <= float(upper) + _TOLERANCE
                )
                rows.append(
                    {
                        "constraint_id": constraint.constraint_id,
                        "group_name": constraint.group_name,
                        "period": label,
                        "site_count": len(constraint.site_ids),
                        "min_open": constraint.min_open,
                        "max_open": upper,
                        "open_count": open_count,
                        "satisfied": bool(satisfied),
                    }
                )
        return NoModuleResult(
            tables={"assets_constraints": pd.DataFrame(rows, columns=ASSETS_COLUMNS)}
        )
