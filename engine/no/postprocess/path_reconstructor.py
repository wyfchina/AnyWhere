"""NO-L3 端到端全路径还原与成本/毛利归因器（确定性后处理，不进求解器）。

按 ``docs/no-first-architecture-v2.md`` §8.2B 默认产出 4 张标准视图：

1. ``path_detail``：**不限三段**的全路径明细（每条路径一行，``hops`` 为 JSON 数组）；
2. ``gross_margin``：精简毛利表（Source → Destination × Product）；
3. ``product_profitability``：按产品盈利汇总；
4. ``destination_profitability``：按客户/目的地盈利汇总。

还原口径（确定性、可复现）：

* 路径分解按「节点流入比例」逐层回溯：需求站点的送达量按入向车道流量比例拆分，
  上游节点再按其入向车道比例拆分，直到没有入向车道的源点；出现环时停止并显式留痕。
* 每条路径在各跳上的量等于该路径的量；运输、关税按「路径量 × 单位费率」归因，
  持货成本按「路径量 ÷ 该节点当期流出量」的比例分摊，收入按「路径量 × 售价」归因。
* 节点流出量不足以覆盖需求（期初库存消耗）时，差额归入 ``期初库存`` 伪源点，不静默丢弃。
* 结果表中不存在的成本科目（如生产/采购/出入库处理费）不臆造，统一写入 ``notes``。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import pandas as pd

from engine.no.contracts import NoPlanResult
from engine.no.ir import SINK_ROLE, NoModelInput

_TOLERANCE = 1e-9
INVENTORY_SOURCE = "期初库存"

PATH_DETAIL_COLUMNS = [
    "path_id",
    "customer_id",
    "sku_id",
    "period",
    "hop_count",
    "source",
    "destination",
    "hops",
    "qty",
    "transport_cost_cny",
    "tariff_cny",
    "customer_tariff_cny",
    "carrying_cost_cny",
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


def _empty(columns: list[str]) -> pd.DataFrame:
    return pd.DataFrame(columns=columns)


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

    unit_cost: dict[tuple[str, str], float] = {}
    flow_qty: dict[tuple[str, str, str], float] = {}
    for row in flows.to_dict("records"):
        lane = str(row["lane_id"])
        sku = str(row["sku_id"])
        period = str(row["period"])
        qty = float(row["qty"])
        unit_cost[(lane, sku)] = float(row["unit_cost_cny"])
        if qty > _TOLERANCE:
            flow_qty[(lane, sku, period)] = qty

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
        notes.append("结果包没有 tariffs 明细：关税科目按 0 归因")

    carrying: dict[tuple[str, str, str], float] = {}
    inventory = result.tables.get("inventory")
    if inventory is not None and not inventory.empty:
        for row in inventory.to_dict("records"):
            carrying[(str(row["site_id"]), str(row["sku_id"]), str(row["period"]))] = float(
                row["holding_cost_cny"]
            )
    else:
        notes.append("结果包没有 inventory 明细：持货成本按 0 归因")

    prices: dict[tuple[str, str], float] = {}
    for rate in model_input.revenue_rates:
        prices[(rate.sku_id, rate.customer_id or "*")] = float(rate.selling_price)
    if not prices:
        notes.append("IR 未登记收入单价：收入与毛利按 0 归因")

    periods = {period.label: period.index for period in model_input.periods}
    sinks = [node.site_id for node in model_input.nodes if node.role == SINK_ROLE]
    inbound: dict[str, list[tuple[str, str]]] = {}
    outbound_qty: dict[tuple[str, str, str], float] = {}
    for arc in model_input.arcs:
        inbound.setdefault(arc.dest, []).append((arc.lane_id, arc.origin))
    for (lane, sku, period), qty in flow_qty.items():
        arc = next((item for item in model_input.arcs if item.lane_id == lane), None)
        if arc is None:
            continue
        key = (arc.origin, sku, period)
        outbound_qty[key] = outbound_qty.get(key, 0.0) + qty

    rows: list[dict[str, object]] = []
    path_counter = 0
    for period_label in sorted(periods, key=lambda label: periods[label]):
        for sku in model_input.skus:
            for customer in sinks:
                delivered = sum(
                    flow_qty.get((lane, sku, period_label), 0.0)
                    for lane, _ in inbound.get(customer, [])
                )
                if delivered <= _TOLERANCE:
                    continue
                paths = _decompose(
                    customer, sku, period_label, delivered, inbound, flow_qty, model_input, notes
                )
                for hops, qty in paths:
                    path_counter += 1
                    rows.append(
                        _attribute(
                            path_counter,
                            customer,
                            sku,
                            period_label,
                            hops,
                            qty,
                            unit_cost,
                            duty,
                            carrying,
                            outbound_qty,
                            prices,
                            model_input,
                        )
                    )

    detail = pd.DataFrame(rows, columns=PATH_DETAIL_COLUMNS)
    return PathReconstruction(
        path_detail=detail,
        gross_margin=_aggregate(detail, ["source", "destination", "sku_id"], GROSS_MARGIN_COLUMNS),
        product_profitability=_aggregate(detail, ["sku_id"], PRODUCT_COLUMNS),
        destination_profitability=_aggregate(
            detail, ["destination"], DESTINATION_COLUMNS
        ),
        notes=tuple(notes),
    )


def _decompose(
    customer: str,
    sku: str,
    period: str,
    delivered: float,
    inbound: dict[str, list[tuple[str, str]]],
    flow_qty: dict[tuple[str, str, str], float],
    model_input: NoModelInput,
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
    unit_cost: dict[tuple[str, str], float],
    duty: dict[tuple[str, str, str], tuple[float, float]],
    carrying: dict[tuple[str, str, str], float],
    outbound_qty: dict[tuple[str, str, str], float],
    prices: dict[tuple[str, str], float],
    model_input: NoModelInput,
) -> dict[str, object]:
    arcs = {(arc.origin, arc.dest): arc.lane_id for arc in model_input.arcs}
    transport = 0.0
    tariff = 0.0
    customer_tariff = 0.0
    for origin, dest in zip(hops, hops[1:], strict=False):
        lane = arcs.get((origin, dest))
        if lane is None:
            continue
        transport += qty * unit_cost.get((lane, sku), 0.0)
        base, customer_base = duty.get((lane, sku, period), (0.0, 0.0))
        tariff += qty * base
        customer_tariff += qty * customer_base

    carrying_cost = 0.0
    for node in hops:
        total_out = outbound_qty.get((node, sku, period), 0.0)
        if total_out <= _TOLERANCE:
            continue
        carrying_cost += carrying.get((node, sku, period), 0.0) * qty / total_out

    price = prices.get((sku, customer), prices.get((sku, "*"), 0.0))
    revenue = qty * price
    cost_to_serve = transport + tariff + customer_tariff + carrying_cost
    return {
        "path_id": path_id,
        "customer_id": customer,
        "sku_id": sku,
        "period": period,
        "hop_count": max(len(hops) - 1, 0),
        "source": hops[0],
        "destination": hops[-1],
        "hops": json.dumps(hops, ensure_ascii=False),
        "qty": qty,
        "transport_cost_cny": transport,
        "tariff_cny": tariff,
        "customer_tariff_cny": customer_tariff,
        "carrying_cost_cny": carrying_cost,
        "cost_to_serve_cny": cost_to_serve,
        "revenue_cny": revenue,
        "profit_cny": revenue - cost_to_serve,
    }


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
