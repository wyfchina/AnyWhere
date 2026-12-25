"""NO 引擎中间表示（IR）：编译器产出的不可变模型输入。

NO-L0 只描述「站点—车道—需求—期初库存」四类要素，不含任何案例专属逻辑。
所有对象均为不可变 dataclass，可整体序列化为规范 JSON 并计算输入指纹，
用于结果可重复性与输入/输出证据绑定。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any

SOURCE_ROLE = "source"
TRANSIT_ROLE = "transit"
SINK_ROLE = "sink"


def _normalize(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {key: _normalize(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {str(key): _normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def canonical_json(payload: Any) -> str:
    """把任意可序列化结构转为规范 JSON（键有序、紧凑、保留中文）。"""
    return json.dumps(
        _normalize(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def canonical_sha256(payload: Any) -> str:
    """返回规范 JSON 的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class NoPeriod:
    """单个计划期。"""

    index: int
    label: str
    start_date: str
    end_date: str


@dataclass(frozen=True)
class NoNode:
    """网络节点及其在 L0 中的角色。

    role 取值：``source``（入度为 0 的供给源）、``transit``（中转/持货节点）、
    ``sink``（存在需求的站点）。
    """

    site_id: str
    site_type: str
    role: str


@dataclass(frozen=True)
class NoArc:
    """一条保留的车道（稀疏化后仍可达需求站点）。

    ``unit_costs`` 为 ``(sku_id, CNY/件)`` 元组，按 SKU 升序排列；
    ``cost_basis`` 记录单件成本的折算口径，供证据核对。
    """

    lane_id: str
    origin: str
    dest: str
    unit_costs: tuple[tuple[str, float], ...]
    cost_basis: str

    def unit_cost(self, sku_id: str) -> float:
        for sku, cost in self.unit_costs:
            if sku == sku_id:
                return float(cost)
        raise KeyError(f"车道 {self.lane_id} 未登记 SKU {sku_id} 的单件成本")


@dataclass(frozen=True)
class NoDemand:
    """按「客户站点 × SKU × 计划期」聚合后的需求。"""

    customer_id: str
    sku_id: str
    period: int
    qty: float
    penalty_per_unit: float | None = None
    trace_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class NoInventory:
    """期初库存与持货成本参数。"""

    site_id: str
    sku_id: str
    initial_on_hand: float
    holding_cost_per_unit_period: float
    stockout_penalty_per_unit: float | None = None


@dataclass(frozen=True)
class NoModelInput:
    """NO-L0 模型输入（不可变）。"""

    periods: tuple[NoPeriod, ...]
    nodes: tuple[NoNode, ...]
    arcs: tuple[NoArc, ...]
    skus: tuple[str, ...]
    demands: tuple[NoDemand, ...]
    inventories: tuple[NoInventory, ...]
    assumptions: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return _normalize(self)

    def fingerprint(self) -> str:
        return canonical_sha256(self)
