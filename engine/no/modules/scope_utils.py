"""NO 模块共用的作用域解析工具。

L3 的两个模块（声明式约束、分段费率）都需要把「运力池」解析成车道集合，口径必须一致，
因此抽到本模块，避免两处各写一份导致口径漂移。
"""

from __future__ import annotations

import json

from engine.no.ir import NoModelInput


def resolve_scope(ir: NoModelInput, scope: str, owner: str) -> tuple[str, ...]:
    """把作用域解析为站点编码元组；``*`` 表示全部站点，无法解析时显式失败。"""
    text = str(scope).strip()
    if text == "*":
        return tuple(node.site_id for node in ir.nodes)
    known = {node.site_id for node in ir.nodes}
    if text in known:
        return (text,)
    raise ValueError(
        f"{owner} 的作用域 {text} 无法解析为站点编码"
        "（站点组/位置编码需由编译器在编译期展开成站点编码）"
    )


def period_indices(
    ir: NoModelInput, period_from: str | None, period_to: str | None, owner: str
) -> tuple[int, ...]:
    """把「期间标签区间」解析成 NO 期间序号元组（含端点；留空表示首期 / 末期）。"""
    labels = {period.label: period.index for period in ir.periods}
    start = labels.get(str(period_from).strip()) if period_from else min(labels.values())
    end = labels.get(str(period_to).strip()) if period_to else max(labels.values())
    if start is None or end is None:
        raise ValueError(f"{owner} 的期间范围无法映射到 NO 期间标签：{period_from} ~ {period_to}")
    if start > end:
        raise ValueError(f"{owner} 的期间范围非法：{period_from} ~ {period_to}")
    return tuple(range(start, end + 1))


def resolve_pool_lanes(ir: NoModelInput, pool_id: str, owner: str) -> tuple[str, ...]:
    """把运力池解析成车道编码元组。

    解析顺序：``pool.scope`` 中的车道编码列表（JSON 数组或逗号分隔）优先；
    其次按「起点 = ``origin_site_id`` 且终点 = ``dest_site_or_region``」匹配车道。
    两种方式都解析不出车道时显式失败，不静默返回空集。
    """
    pool = next((item for item in ir.transport_pools if item.pool_id == pool_id), None)
    if pool is None:
        raise ValueError(f"{owner} 引用了未登记的运力池 {pool_id}")
    known = {arc.lane_id for arc in ir.arcs}
    scope = str(pool.scope or "").strip()
    lanes: tuple[str, ...] = ()
    if scope:
        try:
            parsed = json.loads(scope)
            candidates = [str(item) for item in parsed] if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            candidates = [item.strip() for item in scope.split(",") if item.strip()]
        lanes = tuple(lane for lane in candidates if lane in known)
    if not lanes:
        lanes = tuple(
            arc.lane_id
            for arc in ir.arcs
            if arc.origin == pool.origin_site_id and arc.dest == pool.dest_site_or_region
        )
    if not lanes:
        raise ValueError(
            f"{owner} 的运力池 {pool_id} 无法解析出任何车道"
            "（既没有 lane 列表，起点/终点也不匹配任何车道）"
        )
    return lanes
