"""高性能紧凑数组离散事件仿真（DES）核心循环（零 DataFrame、严格物质守恒）。"""

from __future__ import annotations

import heapq
import math
import random
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from engine.des.compiler import (
    CompiledDesNetwork,
    CompiledEvent,
    LaneSpec,
    compute_lane_freight,
)
from engine.des.contracts import ConservationAudit, DesConfig, SingleRepResult
from engine.des.policies import (
    DOS_MIN_DEMAND_EPS,
    DosReplenishmentPolicy,
    ReplenishmentPolicy,
    RqReplenishmentPolicy,
    SsReplenishmentPolicy,
    build_policy_slots,
)
from engine.des.policy_binding import bind_policy_plan
from engine.inventory_policy import PolicyPlan

# 整数事件常量（避免事件堆字符串比较与分配开销）
EV_EVENT_START = 1
EV_EVENT_END = 2
EV_SHIPMENT_ARRIVE = 3
EV_PROD_COMPLETE = 4
EV_ORDER_ARRIVE = 5
EV_CONSOL_FLUSH = 6
EV_REVIEW = 7
EV_BACKORDER_EXPIRE = 8
EV_DAILY_SNAP = 9

EPS = 1e-7


def _iso_after(base_iso: str, hours: float) -> str:
    dt = datetime.fromisoformat(base_iso) + timedelta(hours=float(hours))
    return dt.isoformat(timespec="minutes")


def run_single_replication(
    net: CompiledDesNetwork,
    config: DesConfig,
    seed: int,
    replication_idx: int = 1,
    policy_plan: PolicyPlan | None = None,
) -> SingleRepResult:
    """运行单次离散事件仿真复制（完全基于扁平索引数组与 heapq）。

    ``policy_plan`` 为 P3.2 Slice C3-2 引入的按组合库存策略计划；``None`` 时完全等价于旧行为
    （整场运行单一策略 + 全局盘点周期），保证旧案例结果不变。
    """
    rng = random.Random(int(seed))
    rep_policy, src_policy, prod_policy, cons_policy = build_policy_slots(config)

    n_sites = net.n_sites
    n_skus = net.n_skus
    total_pairs = n_sites * n_skus
    horizon_h = net.horizon_hours
    horizon_days = net.horizon_days

    # 1. 构建本轮复制（含安全库存/上限倍率覆写）库存台账与参数数组
    s_arr = list(net.safety_stock_s)
    S_arr = list(net.target_max_S)
    ss_mults = config.safety_stock_multipliers
    tmax_mults = config.target_max_multipliers
    if ss_mults or tmax_mults:
        global_ss = float(ss_mults.get("*", 1.0))
        global_tm = float(tmax_mults.get("*", 1.0))
        for si, sid in enumerate(net.site_ids):
            ms = float(ss_mults.get(sid, global_ss))
            mt = float(tmax_mults.get(sid, ss_mults.get(sid, global_tm)))
            if ms != 1.0 or mt != 1.0:
                base = si * n_skus
                for ki in range(n_skus):
                    idx = base + ki
                    if net.has_policy[idx]:
                        s_arr[idx] = round(s_arr[idx] * ms, 4)
                        S_arr[idx] = max(s_arr[idx], round(S_arr[idx] * mt, 4))

    # 1b. 库存策略计划绑定（P3.2 Slice C3-2）：按组合生效的策略类型 / 盘点周期 / 独立批量 / 安全库存
    bound = bind_policy_plan(net, policy_plan, config)
    pair_active = list(bound.active)
    pair_policy_type = list(bound.policy_type)
    pair_review_period_h = list(bound.review_period_h)
    pair_explicit_review = list(bound.explicit_review)
    pair_order_qty = list(bound.order_qty)
    pair_safety_stock = list(bound.safety_stock)
    pair_min_floor = list(bound.min_stock_floor)
    policy_clamped_pairs: list[str] = []
    if policy_plan is not None:
        for idx in range(total_pairs):
            rop_v = bound.reorder_point[idx]
            if rop_v is not None:
                s_arr[idx] = rop_v
            up_v = bound.order_up_to_S[idx]
            if up_v is not None:
                S_arr[idx] = up_v
            if S_arr[idx] < s_arr[idx]:
                # 与编译期口径一致：目标上限不得低于再订货点，按 max 修正并留痕（不静默）
                S_arr[idx] = s_arr[idx]
                policy_clamped_pairs.append(
                    f"{net.site_ids[idx // n_skus]}/{net.sku_ids[idx % n_skus]}"
                )

    # DOS 零需求不补货（Q4）的运行期标注
    dos_zero_state: dict[str, Any] = {"skipped": 0, "pairs": set()}
    # ③ 显式最低库存保底生效（缺少需求依据但按保底补货）的运行期标注，与「未触发」区分
    dos_floor_state: dict[str, Any] = {"orders": 0, "pairs": set()}

    ss_policy_obj = SsReplenishmentPolicy()
    rq_policy_obj = RqReplenishmentPolicy()
    dos_policy_cache: dict[tuple[float, float], DosReplenishmentPolicy] = {}

    def _policy_for(pidx: int) -> ReplenishmentPolicy:
        """按组合取补货策略实例（无计划时等价于旧行为：整场运行单一策略）。"""
        if policy_plan is None:
            return rep_policy
        ptype = pair_policy_type[pidx]
        if ptype == "rq":
            return rq_policy_obj
        if ptype == "dos":
            key = (bound.dos_target_days[pidx], bound.dos_rop_days[pidx])
            obj = dos_policy_cache.get(key)
            if obj is None:
                obj = DosReplenishmentPolicy(target_days=key[0], rop_days=key[1])
                dos_policy_cache[key] = obj
            return obj
        return ss_policy_obj

    def _event_review_allowed(pidx: int) -> bool:
        """事件触发的即时评审是否允许。

        显式声明为「周期检查」的组合在未到检查时点不产生补货（INV-04）；
        取值来自运行请求全局设置的组合保持旧行为（不改变已确认版本的历史结果）。
        """
        return not (pair_explicit_review[pidx] and pair_review_period_h[pidx] > 0.0)

    opening = list(net.init_on_hand)
    on_hand = list(net.init_on_hand)
    reserved = [0.0] * total_pairs
    on_order = [0.0] * total_pairs
    in_transit_in = [0.0] * total_pairs
    cum_received = [0.0] * total_pairs
    cum_issued = [0.0] * total_pairs
    factory_pending_rm_req = [0.0] * total_pairs
    min_on_hand_seen = min(on_hand) if on_hand else 0.0
    site_total_oh = [
        sum(max(0.0, opening[si * n_skus + ki]) for ki in range(n_skus))
        for si in range(n_sites)
    ]
    site_peak_oh = list(site_total_oh)

    # 库存位置辅助函数：available = on_hand - reserved; inv_pos = available + on_order + in_transit_in
    def _receive(idx: int, qty: float) -> None:
        if qty <= 0.0:
            return
        on_hand[idx] += qty
        cum_received[idx] += qty
        si = idx // n_skus
        site_total_oh[si] += qty
        if site_total_oh[si] > site_peak_oh[si]:
            site_peak_oh[si] = site_total_oh[si]

    def _reserve(idx: int, qty: float) -> bool:
        if qty <= 0.0:
            return True
        if on_hand[idx] - reserved[idx] + EPS < qty:
            return False
        reserved[idx] += qty
        return True

    def _issue_reserved(idx: int, qty: float) -> None:
        nonlocal min_on_hand_seen
        if qty <= 0.0:
            return
        reserved[idx] = max(0.0, reserved[idx] - qty)
        on_hand[idx] -= qty
        cum_issued[idx] += qty
        si = idx // n_skus
        site_total_oh[si] = max(0.0, site_total_oh[si] - qty)
        if on_hand[idx] < min_on_hand_seen:
            min_on_hand_seen = on_hand[idx]

    def _issue_direct(idx: int, qty: float) -> bool:
        nonlocal min_on_hand_seen
        if qty <= 0.0:
            return True
        if on_hand[idx] - reserved[idx] + EPS < qty:
            return False
        on_hand[idx] -= qty
        cum_issued[idx] += qty
        si = idx // n_skus
        site_total_oh[si] = max(0.0, site_total_oh[si] - qty)
        if on_hand[idx] < min_on_hand_seen:
            min_on_hand_seen = on_hand[idx]
        return True

    tracked_sites = (*net.dc_indices, *net.factory_indices)
    policy_pairs = [idx for idx in range(total_pairs) if net.has_policy[idx]]
    n_active_pairs = max(1, len(policy_pairs))
    # 盘点分组：按组合生效的盘点周期分组（0 = 连续检查），组内保持「站点 → 产品」的旧遍历顺序
    review_order = [
        si * n_skus + ki
        for si in tracked_sites
        for ki in range(n_skus)
        if pair_active[si * n_skus + ki]
    ]
    _pairs_by_period: dict[float, list[int]] = {}
    for pidx in review_order:
        _pairs_by_period.setdefault(pair_review_period_h[pidx], []).append(pidx)
    review_groups: list[tuple[float, list[int]]] = [
        (period_h, _pairs_by_period[period_h]) for period_h in sorted(_pairs_by_period)
    ]
    fac_fixed_facility_sum = sum(net.fac_fixed_facility_daily)
    fac_fixed_other_sum = sum(net.fac_fixed_other_daily)

    # 2. 状态标记
    site_open = [True] * n_sites
    lane_open = [True] * len(net.lanes)
    active_demand_coeff: dict[int, float] = {}  # cust_idx (-1=ALL) -> multiplier

    # 3. 财务与运营累计器
    revenue_total = 0.0
    procurement_cost = 0.0
    production_cost = 0.0
    changeover_cost = 0.0
    transportation_cost = 0.0
    carrying_cost = 0.0
    carrying_cost_safety_stock = 0.0
    stockout_penalty_cost = 0.0
    facility_cost = fac_fixed_facility_sum * float(horizon_days)
    other_cost_total = fac_fixed_other_sum * float(horizon_days)

    co2_total = 0.0
    shipments_count = 0
    total_distance_km = 0.0
    load_factor_sum = 0.0
    total_produced_qty = 0.0
    total_processing_hours = 0.0
    changeover_total_hours = 0.0
    prod_orders_total = 0
    prod_orders_completed = 0
    backlog_wo_count = 0
    max_wo_queue_wait_h = 0.0

    # 按天指标追踪
    daily_rev = [0.0] * horizon_days
    daily_cost = [0.0] * horizon_days
    daily_inv_sum = [0.0] * horizon_days
    daily_on_time = [0.0] * horizon_days
    daily_late = [0.0] * horizon_days
    daily_dropped = [0.0] * horizon_days
    daily_lt_sum = [0.0] * horizon_days
    daily_lt_cnt = [0] * horizon_days
    daily_ord_cum_demand = [0.0] * horizon_days
    daily_upstream_orders = [0.0] * horizon_days

    on_time_qty_total = 0.0
    late_qty_total = 0.0
    dropped_qty_total = 0.0
    on_time_orders_cnt = 0
    satisfied_orders_cnt = 0
    total_orders_cnt = len(net.order_qty)
    lt_sum_days = 0.0
    lt_cnt = 0
    max_lt_days = 0.0

    # 产线运行状态
    n_lines = len(net.lines)
    line_busy_until = [0.0] * n_lines
    line_last_sku = [-1] * n_lines
    line_orders_cnt = [0] * n_lines
    line_completed_qty = [0.0] * n_lines
    line_proc_hours = [0.0] * n_lines
    line_co_hours = [0.0] * n_lines
    line_co_cost = [0.0] * n_lines
    line_backlog_hours = [0.0] * n_lines
    co_pair_stats: dict[tuple[int, int, int], list[float]] = {}  # (line_idx, from_k, to_k) -> [hrs, cost]

    # 工厂生产工单排队池: factory_idx -> list[(wo_id, sku_idx, qty, rel_h, due_h, target_dc_idx)]
    factory_wo_queue: list[list[tuple[int, int, float, float, float, int]]] = [[] for _ in range(n_sites)]
    wo_counter = 0

    # 通道合运缓冲池: lane_idx -> list[(sku_idx, qty, enqueued_h, target_site_idx)]
    lane_consol_pool: dict[int, list[tuple[int, float, float, int]]] = {}
    consol_timer_scheduled: set[int] = set()

    # 上游到货后等待调拨的内部挂起队列: origin_idx -> list[(dest_idx, sku_idx, qty, due_h, req_h)]
    internal_backorders: dict[int, list[tuple[int, int, float, float, float]]] = {}

    # 客户待履约/欠单队列: dc_idx -> list[order_record_idx]
    cust_backorders: dict[int, list[int]] = {}
    cust_backorder_qty = [0.0] * total_pairs
    internal_backorder_qty = [0.0] * total_pairs
    # 订单台账（轻量 list 存储以加速按索引更新）
    ord_status: list[int] = [0] * total_orders_cnt  # 0=pending, 1=fulfilled, 2=dropped
    ord_fulfilled_qty: list[float] = [0.0] * total_orders_cnt
    ord_dropped_qty: list[float] = [0.0] * total_orders_cnt
    ord_assigned_dc: list[int] = [-1] * total_orders_cnt
    ord_delivered_h: list[float] = [-1.0] * total_orders_cnt
    ord_eff_qty: list[float] = [0.0] * total_orders_cnt
    ord_stockout_flag: list[bool] = [False] * total_orders_cnt
    ord_flow_id: list[str] = [""] * total_orders_cnt
    flow_records: list[dict[str, Any]] = []
    flow_counter = 0

    # 风险事件统计
    events_triggered_cnt = 0
    recovery_durations_days: list[float] = []
    event_start_time: dict[str, float] = {}
    triggered_windows: list[tuple[float, float, str]] = []

    # 事件堆
    ev_heap: list[tuple[float, int, int, int, int, float]] = []
    seq_no = 0

    def _push_ev(t_h: float, etype: int, a: int = 0, b: int = 0, c: float = 0.0) -> None:
        nonlocal seq_no
        seq_no += 1
        heapq.heappush(ev_heap, (t_h, seq_no, etype, a, b, c))

    # 预调度风险事件（含静态情景事件 + 随机概率抽样事件；使用独立 risk_rng 避免扰乱需求/交期 CRN 序列）
    active_events_meta: list[CompiledEvent] = list(net.events) if config.enable_disruptions else []
    risk_rng = random.Random(int(seed) * 10007 + 7919)
    if config.enable_disruptions and config.stochastic_disruptions:
        sup_indices = [i for i, st in enumerate(net.site_types) if st == "SUPPLIER"]
        all_site_indices = [*net.factory_indices, *net.dc_indices, *sup_indices]
        site_id_to_idx = {sid: idx for idx, sid in enumerate(net.site_ids)}
        lane_id_to_idx = {ln.lane_id: ln.lane_idx for ln in net.lanes}

        for s_idx, spec in enumerate(config.stochastic_disruptions):
            if risk_rng.random() > float(spec.trigger_probability):
                continue

            t_site_idx = -1
            t_lane_idx = -1
            t_kind = "GLOBAL"
            tid = str(spec.target_id).strip()

            if spec.event_type == "DemandCoefficient":
                if tid in {"*", "ALL", "ALL_DEMAND", ""}:
                    t_site_idx = -1
                    t_kind = "CUSTOMER"
                elif tid in site_id_to_idx:
                    t_site_idx = site_id_to_idx[tid]
                    t_kind = "CUSTOMER"
                elif net.customer_indices:
                    t_site_idx = int(risk_rng.choice(net.customer_indices))
                    t_kind = "CUSTOMER"
                else:
                    t_site_idx = -1
                    t_kind = "CUSTOMER"
            elif spec.event_type == "PathStateChange":
                if not net.lanes:
                    continue
                if tid in {"*", "ALL", "ALL_LANES", ""}:
                    t_lane_idx = int(risk_rng.randrange(len(net.lanes)))
                elif tid in lane_id_to_idx:
                    t_lane_idx = lane_id_to_idx[tid]
                else:
                    t_lane_idx = int(risk_rng.randrange(len(net.lanes)))
                t_kind = "LANE"
            else:
                # FacilityStateChange
                cand_sites: list[int]
                if tid == "ALL_FACTORIES":
                    cand_sites = list(net.factory_indices)
                elif tid == "ALL_DCS":
                    cand_sites = list(net.dc_indices)
                elif tid == "ALL_SUPPLIERS":
                    cand_sites = list(sup_indices)
                elif tid in {"*", "ALL", ""}:
                    cand_sites = list(all_site_indices)
                elif tid in site_id_to_idx:
                    cand_sites = [site_id_to_idx[tid]]
                else:
                    cand_sites = list(net.factory_indices) or list(all_site_indices)
                if not cand_sites:
                    continue
                t_site_idx = int(risk_rng.choice(cand_sites))
                t_kind = "SITE"

            max_onset = max(1.0, float(horizon_days) - 2.0)
            o_lo = max(0.0, min(float(spec.onset_min_day), max_onset))
            o_hi = max(o_lo, min(float(spec.onset_max_day), max_onset))
            onset_d = risk_rng.uniform(o_lo, o_hi) if o_hi > o_lo else o_lo

            d_vals = sorted(
                [
                    max(0.5, float(spec.duration_min_days)),
                    max(0.5, float(spec.duration_mode_days)),
                    max(0.5, float(spec.duration_max_days)),
                ]
            )
            dur_d = (
                risk_rng.triangular(d_vals[0], d_vals[2], d_vals[1])
                if d_vals[2] > d_vals[0]
                else d_vals[1]
            )
            start_h = onset_d * 24.0
            end_h = min(horizon_h + 1.0, start_h + dur_d * 24.0)

            active_events_meta.append(
                CompiledEvent(
                    event_id=f"{spec.spec_id}_{s_idx}",
                    name=spec.name,
                    event_type=spec.event_type,
                    target_kind=t_kind,
                    target_site_idx=t_site_idx,
                    target_lane_idx=t_lane_idx,
                    start_h=start_h,
                    end_h=end_h,
                    coefficient=float(spec.demand_multiplier)
                    if spec.event_type == "DemandCoefficient"
                    else 0.0,
                    probability=1.0,
                    new_state="Temporarily closed"
                    if spec.event_type != "DemandCoefficient"
                    else "DemandShock",
                )
            )

    for ev_idx, ev in enumerate(active_events_meta):
        if ev.start_h > horizon_h:
            continue
        if ev.probability < 1.0 and risk_rng.random() > ev.probability:
            continue
        if ev.occurrence_type == "Random":
            win_lo = max(0.0, ev.start_h)
            win_hi = max(win_lo, min(horizon_h, ev.end_h))
            actual_start = risk_rng.uniform(win_lo, win_hi) if win_hi > win_lo else win_lo
            actual_end = (actual_start + ev.duration_hours) if ev.duration_hours > 0.0 else (horizon_h + 24.0)
            ev = replace(ev, start_h=actual_start, end_h=actual_end)
            active_events_meta[ev_idx] = ev
        _push_ev(ev.start_h, EV_EVENT_START, ev_idx, 0, 0.0)
        if ev.end_h < horizon_h + 12.0:
            _push_ev(min(ev.end_h, horizon_h), EV_EVENT_END, ev_idx, 0, 0.0)

    # 预调度客户订单到达
    for oi_idx in range(total_orders_cnt):
        _push_ev(net.order_created_h[oi_idx], EV_ORDER_ARRIVE, oi_idx, 0, 0.0)

    # 预调度周期盘点与日度库存快照（按盘点分组调度；连续检查组只在初期做一次启动评审）
    if review_groups:
        for g_idx, (period_h, _g_pairs) in enumerate(review_groups):
            if period_h > 0.0:
                t = 0.0
                while t <= horizon_h + 1e-9:
                    _push_ev(t, EV_REVIEW, g_idx, -1, 0.0)
                    t += period_h
            else:
                # 初期做一次库存启动评审，确保低于 ROP 的初始仓主动补货
                _push_ev(0.0, EV_REVIEW, g_idx, -1, 0.0)
    else:
        # 无生效组合时保持旧行为：仍按运行级盘点周期触发（只做待排工单检查）
        step_h = float(config.review_period_days * 24)
        if step_h > 0.0:
            t = 0.0
            while t <= horizon_h + 1e-9:
                _push_ev(t, EV_REVIEW, -1, -1, 0.0)
                t += step_h
        else:
            _push_ev(0.0, EV_REVIEW, -1, -1, 0.0)

    for d_idx in range(horizon_days):
        _push_ev(float((d_idx + 1) * 24) - 1e-4, EV_DAILY_SNAP, d_idx, 0, 0.0)

    def _sample_lt(base_h: float) -> float:
        if config.lead_time_cv <= 0.0 or base_h <= 0.0:
            return base_h
        factor = max(0.35, rng.gauss(1.0, config.lead_time_cv))
        return base_h * factor

    def _day_bucket(t_h: float) -> int:
        return min(horizon_days - 1, max(0, int(t_h // 24.0)))

    def _dispatch_shipment(
        origin_idx: int,
        dest_idx: int,
        lane: LaneSpec | None,
        items: list[tuple[int, float]],
        now_h: float,
        from_reserved: bool,
    ) -> None:
        """统一底层发运执行器：扣减发运仓库存 -> 计运费/CO2 -> 调度到货事件。"""
        nonlocal transportation_cost, co2_total, shipments_count, total_distance_km, load_factor_sum, flow_counter
        total_qty = sum(q for _, q in items)
        if total_qty <= 1e-9:
            return
        total_wt = sum(q * net.sku_unit_weight_kg[k] for k, q in items)
        total_vol = sum(q * net.sku_unit_volume_m3[k] for k, q in items)

        # 按件执行库存出库
        for k, q in items:
            idx_pair = origin_idx * n_skus + k
            if from_reserved:
                _issue_reserved(idx_pair, q)
            else:
                _issue_direct(idx_pair, q)
            if net.site_types[dest_idx] != "CUSTOMER":
                in_transit_in[dest_idx * n_skus + k] += q

        # 计算运费与碳排
        if lane is not None:
            wt_cap = max(1.0, lane.capacity_weight_kg)
            vol_cap = max(0.1, lane.capacity_volume_m3)
            n_trips = max(1, math.ceil(max(total_wt / wt_cap, total_vol / vol_cap) - 1e-9))
            avg_lf = min(1.0, max(total_wt / (n_trips * wt_cap), total_vol / (n_trips * vol_cap)))
            if lane.rate_type in {"FIXED_PER_TRIP", "DISTANCE_AND_FIXED"}:
                base_trip = lane.fixed_trip_cost_cny + (
                    lane.distance_km * lane.rate_per_km_cny if lane.rate_type == "DISTANCE_AND_FIXED" else 0.0
                )
                freight = max(lane.min_charge_cny, n_trips * base_trip)
            else:
                freight = max(lane.min_charge_cny, total_wt * lane.rate_per_kg_cny + n_trips * lane.fixed_trip_cost_cny)
            dkm = lane.distance_km * n_trips
            co2 = (total_wt / 1000.0) * lane.distance_km * lane.co2_kg_per_ton_km * 1000.0
            # 兼容单位 km×件/吨 CO2 系数口径（取物理换算较大值防数量级坍缩）
            co2 = max(co2, total_qty * lane.distance_km * lane.co2_kg_per_ton_km)
            th_h = _sample_lt(lane.transit_hours)
            t_mode = lane.transport_mode
            v_type = lane.vehicle_type
        else:
            n_trips = 1
            avg_lf = 1.0
            freight = total_wt * 0.4
            dkm = 50.0
            co2 = total_qty * 0.01
            th_h = _sample_lt(4.0)
            t_mode = "LTL"
            v_type = "TRUCK"

        transportation_cost += freight
        co2_total += co2
        shipments_count += n_trips
        total_distance_km += dkm
        load_factor_sum += avg_lf * n_trips
        d_b = _day_bucket(now_h)
        daily_cost[d_b] += freight

        arr_h = now_h + th_h
        for k, q in items:
            _push_ev(arr_h, EV_SHIPMENT_ARRIVE, dest_idx, k, q)

        if config.record_traces and net.site_types[dest_idx] != "CUSTOMER":
            flow_counter += 1
            fid = f"FLW-{flow_counter:05d}"
            for k, q in items:
                flow_records.append(
                    {
                        "flow_id": fid,
                        "trace_id": fid,
                        "origin_site_id": net.site_ids[origin_idx],
                        "dest_site_id": net.site_ids[dest_idx],
                        "sku_id": net.sku_ids[k],
                        "ship_qty": round(q, 4),
                        "dispatch_at": _iso_after(net.horizon_start_iso, now_h),
                        "arrival_at": _iso_after(net.horizon_start_iso, arr_h),
                        "transport_mode": t_mode,
                        "vehicle_type": v_type,
                        "load_factor": round(avg_lf, 4),
                        "stockout_flag": False,
                        "freight_cost_cny": round(freight * (q / max(EPS, total_qty)), 2),
                    }
                )

    def _enqueue_lane_shipment(
        origin_idx: int,
        dest_idx: int,
        lane: LaneSpec | None,
        sku_idx: int,
        qty: float,
        now_h: float,
    ) -> None:
        """执行从发运仓预约库存并进入合运缓冲（或即到即发）。"""
        if qty <= EPS:
            return
        idx_pair = origin_idx * n_skus + sku_idx
        if config.consolidation_policy == "immediate" or lane is None:
            _dispatch_shipment(origin_idx, dest_idx, lane, [(sku_idx, qty)], now_h, from_reserved=False)
            return
        if config.consolidation_policy == "ftl_lanes_only" and lane.transport_mode != "FTL":
            _dispatch_shipment(origin_idx, dest_idx, lane, [(sku_idx, qty)], now_h, from_reserved=False)
            return

        if not _reserve(idx_pair, qty):
            return
        lidx = lane.lane_idx
        pool = lane_consol_pool.setdefault(lidx, [])
        pool.append((sku_idx, qty, now_h, dest_idx))
        _try_flush_lane_pool(lidx, now_h, is_end_flush=False)

    def _try_flush_lane_pool(lidx: int, now_h: float, is_end_flush: bool) -> None:
        pool = lane_consol_pool.get(lidx)
        if not pool:
            return
        lane = net.lanes[lidx]
        total_wt = sum(q * net.sku_unit_weight_kg[k] for k, q, _, _ in pool)
        total_vol = sum(q * net.sku_unit_volume_m3[k] for k, q, _, _ in pool)
        oldest_wait = max(0.0, now_h - pool[0][2])
        if cons_policy.should_dispatch(total_wt, total_vol, oldest_wait, lane, is_end_flush):
            agg: dict[int, float] = {}
            dest_idx = pool[0][3]
            for k, q, _, d_i in pool:
                agg[k] = agg.get(k, 0.0) + q
                dest_idx = d_i
            pool.clear()
            consol_timer_scheduled.discard(lidx)
            _dispatch_shipment(
                lane.origin_idx,
                dest_idx,
                lane,
                list(agg.items()),
                now_h,
                from_reserved=True,
            )
        elif lidx not in consol_timer_scheduled and config.max_consolidation_wait_hours > 0.0:
            consol_timer_scheduled.add(lidx)
            flush_t = min(horizon_h, pool[0][2] + config.max_consolidation_wait_hours)
            _push_ev(flush_t, EV_CONSOL_FLUSH, lidx, 0, 0.0)

    def _trigger_factory_production(fac_idx: int, sku_idx: int, needed_qty: float, now_h: float, due_h: float, dest_idx: int) -> None:
        """为工厂下单生产工单（按 batch_size 向上取整），并尝试调度空闲产线。"""
        nonlocal wo_counter, prod_orders_total
        if needed_qty <= EPS:
            return
        allowed = net.mfg_allowed_skus.get(fac_idx)
        if allowed is not None and not allowed[sku_idx]:
            return
        batch = max(1.0, config.production_batch_size)
        wo_qty = math.ceil((needed_qty - EPS) / batch) * batch if batch > 1.0 else needed_qty
        wo_counter += 1
        prod_orders_total += 1
        on_order[fac_idx * n_skus + sku_idx] += wo_qty
        factory_wo_queue[fac_idx].append((wo_counter, sku_idx, wo_qty, now_h, due_h, dest_idx))
        for rm_idx, comp_q in net.bom_by_sku[sku_idx]:
            factory_pending_rm_req[fac_idx * n_skus + rm_idx] += wo_qty * comp_q
        daily_upstream_orders[_day_bucket(now_h)] += wo_qty
        _try_dispatch_factory_lines(fac_idx, now_h)

    def _has_bom_materials(fac_idx: int, sku_idx: int, qty: float) -> bool:
        bom_items = net.bom_by_sku[sku_idx]
        if not bom_items:
            return True
        for rm_idx, comp_q in bom_items:
            rm_pair = fac_idx * n_skus + rm_idx
            if on_hand[rm_pair] - reserved[rm_pair] + EPS < qty * comp_q:
                return False
        return True

    def _consume_bom_materials(fac_idx: int, sku_idx: int, qty: float) -> bool:
        if not _has_bom_materials(fac_idx, sku_idx, qty):
            return False
        for rm_idx, comp_q in net.bom_by_sku[sku_idx]:
            rm_pair = fac_idx * n_skus + rm_idx
            _issue_direct(rm_pair, qty * comp_q)
            factory_pending_rm_req[rm_pair] = max(0.0, factory_pending_rm_req[rm_pair] - qty * comp_q)
        return True

    def _try_dispatch_factory_lines(fac_idx: int, now_h: float) -> None:
        nonlocal production_cost, changeover_cost, changeover_total_hours, total_processing_hours
        nonlocal backlog_wo_count, max_wo_queue_wait_h
        if not site_open[fac_idx]:
            return
        q_list = factory_wo_queue[fac_idx]
        if not q_list:
            return
        l_indices = net.factory_lines[fac_idx]
        for lidx in l_indices:
            if not q_list:
                break
            if line_busy_until[lidx] > now_h + EPS:
                continue
            lspec = net.lines[lidx]
            eligible = [
                pos
                for pos, wo in enumerate(q_list)
                if lspec.supported_skus[wo[1]] and _has_bom_materials(fac_idx, wo[1], wo[2])
            ]
            if not eligible:
                # 检查是否因缺原料阻塞，若阻塞主动评审原料补货
                missing_rms: set[int] = set()
                for wo in q_list:
                    if lspec.supported_skus[wo[1]]:
                        for rm_idx, comp_q in net.bom_by_sku[wo[1]]:
                            rm_pair = fac_idx * n_skus + rm_idx
                            if on_hand[rm_pair] - reserved[rm_pair] + EPS < wo[2] * comp_q:
                                missing_rms.add(rm_idx)
                for rm_idx in missing_rms:
                    if _event_review_allowed(fac_idx * n_skus + rm_idx):
                        _review_site_sku(fac_idx, rm_idx, now_h, extra_demand=0.0)
                continue

            pick_pos = prod_policy.pick_work_order_pos(
                q_list, eligible, line_last_sku[lidx], now_h, net
            )
            wo_id, sku_idx, wo_qty, rel_h, _due_h, _dest_idx = q_list.pop(pick_pos)
            _consume_bom_materials(fac_idx, sku_idx, wo_qty)

            wait_h = max(0.0, now_h - rel_h)
            if wait_h > 0.25:
                backlog_wo_count += 1
                line_backlog_hours[lidx] += wait_h
                if wait_h > max_wo_queue_wait_h:
                    max_wo_queue_wait_h = wait_h

            last_k = line_last_sku[lidx]
            co_h = 0.0
            co_c = 0.0
            if last_k >= 0 and last_k != sku_idx:
                cidx = last_k * n_skus + sku_idx
                co_h = net.changeover_hours[cidx]
                co_c = net.changeover_cost[cidx]
                if co_h > 0.0 or co_c > 0.0:
                    st = co_pair_stats.setdefault((lidx, last_k, sku_idx), [0.0, 0.0])
                    st[0] += co_h
                    st[1] += co_c

            rate = net.mfg_rate_override.get((fac_idx, sku_idx), lspec.rate_units_per_hour)
            u_cost = net.mfg_cost_override.get((fac_idx, sku_idx), lspec.processing_cost_cny_per_unit)
            proc_h = wo_qty / max(1.0, rate)
            shift_scale = 24.0 / max(1.0, lspec.daily_shift_hours)
            calendar_dur_h = max(0.25, (co_h + proc_h) * shift_scale)
            finish_h = now_h + calendar_dur_h

            co_cal_h = co_h * shift_scale
            proc_cal_h = max(0.0, calendar_dur_h - co_cal_h)
            prod_start_h = now_h + co_cal_h
            if finish_h <= horizon_h + 1e-6:
                eff_proc_h = proc_h
                p_fee = wo_qty * u_cost
            else:
                frac = min(1.0, max(0.0, horizon_h - prod_start_h) / max(1e-6, proc_cal_h))
                eff_proc_h = proc_h * frac
                p_fee = wo_qty * u_cost * frac

            production_cost += p_fee
            changeover_cost += co_c
            changeover_total_hours += co_h
            total_processing_hours += eff_proc_h
            d_b = _day_bucket(now_h)
            daily_cost[d_b] += p_fee + co_c

            line_busy_until[lidx] = finish_h
            line_last_sku[lidx] = sku_idx
            line_orders_cnt[lidx] += 1
            line_proc_hours[lidx] += eff_proc_h
            line_co_hours[lidx] += co_h
            line_co_cost[lidx] += co_c

            # 加工过程中同时主动触发原材料补货评审，降低下次缺料等待
            for rm_idx, _ in net.bom_by_sku[sku_idx]:
                if _event_review_allowed(fac_idx * n_skus + rm_idx):
                    _review_site_sku(fac_idx, rm_idx, now_h, extra_demand=0.0)

            _push_ev(finish_h, EV_PROD_COMPLETE, lidx, sku_idx, wo_qty)

    def _request_interplant_supply(dest_idx: int, sku_idx: int, req_qty: float, now_h: float, due_h: float) -> None:
        """向下游发起向厂际/供应商的补货请求。"""
        nonlocal procurement_cost, transportation_cost
        if req_qty <= EPS:
            return
        opts = net.sourcing_table[dest_idx * n_skus + sku_idx]
        if not opts:
            # 若为工厂自制成品无外部采购边，直接下达工厂排产
            if net.site_types[dest_idx] == "FACTORY" and net.sku_is_finished[sku_idx]:
                _trigger_factory_production(dest_idx, sku_idx, req_qty, now_h, due_h, dest_idx)
            return

        allocs = src_policy.select_sources(opts, req_qty, site_open, lane_open, allow_split=True)
        for opt, part_qty in allocs:
            if part_qty <= EPS:
                continue
            ori = opt.origin_idx
            otype = net.site_types[ori]
            lane = net.lanes[opt.lane_idx] if opt.lane_idx >= 0 else None

            if otype == "SUPPLIER":
                eff_qty = max(part_qty, opt.min_order_qty) if opt.min_order_qty > 0 else part_qty
                # 供应商为无限产能外部节点：按单位价格与可靠度生成外购入库与到货
                pur_fee = eff_qty * opt.unit_cost_cny
                fr_fee = compute_lane_freight(lane, eff_qty, net.sku_unit_weight_kg[sku_idx])
                procurement_cost += pur_fee
                transportation_cost += fr_fee
                daily_cost[_day_bucket(now_h)] += pur_fee + fr_fee
                on_order[dest_idx * n_skus + sku_idx] += eff_qty
                in_transit_in[dest_idx * n_skus + sku_idx] += eff_qty
                daily_upstream_orders[_day_bucket(now_h)] += eff_qty

                # 若供应商停机，延迟至恢复后发运
                delay_extra = 0.0
                if not site_open[ori]:
                    delay_extra = 24.0
                lt_h = _sample_lt(opt.transit_hours) + delay_extra
                if lane is not None:
                    co2_rm = max(0.0, eff_qty * lane.distance_km * lane.co2_kg_per_ton_km)
                    _add_rm_transport_stats(lane.distance_km, co2_rm)
                _push_ev(now_h + lt_h, EV_SHIPMENT_ARRIVE, dest_idx, sku_idx, eff_qty)
                continue

            # 上游为 FACTORY 或 DC：先看上游现货，不足则触发上游生产或转挂内部欠单
            ori_pair = ori * n_skus + sku_idx
            on_order[dest_idx * n_skus + sku_idx] += part_qty
            daily_upstream_orders[_day_bucket(now_h)] += part_qty
            avail = max(0.0, on_hand[ori_pair] - reserved[ori_pair])
            if avail >= part_qty - EPS and site_open[ori] and (lane is None or lane_open[lane.lane_idx]):
                ship_now = min(avail, part_qty)
                _enqueue_lane_shipment(ori, dest_idx, lane, sku_idx, ship_now, now_h)
            else:
                ship_now = min(avail, part_qty) if (avail > EPS and site_open[ori] and (lane is None or lane_open[lane.lane_idx])) else 0.0
                if ship_now > EPS:
                    _enqueue_lane_shipment(ori, dest_idx, lane, sku_idx, ship_now, now_h)
                rem = part_qty - ship_now
                if rem > EPS:
                    internal_backorders.setdefault(ori, []).append((dest_idx, sku_idx, rem, due_h, now_h))
                    internal_backorder_qty[ori_pair] += rem
                    if otype == "FACTORY":
                        # 考虑已有在制工单 + 未挂排产
                        inv_pos_f = (on_hand[ori_pair] - reserved[ori_pair]) + on_order[ori_pair]
                        already_queued = internal_backorder_qty[ori_pair]
                        if inv_pos_f < already_queued - EPS:
                            _trigger_factory_production(ori, sku_idx, already_queued - inv_pos_f, now_h, due_h, dest_idx)
                    else:
                        if _event_review_allowed(ori_pair):
                            _review_site_sku(ori, sku_idx, now_h, extra_demand=rem)

    def _add_rm_transport_stats(dkm: float, co2_val: float) -> None:
        nonlocal shipments_count, total_distance_km, co2_total, load_factor_sum
        shipments_count += 1
        total_distance_km += dkm
        co2_total += co2_val
        load_factor_sum += 0.85

    def _review_site_sku(site_idx: int, sku_idx: int, now_h: float, extra_demand: float = 0.0) -> None:
        pidx = site_idx * n_skus + sku_idx
        if not pair_active[pidx] and extra_demand <= 0.0:
            return
        no_demand_basis = (
            pair_policy_type[pidx] == "dos"
            and net.avg_daily_demand[pidx] <= DOS_MIN_DEMAND_EPS
        )
        floor_v = pair_min_floor[pidx]
        if no_demand_basis and floor_v <= 0.0:
            # Q4：DOS 零需求且未配置显式保底 → 不补货，并标注「缺少需求依据，未触发」
            #（不再隐式回退到 (s,S)）
            dos_zero_state["skipped"] = int(dos_zero_state["skipped"]) + 1
            dos_zero_state["pairs"].add(f"{net.site_ids[site_idx]}/{net.sku_ids[sku_idx]}")
            return
        avail = max(0.0, on_hand[pidx] - reserved[pidx])
        pending_cust = cust_backorder_qty[pidx]
        pending_int = internal_backorder_qty[pidx]
        inv_pos = (
            avail
            + on_order[pidx]
            + in_transit_in[pidx]
            - pending_cust
            - pending_int
            - factory_pending_rm_req[pidx]
        )

        opts = net.sourcing_table[pidx]
        lt_days = (opts[0].transit_hours / 24.0) if opts else 1.0
        batch_size = config.production_batch_size if net.site_types[site_idx] == "FACTORY" else 1.0
        qty_to_ord = _policy_for(pidx).compute_order_qty(
            inv_pos=inv_pos,
            s_level=s_arr[pidx],
            S_level=S_arr[pidx],
            avg_daily_demand=net.avg_daily_demand[pidx],
            lead_time_days=lt_days,
            batch_size=batch_size,
            order_qty=pair_order_qty[pidx],
            min_batch=batch_size,
            min_stock_floor=floor_v,
        )
        if qty_to_ord > EPS:
            if no_demand_basis:
                # ③ 缺少需求依据但按显式保底补货：与「未触发」区分标注
                dos_floor_state["orders"] = int(dos_floor_state["orders"]) + 1
                dos_floor_state["pairs"].add(f"{net.site_ids[site_idx]}/{net.sku_ids[sku_idx]}")
            _request_interplant_supply(site_idx, sku_idx, qty_to_ord, now_h, now_h + 72.0)

    def _fulfill_customer_order(oi_idx: int, dc_idx: int, now_h: float) -> None:
        """向客户尝试履约订单（严格遵守 allow_split_orders 与非负库存约束）。"""
        nonlocal revenue_total, stockout_penalty_cost, other_cost_total
        nonlocal on_time_qty_total, late_qty_total, dropped_qty_total
        nonlocal on_time_orders_cnt, satisfied_orders_cnt, lt_sum_days, lt_cnt, max_lt_days

        if ord_status[oi_idx] != 0:
            return
        sku_idx = net.order_sku_idx[oi_idx]
        rem_qty = max(0.0, ord_eff_qty[oi_idx] - ord_fulfilled_qty[oi_idx])
        if rem_qty <= EPS:
            ord_status[oi_idx] = 1
            return

        dc_pair = dc_idx * n_skus + sku_idx
        avail = max(0.0, on_hand[dc_pair] - reserved[dc_pair])
        lane_idx = net.pair_to_lane_idx.get((dc_idx, net.order_cust_idx[oi_idx]), -1)
        lane = net.lanes[lane_idx] if lane_idx >= 0 else None
        can_ship_now = site_open[dc_idx] and (lane is None or lane_open[lane.lane_idx])

        ship_qty = 0.0
        if can_ship_now:
            if not config.allow_split_orders:
                if avail >= rem_qty - EPS:
                    ship_qty = rem_qty
            else:
                if avail > EPS:
                    ship_qty = min(avail, rem_qty)

        if ship_qty > EPS:
            _enqueue_lane_shipment(dc_idx, net.order_cust_idx[oi_idx], lane, sku_idx, ship_qty, now_h)
            if oi_idx in cust_backorders.get(dc_idx, ()):
                cust_backorder_qty[dc_pair] = max(0.0, cust_backorder_qty[dc_pair] - ship_qty)
            ord_fulfilled_qty[oi_idx] += ship_qty
            transit_h = lane.transit_hours if lane is not None else 2.0
            deliv_h = now_h + transit_h
            ord_delivered_h[oi_idx] = deliv_h
            rev_add = ship_qty * net.order_unit_price[oi_idx]
            revenue_total += rev_add
            d_b = _day_bucket(now_h)
            daily_rev[d_b] += rev_add

            due_h = net.order_due_h[oi_idx]
            lt_d = max(0.0, (deliv_h - net.order_created_h[oi_idx]) / 24.0)
            lt_sum_days += lt_d
            lt_cnt += 1
            if lt_d > max_lt_days:
                max_lt_days = lt_d
            daily_lt_sum[d_b] += lt_d
            daily_lt_cnt[d_b] += 1

            if deliv_h <= due_h + 1e-6:
                on_time_qty_total += ship_qty
                daily_on_time[d_b] += ship_qty
            else:
                late_qty_total += ship_qty
                daily_late[d_b] += ship_qty

            if ord_fulfilled_qty[oi_idx] >= ord_eff_qty[oi_idx] - EPS:
                ord_status[oi_idx] = 1
                satisfied_orders_cnt += 1
                if deliv_h <= due_h + 1e-6:
                    on_time_orders_cnt += 1
                if pair_review_period_h[dc_pair] <= 0.0:
                    _review_site_sku(dc_idx, sku_idx, now_h)
                return

        # 若仍未完全履约
        still_rem = max(0.0, ord_eff_qty[oi_idx] - ord_fulfilled_qty[oi_idx])
        if still_rem > EPS:
            ord_stockout_flag[oi_idx] = True
            if config.backorder_mode == "lost_sales":
                ord_status[oi_idx] = 2
                ord_dropped_qty[oi_idx] += still_rem
                dropped_qty_total += still_rem
                pen = still_rem * net.stockout_penalty[dc_pair]
                stockout_penalty_cost += pen
                d_b = _day_bucket(now_h)
                daily_dropped[d_b] += still_rem
                if config.include_stockout_penalty_in_pnl:
                    other_cost_total += pen
                    daily_cost[d_b] += pen
            else:
                bo_list = cust_backorders.setdefault(dc_idx, [])
                if oi_idx not in bo_list:
                    bo_list.append(oi_idx)
                    cust_backorder_qty[dc_pair] += still_rem
                    if config.backorder_mode == "backorder_with_timeout":
                        exp_t = min(horizon_h - 1e-3, max(now_h + 1.0, net.order_due_h[oi_idx] + config.backorder_grace_hours))
                        _push_ev(exp_t, EV_BACKORDER_EXPIRE, oi_idx, dc_idx, 0.0)

        if pair_review_period_h[dc_pair] <= 0.0:
            _review_site_sku(dc_idx, sku_idx, now_h)

    def _drain_pending_backorders(site_idx: int, sku_idx: int, now_h: float) -> None:
        """到货或完工入库后，优先按先来后到释放客户欠单与内部调拨欠单。"""
        # 1. 先释放客户欠单
        bo_custs = cust_backorders.get(site_idx)
        if bo_custs:
            still_waiting: list[int] = []
            for oi_idx in bo_custs:
                if ord_status[oi_idx] != 0:
                    continue
                if net.order_sku_idx[oi_idx] == sku_idx:
                    _fulfill_customer_order(oi_idx, site_idx, now_h)
                if ord_status[oi_idx] == 0:
                    still_waiting.append(oi_idx)
            cust_backorders[site_idx] = still_waiting

        # 2. 再释放厂际/二级 DC 调拨欠单
        bo_ints = internal_backorders.get(site_idx)
        if bo_ints and site_open[site_idx]:
            pair = site_idx * n_skus + sku_idx
            rem_ints: list[tuple[int, int, float, float, float]] = []
            for dest_i, k_i, rem_q, d_h, req_h in bo_ints:
                if k_i != sku_idx:
                    rem_ints.append((dest_i, k_i, rem_q, d_h, req_h))
                    continue
                avail = max(0.0, on_hand[pair] - reserved[pair])
                lane_idx = net.pair_to_lane_idx.get((site_idx, dest_i), -1)
                lane = net.lanes[lane_idx] if lane_idx >= 0 else None
                if avail > EPS and (lane is None or lane_open[lane.lane_idx]):
                    ship_now = min(avail, rem_q)
                    _enqueue_lane_shipment(site_idx, dest_i, lane, k_i, ship_now, now_h)
                    internal_backorder_qty[pair] = max(0.0, internal_backorder_qty[pair] - ship_now)
                    if rem_q - ship_now > EPS:
                        rem_ints.append((dest_i, k_i, rem_q - ship_now, d_h, req_h))
                else:
                    rem_ints.append((dest_i, k_i, rem_q, d_h, req_h))
            internal_backorders[site_idx] = rem_ints

    # 4. 运行离散事件主循环
    while ev_heap:
        now_h, _, etype, a, b, c = heapq.heappop(ev_heap)
        if now_h > horizon_h + 1e-6:
            break

        if etype == EV_ORDER_ARRIVE:
            oi_idx = a
            ci = net.order_cust_idx[oi_idx]
            ki = net.order_sku_idx[oi_idx]
            base_q = net.order_qty[oi_idx]
            if config.demand_cv > 0.0:
                base_q = max(1.0, round(base_q * max(0.4, rng.gauss(1.0, config.demand_cv)), 2))
            dem_coeff = active_demand_coeff.get(ci, active_demand_coeff.get(-1, 1.0))
            eff_q = max(1.0, round(base_q * dem_coeff, 2))
            ord_eff_qty[oi_idx] = eff_q
            daily_ord_cum_demand[_day_bucket(now_h)] += eff_q

            # 按策略选择服务该客户订单的 DC
            opts = net.sourcing_table[ci * n_skus + ki]
            if opts:
                # 若允许拆分且需从最佳现货 DC 路由，优先选择在线且有货或优先级最高的 DC
                chosen = src_policy.select_sources(opts, eff_q, site_open, lane_open, allow_split=False)
                dc_idx = chosen[0][0].origin_idx
            else:
                dc_idx = net.dc_indices[0] if net.dc_indices else 0
            ord_assigned_dc[oi_idx] = dc_idx
            _fulfill_customer_order(oi_idx, dc_idx, now_h)

        elif etype == EV_SHIPMENT_ARRIVE:
            dest_idx, sku_idx, qty = a, b, c
            if net.site_types[dest_idx] == "CUSTOMER":
                continue
            pair = dest_idx * n_skus + sku_idx
            _receive(pair, qty)
            in_transit_in[pair] = max(0.0, in_transit_in[pair] - qty)
            on_order[pair] = max(0.0, on_order[pair] - qty)
            _drain_pending_backorders(dest_idx, sku_idx, now_h)
            if net.site_types[dest_idx] == "FACTORY":
                _try_dispatch_factory_lines(dest_idx, now_h)

        elif etype == EV_PROD_COMPLETE:
            lidx, sku_idx, qty = a, b, c
            fac_idx = net.lines[lidx].factory_idx
            pair = fac_idx * n_skus + sku_idx
            _receive(pair, qty)
            on_order[pair] = max(0.0, on_order[pair] - qty)
            prod_orders_completed += 1
            total_produced_qty += qty
            line_completed_qty[lidx] += qty
            _drain_pending_backorders(fac_idx, sku_idx, now_h)
            _try_dispatch_factory_lines(fac_idx, now_h)

        elif etype == EV_CONSOL_FLUSH:
            _try_flush_lane_pool(a, now_h, is_end_flush=False)

        elif etype == EV_REVIEW:
            if a >= 0:
                for pidx in review_groups[a][1]:
                    _review_site_sku(pidx // n_skus, pidx % n_skus, now_h)
            # 强制检查待排工单
            for fi in net.factory_indices:
                _try_dispatch_factory_lines(fi, now_h)

        elif etype == EV_BACKORDER_EXPIRE:
            oi_idx, dc_idx = a, b
            if ord_status[oi_idx] == 0:
                rem = max(0.0, ord_eff_qty[oi_idx] - ord_fulfilled_qty[oi_idx])
                ord_status[oi_idx] = 2
                if rem > EPS:
                    ki = net.order_sku_idx[oi_idx]
                    dc_pair = dc_idx * n_skus + ki
                    cust_backorder_qty[dc_pair] = max(0.0, cust_backorder_qty[dc_pair] - rem)
                    ord_dropped_qty[oi_idx] += rem
                    dropped_qty_total += rem
                    pen = rem * net.stockout_penalty[dc_pair]
                    stockout_penalty_cost += pen
                    d_b = _day_bucket(now_h)
                    daily_dropped[d_b] += rem
                    if config.include_stockout_penalty_in_pnl:
                        other_cost_total += pen
                        daily_cost[d_b] += pen

        elif etype == EV_EVENT_START:
            ev = active_events_meta[a]
            events_triggered_cnt += 1
            event_start_time[ev.event_id] = now_h
            t_label = "ALL_DEMAND"
            if ev.event_type == "PathStateChange" and ev.target_lane_idx >= 0:
                t_label = net.lanes[ev.target_lane_idx].lane_id
            elif ev.target_site_idx >= 0:
                t_label = net.site_ids[ev.target_site_idx]
            triggered_windows.append((now_h / 24.0, min(ev.end_h, horizon_h) / 24.0, t_label))
            if ev.event_type == "FacilityStateChange" and ev.target_site_idx >= 0:
                site_open[ev.target_site_idx] = "open" in ev.new_state.lower()
            elif ev.event_type == "PathStateChange" and ev.target_lane_idx >= 0:
                lane_open[ev.target_lane_idx] = "open" in ev.new_state.lower()
            elif ev.event_type == "DemandCoefficient":
                active_demand_coeff[ev.target_site_idx] = max(0.0, ev.coefficient)

        elif etype == EV_EVENT_END:
            ev = active_events_meta[a]
            st_h = event_start_time.get(ev.event_id)
            if st_h is not None:
                recovery_durations_days.append(max(0.0, (now_h - st_h) / 24.0))
            if ev.event_type == "FacilityStateChange" and ev.target_site_idx >= 0:
                site_open[ev.target_site_idx] = True
                si = ev.target_site_idx
                # 恢复后重新触发排队工单及滞留欠单
                _try_dispatch_factory_lines(si, now_h)
                for ki in range(n_skus):
                    _drain_pending_backorders(si, ki, now_h)
            elif ev.event_type == "PathStateChange" and ev.target_lane_idx >= 0:
                lane_open[ev.target_lane_idx] = True
                lane = net.lanes[ev.target_lane_idx]
                for ki in range(n_skus):
                    _drain_pending_backorders(lane.origin_idx, ki, now_h)
            elif ev.event_type == "DemandCoefficient":
                active_demand_coeff.pop(ev.target_site_idx, None)

        elif etype == EV_DAILY_SNAP:
            d_idx = a
            # 按周期累加当日全网总库存及日库存持有/可变场地费用（覆盖 DC 与工厂原料/待发成品）
            day_inv = 0.0
            day_hold = 0.0
            day_hold_ss = 0.0
            day_fac_var = 0.0
            for si in tracked_sites:
                base = si * n_skus
                s_oh = 0.0
                has_explicit_car = net.fac_has_explicit_carrying[si]
                car_rate = net.fac_unit_carrying_daily[si]
                for ki in range(n_skus):
                    idx_pair = base + ki
                    oh_v = on_hand[idx_pair]
                    if oh_v > EPS:
                        s_oh += oh_v
                    ss_v = pair_safety_stock[idx_pair]
                    # 口径 A：计提基数取「实际库存与安全库存取大」，不重复计算；
                    # 「其中：安全库存占用」仅作拆分展示（= min(基数, 安全库存) × 费率），不改变总额。
                    base_v = oh_v if ss_v <= 0.0 else max(oh_v, ss_v)
                    if base_v > EPS:
                        if has_explicit_car:
                            day_hold += base_v * car_rate
                            if ss_v > 0.0:
                                day_hold_ss += min(base_v, ss_v) * car_rate
                        else:
                            hrate = net.annual_holding_rate[idx_pair]
                            day_hold += base_v * net.sku_unit_value[ki] * (hrate / 365.0)
                            if ss_v > 0.0:
                                day_hold_ss += min(base_v, ss_v) * net.sku_unit_value[ki] * (hrate / 365.0)
                day_inv += s_oh
                u_fac = net.fac_unit_facility_daily[si]
                if u_fac > 0.0:
                    fac_qty = site_peak_oh[si] if config.facility_cost_basis == "running_peak" else s_oh
                    day_fac_var += fac_qty * u_fac
            carrying_cost += day_hold
            carrying_cost_safety_stock += day_hold_ss
            facility_cost += day_fac_var
            daily_cost[d_idx] += day_hold + day_fac_var + fac_fixed_facility_sum + fac_fixed_other_sum
            daily_inv_sum[d_idx] = day_inv

            # 如果是最后一天，清仓全部未发合运池确保库存帐实一致
            if d_idx == horizon_days - 1 and lane_consol_pool:
                for lidx in list(lane_consol_pool.keys()):
                    _try_flush_lane_pool(lidx, now_h, is_end_flush=True)

    # 5. 期末仍在途/待发库存及仍挂起的欠单统计（保留真实期末资产快照，不做虚假清零）
    # 期末仍挂起的超时欠单：若为 unlimited_backorder 不计丢单；否则仅作在途统计
    daily_profit: list[float] = []
    daily_total_cost: list[float] = []
    daily_sl: list[float] = []
    daily_lt_curve: list[float] = []
    cum_on_t = 0.0
    cum_lt_d = 0.0
    cum_drop = 0.0
    cum_rev = 0.0
    cum_c = 0.0

    for d_idx in range(horizon_days):
        cum_rev += daily_rev[d_idx]
        cum_c += daily_cost[d_idx]
        daily_total_cost.append(round(cum_c, 2))
        daily_profit.append(round(cum_rev - cum_c, 2))
        cum_on_t += daily_on_time[d_idx]
        cum_lt_d += daily_late[d_idx]
        cum_drop += daily_dropped[d_idx]
        denom = cum_on_t + cum_lt_d + cum_drop
        daily_sl.append(round(cum_on_t / max(1.0, denom), 4) if denom > 0 else 1.0)
        avg_d_lt = (daily_lt_sum[d_idx] / daily_lt_cnt[d_idx]) if daily_lt_cnt[d_idx] > 0 else 0.0
        daily_lt_curve.append(round(avg_d_lt, 3))

    # 6. 绝对物质守恒黑盒审计
    max_err = 0.0
    violations: list[str] = []
    for si in range(n_sites):
        for ki in range(n_skus):
            idx_pair = si * n_skus + ki
            expected_close = opening[idx_pair] + cum_received[idx_pair] - cum_issued[idx_pair]
            err = abs(expected_close - on_hand[idx_pair])
            if err > max_err:
                max_err = err
            if err > 1e-5 or on_hand[idx_pair] < -1e-6:
                violations.append(
                    f"{net.site_ids[si]}/{net.sku_ids[ki]}: exp={expected_close:.4f}, oh={on_hand[idx_pair]:.4f}"
                )

    conservation = ConservationAudit(
        passed=(len(violations) == 0 and min_on_hand_seen >= -1e-6),
        max_abs_error=round(max_err, 9),
        min_on_hand=round(min_on_hand_seen, 6),
        checked_pairs=total_pairs,
        violations=violations[:20],
    )

    # 7. P&L 与统计指标汇总
    pnl = {
        "Revenue": round(revenue_total, 2),
        "Inventory Spend": round(procurement_cost, 2),
        "Production Cost": round(production_cost, 2),
        "Changeover Cost": round(changeover_cost, 2),
        "Transportation Cost": round(transportation_cost, 2),
        "Inventory Carrying Cost": round(carrying_cost, 2),
        "Facility Cost": round(facility_cost, 2),
        "Other Cost": round(other_cost_total, 2),
    }
    total_cost = round(
        procurement_cost
        + production_cost
        + changeover_cost
        + transportation_cost
        + carrying_cost
        + facility_cost
        + other_cost_total,
        2,
    )
    pnl["Profit"] = round(revenue_total - total_cost, 2)

    otif_ratio = round(on_time_orders_cnt / max(1, total_orders_cnt), 4)
    qty_denom = on_time_qty_total + late_qty_total + dropped_qty_total
    prod_sl = round(on_time_qty_total / max(1.0, qty_denom), 4) if qty_denom > 0 else 1.0
    mean_lt_d = round(lt_sum_days / max(1, lt_cnt), 3) if lt_cnt > 0 else 0.0
    total_net_inv_mean = round(sum(daily_inv_sum) / max(1, horizon_days), 2)
    active_pairs = sum(
        1
        for si in tracked_sites
        for ki in range(n_skus)
        if net.has_policy[si * n_skus + ki]
        or opening[si * n_skus + ki] > EPS
        or cum_received[si * n_skus + ki] > EPS
    )
    inv_mean = round(total_net_inv_mean / max(1, active_pairs or n_active_pairs), 2)
    ss_vals = [s_arr[idx] for idx in range(total_pairs) if net.has_policy[idx]]
    ss_mean = round(sum(ss_vals) / max(1, len(ss_vals)), 2) if ss_vals else 0.0

    # 牛鞭效应：上游订货标准差 / 下游需求标准差（按日口径估计）
    dem_mean = sum(daily_ord_cum_demand) / max(1, horizon_days)
    ord_mean = sum(daily_upstream_orders) / max(1, horizon_days)
    dem_var = sum((x - dem_mean) ** 2 for x in daily_ord_cum_demand) / max(1, horizon_days)
    ord_var = sum((x - ord_mean) ** 2 for x in daily_upstream_orders) / max(1, horizon_days)
    if dem_var > 1e-6:
        bullwhip = round(max(0.1, min(10.0, math.sqrt(ord_var) / math.sqrt(dem_var))), 4)
    else:
        bullwhip = 1.0

    line_stats: dict[str, dict[str, Any]] = {}
    for lidx, lspec in enumerate(net.lines):
        avail_cap_h = max(1.0, horizon_days * lspec.daily_shift_hours)
        util = min(1.0, (line_proc_hours[lidx] + line_co_hours[lidx]) / avail_cap_h)
        line_stats[lspec.line_id] = {
            "factory": net.site_ids[lspec.factory_idx],
            "orders": line_orders_cnt[lidx],
            "completed_qty": round(line_completed_qty[lidx] if line_completed_qty[lidx] > 0 else line_proc_hours[lidx] * lspec.rate_units_per_hour, 2),
            "backlog_hours": round(line_backlog_hours[lidx], 2),
            "processing_hours": round(line_proc_hours[lidx], 2),
            "changeover_hours": round(line_co_hours[lidx], 2),
            "utilization": round(util, 4),
            "changeover_cost": round(line_co_cost[lidx], 2),
        }

    co_matrix_stats = [
        {
            "line_id": net.lines[lidx].line_id,
            "from_sku": net.sku_ids[fk],
            "to_sku": net.sku_ids[tk],
            "hours": round(vals[0], 3),
            "cost": round(vals[1], 2),
        }
        for (lidx, fk, tk), vals in sorted(co_pair_stats.items())
    ]

    # 代表性订单追溯（仅当 record_traces=True）
    traces_out: list[dict[str, Any]] = []
    if config.record_traces:
        for oi_idx in range(total_orders_cnt):
            dc_idx = ord_assigned_dc[oi_idx]
            dc_id = net.site_ids[dc_idx] if dc_idx >= 0 else ""
            ki = net.order_sku_idx[oi_idx]
            opts = net.sourcing_table[dc_idx * n_skus + ki] if dc_idx >= 0 else ()
            fac_id = net.site_ids[opts[0].origin_idx] if opts else ""
            deliv_h = ord_delivered_h[oi_idx]
            on_t = ord_status[oi_idx] == 1 and deliv_h <= net.order_due_h[oi_idx] + 1e-6 and not ord_stockout_flag[oi_idx]
            if on_t:
                tag = "ON_TIME"
            elif ord_status[oi_idx] == 2:
                tag = "DROPPED_STOCKOUT"
            elif ord_stockout_flag[oi_idx]:
                tag = "DC_STOCKOUT"
            else:
                tag = "TRANSIT_LATE"
            traces_out.append(
                {
                    "trace_id": net.order_trace_ids[oi_idx],
                    "customer_id": net.site_ids[net.order_cust_idx[oi_idx]],
                    "sku_id": net.sku_ids[ki],
                    "order_qty": round(ord_eff_qty[oi_idx], 2),
                    "order_created_at": _iso_after(net.horizon_start_iso, net.order_created_h[oi_idx]),
                    "customer_due_at": _iso_after(net.horizon_start_iso, net.order_due_h[oi_idx]),
                    "assigned_dc_id": dc_id,
                    "assigned_factory_id": fac_id,
                    "linked_wo_id": "",
                    "linked_flow_id": ord_flow_id[oi_idx],
                    "linked_route_id": f"DES_{net.scenario_id}",
                    "delivered_at": _iso_after(net.horizon_start_iso, deliv_h) if deliv_h >= 0 else None,
                    "on_time_flag": on_t,
                    "root_cause_tag": tag,
                }
            )

    disruption_duration_days = 0.0
    operational_ttr_days = 0.0
    tts_days = 0.0
    triggered_targets = list(dict.fromkeys(w[2] for w in triggered_windows))
    if triggered_windows:
        first_onset_d = min(w[0] for w in triggered_windows)
        last_end_d = max(w[1] for w in triggered_windows)
        disruption_duration_days = round(max(0.0, last_end_d - first_onset_d), 3)
        start_bucket = min(horizon_days - 1, max(0, int(first_onset_d)))
        bad_days = [
            d_i
            for d_i in range(start_bucket, horizon_days)
            if (daily_late[d_i] + daily_dropped[d_i]) > 1e-6
        ]
        if bad_days:
            tts_days = round(max(0.0, float(bad_days[0]) - first_onset_d), 3)
            last_bad_d = bad_days[-1]
            if last_bad_d >= horizon_days - 1:
                operational_ttr_days = round(max(disruption_duration_days, float(horizon_days) - first_onset_d), 3)
            else:
                operational_ttr_days = round(max(disruption_duration_days, float(last_bad_d + 1) - first_onset_d), 3)
        else:
            tts_days = disruption_duration_days
            operational_ttr_days = 0.0

    # ALX 同口径双阈值恢复时间（按日产品服务水平跌破 failure_service_level 后至回升至 recovery_service_level）
    alx_ttr_days = 0.0
    in_failure = False
    fail_start_day = 0
    fail_thr = float(config.failure_service_level)
    rec_thr = float(config.recovery_service_level)
    for d_i in range(horizon_days):
        d_den = daily_on_time[d_i] + daily_late[d_i] + daily_dropped[d_i]
        day_sl = (daily_on_time[d_i] / d_den) if d_den > 1e-6 else 1.0
        if not in_failure and day_sl < fail_thr - 1e-9:
            in_failure = True
            fail_start_day = d_i
        elif in_failure and day_sl >= rec_thr - 1e-9:
            in_failure = False
            # ALX's daily ``Total Time to Recover`` counts both the first
            # failed service day and the recovery-observation day.
            alx_ttr_days += float(d_i - fail_start_day + 1)
    if in_failure:
        alx_ttr_days += float(horizon_days - fail_start_day)

    return SingleRepResult(
        replication=replication_idx,
        seed=int(seed),
        pnl=pnl,
        total_cost=total_cost,
        otif_ratio=otif_ratio,
        product_service_level=prod_sl,
        mean_lead_time_days=mean_lt_d,
        max_lead_time_days=round(max_lt_days, 3),
        on_time_qty=round(on_time_qty_total, 2),
        late_qty=round(late_qty_total, 2),
        dropped_qty=round(dropped_qty_total, 2),
        total_orders=total_orders_cnt,
        satisfied_orders=satisfied_orders_cnt,
        on_time_orders=on_time_orders_cnt,
        bullwhip_mean=bullwhip,
        available_inventory_mean=inv_mean,
        total_network_inventory_mean=total_net_inv_mean,
        safety_stock_mean=ss_mean,
        stockout_penalty_cny=round(stockout_penalty_cost, 2),
        total_produced_qty=round(total_produced_qty, 2),
        total_processing_hours=round(total_processing_hours, 2),
        changeover_hours=round(changeover_total_hours, 2),
        changeover_cost=round(changeover_cost, 2),
        production_orders_total=prod_orders_total,
        production_orders_completed=prod_orders_completed,
        production_orders_pending=max(0, prod_orders_total - prod_orders_completed),
        backlog_orders_count=backlog_wo_count,
        max_backlog_hours=round(max_wo_queue_wait_h, 2),
        shipments_count=shipments_count,
        total_distance_km=round(total_distance_km, 2),
        avg_load_factor=round(load_factor_sum / max(1, shipments_count), 4),
        co2_total=round(co2_total, 2),
        events_triggered_count=events_triggered_cnt,
        recovery_mean_days=round(
            sum(recovery_durations_days) / len(recovery_durations_days), 3
        )
        if recovery_durations_days
        else 0.0,
        line_stats=line_stats,
        changeover_matrix_stats=co_matrix_stats,
        daily_revenue=daily_rev,
        daily_total_cost=daily_total_cost,
        daily_profit=daily_profit,
        daily_inventory=daily_inv_sum,
        daily_on_time=daily_on_time,
        daily_late=daily_late,
        daily_dropped=daily_dropped,
        daily_service_level=daily_sl,
        daily_lead_time=daily_lt_curve,
        conservation_audit=conservation,
        orders_trace=traces_out,
        interplant_flows=flow_records,
        disruption_duration_days=disruption_duration_days,
        operational_ttr_days=operational_ttr_days,
        tts_days=tts_days,
        alx_ttr_days=round(alx_ttr_days, 3),
        triggered_event_targets=triggered_targets,
        carrying_cost_safety_stock=round(carrying_cost_safety_stock, 2),
        dos_zero_demand_skipped=int(dos_zero_state["skipped"]),
        dos_zero_demand_pairs=sorted(dos_zero_state["pairs"])[:200],
        dos_floor_orders=int(dos_floor_state["orders"]),
        dos_floor_pairs=sorted(dos_floor_state["pairs"])[:200],
        policy_clamped_pairs=sorted(policy_clamped_pairs)[:200],
    )
