"""DES 4 大可插拔策略插槽实现（补货 / 寻源 / 车间排程 / 发运合运）。"""

from __future__ import annotations

import math
from typing import Protocol

from engine.des.compiler import CompiledDesNetwork, LaneSpec, SourcingOption
from engine.des.contracts import DesConfig

#: DOS 判定「零需求」的阈值（日均需求 <= 该值视为缺少需求依据，Q4 不补货）
DOS_MIN_DEMAND_EPS = 1e-9


class ReplenishmentPolicy(Protocol):
    """补货策略插槽协议：给定库存位置与政策参数，返回本轮补货数量。

    ``order_qty`` / ``min_batch`` 为 P3.2 Slice C3-2 新增的可选参数：
    - ``order_qty``：独立订货批量（仅 (R,Q) 适用，Q3「独立批量优先」）；``None`` 表示沿用推导值；
    - ``min_batch``：最小生产批量，实际下单量向上取整到其整数倍（仅独立批量路径生效）。

    ``min_stock_floor`` 为 P3.2 Slice C3-2b 新增：显式最低库存保底，**仅 DOS 在缺少需求依据
    （零需求）时生效**，补到保底值即止；0 表示未配置（此时按 Q4 不补货并标注依据缺失）。
    """

    def compute_order_qty(
        self,
        inv_pos: float,
        s_level: float,
        S_level: float,
        avg_daily_demand: float,
        lead_time_days: float,
        batch_size: float,
        *,
        order_qty: float | None = None,
        min_batch: float = 1.0,
        min_stock_floor: float = 0.0,
    ) -> float: ...


class SsReplenishmentPolicy:
    """经典 `(s, S)` 订货至上限策略。"""

    def compute_order_qty(
        self,
        inv_pos: float,
        s_level: float,
        S_level: float,
        avg_daily_demand: float,
        lead_time_days: float,
        batch_size: float,
        *,
        order_qty: float | None = None,
        min_batch: float = 1.0,
        min_stock_floor: float = 0.0,
    ) -> float:
        # 独立批量仅 (R,Q) 适用（Q3），(s,S) 忽略该参数；保底仅 DOS 零需求生效
        del order_qty, min_batch, min_stock_floor
        if S_level <= 0.0 and s_level <= 0.0:
            return max(0.0, -inv_pos)
        if inv_pos <= s_level + 1e-9:
            target = max(s_level, S_level)
            return max(0.0, target - inv_pos)
        return 0.0


class RqReplenishmentPolicy:
    """定量订货 `(R, Q)` 策略：跌破 R 触发固定批量 Q 的整数倍补货。"""

    def compute_order_qty(
        self,
        inv_pos: float,
        s_level: float,
        S_level: float,
        avg_daily_demand: float,
        lead_time_days: float,
        batch_size: float,
        *,
        order_qty: float | None = None,
        min_batch: float = 1.0,
        min_stock_floor: float = 0.0,
    ) -> float:
        # 保底仅 DOS 零需求生效，(R,Q) 忽略该参数
        del min_stock_floor
        if S_level <= 0.0 and s_level <= 0.0:
            return max(0.0, -inv_pos)
        rop = s_level
        if order_qty is not None and order_qty > 0.0:
            # 独立批量优先（Q3）：用户填了就用它；实际下单量 = 独立批量 × 批数，
            # 并向上取整到最小生产批量的整数倍（推导值路径保持旧行为不变）。
            if inv_pos > rop + 1e-9:
                return 0.0
            fixed_q = float(order_qty)
            deficit = max(1e-6, rop - inv_pos)
            n_batches = max(1, math.ceil(deficit / fixed_q))
            raw = n_batches * fixed_q
            mb = float(min_batch or 1.0)
            if mb > 1.0:
                raw = math.ceil(raw / mb - 1e-9) * mb
            return raw
        fixed_q = max(S_level - s_level, batch_size, 1.0)
        if inv_pos <= rop + 1e-9:
            deficit = max(1e-6, rop - inv_pos)
            n_batches = max(1, math.ceil(deficit / fixed_q))
            return n_batches * fixed_q
        return 0.0


class DosReplenishmentPolicy:
    """动态覆盖天数（Days of Supply）策略：随历史日均需求速率动态调整 ROP 与目标库存。"""

    def __init__(self, target_days: float = 14.0, rop_days: float = 7.0) -> None:
        self.target_days = max(1.0, float(target_days))
        self.rop_days = max(0.5, float(rop_days))

    def compute_order_qty(
        self,
        inv_pos: float,
        s_level: float,
        S_level: float,
        avg_daily_demand: float,
        lead_time_days: float,
        batch_size: float,
        *,
        order_qty: float | None = None,
        min_batch: float = 1.0,
        min_stock_floor: float = 0.0,
    ) -> float:
        # 独立批量仅 (R,Q) 适用（Q3），DOS 忽略该参数
        del order_qty
        if avg_daily_demand <= DOS_MIN_DEMAND_EPS:
            # Q4：缺少需求依据时不再隐式回退到 (s,S) 静态行为。
            if min_stock_floor > 0.0:
                # ③ 显式最低库存保底：库存位置低于保底值即补到保底值（按最小生产批量取整），
                # 绝不读取基础行的 s / S，避免回到隐式保底。
                if inv_pos <= min_stock_floor + 1e-9:
                    raw = max(0.0, min_stock_floor - inv_pos)
                    mb = float(min_batch or 1.0)
                    if mb > 1.0:
                        raw = math.ceil(raw / mb - 1e-9) * mb
                    return raw
                return 0.0
            # 未配置保底：不补货，由内核标注「缺少需求依据，未触发」
            return 0.0
        dyn_rop = max(0.25 * s_level, avg_daily_demand * (self.rop_days + lead_time_days))
        dyn_target = max(dyn_rop * 1.25, avg_daily_demand * (self.target_days + lead_time_days))
        if dyn_target <= 0.0:
            return max(0.0, -inv_pos)
        if inv_pos <= dyn_rop + 1e-9:
            return max(0.0, dyn_target - inv_pos)
        return 0.0


class SourcingPolicy(Protocol):
    """寻源策略插槽协议：从候选边列表中按状态选择上游并切分分配数量。"""

    def select_sources(
        self,
        options: tuple[SourcingOption, ...],
        qty: float,
        site_open: list[bool],
        lane_open: list[bool],
        allow_split: bool,
    ) -> list[tuple[SourcingOption, float]]: ...


def _active_options(
    options: tuple[SourcingOption, ...],
    site_open: list[bool],
    lane_open: list[bool],
) -> list[SourcingOption]:
    active = [
        o
        for o in options
        if site_open[o.origin_idx] and (o.lane_idx < 0 or lane_open[o.lane_idx])
    ]
    return active if active else [options[0]]


class PrioritySourcingPolicy:
    """按图边优先级 `priority_rank` 选最优在线上游，支持停机自动切备份。"""

    def select_sources(
        self,
        options: tuple[SourcingOption, ...],
        qty: float,
        site_open: list[bool],
        lane_open: list[bool],
        allow_split: bool,
    ) -> list[tuple[SourcingOption, float]]:
        if not options or qty <= 0.0:
            return []
        active = _active_options(options, site_open, lane_open)
        best = min(active, key=lambda o: (o.priority_rank, o.origin_idx))
        return [(best, qty)]


class CheapestSourcingPolicy:
    """按采购单价 + 预估单位运费最低选在线上游。"""

    def select_sources(
        self,
        options: tuple[SourcingOption, ...],
        qty: float,
        site_open: list[bool],
        lane_open: list[bool],
        allow_split: bool,
    ) -> list[tuple[SourcingOption, float]]:
        if not options or qty <= 0.0:
            return []
        active = _active_options(options, site_open, lane_open)
        best = min(
            active,
            key=lambda o: (o.unit_cost_cny + o.approx_unit_freight_cny, o.priority_rank, o.origin_idx),
        )
        return [(best, qty)]


class ClosestSourcingPolicy:
    """按运距与提前期最短选在线上游。"""

    def select_sources(
        self,
        options: tuple[SourcingOption, ...],
        qty: float,
        site_open: list[bool],
        lane_open: list[bool],
        allow_split: bool,
    ) -> list[tuple[SourcingOption, float]]:
        if not options or qty <= 0.0:
            return []
        active = _active_options(options, site_open, lane_open)
        best = min(
            active,
            key=lambda o: (o.distance_km, o.transit_hours, o.priority_rank, o.origin_idx),
        )
        return [(best, qty)]


class SplitRatioSourcingPolicy:
    """按候选边 `split_ratio` 比例在多个在线上游间分摊；禁止拆单时择权重最高者。"""

    def select_sources(
        self,
        options: tuple[SourcingOption, ...],
        qty: float,
        site_open: list[bool],
        lane_open: list[bool],
        allow_split: bool,
    ) -> list[tuple[SourcingOption, float]]:
        if not options or qty <= 0.0:
            return []
        active = _active_options(options, site_open, lane_open)
        if not allow_split or len(active) == 1:
            best = max(active, key=lambda o: (o.split_ratio, -o.priority_rank))
            return [(best, qty)]
        weights = [max(0.01, o.split_ratio) for o in active]
        total_w = sum(weights)
        allocs: list[tuple[SourcingOption, float]] = []
        rem = qty
        for idx, opt in enumerate(active):
            if idx == len(active) - 1:
                part = max(0.0, rem)
            else:
                part = round(qty * (weights[idx] / total_w), 4)
                rem -= part
            if part > 1e-6:
                allocs.append((opt, part))
        return allocs if allocs else [(active[0], qty)]


class ProductionSchedulingPolicy(Protocol):
    """车间排程策略插槽协议：从工厂可行就绪工单索引中选取下一批投产工单。"""

    def pick_work_order_pos(
        self,
        queue: list[tuple[int, int, float, float, float, int]],  # (wo_id, sku_idx, qty, rel_h, due_h, dest_idx)
        eligible_positions: list[int],
        last_sku_idx: int,
        now_h: float,
        net: CompiledDesNetwork,
    ) -> int: ...


class FifoProductionPolicy:
    """先进先出（FIFO）派工策略。"""

    def pick_work_order_pos(
        self,
        queue: list[tuple[int, int, float, float, float, int]],
        eligible_positions: list[int],
        last_sku_idx: int,
        now_h: float,
        net: CompiledDesNetwork,
    ) -> int:
        return eligible_positions[0]


class EddProductionPolicy:
    """最早交期优先（EDD）派工策略。"""

    def pick_work_order_pos(
        self,
        queue: list[tuple[int, int, float, float, float, int]],
        eligible_positions: list[int],
        last_sku_idx: int,
        now_h: float,
        net: CompiledDesNetwork,
    ) -> int:
        return min(eligible_positions, key=lambda p: (queue[p][4], queue[p][3]))


class MinChangeoverProductionPolicy:
    """最小换型损耗（Min Changeover + 防饥饿超时守护）派工策略。"""

    def __init__(self, starvation_hours: float = 72.0) -> None:
        self.starvation_hours = starvation_hours

    def pick_work_order_pos(
        self,
        queue: list[tuple[int, int, float, float, float, int]],
        eligible_positions: list[int],
        last_sku_idx: int,
        now_h: float,
        net: CompiledDesNetwork,
    ) -> int:
        # 若队头已等待超阈值则优先释放防饥饿
        head_pos = eligible_positions[0]
        if now_h - queue[head_pos][3] >= self.starvation_hours:
            return head_pos
        if last_sku_idx < 0:
            return min(eligible_positions, key=lambda p: (queue[p][4], queue[p][3]))
        n_skus = net.n_skus
        co_h = net.changeover_hours
        return min(
            eligible_positions,
            key=lambda p: (co_h[last_sku_idx * n_skus + queue[p][1]], queue[p][4]),
        )


class ShipmentConsolidationPolicy(Protocol):
    """发运合运策略插槽协议：判断通道待发池是否达到发车条件。"""

    def should_dispatch(
        self,
        total_weight_kg: float,
        total_volume_m3: float,
        oldest_wait_hours: float,
        lane: LaneSpec,
        is_end_flush: bool,
    ) -> bool: ...


class ImmediateConsolidationPolicy:
    """即到即发策略。"""

    def should_dispatch(
        self,
        total_weight_kg: float,
        total_volume_m3: float,
        oldest_wait_hours: float,
        lane: LaneSpec,
        is_end_flush: bool,
    ) -> bool:
        return total_weight_kg > 1e-9 or total_volume_m3 > 1e-9


class FtlMinLoadConsolidationPolicy:
    """FTL 凑整车合运策略：满足最低装载率、超过最长集货等待窗或仿真清仓时发车。"""

    def __init__(self, min_load_factor: float = 0.70, max_wait_hours: float = 24.0) -> None:
        self.min_load_factor = max(0.0, min(1.0, float(min_load_factor)))
        self.max_wait_hours = max(0.0, float(max_wait_hours))

    def should_dispatch(
        self,
        total_weight_kg: float,
        total_volume_m3: float,
        oldest_wait_hours: float,
        lane: LaneSpec,
        is_end_flush: bool,
    ) -> bool:
        if total_weight_kg <= 1e-9 and total_volume_m3 <= 1e-9:
            return False
        if is_end_flush:
            return True
        load_w = total_weight_kg / max(1.0, lane.capacity_weight_kg)
        load_v = total_volume_m3 / max(0.1, lane.capacity_volume_m3)
        if max(load_w, load_v) >= self.min_load_factor - 1e-9:
            return True
        return oldest_wait_hours >= self.max_wait_hours - 1e-9


def build_policy_slots(
    config: DesConfig,
) -> tuple[
    ReplenishmentPolicy,
    SourcingPolicy,
    ProductionSchedulingPolicy,
    ShipmentConsolidationPolicy,
]:
    """根据 DesConfig 实例化 4 大策略插槽对象。"""
    if config.replenishment_policy == "rq":
        rep: ReplenishmentPolicy = RqReplenishmentPolicy()
    elif config.replenishment_policy == "dos":
        rep = DosReplenishmentPolicy(
            target_days=config.dos_target_days, rop_days=config.dos_rop_days
        )
    else:
        rep = SsReplenishmentPolicy()

    if config.sourcing_policy == "cheapest":
        src: SourcingPolicy = CheapestSourcingPolicy()
    elif config.sourcing_policy == "closest":
        src = ClosestSourcingPolicy()
    elif config.sourcing_policy == "split_ratio":
        src = SplitRatioSourcingPolicy()
    else:
        src = PrioritySourcingPolicy()

    if config.production_policy == "fifo":
        prod: ProductionSchedulingPolicy = FifoProductionPolicy()
    elif config.production_policy == "edd":
        prod = EddProductionPolicy()
    else:
        prod = MinChangeoverProductionPolicy()

    if config.consolidation_policy in ("ftl_min_load", "ftl_lanes_only"):
        cons: ShipmentConsolidationPolicy = FtlMinLoadConsolidationPolicy(
            min_load_factor=config.min_load_factor,
            max_wait_hours=config.max_consolidation_wait_hours,
        )
    else:
        cons = ImmediateConsolidationPolicy()

    return rep, src, prod, cons


POLICY_META: dict[str, list[dict[str, str]]] = {
    "replenishment_policies": [
        {"id": "ss", "label": "(s, S) 订货至上限", "desc": "可用库存位置跌破安全库存 s 时补足至目标上限 S"},
        {"id": "rq", "label": "(R, Q) 固定批量", "desc": "跌破再订货点 R 后按 Q = S - s 的整数倍下单"},
        {"id": "dos", "label": "动态覆盖天数 (DOS)", "desc": "按历史日均需求速率与交期动态重算补货点与目标库存"},
    ],
    "sourcing_policies": [
        {"id": "priority", "label": "主备优先级", "desc": "按边优先级 priority_rank 优先择源，断供时自动切换备用"},
        {"id": "cheapest", "label": "最低到岸成本", "desc": "按采购成本与单位干线运费之和最低选择在线上游"},
        {"id": "closest", "label": "最近地理运距", "desc": "按公路里程与干线时效最短选择在线上游"},
        {"id": "split_ratio", "label": "按配额比例分摊", "desc": "多活跃上游按 split_ratio 分摊补货量（禁止拆单时单源直配）"},
    ],
    "production_policies": [
        {"id": "min_changeover", "label": "最小换型 + 防饥饿", "desc": "优先匹配与当前产线尾品同族/换型耗时最短的工单，兼顾超时防饥饿"},
        {"id": "edd", "label": "最早交期优先 (EDD)", "desc": "按交期从早到晚排产以压低订单延期"},
        {"id": "fifo", "label": "先进先出 (FIFO)", "desc": "严格按工单释放先后顺序排产"},
    ],
    "consolidation_policies": [
        {"id": "ftl_lanes_only", "label": "干线 FTL 合运 + 末端直发（推荐）", "desc": "干线 FTL 通道按装载率与等待窗合车，LTL 与末端通道即到即发（对齐 ALX 默认口径）"},
        {"id": "immediate", "label": "全通道即到即发", "desc": "所有通道调拨请求齐货后立即装车发运"},
        {"id": "ftl_min_load", "label": "全通道凑整车合运", "desc": "全网通道均按累计装载率与最长等待窗合单整车发运"},
    ],
    "backorder_modes": [
        {"id": "backorder_with_timeout", "label": "限期欠单转丢单", "desc": "超过宽限期仍无法履约的欠单转为未满足丢单并计罚金"},
        {"id": "lost_sales", "label": "即时丢单 (Lost Sales)", "desc": "现货不足立即按缺口计为未满足丢单"},
        {"id": "unlimited_backorder", "label": "无限期挂欠等待", "desc": "所有缺货订单持续等待至后期补货到达"},
    ],
}
