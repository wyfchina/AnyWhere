"""NO-L3 端到端全路径还原与成本/毛利归因器（确定性后处理，不进求解器）。

按 ``docs/no-first-architecture-v2.md`` §8.2B 默认产出 4 张标准视图：

1. ``path_detail``：**不限三段**的全路径明细（每条路径一行，``hops`` 与 ``legs`` 为 JSON 数组）；
2. ``gross_margin``：精简毛利表（Source → Destination × Product）；
3. ``product_profitability``：按产品盈利汇总；
4. ``destination_profitability``：按客户/目的地盈利汇总。

还原口径（确定性、可复现，对齐 ALX ``Cost to Serve Table`` 实测口径）：

* 路径分解按「节点流入比例」逐层回溯：需求站点的送达量按入向车道流量比例拆分，
  上游节点再按其入向车道比例拆分，直到没有入向车道的源点；出现环时停止并显式留痕。
* **跳（leg）归因规则**：一条跳 = ``origin → dest``。运输、关税、客户关税按「路径量 × 该车道单位费率」
  归因到该跳；**节点级成本归因到该节点的出向跳**（ALX 实测：``Cost to Serve, leg II`` 含 Point I 的
  ``Carrying / Other Cost``，``leg I`` 含源点侧 ``Supply Cost``）；目的地节点没有出向跳，其节点级成本
  不归因（存在时写入 ``notes``）。
* 节点级成本分摊基数：与 SKU 相关的科目（持货、自产）按「路径量 ÷ 该节点当期该 SKU 流出量」；
  **固定运营费按「路径托盘量 ÷ 该节点当期托盘流出量」**（托盘量 = 件数 ÷ ``units_per_pallet``，
  IR 未登记该换算时回退为件数并在 ``notes`` 留痕）；开办/关闭费、出入库装卸费按
  「路径量 ÷ 该节点当期全部流出量」；**采购成本按「路径量 ÷ 该采购弧当期该原料 SKU 流出量」**
  归因到该采购弧所在的跳（结果表缺 ``raw_sku_id``、或该原料 SKU 在该弧当期无流量时，按该弧
  剩余采购额与剩余流量回退，保证采购总额守恒）。
* **供应商起点直供采购**（``direct_supply_procurement``，S5 起）：按 ``(origin, dest, sku_id, period)``
  归因到该弧所在的跳（纯分销网络即首跳 ``leg I``），分摊基数与采购一致（路径量 ÷ 该弧当期该 SKU
  流出量）；同一键已由 ``purchase`` 表逐原料归因时不再叠加（避免重复计费），并在 ``notes`` 留痕。
* 节点流出量不足以覆盖需求（期初库存消耗）时，差额归入 ``期初库存`` 伪源点，不静默丢弃。
* 结果表中不存在的成本科目不臆造：对应列按 0 归因并写入 ``notes``；罚金没有按路径的结果表，
  统一不归因（``notes`` 留痕）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import pandas as pd

from engine.no.contracts import NoPlanResult
from engine.no.ir import SINK_ROLE, NoModelInput

_TOLERANCE = 1e-9
INVENTORY_SOURCE = "期初库存"

_LEG_COST_KEYS = (
    "transport_cost_cny",
    "tariff_cny",
    "customer_tariff_cny",
    "carrying_cost_cny",
    "production_cost_cny",
    "purchase_cost_cny",
    "other_cost_cny",
    "initial_cost_cny",
    "closing_cost_cny",
    "inbound_cost_cny",
    "outbound_cost_cny",
)

PATH_DETAIL_COLUMNS = [
    "path_id",
    "customer_id",
    "sku_id",
    "period",
    "hop_count",
    "source",
    "destination",
    "hops",
    "legs",
    "qty",
    "transport_cost_cny",
    "tariff_cny",
    "customer_tariff_cny",
    "carrying_cost_cny",
    "production_cost_cny",
    "purchase_cost_cny",
    "other_cost_cny",
    "initial_cost_cny",
    "closing_cost_cny",
    "inbound_cost_cny",
    "outbound_cost_cny",
    "cost_to_serve_cny",
    "revenue_cny",
    "profit_cny",
]
GROSS_MARGIN_COLUMNS = [
    "source",
    "destination",
    "sku_id",
    "qty",
    "revenue_cny",
    "cost_to_serve_cny",
    "profit_cny",
    "margin_rate",
]
PRODUCT_COLUMNS = [
    "sku_id",
    "qty",
    "revenue_cny",
    "cost_to_serve_cny",
    "profit_cny",
    "margin_rate",
]
DESTINATION_COLUMNS = [
    "destination",
    "qty",
    "revenue_cny",
    "cost_to_serve_cny",
    "profit_cny",
    "margin_rate",
]


@dataclass(frozen=True)
class PathReconstruction:
    """全路径还原结果：4 张标准视图 + 口径留痕。"""

    path_detail: pd.DataFrame
    gross_margin: pd.DataFrame
    product_profitability: pd.DataFrame
    destination_profitability: pd.DataFrame
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class _CostBook:
    """归因用的成本与流量查表（全部来自结果表明细或 IR 声明值）。"""

    arcs: dict[tuple[str, str], str]
    unit_cost: dict[tuple[str, str], float]
    duty: dict[tuple[str, str, str], tuple[float, float]]
    carrying: dict[tuple[str, str, str], float] = field(default_factory=dict)
    production: dict[tuple[str, str, str], float] = field(default_factory=dict)
    purchase: dict[tuple[str, str, str], float] = field(default_factory=dict)
    purchase_by_raw: dict[tuple[str, str, str, str], float] = field(default_factory=dict)
    purchase_residual: dict[tuple[str, str, str], float] = field(default_factory=dict)
    purchase_residual_basis: dict[tuple[str, str], float] = field(default_factory=dict)
    #: 供应商起点直供采购成本，按 ``(origin, dest, sku_id, period)`` 归因到该弧所在的跳
    direct_supply: dict[tuple[str, str, str, str], float] = field(default_factory=dict)
    other: dict[tuple[str, str], float] = field(default_factory=dict)
    initial: dict[tuple[str, str], float] = field(default_factory=dict)
    closing: dict[tuple[str, str], float] = field(default_factory=dict)
    inbound: dict[tuple[str, str], float] = field(default_factory=dict)
    outbound: dict[tuple[str, str], float] = field(default_factory=dict)
    sku_outflow: dict[tuple[str, str, str], float] = field(default_factory=dict)
    site_outflow: dict[tuple[str, str], float] = field(default_factory=dict)
    site_inflow: dict[tuple[str, str], float] = field(default_factory=dict)
    site_pallet_outflow: dict[tuple[str, str], float] = field(default_factory=dict)
    pallet_factor: dict[str, float] = field(default_factory=dict)
    lane_outflow: dict[tuple[str, str], float] = field(default_factory=dict)
    lane_sku_outflow: dict[tuple[str, str, str], float] = field(default_factory=dict)
    prices: dict[tuple[str, str], float] = field(default_factory=dict)


def _empty(columns: list[str]) -> pd.DataFrame:
    return pd.DataFrame(columns=columns)


def _share(cost: float, qty: float, basis: float) -> float:
    """按分摊基数取路径份额；基数为 0 时不归因（避免除零与凭空分摊）。"""
    if cost <= _TOLERANCE or basis <= _TOLERANCE or qty <= _TOLERANCE:
        return 0.0
    return float(cost) * float(qty) / float(basis)


def _sum_by(
    frame: pd.DataFrame | None,
    keys: list[str],
    value: str,
) -> dict[tuple[str, ...], float]:
    """把结果表按 keys 汇总成查表；表缺失或列缺失时返回空字典。"""
    if frame is None or frame.empty or not set([*keys, value]).issubset(frame.columns):
        return {}
    totals: dict[tuple[str, ...], float] = {}
    for row in frame.to_dict("records"):
        key = tuple(str(row[item]) for item in keys)
        totals[key] = totals.get(key, 0.0) + float(row[value])
    return totals


def _pallet_factors(
    model_input: NoModelInput,
    flow_qty: dict[tuple[str, str, str], float],
    notes: list[str],
) -> dict[str, float]:
    """SKU → 每件托盘数（件数 ÷ ``units_per_pallet``）。

    IR 未给全流量涉及 SKU 的 ``units_per_pallet`` 时，整体回退为件数基数并留痕，
    避免「部分 SKU 按托盘、部分按件数」混用分母。
    """
    units_per_pallet = {
        str(spec.sku_id): float(spec.units_per_pallet)
        for spec in model_input.sku_specs
        if float(spec.units_per_pallet) > 0.0
    }
    flow_skus = {sku for (_, sku, _) in flow_qty}
    if flow_skus.issubset(units_per_pallet):
        return {sku: 1.0 / units_per_pallet[sku] for sku in flow_skus}
    notes.append("IR 未登记 units_per_pallet：站点级固定运营费按件数分摊（回退）")
    return {sku: 1.0 for sku in flow_skus}


def _build_cost_book(
    model_input: NoModelInput,
    result: NoPlanResult,
    flow_qty: dict[tuple[str, str, str], float],
    notes: list[str],
) -> _CostBook:
    flows = result.tables["flows"]
    unit_cost: dict[tuple[str, str], float] = {}
    for row in flows.to_dict("records"):
        unit_cost[(str(row["lane_id"]), str(row["sku_id"]))] = float(row["unit_cost_cny"])

    duty: dict[tuple[str, str, str], tuple[float, float]] = {}
    tariffs = result.tables.get("tariffs")
    if tariffs is not None and not tariffs.empty:
        for row in tariffs.to_dict("records"):
            key = (str(row["lane_id"]), str(row["sku_id"]), str(row["period"]))
            per_unit = float(row["duty_per_unit_cny"])
            current = duty.get(key, (0.0, 0.0))
            if str(row["account"]) == "客户关税":
                duty[key] = (current[0], per_unit)
            else:
                duty[key] = (per_unit, current[1])
    else:
        notes.append("结果包没有 tariffs 明细：关税与客户关税按 0 归因")

    arcs = {(arc.origin, arc.dest): arc.lane_id for arc in model_input.arcs}
    lane_endpoints = {arc.lane_id: (arc.origin, arc.dest) for arc in model_input.arcs}
    pallet_factor = _pallet_factors(model_input, flow_qty, notes)
    sku_outflow: dict[tuple[str, str, str], float] = {}
    site_outflow: dict[tuple[str, str], float] = {}
    site_inflow: dict[tuple[str, str], float] = {}
    site_pallet_outflow: dict[tuple[str, str], float] = {}
    lane_outflow: dict[tuple[str, str], float] = {}
    for (lane, sku, period), qty in flow_qty.items():
        lane_outflow[(lane, period)] = lane_outflow.get((lane, period), 0.0) + qty
        endpoints = lane_endpoints.get(lane)
        if endpoints is None:
            continue
        origin, dest = endpoints
        sku_outflow[(origin, sku, period)] = sku_outflow.get((origin, sku, period), 0.0) + qty
        site_outflow[(origin, period)] = site_outflow.get((origin, period), 0.0) + qty
        site_pallet_outflow[(origin, period)] = (
            site_pallet_outflow.get((origin, period), 0.0) + qty * pallet_factor.get(sku, 1.0)
        )
        site_inflow[(dest, period)] = site_inflow.get((dest, period), 0.0) + qty

    carrying = {
        (key[0], key[1], key[2]): value
        for key, value in _sum_by(
            result.tables.get("inventory"), ["site_id", "sku_id", "period"], "holding_cost_cny"
        ).items()
    }
    if not carrying:
        notes.append("结果包没有 inventory 明细：持货成本按 0 归因")

    production = {
        (key[0], key[1], key[2]): value
        for key, value in _sum_by(
            result.tables.get("production"), ["factory_id", "sku_id", "period"], "cost_cny"
        ).items()
    }
    if not production:
        notes.append("结果包没有 production 明细：自产成本按 0 归因")

    purchase_frame = result.tables.get("purchase")
    purchase = {
        (key[0], key[1], key[2]): value
        for key, value in _sum_by(
            purchase_frame, ["supplier_id", "factory_id", "period"], "cost_cny"
        ).items()
    }
    if not purchase:
        notes.append("结果包没有 purchase 明细：采购成本按 0 归因")

    # 采购按 raw_sku_id 逐 SKU 归因：只有「该弧当期确有该原料 SKU 流量」的采购行才逐 SKU 分摊，
    # 其余采购额留在该弧剩余额里按剩余流量回退，保证采购总额守恒（结果表缺 raw_sku_id 时
    # purchase_by_raw 为空，行为与逐 SKU 归因前完全一致）。
    purchase_by_raw = {
        (key[0], key[1], key[2], key[3]): value
        for key, value in _sum_by(
            purchase_frame, ["supplier_id", "factory_id", "raw_sku_id", "period"], "cost_cny"
        ).items()
    }
    matched_raw_cost: dict[tuple[str, str], float] = {}
    matched_raw_skus: dict[tuple[str, str], set[str]] = {}
    for (supplier, factory, raw_sku, period), cost in purchase_by_raw.items():
        lane = arcs.get((supplier, factory))
        if lane is None or flow_qty.get((lane, raw_sku, period), 0.0) <= _TOLERANCE:
            continue
        matched_raw_skus.setdefault((lane, period), set()).add(raw_sku)
        matched_raw_cost[(lane, period)] = matched_raw_cost.get((lane, period), 0.0) + cost
    purchase_residual: dict[tuple[str, str, str], float] = {}
    purchase_residual_basis: dict[tuple[str, str], float] = {}
    for (origin, dest, period), total in purchase.items():
        lane = arcs.get((origin, dest))
        if lane is None:
            continue
        matched = matched_raw_skus.get((lane, period), set())
        purchase_residual[(origin, dest, period)] = total - matched_raw_cost.get((lane, period), 0.0)
        purchase_residual_basis[(lane, period)] = lane_outflow.get((lane, period), 0.0) - sum(
            flow_qty.get((lane, sku, period), 0.0) for sku in matched
        )

    # 供应商起点直供采购（S5）：按 (origin, dest, sku, period) 归因到该弧所在的跳；
    # 与 purchase 表同键（已逐原料归因）时不再叠加，避免重复计费。
    direct_supply: dict[tuple[str, str, str, str], float] = {}
    direct_frame = result.tables.get("direct_supply_procurement")
    if (
        direct_frame is not None
        and not direct_frame.empty
        and {"lane_id", "sku_id", "period", "cost_cny"}.issubset(direct_frame.columns)
    ):
        for row in direct_frame.to_dict("records"):
            endpoints = lane_endpoints.get(str(row["lane_id"]))
            if endpoints is None:
                continue
            key = (endpoints[0], endpoints[1], str(row["sku_id"]), str(row["period"]))
            direct_supply[key] = direct_supply.get(key, 0.0) + float(row["cost_cny"])
        overlapped = sorted(key for key in direct_supply if key in purchase_by_raw)
        if overlapped:
            for key in overlapped:
                direct_supply.pop(key, None)
            notes.append(
                f"direct_supply_procurement 有 {len(overlapped)} 个 (起点, 终点, SKU, 期间) "
                "已由 purchase 表逐原料归因，为避免重复计费不再叠加直供采购成本"
            )

    other = {
        (key[0], key[1]): value
        for key, value in _sum_by(
            result.tables.get("other_costs"), ["site_id", "period"], "other_cost_per_period_cny"
        ).items()
    }
    if not other:
        notes.append("结果包没有 other_costs 明细：固定运营费按 0 归因")

    state = result.tables.get("site_state")
    initial = {
        (key[0], key[1]): value
        for key, value in _sum_by(state, ["site_id", "period"], "initial_cost_cny").items()
    }
    closing = {
        (key[0], key[1]): value
        for key, value in _sum_by(state, ["site_id", "period"], "closing_cost_cny").items()
    }
    if not initial and not closing:
        notes.append("结果包没有 site_state 明细：开办费与关闭费按 0 归因")

    warehouse = result.tables.get("warehouse_load")
    inbound = {
        (key[0], key[1]): value
        for key, value in _sum_by(warehouse, ["site_id", "period"], "inbound_cost_cny").items()
    }
    outbound = {
        (key[0], key[1]): value
        for key, value in _sum_by(warehouse, ["site_id", "period"], "outbound_cost_cny").items()
    }
    if not inbound and not outbound:
        notes.append("结果包没有 warehouse_load 明细：出入库装卸费按 0 归因")

    notes.append("罚金没有按路径的结果表明细，全路径视图不归因罚金")

    prices: dict[tuple[str, str], float] = {}
    for rate in model_input.revenue_rates:
        prices[(rate.sku_id, rate.customer_id or "*")] = float(rate.selling_price)
    if not prices:
        notes.append("IR 未登记收入单价：收入与毛利按 0 归因")

    return _CostBook(
        arcs=arcs,
        unit_cost=unit_cost,
        duty=duty,
        carrying=carrying,
        production=production,
        purchase=purchase,
        purchase_by_raw=purchase_by_raw,
        purchase_residual=purchase_residual,
        purchase_residual_basis=purchase_residual_basis,
        direct_supply=direct_supply,
        other=other,
        initial=initial,
        closing=closing,
        inbound=inbound,
        outbound=outbound,
        sku_outflow=sku_outflow,
        site_outflow=site_outflow,
        site_inflow=site_inflow,
        site_pallet_outflow=site_pallet_outflow,
        pallet_factor=pallet_factor,
        lane_outflow=lane_outflow,
        lane_sku_outflow=dict(flow_qty),
        prices=prices,
    )


def reconstruct_paths(model_input: NoModelInput, result: NoPlanResult) -> PathReconstruction:
    """把已求解的流量网络还原成端到端全路径，并归因成本与毛利。"""
    notes: list[str] = []
    flows = result.tables.get("flows")
    if flows is None or flows.empty:
        return PathReconstruction(
            _empty(PATH_DETAIL_COLUMNS),
            _empty(GROSS_MARGIN_COLUMNS),
            _empty(PRODUCT_COLUMNS),
            _empty(DESTINATION_COLUMNS),
            ("结果包缺少 flows 明细，无法还原路径",),
        )

    flow_qty: dict[tuple[str, str, str], float] = {}
    for row in flows.to_dict("records"):
        qty = float(row["qty"])
        if qty > _TOLERANCE:
            flow_qty[(str(row["lane_id"]), str(row["sku_id"]), str(row["period"]))] = qty

    book = _build_cost_book(model_input, result, flow_qty, notes)

    periods = {period.label: period.index for period in model_input.periods}
    sinks = [node.site_id for node in model_input.nodes if node.role == SINK_ROLE]
    inbound_arcs: dict[str, list[tuple[str, str]]] = {}
    for arc in model_input.arcs:
        inbound_arcs.setdefault(arc.dest, []).append((arc.lane_id, arc.origin))

    rows: list[dict[str, object]] = []
    path_counter = 0
    dropped_destination_cost = False
    for period_label in sorted(periods, key=lambda label: periods[label]):
        for sku in model_input.skus:
            for customer in sinks:
                delivered = sum(
                    flow_qty.get((lane, sku, period_label), 0.0)
                    for lane, _ in inbound_arcs.get(customer, [])
                )
                if delivered <= _TOLERANCE:
                    continue
                paths = _decompose(
                    customer, sku, period_label, delivered, inbound_arcs, flow_qty, notes
                )
                for hops, qty in paths:
                    path_counter += 1
                    row, dropped = _attribute(
                        path_counter, customer, sku, period_label, hops, qty, book
                    )
                    dropped_destination_cost = dropped_destination_cost or dropped
                    rows.append(row)

    if dropped_destination_cost:
        notes.append("目的地节点没有出向跳，其节点级成本（持货/运营/开办/关闭/装卸）未归因到任何跳")

    detail = pd.DataFrame(rows, columns=PATH_DETAIL_COLUMNS)
    return PathReconstruction(
        path_detail=detail,
        gross_margin=_aggregate(detail, ["source", "destination", "sku_id"], GROSS_MARGIN_COLUMNS),
        product_profitability=_aggregate(detail, ["sku_id"], PRODUCT_COLUMNS),
        destination_profitability=_aggregate(detail, ["destination"], DESTINATION_COLUMNS),
        notes=tuple(notes),
    )


def _decompose(
    customer: str,
    sku: str,
    period: str,
    delivered: float,
    inbound: dict[str, list[tuple[str, str]]],
    flow_qty: dict[tuple[str, str, str], float],
    notes: list[str],
) -> list[tuple[list[str], float]]:
    """按入向流量比例逐层回溯，返回（节点序列, 量）列表；出现环时停止并留痕。"""
    results: list[tuple[list[str], float]] = []

    def walk(node: str, qty: float, tail: list[str], seen: set[str]) -> None:
        if node in seen:
            notes.append(f"{period} 期 {sku} 在 {node} 出现流量环，路径在此截断")
            results.append(([node, *reversed(tail)], qty))
            return
        arcs = [
            (lane, origin)
            for lane, origin in inbound.get(node, [])
            if flow_qty.get((lane, sku, period), 0.0) > _TOLERANCE
        ]
        if not arcs:
            results.append(([node, *reversed(tail)], qty))
            return
        total = sum(flow_qty[(lane, sku, period)] for lane, _ in arcs)
        for lane, origin in arcs:
            share = flow_qty[(lane, sku, period)] / total
            walk(origin, qty * share, [*tail, node], seen | {node})

    walk(customer, delivered, [], set())
    return results


def _attribute(
    path_id: int,
    customer: str,
    sku: str,
    period: str,
    hops: list[str],
    qty: float,
    book: _CostBook,
) -> tuple[dict[str, object], bool]:
    """把一条路径的成本拆到各跳；返回（明细行, 是否丢弃了目的地节点成本）。"""
    legs: list[dict[str, object]] = []
    for origin, dest in zip(hops, hops[1:], strict=False):
        lane = book.arcs.get((origin, dest))
        leg: dict[str, object] = {"origin": origin, "dest": dest, "lane_id": lane or ""}
        for key in _LEG_COST_KEYS:
            leg[key] = 0.0
        if lane is not None:
            leg["transport_cost_cny"] = qty * book.unit_cost.get((lane, sku), 0.0)
            base, customer_base = book.duty.get((lane, sku, period), (0.0, 0.0))
            leg["tariff_cny"] = qty * base
            leg["customer_tariff_cny"] = qty * customer_base
            raw_cost = book.purchase_by_raw.get((origin, dest, sku, period))
            if raw_cost is None:
                leg["purchase_cost_cny"] = _share(
                    book.purchase_residual.get((origin, dest, period), 0.0),
                    qty,
                    book.purchase_residual_basis.get((lane, period), 0.0),
                )
            else:
                leg["purchase_cost_cny"] = _share(
                    raw_cost, qty, book.lane_sku_outflow.get((lane, sku, period), 0.0)
                )
            direct_cost = book.direct_supply.get((origin, dest, sku, period))
            if direct_cost is not None:
                leg["purchase_cost_cny"] = float(leg["purchase_cost_cny"]) + _share(
                    direct_cost, qty, book.lane_sku_outflow.get((lane, sku, period), 0.0)
                )
        sku_basis = book.sku_outflow.get((origin, sku, period), 0.0)
        leg["carrying_cost_cny"] = _share(
            book.carrying.get((origin, sku, period), 0.0), qty, sku_basis
        )
        leg["production_cost_cny"] = _share(
            book.production.get((origin, sku, period), 0.0), qty, sku_basis
        )
        site_basis = book.site_outflow.get((origin, period), 0.0)
        leg["other_cost_cny"] = _share(
            book.other.get((origin, period), 0.0),
            qty * book.pallet_factor.get(sku, 1.0),
            book.site_pallet_outflow.get((origin, period), 0.0),
        )
        leg["initial_cost_cny"] = _share(book.initial.get((origin, period), 0.0), qty, site_basis)
        leg["closing_cost_cny"] = _share(book.closing.get((origin, period), 0.0), qty, site_basis)
        leg["outbound_cost_cny"] = _share(book.outbound.get((origin, period), 0.0), qty, site_basis)
        leg["inbound_cost_cny"] = _share(
            book.inbound.get((dest, period), 0.0), qty, book.site_inflow.get((dest, period), 0.0)
        )
        leg["cost_to_serve_cny"] = sum(float(leg[key]) for key in _LEG_COST_KEYS)
        legs.append(leg)

    dropped = _destination_has_cost(hops[-1], sku, period, book) if hops else False

    row: dict[str, object] = {
        "path_id": path_id,
        "customer_id": customer,
        "sku_id": sku,
        "period": period,
        "hop_count": max(len(hops) - 1, 0),
        "source": hops[0],
        "destination": hops[-1],
        "hops": json.dumps(hops, ensure_ascii=False),
        "legs": json.dumps(legs, ensure_ascii=False),
        "qty": qty,
    }
    cost_to_serve = 0.0
    for key in _LEG_COST_KEYS:
        total = sum(float(leg[key]) for leg in legs)
        row[key] = total
        cost_to_serve += total
    price = book.prices.get((sku, customer), book.prices.get((sku, "*"), 0.0))
    revenue = qty * price
    row["cost_to_serve_cny"] = cost_to_serve
    row["revenue_cny"] = revenue
    row["profit_cny"] = revenue - cost_to_serve
    return row, dropped


def _destination_has_cost(site: str, sku: str, period: str, book: _CostBook) -> bool:
    """目的地节点是否存在未归因的节点级成本（用于 notes 留痕）。"""
    return any(
        abs(value) > _TOLERANCE
        for value in (
            book.carrying.get((site, sku, period), 0.0),
            book.production.get((site, sku, period), 0.0),
            book.other.get((site, period), 0.0),
            book.initial.get((site, period), 0.0),
            book.closing.get((site, period), 0.0),
            book.outbound.get((site, period), 0.0),
        )
    )


def _aggregate(detail: pd.DataFrame, keys: list[str], columns: list[str]) -> pd.DataFrame:
    if detail.empty:
        return _empty(columns)
    grouped = (
        detail.groupby(keys, dropna=False, as_index=False)[
            ["qty", "revenue_cny", "cost_to_serve_cny", "profit_cny"]
        ]
        .sum()
        .reset_index(drop=True)
    )
    grouped["margin_rate"] = grouped.apply(
        lambda row: float(row["profit_cny"]) / float(row["revenue_cny"])
        if float(row["revenue_cny"]) > _TOLERANCE
        else 0.0,
        axis=1,
    )
    return grouped[columns]
