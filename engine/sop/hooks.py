"""S&OP 优化器可插拔约束钩子协议与内置商业规则插件（MOQ / 单客单源）。

默认情况下，主干求解器仅加载纯线性商业规则以保证万级变量下的秒级响应；
对于供应商最小起订量（MOQ）或单目的地单品单源二元锁定等整数规则，
可通过 ``constraint_hooks`` 按需注入，不污染主干模型代码。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from engine.scenario_loader import CaseBundle
from engine.sop.contracts import SopDataPackage, SopPeriodBucket
from engine.sop.solver_backend import ConstraintMeta


@dataclass
class SopSolverContext:
    """暴露给外挂约束钩子的求解器上下文（含全部决策变量字典与拓扑元数据）。"""

    solver: Any
    objective: Any
    bundle: CaseBundle
    sop_package: SopDataPackage
    buckets: list[SopPeriodBucket]
    months: list[SopPeriodBucket]
    is_mip: bool
    vars: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


class SopConstraintHook(Protocol):
    """企业特殊业务规则的外挂求解约束钩子接口。"""

    name: str
    requires_mip: bool

    def apply(self, ctx: SopSolverContext) -> dict[str, Any]:
        """向 ``ctx.solver`` 注入自定义变量或线性/整数约束，返回摘要统计字典。"""
        ...


class SupplierMoqHook:
    """可选插件：对 ``supply_edges`` 中配置了 ``min_order_qty > 0`` 的边启用二元最小起订量约束。"""

    name: str = "supplier_moq_hook"
    requires_mip: bool = True

    def __init__(self, big_m_fallback: float = 1_000_000.0) -> None:
        self.big_m_fallback = float(big_m_fallback)

    def apply(self, ctx: SopSolverContext) -> dict[str, Any]:
        if not ctx.is_mip:
            raise RuntimeError("SupplierMoqHook 需要 MIP 求解器支持二元起订量约束")

        buy_var: dict[tuple[str, str, str, int], Any] = ctx.vars["buy_var"]
        supply_edge_meta: dict[tuple[str, str, str], dict[str, Any]] = ctx.metadata.get("supply_edge_meta", {})

        added_vars = 0
        added_cts = 0
        for (sup_id, fid, rm), meta in supply_edge_meta.items():
            moq = meta.get("min_order_qty")
            if moq is None or float(moq) <= 0.0:
                continue
            moq_val = float(moq)
            cap_base = meta.get("max_monthly_capacity_qty")
            for t_idx, b in enumerate(ctx.buckets):
                bv = buy_var.get((sup_id, fid, rm, t_idx))
                if bv is None:
                    continue
                big_m = (
                    float(cap_base) * b.capacity_scale
                    if cap_base is not None and float(cap_base) > 0.0
                    else max(self.big_m_fallback, moq_val * 20.0)
                )
                zv = ctx.solver.IntVar(0, 1, f"MOQ_{sup_id}_{fid}_{rm}_{t_idx}")
                added_vars += 1

                ct_lo = ctx.solver.Constraint(0.0, ctx.solver.infinity(), f"MOQLO_{sup_id}_{fid}_{rm}_{t_idx}")
                ct_lo.SetCoefficient(bv, 1.0)
                ct_lo.SetCoefficient(zv, -moq_val)

                ct_hi = ctx.solver.Constraint(-ctx.solver.infinity(), 0.0, f"MOQHI_{sup_id}_{fid}_{rm}_{t_idx}")
                ct_hi.SetCoefficient(bv, 1.0)
                ct_hi.SetCoefficient(zv, -big_m)
                added_cts += 2
                if hasattr(ctx.solver, "register_constraint_meta"):
                    ctx.solver.register_constraint_meta(
                        ConstraintMeta(
                            name=f"MOQLO_{sup_id}_{fid}_{rm}_{t_idx}",
                            category="SUPPLIER_MOQ",
                            period_id=b.period_id,
                            entity_id=f"{sup_id}->{fid}",
                            sku_id=rm,
                            description_zh=(
                                f"{b.period_id} 期供应商 {sup_id} 向工厂 {fid} 供应 {rm} 启用最小起订量 MOQ ≥ {moq_val:,.0f} 件（否则采购为 0）"
                            ),
                            suggested_action_zh="核查 MOQ 是否高于当期原料需求或供应商供料上限，必要时合并采购周期或下调 MOQ。",
                        )
                    )
                    ctx.solver.register_constraint_meta(
                        ConstraintMeta(
                            name=f"MOQHI_{sup_id}_{fid}_{rm}_{t_idx}",
                            category="SUPPLIER_MOQ",
                            period_id=b.period_id,
                            entity_id=f"{sup_id}->{fid}",
                            sku_id=rm,
                            description_zh=(
                                f"{b.period_id} 期供应商 {sup_id} 向工厂 {fid} 供应 {rm} 触发 MOQ 开关上限（上限 {big_m:,.0f} 件）"
                            ),
                            suggested_action_zh="核查供应边最大月供应能力或调整起订量挂钩开关。",
                        )
                    )

        return {"binary_vars": added_vars, "constraints": added_cts}


class SingleSourceCustomerHook:
    """可选插件：对发往指定或全部 DC/目的地的成品 SKU 强制每期至多启用 1 个上游工厂（单源锁定）。"""

    name: str = "single_source_customer_hook"
    requires_mip: bool = True

    def __init__(
        self,
        sku_ids: set[str] | None = None,
        big_m: float = 1_000_000.0,
    ) -> None:
        self.sku_ids = set(sku_ids) if sku_ids is not None else None
        self.big_m = float(big_m)

    def apply(self, ctx: SopSolverContext) -> dict[str, Any]:
        if not ctx.is_mip:
            raise RuntimeError("SingleSourceCustomerHook 需要 MIP 求解器支持单源二元选择")

        ship_trunk_var: dict[tuple[str, str, str, int], Any] = ctx.vars["ship_trunk_var"]
        by_dest_sku_t: dict[tuple[str, str, int], list[tuple[str, Any]]] = {}
        for (fid, did, sku, t_idx), sv in ship_trunk_var.items():
            if self.sku_ids is not None and sku not in self.sku_ids:
                continue
            by_dest_sku_t.setdefault((did, sku, t_idx), []).append((fid, sv))

        added_vars = 0
        added_cts = 0
        for (did, sku, t_idx), src_list in by_dest_sku_t.items():
            if len(src_list) <= 1:
                continue
            ct_one = ctx.solver.Constraint(0.0, 1.0, f"SSRC_SUM_{did}_{sku}_{t_idx}")
            added_cts += 1
            if hasattr(ctx.solver, "register_constraint_meta"):
                ctx.solver.register_constraint_meta(
                    ConstraintMeta(
                        name=f"SSRC_SUM_{did}_{sku}_{t_idx}",
                        category="SINGLE_SOURCE_LOCK",
                        period_id=ctx.buckets[t_idx].period_id if t_idx < len(ctx.buckets) else f"T{t_idx}",
                        entity_id=did,
                        sku_id=sku,
                        description_zh=f"目的地 {did} 的成品 {sku} 在时段 T{t_idx} 至多启用 1 家上游工厂（单源锁定）",
                        suggested_action_zh="若单厂产能或运力无法兜底全部需求，请放开单源锁定钩子改用双源分摊。",
                    )
                )
            for fid, sv in src_list:
                zv = ctx.solver.IntVar(0, 1, f"SSRC_{fid}_{did}_{sku}_{t_idx}")
                added_vars += 1
                ct_one.SetCoefficient(zv, 1.0)

                ct_link = ctx.solver.Constraint(-ctx.solver.infinity(), 0.0, f"SSRC_M_{fid}_{did}_{sku}_{t_idx}")
                ct_link.SetCoefficient(sv, 1.0)
                ct_link.SetCoefficient(zv, -self.big_m)
                added_cts += 1
                if hasattr(ctx.solver, "register_constraint_meta"):
                    ctx.solver.register_constraint_meta(
                        ConstraintMeta(
                            name=f"SSRC_M_{fid}_{did}_{sku}_{t_idx}",
                            category="SINGLE_SOURCE_LOCK",
                            period_id=ctx.buckets[t_idx].period_id if t_idx < len(ctx.buckets) else f"T{t_idx}",
                            entity_id=f"{fid}->{did}",
                            sku_id=sku,
                            description_zh=f"通道 {fid}->{did}（{sku}）受单源大M联动开关约束",
                            suggested_action_zh="核查该单源开关是否与多厂最小分流份额或单厂产能上限冲突。",
                        )
                    )

        return {"binary_vars": added_vars, "constraints": added_cts}
