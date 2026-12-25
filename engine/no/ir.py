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

#: 为空时不参与输入指纹的 NO-L3 段（同上，保持既有证据指纹不变）
_L3_FINGERPRINT_SECTIONS: tuple[str, ...] = (
    "business_rules",
    "tariffs",
    "piecewise_rates",
    "revenue_rates",
    "safety_stock_targets",
    "outage_windows",
    "planning_buckets",
    "carbon_factors",
)

#: NO-L3 声明式业务规则类型（与 ``engine.schema_registry.NO_L3_RULE_TYPES`` 同源）
RULE_TYPE_MOQ = "MOQ"
RULE_TYPE_SINGLE_SOURCE = "SINGLE_SOURCE"
RULE_TYPE_SHARE_BOUNDS = "SHARE_BOUNDS"
RULE_TYPE_CARBON_CAP = "CARBON_CAP"
RULE_TYPE_WORKING_CAPITAL_CAP = "WORKING_CAPITAL_CAP"
RULE_TYPE_SHARED_CAPACITY_CAP = "SHARED_CAPACITY_CAP"
NO_L3_RULE_TYPES: tuple[str, ...] = (
    RULE_TYPE_MOQ,
    RULE_TYPE_SINGLE_SOURCE,
    RULE_TYPE_SHARE_BOUNDS,
    RULE_TYPE_CARBON_CAP,
    RULE_TYPE_WORKING_CAPITAL_CAP,
    RULE_TYPE_SHARED_CAPACITY_CAP,
)

#: 关税计税基数：AUTO=设施间按单位成本、对客户按售价；COST / PRICE 为显式覆盖
TAX_BASE_AUTO = "AUTO"
TAX_BASE_COST = "COST"
TAX_BASE_PRICE = "PRICE"
NO_L3_TAX_BASES: tuple[str, ...] = (TAX_BASE_AUTO, TAX_BASE_COST, TAX_BASE_PRICE)

#: 分段费率类型
RATE_KIND_TIERED = "TIERED_RATE"
RATE_KIND_VOLUME_DISCOUNT = "VOLUME_DISCOUNT"
NO_L3_RATE_KINDS: tuple[str, ...] = (RATE_KIND_TIERED, RATE_KIND_VOLUME_DISCOUNT)

#: 分段费率作用域
RATE_SCOPE_LANE = "LANE"
RATE_SCOPE_POOL = "POOL"
RATE_SCOPE_SITE = "SITE"
RATE_SCOPE_CUSTOMER = "CUSTOMER"
NO_L3_RATE_SCOPES: tuple[str, ...] = (
    RATE_SCOPE_LANE,
    RATE_SCOPE_POOL,
    RATE_SCOPE_SITE,
    RATE_SCOPE_CUSTOMER,
)

#: 停线/停供事件作用对象
OUTAGE_TARGET_LINE = "LINE"
OUTAGE_TARGET_SUPPLIER = "SUPPLIER"
OUTAGE_TARGET_SITE = "SITE"
OUTAGE_TARGET_LANE = "LANE"
NO_L3_OUTAGE_TARGETS: tuple[str, ...] = (
    OUTAGE_TARGET_LINE,
    OUTAGE_TARGET_SUPPLIER,
    OUTAGE_TARGET_SITE,
    OUTAGE_TARGET_LANE,
)

#: 计划时间桶类型
BUCKET_TYPE_WEEK = "WEEK"
BUCKET_TYPE_MONTH = "MONTH"
NO_L3_BUCKET_TYPES: tuple[str, ...] = (BUCKET_TYPE_WEEK, BUCKET_TYPE_MONTH)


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
class NoBusinessRule:
    """声明式业务规则（NO-L3）：由 ``custom_constraints`` 按 ``rule_type`` 解释。

    参数列按规则类型解释，未使用的列留空：

    * ``MOQ``：``site_ids``（供应/生产站点）+ ``sku_ids`` + ``min_qty``；
    * ``SINGLE_SOURCE``：``customer_ids`` + ``sku_ids``（每个客户单品只能由一个上游站点满足）；
    * ``SHARE_BOUNDS``：``site_ids``（份额分子站点组）+ ``sku_ids`` + ``min_share`` / ``max_share``；
    * ``CARBON_CAP`` / ``WORKING_CAPITAL_CAP``：``max_value`` + ``cap_unit``（作用域为空表示全网）；
    * ``SHARED_CAPACITY_CAP``：``pool_id`` + ``min_qty`` / ``max_qty``（多方式共享运力上限）。
    """

    rule_id: str
    rule_type: str
    enabled: bool = True
    period_from: str | None = None
    period_to: str | None = None
    site_ids: tuple[str, ...] = ()
    sku_ids: tuple[str, ...] = ()
    customer_ids: tuple[str, ...] = ()
    pool_id: str | None = None
    min_qty: float | None = None
    max_qty: float | None = None
    min_share: float | None = None
    max_share: float | None = None
    max_value: float | None = None
    cap_unit: str | None = None
    description: str = ""


@dataclass(frozen=True)
class NoTariff:
    """关税（NO-L3）：``COMPOUND = ad_valorem × tax_base + fixed_per_unit``。

    ``from_scope`` / ``to_scope`` 可为站点编码、站点组名或位置编码（``*`` 表示全部）；
    作用域展开由编译器完成，模块只接收展开后的站点对。
    """

    tariff_id: str
    from_scope: str
    to_scope: str
    sku_id: str | None = None
    tariff_type: str = "COMPOUND"
    ad_valorem: float = 0.0
    fixed_per_unit: float = 0.0
    tax_base: str = TAX_BASE_AUTO
    period_from: str | None = None
    period_to: str | None = None
    description: str = ""


@dataclass(frozen=True)
class NoPiecewiseRate:
    """分段阶梯费率 / 量价折扣（NO-L3）：区间左闭右开，``tier_to=None`` 表示无上限。"""

    rate_id: str
    rate_kind: str
    scope_type: str
    scope_id: str
    sku_id: str | None = None
    period_from: str | None = None
    period_to: str | None = None
    tier_from: float = 0.0
    tier_to: float | None = None
    unit_rate: float | None = None
    discount_rate: float | None = None
    fixed_fee: float = 0.0
    description: str = ""


@dataclass(frozen=True)
class NoRevenueRate:
    """收入单价（NO-L3）：收入 = 送达量 × 售价；单位成本沿用 ``NoSkuSpec.unit_value_cny``。"""

    rate_id: str
    sku_id: str
    selling_price: float
    customer_id: str | None = None
    period_from: str | None = None
    period_to: str | None = None
    description: str = ""


@dataclass(frozen=True)
class NoSafetyStockTarget:
    """安全库存软约束（NO-L3）：期末库存低于 ``min_qty`` 的缺口按 ``penalty_per_unit`` 计罚金。"""

    target_id: str
    site_id: str
    sku_id: str
    min_qty: float
    penalty_per_unit: float = 0.0
    period: str | None = None
    description: str = ""


@dataclass(frozen=True)
class NoOutageWindow:
    """停线/停供事件窗口（NO-L3）：期间范围内按 ``capacity_factor`` 折减目标对象可用能力。"""

    event_id: str
    target_type: str
    target_id: str
    period_from: str
    period_to: str
    capacity_factor: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class NoPlanningBucket:
    """计划时间桶（NO-L3）：支持周桶与月桶混合；``parent_bucket_id`` 把周桶归属到月桶。"""

    bucket_id: str
    bucket_type: str
    start_date: str
    end_date: str
    sequence: int
    parent_bucket_id: str | None = None


@dataclass(frozen=True)
class NoCarbonFactor:
    """车道碳排因子（NO-L3）：碳排 = 流量 × (每件固定 + 每件每公里 × 距离)。

    ``distance_km`` 为该车道的计费距离；登记了 ``kg_co2e_per_unit_km`` 却缺少距离时，
    约束引擎显式失败（不静默按 0 计）。
    """

    factor_id: str
    lane_id: str
    sku_id: str | None = None
    kg_co2e_per_unit: float = 0.0
    kg_co2e_per_unit_km: float = 0.0
    distance_km: float | None = None
    description: str = ""


@dataclass(frozen=True)
class NoModelInput:
    """NO 模型输入（不可变）。

    L0 只使用前七项；L1 追加制造/采购/库容/运力/滚动稳定性要素（默认为空，L0 行为不变）；
    L2 追加站点选址属性、资产数量约束与离散仓容分档；
    L3 追加声明式业务规则、关税、分段费率、收入、安全库存、事件窗口、时间桶与碳排因子
    （默认为空，L0/L1/L2 行为与指纹不变）。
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
    business_rules: tuple[NoBusinessRule, ...] = ()
    tariffs: tuple[NoTariff, ...] = ()
    piecewise_rates: tuple[NoPiecewiseRate, ...] = ()
    revenue_rates: tuple[NoRevenueRate, ...] = ()
    safety_stock_targets: tuple[NoSafetyStockTarget, ...] = ()
    outage_windows: tuple[NoOutageWindow, ...] = ()
    planning_buckets: tuple[NoPlanningBucket, ...] = ()
    carbon_factors: tuple[NoCarbonFactor, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return _normalize(self)

    def fingerprint(self) -> str:
        """输入指纹。

        L2 / L3 各段为空时从规范化载荷中剔除，保证 NO-L0/NO-L1 的既有证据指纹逐字节不变；
        一旦登记了对应要素，指纹自然随之变化（证据按新指纹绑定）。
        """
        payload = self.to_dict()
        for key in (*_L2_FINGERPRINT_SECTIONS, *_L3_FINGERPRINT_SECTIONS):
            if not payload.get(key):
                payload.pop(key, None)
        return canonical_sha256(payload)
