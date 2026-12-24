"""把解析后的库存策略计划绑定到已编译 DES 网络（生成按组合的扁平数组）。

本模块是「纯解析」（``engine.inventory_policy``）与「仿真内核」（``engine.des.kernel``）之间的
唯一适配层：内核只消费按组合的扁平数组，不关心配置表结构与继承规则。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from engine.des.compiler import CompiledDesNetwork
from engine.inventory_policy import (
    PolicyPlan,
    PolicyResolver,
    RunLevelDefaults,
    build_policy_plan,
)


@dataclass(frozen=True)
class BoundPolicy:
    """长度 ``n_sites * n_skus`` 的按组合扁平数组（下标 ``site * n_skus + sku``）。

    未出现在计划中的组合（客户 / 供应商等非跟踪站点）保持旧行为：
    ``active`` 取既有 16 表是否有策略行，策略类型与盘点周期取运行请求的全局设置。
    """

    active: tuple[bool, ...]
    policy_type: tuple[str, ...]
    review_period_h: tuple[float, ...]
    explicit_review: tuple[bool, ...]
    order_qty: tuple[float | None, ...]
    safety_stock: tuple[float, ...]
    reorder_point: tuple[float | None, ...]
    order_up_to_S: tuple[float | None, ...]
    dos_target_days: tuple[float, ...]
    dos_rop_days: tuple[float, ...]
    min_stock_floor: tuple[float, ...]
    plan: PolicyPlan | None


def build_plan_for_network(
    net: CompiledDesNetwork,
    policy_config: dict[str, Any] | None,
    run_defaults: RunLevelDefaults,
) -> PolicyPlan:
    """对网络内全部跟踪站点（DC / 工厂）的（站点, 产品）组合解析策略计划。"""
    cfg = policy_config or {}
    tracked = (*net.dc_indices, *net.factory_indices)
    pairs = [
        (net.site_ids[si], net.sku_ids[ki], bool(net.has_policy[si * net.n_skus + ki]))
        for si in tracked
        for ki in range(net.n_skus)
    ]
    resolver = PolicyResolver(
        extensions=cfg.get("extensions"),
        assignments=cfg.get("assignments"),
        templates=cfg.get("templates"),
        floors=cfg.get("floors"),
        run_defaults=run_defaults,
    )
    return build_policy_plan(resolver, pairs)


def bind_policy_plan(
    net: CompiledDesNetwork,
    plan: PolicyPlan | None,
    config: Any,
) -> BoundPolicy:
    """把计划展开成内核可用的按组合数组；``plan is None`` 时等价于旧行为。"""
    total = net.n_sites * net.n_skus
    rd = RunLevelDefaults.from_des_config(config)
    legacy_period_h = float(max(0, int(getattr(config, "review_period_days", 0) or 0)) * 24)

    active: list[bool] = list(net.has_policy)
    policy_type: list[str] = [rd.policy_type] * total
    review_period_h: list[float] = [legacy_period_h] * total
    explicit_review: list[bool] = [False] * total
    order_qty: list[float | None] = [None] * total
    safety_stock: list[float] = [0.0] * total
    reorder_point: list[float | None] = [None] * total
    order_up_to_S: list[float | None] = [None] * total
    dos_target_days: list[float] = [rd.dos_target_days] * total
    dos_rop_days: list[float] = [rd.dos_rop_days] * total
    min_stock_floor: list[float] = [0.0] * total

    if plan is not None:
        for si in range(net.n_sites):
            for ki in range(net.n_skus):
                idx = si * net.n_skus + ki
                pol = plan.pairs.get((net.site_ids[si], net.sku_ids[ki]))
                if pol is None:
                    continue
                active[idx] = pol.active
                policy_type[idx] = pol.policy_type
                review_period_h[idx] = float(pol.review_period_days * 24)
                explicit_review[idx] = pol.explicit_review
                order_qty[idx] = pol.order_qty
                safety_stock[idx] = pol.safety_stock
                reorder_point[idx] = pol.reorder_point
                order_up_to_S[idx] = pol.order_up_to_S
                dos_target_days[idx] = pol.dos_target_days
                dos_rop_days[idx] = pol.dos_rop_days
                min_stock_floor[idx] = pol.min_stock_floor

    return BoundPolicy(
        active=tuple(active),
        policy_type=tuple(policy_type),
        review_period_h=tuple(review_period_h),
        explicit_review=tuple(explicit_review),
        order_qty=tuple(order_qty),
        safety_stock=tuple(safety_stock),
        reorder_point=tuple(reorder_point),
        order_up_to_S=tuple(order_up_to_S),
        dos_target_days=tuple(dos_target_days),
        dos_rop_days=tuple(dos_rop_days),
        min_stock_floor=tuple(min_stock_floor),
        plan=plan,
    )
