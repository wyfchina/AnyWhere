"""NO-L0 编译器：把案例数据包与运行配置编译为不可变 IR。

只读取 L0 最小输入表（sites / products / transport_lanes / demand_orders，可选 inventory_policies），
不做任何案例专属分支；口径不符时显式失败（fail-closed），不静默退化。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

import pandas as pd

from engine.no.contracts import NoRunConfig
from engine.no.ir import (
    SINK_ROLE,
    SOURCE_ROLE,
    TRANSIT_ROLE,
    NoArc,
    NoDemand,
    NoInventory,
    NoModelInput,
    NoNode,
    NoPeriod,
)

_REQUIRED_TABLES = ("sites", "products", "transport_lanes", "demand_orders")
_OPTIONAL_TABLES = ("inventory_policies",)
_DAYS_PER_YEAR = 365.0
_COST_BASIS = {
    "PER_KG_WITH_MIN": "按公斤费率折算单件变动费（最低收费 min_charge_cny 未计入）",
    "FIXED_PER_TRIP": "按整车满载折算单件固定费（固定费 × 单件重量 / 整车载重）",
    "DISTANCE_AND_FIXED": "按整车满载折算单件（固定费 + 里程费）",
}
_SUPPORTED_RATE_TYPES = tuple(_COST_BASIS)


def compile_no_model_input(
    bundle: Any,
    config: NoRunConfig,
    *,
    periods: tuple[NoPeriod, ...] | None = None,
) -> NoModelInput:
    """把案例数据包（CaseBundle 或表名字典）编译为 NO-L0 模型输入。

    ``periods`` 缺省（None）时按 ``config.num_periods × config.period_days`` 生成等长网格，
    行为与既有 NO-L0 证据逐位一致。

    2.5b 起支持显式传入**不等长计划桶**（如「前 3 月周桶 + 后 15 月月桶」）：
    传入时期间完全由调用方给出（序号连续、标签唯一、起止升序且不重叠），
    需求按交期落入的真实桶归档；落在桶间隙的需求显式失败（fail-closed），不静默归期。
    """
    frames = _read_frames(bundle)
    warnings: list[str] = []
    site_types = _read_sites(frames["sites"])
    products = _read_products(frames["products"])
    if periods is None:
        start_date = config.start_date or _earliest_order_date(frames["demand_orders"])
        resolved_periods = _build_periods(start_date, config)
        period_ranges: tuple[tuple[date, date], ...] | None = None
    else:
        resolved_periods = _validate_custom_periods(periods, config)
        start_date = date.fromisoformat(resolved_periods[0].start_date)
        period_ranges = tuple(
            (date.fromisoformat(item.start_date), date.fromisoformat(item.end_date))
            for item in resolved_periods
        )
    periods = resolved_periods

    grouped, traces, demand_sites, sku_scope = _read_demands(
        frames["demand_orders"], site_types, products, start_date, config, warnings, period_ranges
    )
    inventories, penalty_lookup = _read_inventories(
        frames["inventory_policies"], site_types, demand_sites, products, config
    )
    sku_scope.update(inv.sku_id for inv in inventories)
    skus = tuple(sorted(sku_scope))

    arcs = _build_arcs(frames["transport_lanes"], site_types, demand_sites, products, skus, warnings)
    nodes = _build_nodes(site_types, arcs, demand_sites, inventories)
    for node in nodes:
        if node.role == SINK_ROLE and not any(arc.dest == node.site_id for arc in arcs):
            warnings.append(f"需求站点 {node.site_id} 无可用入向车道")
    demands = _finalize_demands(grouped, traces, penalty_lookup, config)

    assumptions = _l0_assumptions(config, nodes)
    if period_ranges is not None:
        assumptions = (
            *assumptions,
            "计划桶：期间由 no_planning_buckets 给出的不等长桶决定；"
            f"持货单价按基准期 {config.period_days} 天计价，各期再按 capacity_scale 折算。",
        )

    return NoModelInput(
        periods=periods,
        nodes=nodes,
        arcs=arcs,
        skus=skus,
        demands=demands,
        inventories=inventories,
        assumptions=assumptions,
        warnings=tuple(warnings),
    )


def _validate_custom_periods(
    periods: tuple[NoPeriod, ...], config: NoRunConfig
) -> tuple[NoPeriod, ...]:
    """校验显式传入的计划桶：序号连续、标签唯一、起止升序且不重叠。"""
    if not periods:
        raise ValueError("显式传入的计划桶不能为空")
    seen_labels: set[str] = set()
    previous_end: date | None = None
    for expected_index, item in enumerate(periods):
        if item.index != expected_index:
            raise ValueError(
                f"计划桶序号必须从 0 起连续递增（期望 {expected_index}，实际 {item.index}）"
            )
        if item.label in seen_labels:
            raise ValueError(f"计划桶标签重复：{item.label}")
        seen_labels.add(item.label)
        start = date.fromisoformat(item.start_date)
        end = date.fromisoformat(item.end_date)
        if end < start:
            raise ValueError(f"计划桶 {item.label} 的结束日期早于开始日期")
        if previous_end is not None and start <= previous_end:
            raise ValueError(
                f"计划桶 {item.label} 的开始日期 {start} 必须晚于上一桶结束日期 {previous_end}"
            )
        previous_end = end
    if config.start_date is not None and config.start_date != date.fromisoformat(periods[0].start_date):
        raise ValueError(
            f"config.start_date={config.start_date} 与首个计划桶起点 "
            f"{periods[0].start_date} 不一致（显式计划桶以桶为准，请保持一致）"
        )
    return tuple(periods)


# ---------------------------------------------------------------- 输入读取


def _read_frames(bundle: Any) -> dict[str, pd.DataFrame]:
    def _get(name: str) -> Any:
        if isinstance(bundle, Mapping):
            return bundle.get(name)
        return getattr(bundle, name, None)

    frames: dict[str, pd.DataFrame] = {}
    for name in _REQUIRED_TABLES:
        raw = _get(name)
        if raw is None:
            raise ValueError(f"NO-L0 缺少必需输入表 {name}")
        frames[name] = _as_frame(name, raw)
    for name in _OPTIONAL_TABLES:
        raw = _get(name)
        frames[name] = _as_frame(name, raw) if raw is not None else pd.DataFrame()
    return frames


def _as_frame(name: str, raw: Any) -> pd.DataFrame:
    if isinstance(raw, pd.DataFrame):
        return raw.copy()
    if isinstance(raw, list):
        return pd.DataFrame(raw)
    raise ValueError(f"输入表 {name} 必须是 DataFrame 或记录列表，实际为 {type(raw).__name__}")


def _require_columns(frame: pd.DataFrame, table: str, columns: list[str]) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"输入表 {table} 缺少必需列：{', '.join(missing)}")


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _clean_id(value: Any, field: str) -> str:
    if _is_blank(value):
        raise ValueError(f"{field} 存在空值")
    text = str(value).strip()
    if not text:
        raise ValueError(f"{field} 存在空值")
    return text


def _float_or_none(value: Any, field: str) -> float | None:
    if _is_blank(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 不是数值：{value!r}") from exc
    if math.isnan(number):
        return None
    if math.isinf(number):
        raise ValueError(f"{field} 不能为无穷大")
    return number


def _require_non_negative(value: Any, field: str) -> float:
    number = _float_or_none(value, field)
    if number is None:
        raise ValueError(f"{field} 缺失")
    if number < 0:
        raise ValueError(f"{field} 不能为负（实际 {number}）")
    return number


def _require_positive(value: Any, field: str) -> float:
    number = _require_non_negative(value, field)
    if number <= 0:
        raise ValueError(f"{field} 必须大于 0（实际 {number}）")
    return number


def _to_date(value: Any, field: str) -> date:
    try:
        stamp = pd.Timestamp(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 不是有效日期时间：{value!r}") from exc
    if pd.isna(stamp):
        raise ValueError(f"{field} 为空")
    return stamp.date()


def _read_sites(frame: pd.DataFrame) -> dict[str, str]:
    _require_columns(frame, "sites", ["site_id", "site_type"])
    site_types: dict[str, str] = {}
    for row in frame.itertuples(index=False):
        site = _clean_id(row.site_id, "sites.site_id")
        if site in site_types:
            raise ValueError(f"sites 存在重复 site_id：{site}")
        site_types[site] = _clean_id(row.site_type, f"sites[{site}].site_type").upper()
    return site_types


def _read_products(frame: pd.DataFrame) -> dict[str, tuple[float, float | None]]:
    _require_columns(frame, "products", ["sku_id", "unit_weight_kg"])
    products: dict[str, tuple[float, float | None]] = {}
    for row in frame.itertuples(index=False):
        sku = _clean_id(row.sku_id, "products.sku_id")
        if sku in products:
            raise ValueError(f"products 存在重复 sku_id：{sku}")
        weight = _require_positive(row.unit_weight_kg, f"products[{sku}].unit_weight_kg")
        unit_value = _float_or_none(getattr(row, "unit_value", None), f"products[{sku}].unit_value")
        if unit_value is not None and unit_value < 0:
            raise ValueError(f"products[{sku}].unit_value 不能为负（实际 {unit_value}）")
        products[sku] = (weight, unit_value)
    return products


def _earliest_order_date(frame: pd.DataFrame) -> date:
    _require_columns(frame, "demand_orders", ["order_created_at"])
    if frame.empty:
        raise ValueError("NO-L0 无需求订单，无法生成计划")
    return min(_to_date(value, "demand_orders.order_created_at") for value in frame["order_created_at"])


def _build_periods(start_date: date, config: NoRunConfig) -> tuple[NoPeriod, ...]:
    periods: list[NoPeriod] = []
    for index in range(config.num_periods):
        start = start_date + timedelta(days=index * config.period_days)
        end = start + timedelta(days=config.period_days - 1)
        periods.append(NoPeriod(index, f"P{index + 1}", start.isoformat(), end.isoformat()))
    return tuple(periods)


def _read_demands(
    frame: pd.DataFrame,
    site_types: dict[str, str],
    products: dict[str, tuple[float, float | None]],
    start_date: date,
    config: NoRunConfig,
    warnings: list[str],
    period_ranges: tuple[tuple[date, date], ...] | None = None,
) -> tuple[dict[tuple[str, str, int], float], dict[tuple[str, str, int], list[str]], set[str], set[str]]:
    _require_columns(
        frame,
        "demand_orders",
        ["trace_id", "customer_id", "sku_id", "order_qty", "order_created_at", "customer_due_at"],
    )
    if frame.empty:
        raise ValueError("NO-L0 无需求订单，无法生成计划")

    grouped: dict[tuple[str, str, int], float] = {}
    traces: dict[tuple[str, str, int], list[str]] = {}
    demand_sites: set[str] = set()
    sku_scope: set[str] = set()
    unknown_sites: set[str] = set()
    unknown_skus: set[str] = set()
    overflow: list[str] = []
    in_gap: list[str] = []

    for row in frame.itertuples(index=False):
        customer = _clean_id(row.customer_id, "demand_orders.customer_id")
        sku = _clean_id(row.sku_id, "demand_orders.sku_id")
        field_prefix = f"demand_orders[{customer}/{sku}]"
        qty = _require_positive(row.order_qty, f"{field_prefix}.order_qty")
        due = _to_date(row.customer_due_at, f"{field_prefix}.customer_due_at")
        trace_id = _clean_id(row.trace_id, f"{field_prefix}.trace_id")
        if customer not in site_types:
            unknown_sites.add(customer)
        if sku not in products:
            unknown_skus.add(sku)

        if period_ranges is None:
            offset = (due - start_date).days
            if offset < 0:
                warnings.append(f"需求 {customer}/{sku} 的交期 {due} 早于计划起点 {start_date}，已归入首期")
                period = 0
            else:
                period = offset // config.period_days
                if period >= config.num_periods:
                    overflow.append(f"{customer}/{sku}@{due}")
                    continue
        else:
            if due < period_ranges[0][0]:
                warnings.append(f"需求 {customer}/{sku} 的交期 {due} 早于计划起点 {start_date}，已归入首期")
                period = 0
            elif due > period_ranges[-1][1]:
                overflow.append(f"{customer}/{sku}@{due}")
                continue
            else:
                matched = next(
                    (
                        index
                        for index, (bucket_start, bucket_end) in enumerate(period_ranges)
                        if bucket_start <= due <= bucket_end
                    ),
                    None,
                )
                if matched is None:
                    in_gap.append(f"{customer}/{sku}@{due}")
                    continue
                period = matched

        key = (customer, sku, period)
        grouped[key] = grouped.get(key, 0.0) + qty
        traces.setdefault(key, []).append(trace_id)
        demand_sites.add(customer)
        sku_scope.add(sku)

    if unknown_sites:
        raise ValueError(f"demand_orders.customer_id 引用了未登记站点：{', '.join(sorted(unknown_sites))}")
    if unknown_skus:
        raise ValueError(f"demand_orders.sku_id 引用了未登记 SKU：{', '.join(sorted(unknown_skus))}")
    if in_gap:
        raise ValueError(
            f"有 {len(in_gap)} 条需求的交期落在计划桶之间的空隙（计划桶必须连续覆盖计划期）："
            f"{'; '.join(sorted(in_gap)[:5])}"
        )
    if overflow:
        horizon = (
            f"共 {config.num_periods} 期 × {config.period_days} 天"
            if period_ranges is None
            else f"{period_ranges[0][0]} ~ {period_ranges[-1][1]} 的 {len(period_ranges)} 个计划桶"
        )
        raise ValueError(
            f"有 {len(overflow)} 条需求超出计划期（{horizon}）：{'; '.join(sorted(overflow)[:5])}"
        )
    return grouped, traces, demand_sites, sku_scope


def _read_inventories(
    frame: pd.DataFrame,
    site_types: dict[str, str],
    demand_sites: set[str],
    products: dict[str, tuple[float, float | None]],
    config: NoRunConfig,
) -> tuple[tuple[NoInventory, ...], dict[tuple[str, str], float]]:
    if frame is None or frame.empty:
        return (), {}
    _require_columns(
        frame,
        "inventory_policies",
        ["facility_id", "sku_id", "initial_on_hand", "annual_holding_rate", "stockout_penalty_cny_per_unit"],
    )

    rows: dict[tuple[str, str], NoInventory] = {}
    penalty_lookup: dict[tuple[str, str], float] = {}
    seen: set[tuple[str, str]] = set()
    missing_value_skus: set[str] = set()
    sink_with_stock: list[str] = []

    for row in frame.itertuples(index=False):
        site = _clean_id(row.facility_id, "inventory_policies.facility_id")
        sku = _clean_id(row.sku_id, "inventory_policies.sku_id")
        field_prefix = f"inventory_policies[{site}/{sku}]"
        if site not in site_types:
            raise ValueError(f"inventory_policies.facility_id 引用了未登记站点：{site}")
        if sku not in products:
            raise ValueError(f"inventory_policies.sku_id 引用了未登记 SKU：{sku}")
        key = (site, sku)
        if key in seen:
            raise ValueError(f"inventory_policies 存在重复主键：{site}/{sku}")
        seen.add(key)

        initial = _require_non_negative(row.initial_on_hand, f"{field_prefix}.initial_on_hand")
        rate = _require_non_negative(row.annual_holding_rate, f"{field_prefix}.annual_holding_rate")
        penalty = _float_or_none(
            row.stockout_penalty_cny_per_unit, f"{field_prefix}.stockout_penalty_cny_per_unit"
        )
        if penalty is not None and penalty < 0:
            raise ValueError(f"{field_prefix}.stockout_penalty_cny_per_unit 不能为负（实际 {penalty}）")
        if penalty:
            penalty_lookup[key] = penalty
        else:
            penalty = None

        if site in demand_sites:
            if initial > 0:
                sink_with_stock.append(f"{site}/{sku}")
            continue

        unit_value = products[sku][1]
        if rate > 0 and unit_value is None:
            missing_value_skus.add(sku)
            continue
        holding = rate * (unit_value or 0.0) * config.period_days / config.holding_day_count_basis
        rows[key] = NoInventory(site, sku, initial, holding, penalty)

    if sink_with_stock:
        raise ValueError(
            "需求站点存在期初库存，NO-L0 不支持需求站点持货：" + ", ".join(sorted(sink_with_stock))
        )
    if missing_value_skus:
        raise ValueError(
            "以下 SKU 缺少 products.unit_value，无法核算持货成本："
            + ", ".join(sorted(missing_value_skus))
        )
    ordered = tuple(sorted(rows.values(), key=lambda inv: (inv.site_id, inv.sku_id)))
    return ordered, penalty_lookup


# ---------------------------------------------------------------- 网络构建


def _build_arcs(
    frame: pd.DataFrame,
    site_types: dict[str, str],
    demand_sites: set[str],
    products: dict[str, tuple[float, float | None]],
    skus: tuple[str, ...],
    warnings: list[str],
) -> tuple[NoArc, ...]:
    _require_columns(frame, "transport_lanes", ["lane_id", "origin_site_id", "dest_site_id", "rate_type"])
    seen_lanes: set[str] = set()
    raw_arcs: list[NoArc] = []
    for row in frame.itertuples(index=False):
        lane_id = _clean_id(row.lane_id, "transport_lanes.lane_id")
        if lane_id in seen_lanes:
            raise ValueError(f"transport_lanes 存在重复 lane_id：{lane_id}")
        seen_lanes.add(lane_id)
        origin = _clean_id(row.origin_site_id, f"transport_lanes[{lane_id}].origin_site_id")
        dest = _clean_id(row.dest_site_id, f"transport_lanes[{lane_id}].dest_site_id")
        if origin not in site_types:
            raise ValueError(f"车道 {lane_id} 的起点引用了未登记站点：{origin}")
        if dest not in site_types:
            raise ValueError(f"车道 {lane_id} 的终点引用了未登记站点：{dest}")
        if origin == dest:
            warnings.append(f"车道 {lane_id} 起讫相同，已忽略")
            continue
        if origin in demand_sites:
            raise ValueError(f"需求站点 {origin} 存在出向车道 {lane_id}，NO-L0 不支持需求站点继续外发")
        rate_type = str(row.rate_type).strip().upper()
        costs = tuple(
            (sku, _lane_unit_cost(row, lane_id, rate_type, products[sku][0])) for sku in skus
        )
        raw_arcs.append(NoArc(lane_id, origin, dest, costs, _COST_BASIS[rate_type]))

    # 稀疏化：只保留终点可到达需求站点的车道
    can_reach_sink = set(demand_sites)
    changed = True
    while changed:
        changed = False
        for arc in raw_arcs:
            if arc.dest in can_reach_sink and arc.origin not in can_reach_sink:
                can_reach_sink.add(arc.origin)
                changed = True

    kept = sorted((arc for arc in raw_arcs if arc.dest in can_reach_sink), key=lambda arc: arc.lane_id)
    pruned = sorted(arc.lane_id for arc in raw_arcs if arc.dest not in can_reach_sink)
    if pruned:
        preview = "、".join(pruned[:10])
        more = f" 等 {len(pruned)} 条" if len(pruned) > 10 else f" 共 {len(pruned)} 条"
        warnings.append(f"已剪枝无法到达需求站点的车道：{preview}{more}")
    return tuple(kept)


def _lane_unit_cost(row: Any, lane_id: str, rate_type: str, weight: float) -> float:
    field_prefix = f"transport_lanes[{lane_id}]"
    rate_per_kg = _float_or_none(getattr(row, "rate_per_kg_cny", None), f"{field_prefix}.rate_per_kg_cny")
    fixed = _float_or_none(getattr(row, "fixed_trip_cost_cny", None), f"{field_prefix}.fixed_trip_cost_cny")
    rate_per_km = _float_or_none(getattr(row, "rate_per_km_cny", None), f"{field_prefix}.rate_per_km_cny")
    distance = _float_or_none(getattr(row, "distance_km", None), f"{field_prefix}.distance_km")
    capacity = _float_or_none(getattr(row, "capacity_weight_kg", None), f"{field_prefix}.capacity_weight_kg")

    if rate_type == "PER_KG_WITH_MIN":
        if rate_per_kg is None:
            raise ValueError(f"车道 {lane_id} 为 PER_KG_WITH_MIN，但缺少 rate_per_kg_cny")
        cost = rate_per_kg * weight
    elif rate_type in ("FIXED_PER_TRIP", "DISTANCE_AND_FIXED"):
        if capacity is None or capacity <= 0:
            raise ValueError(
                f"车道 {lane_id} 为 {rate_type}，需 capacity_weight_kg > 0 才能折算单件成本"
            )
        if rate_type == "FIXED_PER_TRIP":
            if fixed is None:
                raise ValueError(f"车道 {lane_id} 为 FIXED_PER_TRIP，但缺少 fixed_trip_cost_cny")
            cost = fixed * weight / capacity
        else:
            if fixed is None or rate_per_km is None or distance is None:
                raise ValueError(
                    f"车道 {lane_id} 为 DISTANCE_AND_FIXED，需同时提供 fixed_trip_cost_cny、"
                    "rate_per_km_cny 与 distance_km"
                )
            cost = (fixed + rate_per_km * distance) * weight / capacity
    else:
        raise ValueError(
            f"车道 {lane_id} 的 rate_type={rate_type} 不在 NO-L0 支持范围"
            f"（{' / '.join(_SUPPORTED_RATE_TYPES)}）"
        )

    if cost < 0:
        raise ValueError(f"车道 {lane_id} 折算单件成本为负（{cost}）")
    return cost


def _build_nodes(
    site_types: dict[str, str],
    arcs: tuple[NoArc, ...],
    demand_sites: set[str],
    inventories: tuple[NoInventory, ...],
) -> tuple[NoNode, ...]:
    referenced = (
        {arc.origin for arc in arcs}
        | {arc.dest for arc in arcs}
        | set(demand_sites)
        | {inv.site_id for inv in inventories}
    )
    inbound_sites = {arc.dest for arc in arcs}
    nodes: list[NoNode] = []
    for site in sorted(referenced):
        if site in demand_sites:
            role = SINK_ROLE
        elif site not in inbound_sites:
            role = SOURCE_ROLE
        else:
            role = TRANSIT_ROLE
        nodes.append(NoNode(site, site_types[site], role))
    return tuple(nodes)


def _finalize_demands(
    grouped: dict[tuple[str, str, int], float],
    traces: dict[tuple[str, str, int], list[str]],
    penalty_lookup: dict[tuple[str, str], float],
    config: NoRunConfig,
) -> tuple[NoDemand, ...]:
    demands: list[NoDemand] = []
    missing_penalty: list[str] = []
    for key in sorted(grouped):
        customer, sku, period = key
        penalty = penalty_lookup.get((customer, sku))
        if config.allow_unmet_demand and penalty is None:
            penalty = config.default_unmet_penalty_cny_per_unit
            if penalty is None:
                missing_penalty.append(f"{customer}/{sku}")
        demands.append(
            NoDemand(
                customer_id=customer,
                sku_id=sku,
                period=period,
                qty=grouped[key],
                penalty_per_unit=penalty,
                trace_ids=tuple(sorted(traces.get(key, ()))),
            )
        )
    if missing_penalty:
        raise ValueError(
            "允许缺货时必须提供缺货惩罚（inventory_policies.stockout_penalty_cny_per_unit "
            "或 default_unmet_penalty_cny_per_unit）：" + ", ".join(missing_penalty)
        )
    return tuple(demands)


def _l0_assumptions(config: NoRunConfig, nodes: tuple[NoNode, ...]) -> tuple[str, ...]:
    sources = [node.site_id for node in nodes if node.role == SOURCE_ROLE]
    if config.allow_unmet_demand:
        floor = (
            f"，服务下限 {config.min_service_level:.0%}" if config.min_service_level is not None else ""
        )
        demand_line = f"需求：允许缺货，按缺货惩罚计价{floor}。"
    else:
        demand_line = "需求：硬约束，不允许缺货。"
    return (
        f"供给：入度为 0 的非需求站点视为供给源（{', '.join(sources) or '无'}），期内供给无限且不含采购成本。",
        "运输：按单件变动成本线性计价；最低收费 min_charge_cny 与整车趟次未建模（运力池属 NO-L1）。",
        "时效：车道 transit_hours 未建模，期内发货即期内到货。",
        "容量：车道与站点容量未建模。",
        demand_line,
        _holding_assumption(config),
        "越库：CROSS_DOCK 站点按中转节点处理，允许持货并计持货成本，不强制零库存。",
    )


def _holding_assumption(config: NoRunConfig) -> str:
    """持货口径假设；默认 365 天口径下保持与 NO-L0 证据完全一致的措辞。"""
    if abs(float(config.holding_day_count_basis) - _DAYS_PER_YEAR) < 1e-9:
        return (
            f"持货：按期末库存计价，单件单期持货成本 = 年费率 × 货值 × {config.period_days} / 365；"
            "期初库存为沉没资产。"
        )
    return (
        f"持货：按期末库存计价，单件单期持货成本 = 年费率 × 货值 × {config.period_days} / "
        f"{config.holding_day_count_basis:g}（年化口径已显式配置，非默认 365）；期初库存为沉没资产。"
    )
