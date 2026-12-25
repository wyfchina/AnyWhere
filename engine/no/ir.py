"""NO 引擎中间表示（IR）：编译器产出的不可变模型输入。

NO-L0 只描述「站点—车道—需求—期初库存」四类要素，不含任何案例专属逻辑；
NO-L1 追加制造/采购/仓储/运力/滚动稳定性要素，NO-L2 追加站点选址属性、资产数量约束与离散仓容分档。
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

INCLUDE_FACILITY = "INCLUDE"
CONSIDER_FACILITY = "CONSIDER"
EXCLUDE_FACILITY = "EXCLUDE"
FACILITY_INCLUSION_TYPES: tuple[str, ...] = (
    INCLUDE_FACILITY,
    CONSIDER_FACILITY,
    EXCLUDE_FACILITY,
)

#: 为空时不参与输入指纹的 NO-L2 段（保持 L0/L1 既有证据指纹不变）
_L2_FINGERPRINT_SECTIONS: tuple[str, ...] = ("facilities", "assets_constraints", "capacity_tiers")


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
class NoSkuSpec:
    """SKU 主数据（L1 托盘折算与货值口径）。"""

    sku_id: str
    units_per_pallet: float
    unit_value_cny: float


@dataclass(frozen=True)
class NoBomLink:
    """BOM 单耗：每生产 1 件 ``parent_sku`` 消耗 ``qty_per_parent`` 件 ``component_sku``。"""

    parent_sku: str
    component_sku: str
    qty_per_parent: float


@dataclass(frozen=True)
class NoManufacturingEdge:
    """制造资质边（Deny by Default：只有登记的产线×SKU 才允许生产）。"""

    factory_id: str
    line_id: str
    sku_id: str
    rate_units_per_hour: float
    processing_cost_cny_per_unit: float
    yield_rate: float = 1.0
    role: str = "PRIMARY"
    priority_rank: int = 1


@dataclass(frozen=True)
class NoSupplyEdge:
    """供应边：供应商向工厂供应原料的采购通道。"""

    edge_id: str
    supplier_id: str
    factory_id: str
    raw_sku_id: str
    unit_cost_cny: float
    role: str = "PRIMARY"
    priority_rank: int = 1
    max_period_capacity_qty: float | None = None


@dataclass(frozen=True)
class NoLine:
    """产线与班次阶梯参数。

    ``period_effective_cap_ratio`` 为期间专属有效产能系数 ``(期间标签, 系数)``；
    某期间没有专属行时回退到 ``effective_cap_ratio``（对应 ``production_shift_tiers`` 的 DEFAULT 行）。
    ``hours_per_shift_month`` 缺失（None）时按 5 天工作制由 ``capacity_damping`` 推导。
    """

    line_id: str
    factory_id: str
    base_shifts: int
    max_shifts: int
    hours_per_shift_month: float | None
    effective_cap_ratio: float
    extra_shift_fixed_cost_cny: float
    max_overtime_hours: float
    overtime_cost_cny_per_hour: float
    subcontract_allowed: bool
    subcontract_max_units: float
    subcontract_premium_cny_per_unit: float
    daily_shift_hours: float | None = None
    workdays_per_week: float | None = None
    period_effective_cap_ratio: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class NoWarehouse:
    """仓库库容、吞吐与溢流外租参数。"""

    site_id: str
    max_storage_pallets: float
    intra_month_peak_factor: float
    max_inbound_pallets: float
    max_outbound_pallets: float
    inbound_cost_cny_per_pallet: float
    outbound_cost_cny_per_pallet: float
    overflow_max_pallets: float
    overflow_cost_cny_per_pallet: float


@dataclass(frozen=True)
class NoTransportPool:
    """运力池：长协固定运力 + 现货外协运力（按托盘计价）。"""

    pool_id: str
    scope: str
    origin_site_id: str
    dest_site_or_region: str
    contract_capacity_pallets: float
    contract_cost_cny_per_pallet: float
    spot_max_pallets: float
    spot_cost_cny_per_pallet: float
    avg_pallet_utilization: float


@dataclass(frozen=True)
class NoFirmOrder:
    """锁定期已确认工单。"""

    line_id: str
    sku_id: str
    period_label: str
    qty: float
    hard_lock: bool = True


@dataclass(frozen=True)
class NoPreviousBaseline:
    """上期已批准计划基线（滚动冻结与防抖动用）。

    ``production_qty`` 键为 ``line_id|sku_id|period_label``，
    ``shipment_qty`` 键为 ``origin|dest|sku_id|period_label``。
    """

    plan_id: str
    production_qty: tuple[tuple[str, float], ...] = ()
    shipment_qty: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True)
class NoFacility:
    """站点选址属性（NO-L2）：三态纳入、初始开闭与一次性/按日费用。

    ``inclusion_type`` 取值见 :data:`FACILITY_INCLUSION_TYPES`：
    ``INCLUDE`` 强制开启、``CONSIDER`` 由模型决定开闭、``EXCLUDE`` 强制关闭。
    未在 IR 中登记的站点视为常开，不参与开闭决策。
    """

    site_id: str
    inclusion_type: str = INCLUDE_FACILITY
    initially_open: bool = True
    initial_cost_cny: float = 0.0
    closing_cost_cny: float = 0.0
    other_cost_cny_per_day: float = 0.0


@dataclass(frozen=True)
class NoAssetsConstraint:
    """资产数量约束：期间范围内某站点组开启设施总数落在 [min_open, max_open]。

    ``period_from`` / ``period_to`` 为期间标签（含端点）；``None`` 表示首期 / 末期。
    ``max_open=None`` 表示不设上限。
    """

    constraint_id: str
    group_name: str
    site_ids: tuple[str, ...]
    min_open: int = 0
    max_open: int | None = None
    period_from: str | None = None
    period_to: str | None = None


@dataclass(frozen=True)
class NoCapacityTier:
    """离散仓容分档（NO-L2 一等公民）：选中某档即生效该档容量上限。

    ``capex_cny`` 在档位首次生效当期计提一次；``maintenance_cny_per_period`` 按生效期间计提。
    """

    site_id: str
    tier_name: str
    capacity_pallets: float
    capex_cny: float = 0.0
    maintenance_cny_per_period: float = 0.0


@dataclass(frozen=True)
class NoModelInput:
    """NO 模型输入（不可变）。

    L0 只使用前七项；L1 追加制造/采购/库容/运力/滚动稳定性要素（默认为空，L0 行为不变）；
    L2 追加站点选址属性、资产数量约束与离散仓容分档（默认为空，L0/L1 行为与指纹不变）。
    """

    periods: tuple[NoPeriod, ...]
    nodes: tuple[NoNode, ...]
    arcs: tuple[NoArc, ...]
    skus: tuple[str, ...]
    demands: tuple[NoDemand, ...]
    inventories: tuple[NoInventory, ...]
    assumptions: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    sku_specs: tuple[NoSkuSpec, ...] = ()
    bom_links: tuple[NoBomLink, ...] = ()
    manufacturing_edges: tuple[NoManufacturingEdge, ...] = ()
    supply_edges: tuple[NoSupplyEdge, ...] = ()
    lines: tuple[NoLine, ...] = ()
    warehouses: tuple[NoWarehouse, ...] = ()
    transport_pools: tuple[NoTransportPool, ...] = ()
    firm_orders: tuple[NoFirmOrder, ...] = ()
    previous_baseline: NoPreviousBaseline | None = None
    facilities: tuple[NoFacility, ...] = ()
    assets_constraints: tuple[NoAssetsConstraint, ...] = ()
    capacity_tiers: tuple[NoCapacityTier, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return _normalize(self)

    def fingerprint(self) -> str:
        """输入指纹。

        L2 三段为空时从规范化载荷中剔除，保证 NO-L0/NO-L1 的既有证据指纹逐字节不变；
        一旦登记了 L2 要素，指纹自然随之变化（证据按新指纹绑定）。
        """
        payload = self.to_dict()
        for key in _L2_FINGERPRINT_SECTIONS:
            if not payload.get(key):
                payload.pop(key, None)
        return canonical_sha256(payload)
