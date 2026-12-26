"""Anylo 规范字段模型（canonical field model）——P3.1 唯一业务规则定义来源。

职责边界（见 ``docs/p3-input-experience-handoff.md`` §2.1、``docs/input-experience-spec.md`` §4.1）：

- 本模块**只声明规则**，不执行校验、不读写数据、不依赖任何第三方库（仅标准库）。
- 统一校验服务（``engine/validation_service.py``）**只读取本模块并执行规则**，
  不得维护第二份规则定义；执行层发现规则缺失或不可执行时只能提出登记请求，不得就地硬编码。
- ORM（``engine/storage/models.py``）、Pydantic 契约（``engine/contracts.py`` 等）、
  ``CaseBundle`` 列定义与 Excel 工作簿结构一律降级为**持久化或交换映射**，不得另立运行时业务规则。
- ``docs/data-dictionary.md`` 是业务语义来源；本模块是可执行载体，二者不一致时以字典为准并登记差异。

覆盖范围（2026-12-20 确认 Q1-A / Q2-A）：首期只覆盖**站点、产品、客户订单、运输车道、库存策略、情景参数**；
未纳入首期的实体只在 :data:`DEFERRED_ENTITIES` 登记映射，字段模型与规则迁移列第二批。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# ---------------------------------------------------------------------------
# 严重级别（阻断语义见 handoff §2.2）
# ---------------------------------------------------------------------------
ERROR = "ERROR"  # 阻断保存、确认与运行
WARNING = "WARNING"  # 不阻断，但必须展示并留痕
INFO = "INFO"  # 仅提示
SEVERITIES: tuple[str, ...] = (ERROR, WARNING, INFO)


# ---------------------------------------------------------------------------
# 稳定错误码（code 稳定；严重级别由具体规则声明，缺省取本表默认值）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ErrorCodeSpec:
    """稳定错误码定义。"""

    code: str
    default_severity: str
    message: str
    hint: str = ""


ERROR_CODES: dict[str, ErrorCodeSpec] = {
    "E_REQUIRED": ErrorCodeSpec("E_REQUIRED", ERROR, "必填字段为空"),
    "E_TYPE": ErrorCodeSpec("E_TYPE", ERROR, "值类型不合法"),
    "E_ENUM": ErrorCodeSpec("E_ENUM", ERROR, "值不在允许的枚举范围内"),
    "E_RANGE": ErrorCodeSpec("E_RANGE", ERROR, "数值超出允许范围"),
    "E_FORMAT": ErrorCodeSpec("E_FORMAT", ERROR, "值格式不符合要求"),
    "E_TIMEZONE": ErrorCodeSpec(
        "E_TIMEZONE",
        ERROR,
        "时区不是有效的 IANA 时区标识",
        "使用 IANA 时区标识，如 Asia/Shanghai、UTC",
    ),
    "E_DUPLICATE_KEY": ErrorCodeSpec("E_DUPLICATE_KEY", ERROR, "主键/唯一键重复"),
    "E_FK_NOT_FOUND": ErrorCodeSpec("E_FK_NOT_FOUND", ERROR, "外键引用的记录不存在"),
    "E_CROSS_FIELD": ErrorCodeSpec("E_CROSS_FIELD", ERROR, "跨字段约束不满足"),
    "E_CONDITIONAL": ErrorCodeSpec("E_CONDITIONAL", ERROR, "条件约束不满足"),
    "E_LEGACY_RULE": ErrorCodeSpec(
        "E_LEGACY_RULE",
        ERROR,
        "遗留校验器规则命中（未纳入首期规范字段模型的实体）",
        "该实体的规则迁移列第二批；如需纳入请提交登记请求",
    ),
    "I_UNKNOWN_FIELD": ErrorCodeSpec(
        "I_UNKNOWN_FIELD",
        INFO,
        "字段未在规范字段模型中登记，已忽略",
        "如需支持该字段，请提交规则登记请求",
    ),
}


# ---------------------------------------------------------------------------
# 规则数据结构（纯声明）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FieldRule:
    """单字段规则声明。"""

    name: str
    display_name: str
    dtype: str = "string"  # string | int | float | bool | datetime | json | number_map | object_list
    required: bool = True
    unit: str | None = None
    enum: tuple[str, ...] | None = None
    ge: float | None = None
    gt: float | None = None
    le: float | None = None
    lt: float | None = None
    pattern: str | None = None
    pattern_hint: str = ""
    references: str | None = None  # "table.field"
    key: bool = False
    editable: bool = True
    default: Any = None
    has_default: bool = False
    description: str = ""
    severity: str = ERROR
    item_table: str | None = None  # object_list 元素的规则表名
    # 声明式校验器标识（如 iana_timezone）；规则定义在本模块，执行在统一校验服务
    validator: str | None = None

    @property
    def nullable(self) -> bool:
        return not self.required

    @property
    def legacy_type(self) -> str:
        """兼容既有前端/接口的粗粒度类型（int / float / string）。"""
        if self.dtype == "int":
            return "int"
        if self.dtype == "float":
            return "float"
        return "string"


@dataclass(frozen=True)
class CrossFieldRule:
    """跨字段比较规则：``left`` 必须 ``>=`` ``right``（数值或日期时间）。"""

    code: str
    left: str
    right: str
    message: str
    hint: str = ""
    severity: str = ERROR


@dataclass(frozen=True)
class ConditionalRule:
    """条件规则：当 ``when_field`` 取值等于 ``when_equals`` 时，``then_field`` 必须满足阈值或取值集合。"""

    code: str
    when_field: str
    when_equals: Any
    then_field: str
    message: str
    hint: str = ""
    then_gt: float | None = None
    then_ge: float | None = None
    then_le: float | None = None
    then_lt: float | None = None
    #: 取值集合约束（4.2-3 新增）：``then_field`` 非空时取值必须属于该集合；
    #: 与数值阈值互斥（同时声明时以 ``then_in`` 为准），空值仍由必填规则判定。
    then_in: tuple[str, ...] | None = None
    severity: str = WARNING


@dataclass(frozen=True)
class TableRule:
    """表级（或对象级）规则声明。"""

    name: str
    display_name: str
    entity: str
    kind: str = "table"  # table | object | object_item
    fields: tuple[FieldRule, ...] = ()
    key_fields: tuple[str, ...] = ()
    cross_field_rules: tuple[CrossFieldRule, ...] = ()
    conditional_rules: tuple[ConditionalRule, ...] = ()
    description: str = ""
    source: str = ""

    def field_map(self) -> dict[str, FieldRule]:
        return {f.name: f for f in self.fields}


# ---------------------------------------------------------------------------
# 首期已批准范围：站点 / 产品 / 运输车道 / 库存策略 / 客户订单 / 情景参数
# 规则来源：docs/data-dictionary.md §2.1–§2.3（语义权威）+ 评审确认（2026-12-20）
# ---------------------------------------------------------------------------
SITES = TableRule(
    name="sites",
    display_name="站点主数据",
    entity="站点",
    key_fields=("site_id",),
    source="data-dictionary §2.1；ORM sites 表列集合",
    description="定义供应商、工厂、分拨仓、越库点与客户节点及其地理坐标",
    fields=(
        FieldRule(
            "site_id",
            "站点编码",
            description="节点唯一编码（业务主键，如 S001 / F001 / D001）",
            key=True,
        ),
        FieldRule("site_name", "站点名称", description="直观业务名称"),
        FieldRule(
            "site_type",
            "站点类型",
            enum=("SUPPLIER", "FACTORY", "DC", "CROSS_DOCK", "CUSTOMER"),
            description="节点角色",
        ),
        FieldRule("latitude", "纬度", dtype="float", unit="°", ge=-90.0, le=90.0, description="地理纬度（GIS 与 LMO 必需）"),
        FieldRule("longitude", "经度", dtype="float", unit="°", ge=-180.0, le=180.0, description="地理经度"),
        FieldRule(
            "timezone",
            "时区",
            validator="iana_timezone",
            description="IANA 时区标识（如 Asia/Shanghai、UTC）；由统一校验服务按本机 IANA 时区库校验",
        ),
        FieldRule(
            "open_hours_json",
            "营业时间 JSON",
            dtype="json",
            required=False,
            description="分作业类型营业时间窗，必须是合法 JSON",
        ),
        FieldRule("dock_gates_count", "装卸月台数", dtype="int", required=False, ge=0.0, description="月台门数量（LMO 月台约束）"),
        FieldRule("city", "城市", required=False, description="城市（持久化扩展列，字典未定义业务规则）"),
        FieldRule("region", "区域", required=False, description="区域（持久化扩展列，字典未定义业务规则）"),
        FieldRule("country", "国家", required=False, description="国家（持久化扩展列，字典未定义业务规则）"),
    ),
)

PRODUCTS = TableRule(
    name="products",
    display_name="物料主数据",
    entity="产品",
    key_fields=("sku_id",),
    source="data-dictionary §2.2；ORM products 表列集合",
    description="定义成品/原料编码、计量单位、重量体积、托盘换算与货值",
    fields=(
        FieldRule("sku_id", "物料编码", description="产品/物料唯一编码", key=True),
        FieldRule("sku_name", "物料名称", description="业务名称"),
        FieldRule("product_family", "物料组", description="产品族/换型家族（换型矩阵分组与聚合）"),
        FieldRule(
            "base_unit",
            "基准计量单位",
            enum=("pcs", "kg", "m3", "pallet"),
            description="基准计量单位",
        ),
        FieldRule("unit_weight_kg", "单件重量", dtype="float", unit="kg", gt=0.0, description="单件毛重（FTL 载重折算与吨公里计费）"),
        FieldRule("unit_volume_m3", "单件体积", dtype="float", unit="m³", gt=0.0, description="单件体积（车厢容积约束）"),
        FieldRule("units_per_pallet", "每托盘件数", dtype="float", unit="件/托盘", gt=0.0, description="托盘换算系数"),
        FieldRule("unit_value", "单件货值", dtype="float", unit="CNY", required=False, ge=0.0, description="标准成本/货值"),
    ),
)

TRANSPORT_LANES = TableRule(
    name="transport_lanes",
    display_name="运输通道与运价",
    entity="运输车道",
    key_fields=("lane_id",),
    source="ORM transport_lanes 表列集合；枚举与格式来自 Excel 列注释与案例数据；非负约束来自 data-dictionary 强制校验红线 2",
    description="定义站间运距、车型载重、时效、截单时间及计费标准",
    fields=(
        FieldRule("lane_id", "运输通道编码", description="运输通道唯一编码", key=True),
        FieldRule("origin_site_id", "起点站点", references="sites.site_id", description="起点站点编码（须存在于 sites）"),
        FieldRule("dest_site_id", "终点站点", references="sites.site_id", description="终点站点编码（须存在于 sites）"),
        FieldRule(
            "transport_mode",
            "运输方式",
            enum=("FTL", "LTL", "VAN", "RAIL", "PARCEL"),
            description="运输方式",
        ),
        FieldRule("vehicle_type", "车型", description="车型标识"),
        FieldRule(
            "rate_type",
            "计费方式",
            enum=("PER_KG_WITH_MIN", "FIXED_PER_TRIP", "DISTANCE_AND_FIXED"),
            description="计费方式",
        ),
        FieldRule("distance_km", "公路里程", dtype="float", unit="km", ge=0.0, description="公路里程"),
        FieldRule("capacity_weight_kg", "载重上限", dtype="float", unit="kg", ge=0.0, description="车辆载重上限"),
        FieldRule("capacity_volume_m3", "容积上限", dtype="float", unit="m³", ge=0.0, description="车辆容积上限"),
        FieldRule("capacity_pallets", "托盘位上限", dtype="float", unit="托盘", ge=0.0, description="车辆托盘位上限"),
        FieldRule("min_charge_cny", "最低收费", dtype="float", unit="CNY", ge=0.0, description="单票最低收费"),
        FieldRule("fixed_trip_cost_cny", "单程固定费", dtype="float", unit="CNY", ge=0.0, description="单程固定成本"),
        FieldRule("rate_per_km_cny", "每公里费率", dtype="float", unit="CNY/km", ge=0.0, description="里程费率"),
        FieldRule("rate_per_kg_cny", "每公斤费率", dtype="float", unit="CNY/kg", ge=0.0, description="重量费率"),
        FieldRule("transit_hours", "在途时长", dtype="float", unit="小时", ge=0.0, description="在途时长"),
        FieldRule(
            "cutoff_time_hhmm",
            "截单时刻",
            pattern=r"^([01]?\d|2[0-3]):[0-5]\d$",
            pattern_hint="HH:MM（00:00–23:59）",
            description="每日截单时刻",
        ),
    ),
    conditional_rules=(
        ConditionalRule(
            code="E_CONDITIONAL",
            when_field="transport_mode",
            when_equals="FTL",
            then_field="capacity_weight_kg",
            then_gt=0.0,
            severity=ERROR,
            message="FTL 通道载重上限为 0，无法支撑载重折算与吨公里计费",
            hint="data-dictionary 强制校验红线 2 要求 FTL 流向具备合法非零车辆容量；2026-12-20 决策由 WARNING 升级为 ERROR，阻断保存、确认与运行",
        ),
    ),
)

INVENTORY_POLICIES = TableRule(
    name="inventory_policies",
    display_name="库存策略",
    entity="库存策略",
    key_fields=("facility_id", "sku_id"),
    source="ORM inventory_policies 表列集合；上下限关系来自 data-dictionary 与既有体检口径",
    description="定义各节点 SKU 的期初库存、安全库存 s、上限 S 与持货费率",
    fields=(
        FieldRule("facility_id", "设施站点", references="sites.site_id", description="设施站点编码（须存在于 sites）", key=True),
        FieldRule("sku_id", "物料编码", references="products.sku_id", description="物料编码（须存在于 products）", key=True),
        FieldRule("initial_on_hand", "期初库存", dtype="float", unit="件", ge=0.0, description="期初可用库存"),
        FieldRule("safety_stock_s", "安全库存 s", dtype="float", unit="件", ge=0.0, description="再订货点 / 安全库存"),
        FieldRule("target_max_S", "目标上限 S", dtype="float", unit="件", ge=0.0, description="目标库存上限（须 >= safety_stock_s）"),
        FieldRule("annual_holding_rate", "年持货费率", dtype="float", unit="比率", ge=0.0, description="年持货费率（如 0.18）"),
        FieldRule(
            "stockout_penalty_cny_per_unit",
            "缺货损失单价",
            dtype="float",
            unit="CNY/件",
            ge=0.0,
            description="单位缺货损失",
        ),
    ),
    cross_field_rules=(
        CrossFieldRule(
            code="E_CROSS_FIELD",
            left="target_max_S",
            right="safety_stock_s",
            message="目标上限 S 不得小于安全库存 s（target_max_S < safety_stock_s）",
            hint="(s, S) 策略要求 S >= s",
        ),
    ),
)

DEMAND_ORDERS = TableRule(
    name="demand_orders",
    display_name="客户需求订单",
    entity="客户订单",
    key_fields=("trace_id",),
    source="data-dictionary §2.3 orders_trace（场景表为同一实体的持久化映射，缺 scenario_id 列）",
    description="定义客户 SKU 需求数量、下单时间与期望交期",
    fields=(
        FieldRule("trace_id", "订单追溯号", description="全链路唯一溯源 ID", key=True),
        FieldRule("customer_id", "客户编码", references="sites.site_id", description="最终客户节点（须存在于 sites）"),
        FieldRule("sku_id", "物料编码", references="products.sku_id", description="需求物料（须存在于 products）"),
        FieldRule("order_qty", "订单数量", dtype="float", unit="件", gt=0.0, description="原始需求数量（base_unit）"),
        FieldRule("order_created_at", "下单时间", dtype="datetime", description="需求产生时刻（ISO-8601）"),
        FieldRule("customer_due_at", "期望交期", dtype="datetime", description="客户期望交付截止时间（须不早于下单时间）"),
    ),
    cross_field_rules=(
        CrossFieldRule(
            code="E_CROSS_FIELD",
            left="customer_due_at",
            right="order_created_at",
            message="期望交期不得早于下单时间（customer_due_at < order_created_at）",
            hint="data-dictionary §2.3 要求 customer_due_at >= order_created_at",
        ),
    ),
)

SCENARIO_OVERLAY = TableRule(
    name="scenario_overlay",
    display_name="情景参数",
    entity="情景参数",
    kind="object",
    source="engine/scenario_loader.ScenarioOverlay（Pydantic 为映射载体，规则以本表为准）",
    description="轻量场景补丁：需求乘子、库存乘子、换型乘子、事件、费用与 CO₂ 系数",
    fields=(
        FieldRule("scenario_id", "情景编号", description="情景唯一编号"),
        FieldRule("description", "情景说明", required=False, default="", has_default=True, description="情景说明"),
        FieldRule(
            "period_demand_multipliers",
            "分期需求乘子",
            dtype="number_map",
            required=False,
            default={},
            has_default=True,
            description="按期间的需求乘子（值必须为数字）",
        ),
        FieldRule(
            "inventory_multipliers",
            "库存缩放规则",
            dtype="object_list",
            required=False,
            default=[],
            has_default=True,
            item_table="scenario_overlay.inventory_scale_rule",
            description="按节点/物料维度缩放库存策略的补丁规则",
        ),
        FieldRule(
            "changeover_time_multiplier",
            "换型时间乘子",
            dtype="float",
            required=False,
            default=1.0,
            has_default=True,
            gt=0.0,
            description="换型时间缩放系数",
        ),
        FieldRule(
            "facility_expenses_mode",
            "费用合并方式",
            required=False,
            default="append",
            has_default=True,
            enum=("append", "replace"),
            description="情景费用与案例费用的合并方式",
        ),
        FieldRule(
            "facility_expenses",
            "情景费用",
            dtype="object_list",
            required=False,
            default=[],
            has_default=True,
            item_table="scenario_overlay.facility_expense_spec",
            description="情景追加/替换的站点费用",
        ),
        FieldRule(
            "events",
            "情景事件",
            dtype="object_list",
            required=False,
            default=[],
            has_default=True,
            item_table="scenario_overlay.event_spec",
            description="情景风险与扰动事件",
        ),
        FieldRule(
            "path_co2_per_unit",
            "路径 CO₂ 系数",
            dtype="number_map",
            required=False,
            default={},
            has_default=True,
            description="按路径的 CO₂ 系数（值必须为数字）",
        ),
    ),
)

SCENARIO_OVERLAY_INVENTORY_SCALE_RULE = TableRule(
    name="scenario_overlay.inventory_scale_rule",
    display_name="库存缩放规则项",
    entity="情景参数",
    kind="object_item",
    source="engine/scenario_loader.InventoryScaleRule",
    description="库存缩放规则项",
    fields=(
        FieldRule("site_type", "站点类型", required=False, description="按站点类型匹配（可空）"),
        FieldRule("facility_id", "设施站点", required=False, description="按站点匹配（可空）"),
        FieldRule("sku_family", "物料组", required=False, description="按物料组匹配（可空）"),
        FieldRule("sku_id", "物料编码", required=False, description="按物料匹配（可空）"),
        FieldRule("safety_stock_multiplier", "安全库存乘子", dtype="float", required=False, default=1.0, has_default=True, gt=0.0),
        FieldRule("target_max_multiplier", "上限乘子", dtype="float", required=False, default=1.0, has_default=True, gt=0.0),
        FieldRule("initial_on_hand_multiplier", "期初库存乘子", dtype="float", required=False, default=1.0, has_default=True, gt=0.0),
    ),
)

SCENARIO_OVERLAY_EVENT_SPEC = TableRule(
    name="scenario_overlay.event_spec",
    display_name="情景事件项",
    entity="情景参数",
    kind="object_item",
    source="engine/scenario_loader.EventSpec",
    description="情景风险与扰动事件项",
    fields=(
        FieldRule("event_id", "事件编号", description="事件唯一编号"),
        FieldRule("name", "事件名称", description="事件名称"),
        FieldRule(
            "event_type",
            "事件类型",
            enum=("FacilityStateChange", "DemandCoefficient", "PathStateChange"),
            description="事件类型",
        ),
        FieldRule("target_kind", "目标类别", description="目标对象类别"),
        FieldRule("target_object", "目标对象", description="目标对象编码"),
        FieldRule("new_state", "新状态", required=False, description="设施/路径新状态"),
        FieldRule("coefficient", "系数", dtype="float", required=False, description="需求系数等"),
        FieldRule(
            "occurrence_type",
            "发生方式",
            required=False,
            default="Date",
            has_default=True,
            enum=("Date", "Delay", "Random"),
            description="发生方式",
        ),
        FieldRule("occurrence_at", "发生时间", dtype="datetime", required=False, description="发生时刻"),
        FieldRule("end_at", "结束时间", dtype="datetime", required=False, description="结束时刻"),
        FieldRule("delay_days", "延迟天数", dtype="float", required=False, description="延迟天数"),
        FieldRule("trigger", "触发条件", required=False, description="触发条件"),
        FieldRule(
            "probability",
            "发生概率",
            dtype="float",
            required=False,
            default=1.0,
            has_default=True,
            ge=0.0,
            le=1.0,
            description="发生概率",
        ),
    ),
)

SCENARIO_OVERLAY_FACILITY_EXPENSE_SPEC = TableRule(
    name="scenario_overlay.facility_expense_spec",
    display_name="情景费用项",
    entity="情景参数",
    kind="object_item",
    source="engine/scenario_loader.FacilityExpenseSpec",
    description="情景站点费用项",
    fields=(
        FieldRule("facility_id", "设施站点", description="设施站点编码"),
        FieldRule(
            "expense_type",
            "费用类型",
            enum=("otherCost", "facilityCost", "carryingCost"),
            description="费用类型",
        ),
        FieldRule("value_cny", "费用金额", dtype="float", unit="CNY", ge=0.0, description="费用金额"),
        FieldRule("time_unit", "时间单位", required=False, default="day", has_default=True, description="时间单位"),
        FieldRule("product_unit", "计量单位", required=False, description="计量单位（可空）"),
        FieldRule(
            "time_period",
            "时间期间",
            required=False,
            default="(All periods)",
            has_default=True,
            description="时间期间",
        ),
    ),
)


PRODUCTION_SHIFT_TIERS = TableRule(
    name="production_shift_tiers",
    display_name="产线班次阶梯与有效产能",
    entity="产线班次阶梯",
    key_fields=("line_id", "period_id"),
    source="S&OP 增量表；Q8-A 迁移登记（2026-12-22）",
    description=(
        "按产线与期间登记班次阶梯、代表周标定后的有效产能系数、加班与委外契约；"
        "period_id 留空或为 DEFAULT 表示产线默认行，某期间无专属行时回退到默认行"
    ),
    fields=(
        FieldRule(
            "line_id",
            "产线编码",
            references="production_lines.line_id",
            description="产线唯一编码（须存在于 production_lines）",
            key=True,
        ),
        FieldRule(
            "period_id",
            "期间",
            description="月度期间（如 2027-01）；留空或 DEFAULT 表示产线默认行",
            key=True,
            required=False,
            default="DEFAULT",
            has_default=True,
        ),
        FieldRule(
            "season_code",
            "季节",
            description="标定抽样与报表分组：PEAK 旺季 / NORMAL 平常 / LOW 淡季 / NEW_PRODUCT 新品季",
            enum=("PEAK", "NORMAL", "LOW", "NEW_PRODUCT"),
            required=False,
        ),
        FieldRule(
            "base_shifts",
            "基础班次数",
            dtype="int",
            ge=1,
            le=3,
            required=False,
            default=2,
            has_default=True,
            description="日常开班数",
        ),
        FieldRule(
            "max_shifts",
            "最大班次数",
            dtype="int",
            ge=1,
            le=3,
            required=False,
            default=3,
            has_default=True,
            description="加班可开到的班次数",
        ),
        FieldRule(
            "hours_per_shift_month",
            "每班月工时",
            dtype="float",
            gt=0.0,
            unit="h",
            required=False,
            default=192.0,
            has_default=True,
            description="单班月度名义工时",
        ),
        FieldRule(
            "calibrated_effective_cap_ratio",
            "有效产能系数",
            dtype="float",
            gt=0.0,
            le=1.0,
            required=False,
            default=0.94,
            has_default=True,
            description="代表周标定后的有效产能占名义产能比例",
        ),
        FieldRule(
            "calibration_source",
            "系数来源",
            description="MEASURED 单代表周实测 / BLENDED 多代表周加权融合 / DEFAULT 未标定缺省",
            enum=("MEASURED", "BLENDED", "DEFAULT"),
            required=False,
        ),
        FieldRule(
            "representative_weeks",
            "代表周数量",
            dtype="int",
            ge=0,
            required=False,
            description="该系数由多少个代表周标定得到",
        ),
        FieldRule(
            "extra_shift_fixed_cost_cny_per_month",
            "加开班次月固定费",
            dtype="float",
            ge=0.0,
            unit="CNY/月",
            required=False,
            default=28000.0,
            has_default=True,
        ),
        FieldRule(
            "max_overtime_hours_per_month",
            "月最大加班工时",
            dtype="float",
            ge=0.0,
            unit="h/月",
            required=False,
            default=60.0,
            has_default=True,
        ),
        FieldRule(
            "overtime_cost_cny_per_hour",
            "加班小时成本",
            dtype="float",
            ge=0.0,
            unit="CNY/h",
            required=False,
            default=180.0,
            has_default=True,
        ),
        FieldRule(
            "subcontract_allowed",
            "允许委外",
            dtype="bool",
            required=False,
            default=True,
            has_default=True,
            description="是否允许委外补产能",
        ),
        FieldRule(
            "subcontract_max_units_per_month",
            "月委外上限",
            dtype="float",
            ge=0.0,
            unit="件/月",
            required=False,
            default=0.0,
            has_default=True,
        ),
        FieldRule(
            "subcontract_premium_cny_per_unit",
            "委外单件溢价",
            dtype="float",
            ge=0.0,
            unit="CNY/件",
            required=False,
            default=30.0,
            has_default=True,
        ),
    ),
    cross_field_rules=(
        CrossFieldRule(
            code="E_CROSS_FIELD",
            left="max_shifts",
            right="base_shifts",
            message="最大班次数不得小于基础班次数（max_shifts < base_shifts）",
            hint="加班可开到的班次数必须 >= 日常开班数（与 S&OP 契约 ProductionShiftTierRecord 一致）",
        ),
    ),
)


TABLES: dict[str, TableRule] = {
    t.name: t
    for t in (
        SITES,
        PRODUCTS,
        TRANSPORT_LANES,
        INVENTORY_POLICIES,
        DEMAND_ORDERS,
        PRODUCTION_SHIFT_TIERS,
        SCENARIO_OVERLAY,
        SCENARIO_OVERLAY_INVENTORY_SCALE_RULE,
        SCENARIO_OVERLAY_EVENT_SPEC,
        SCENARIO_OVERLAY_FACILITY_EXPENSE_SPEC,
    )
}

#: 首期已批准的实体表（不含情景参数对象及其子项）
APPROVED_TABLE_NAMES: tuple[str, ...] = (
    "sites",
    "products",
    "transport_lanes",
    "inventory_policies",
    "demand_orders",
)

#: 首期不纳入、仅登记映射的实体（Q1-A / Q2-A：第二批）
DEFERRED_ENTITIES: dict[str, str] = {
    "bom": "制造侧，第二批；现由 repository 遗留校验器覆盖",
    "supplier_catalog": "制造侧旧格式兼容表，第二批",
    "production_lines": "制造侧，第二批",
    "changeover_matrix": "制造侧，第二批",
    "manufacturing_edges": "图边，第二批",
    "supply_edges": "图边，第二批",
    "distribution_edges": "图边，第二批",
    "fleets": "低频表，第二批",
    "sourcing_rules": "旧格式兼容表，第二批",
    "facility_expenses": "低频表，第二批（情景参数内的费用项已纳入 scenario_overlay）",
    "events": "低频表，第二批（情景参数内的事件项已纳入 scenario_overlay）",
    "warehouse_capacities": "S&OP 增量表，Q2-A 不纳入首期",
    "transport_capacity_pools": "S&OP 增量表，Q2-A 不纳入首期",
    "monthly_demand_plan": "S&OP 增量表，Q2-A 不纳入首期",
}


# ---------------------------------------------------------------------------
# 库存策略扩展模型枚举（P3.2 Slice C3；唯一规则来源，仓储层与接口一律引用此处）
# ---------------------------------------------------------------------------
#: 补货策略类型（与 ``DesConfig.replenishment_policy`` 取值保持一致）
INVENTORY_POLICY_TYPES: tuple[str, ...] = ("ss", "rq", "dos")

#: 库存检查方式：连续检查 / 周期检查
INVENTORY_REVIEW_MODES: tuple[str, ...] = ("continuous", "periodic")

#: 策略分配作用域：情景运行级兜底 / 全局默认 / 站点默认
INVENTORY_ASSIGNMENT_SCOPES: tuple[str, ...] = ("run_fallback", "global_default", "site_default")

#: 取值来源标记：用户录入 / 旧版迁移 / 旧版迁移未确认 / 推导值 / 继承 / 模板 / 未配置
INVENTORY_VALUE_SOURCES: tuple[str, ...] = (
    "user_entered",
    "migrated",
    "migrated_unconfirmed",
    "derived",
    "inherited",
    "template",
    "not_configured",
)

#: 迁移写入的来源标记（旧 s 拆为「再订货点 + 安全库存」，安全库存缺省 0 且未确认）
MIGRATED_REORDER_POINT_SOURCE: str = "migrated"
MIGRATED_SAFETY_STOCK_SOURCE: str = "migrated_unconfirmed"
DERIVED_ORDER_QTY_SOURCE: str = "derived"
INHERITED_POLICY_SOURCE: str = "inherited"
#: 显式最低库存保底未配置时的来源标记（保底只能由用户显式录入，系统绝不隐式生成）
NO_FLOOR_SOURCE: str = "not_configured"


# ---------------------------------------------------------------------------
# 库存策略配置四表（NO-First Phase 2 / 2.0-a 补登记，2026-12-25）
# 语义来源：docs/p3-inventory-policy-spec.md（Q12–Q17）+ ORM 列定义（engine/storage/models.py）
# 登记边界：
# - 只登记**字段级**规则（类型 / 必填 / 枚举 / 范围 / 主键），枚举一律引用本模块常量；
# - 跨字段（如 (s,S) 的 S >= s）与按策略类型的参数完整性规则，待规格「差异方案」定稿后再登记，
#   本轮不凭实现推定；
# - 不声明 ``references``：四表按（站点, 产品）与 inventory_policies 关联，属复合关联，
#   现有单字段外键机制表达不了，宁可不声明也不降级成弱校验；
# - 本轮不接入运行门禁（仍只进输入哈希），接线另行拍板。
# ---------------------------------------------------------------------------
INVENTORY_POLICY_TEMPLATES = TableRule(
    name="inventory_policy_templates",
    display_name="库存策略模板库",
    entity="库存策略模板",
    key_fields=("template_code", "version"),
    source="ORM inventory_policy_templates 表列集合；docs/p3-inventory-policy-spec.md §1 Q12；枚举取自本模块",
    description=(
        "工程级命名策略模板；同一模板编码下按版本唯一，修改只能追加新版本，"
        "历史版本与已确认运行不得因后来修改而改变"
    ),
    fields=(
        FieldRule("template_code", "模板编码", key=True, description="模板唯一编码（工程内）"),
        FieldRule(
            "version",
            "版本号",
            dtype="int",
            ge=1,
            key=True,
            default=1,
            has_default=True,
            description="模板版本，从 1 起递增；与模板编码共同构成唯一键",
        ),
        FieldRule(
            "is_current",
            "当前版本",
            dtype="bool",
            default=True,
            has_default=True,
            description="是否为该模板编码的当前生效版本",
        ),
        FieldRule(
            "template_name",
            "模板名称",
            required=False,
            default="",
            has_default=True,
            description="模板显示名称（库内默认空串；命名要求由写入接口 C3-3b 约束）",
        ),
        FieldRule(
            "policy_type",
            "补货策略类型",
            enum=INVENTORY_POLICY_TYPES,
            required=False,
            description="ss=(s,S) 订货至上限 / rq=(R,Q) 定量订货 / dos=按覆盖天数；留空表示未指定",
        ),
        FieldRule(
            "review_mode",
            "检查方式",
            enum=INVENTORY_REVIEW_MODES,
            required=False,
            description="continuous 连续检查 / periodic 周期检查；留空表示未指定",
        ),
        FieldRule(
            "review_period_days",
            "检查周期",
            dtype="int",
            unit="天",
            ge=0,
            required=False,
            description="周期检查的盘点周期天数；0 或留空表示未设置",
        ),
        FieldRule(
            "reorder_point",
            "再订货点",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="(s,S) 的 s / (R,Q) 的 R；留空表示未指定",
        ),
        FieldRule(
            "order_up_to_S",
            "目标库存上限 S",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="(s,S) 的 S；留空表示未指定",
        ),
        FieldRule(
            "order_qty",
            "独立订货批量 Q",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="(R,Q) 的 Q；留空或非正时引擎回退为推导值",
        ),
        FieldRule(
            "dos_target_days",
            "DOS 目标覆盖天数",
            dtype="float",
            unit="天",
            ge=0.0,
            required=False,
            description="dos 策略的目标覆盖天数",
        ),
        FieldRule(
            "dos_rop_days",
            "DOS 触发覆盖天数",
            dtype="float",
            unit="天",
            ge=0.0,
            required=False,
            description="dos 策略的触发覆盖天数",
        ),
        FieldRule(
            "safety_stock",
            "安全库存",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="安全库存（与再订货点分开表达）",
        ),
        FieldRule(
            "safety_stock_method",
            "安全库存确定方法",
            required=False,
            default="",
            has_default=True,
            description="安全库存的确定方法说明",
        ),
        FieldRule("description", "模板说明", required=False, default="", has_default=True),
    ),
)

INVENTORY_POLICY_ASSIGNMENTS = TableRule(
    name="inventory_policy_assignments",
    display_name="库存策略分配",
    entity="库存策略分配",
    key_fields=("scope", "facility_id"),
    source="ORM inventory_policy_assignments 表列集合；docs/p3-inventory-policy-spec.md §1 Q16；枚举取自本模块",
    description=(
        "情景级策略分配：运行级兜底 / 全局默认 / 站点默认；facility_id 用空串表达「无站点」"
        "（run_fallback 与 global_default）；默认值不得覆盖扩展行的独立配置。"
        "注意：主键含可空的 facility_id，字段模型的重复键检查会跳过含空键值的行，"
        "该唯一性由数据库唯一约束兜底"
    ),
    fields=(
        FieldRule(
            "scope",
            "分配作用域",
            enum=INVENTORY_ASSIGNMENT_SCOPES,
            key=True,
            description="run_fallback 运行级兜底 / global_default 全局默认 / site_default 站点默认",
        ),
        FieldRule(
            "facility_id",
            "设施站点",
            key=True,
            required=False,
            default="",
            has_default=True,
            description="站点编码；空串表示无站点（仅 run_fallback 与 global_default）",
        ),
        FieldRule(
            "enabled",
            "是否启用",
            dtype="bool",
            default=False,
            has_default=True,
            description="该分配行是否生效（库内默认关闭）",
        ),
        FieldRule(
            "policy_type",
            "补货策略类型",
            enum=INVENTORY_POLICY_TYPES,
            required=False,
            description="ss / rq / dos；留空表示未指定",
        ),
        FieldRule(
            "review_mode",
            "检查方式",
            enum=INVENTORY_REVIEW_MODES,
            required=False,
            description="continuous / periodic；留空表示未指定",
        ),
        FieldRule(
            "review_period_days",
            "检查周期",
            dtype="int",
            unit="天",
            ge=0,
            required=False,
            description="周期检查的盘点周期天数；0 或留空表示未设置",
        ),
        FieldRule(
            "reorder_point",
            "再订货点",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="(s,S) 的 s / (R,Q) 的 R；留空表示未指定",
        ),
        FieldRule(
            "order_up_to_S",
            "目标库存上限 S",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="(s,S) 的 S；留空表示未指定",
        ),
        FieldRule(
            "order_qty",
            "独立订货批量 Q",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="(R,Q) 的 Q；留空或非正时引擎回退为推导值",
        ),
        FieldRule(
            "dos_target_days",
            "DOS 目标覆盖天数",
            dtype="float",
            unit="天",
            ge=0.0,
            required=False,
            description="dos 策略的目标覆盖天数",
        ),
        FieldRule(
            "dos_rop_days",
            "DOS 触发覆盖天数",
            dtype="float",
            unit="天",
            ge=0.0,
            required=False,
            description="dos 策略的触发覆盖天数",
        ),
        FieldRule(
            "safety_stock",
            "安全库存",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="安全库存（与再订货点分开表达）",
        ),
        FieldRule(
            "template_code",
            "引用模板编码",
            required=False,
            default="",
            has_default=True,
            description="引用的策略模板编码；空串表示不引用模板",
        ),
        FieldRule(
            "template_version",
            "引用模板版本",
            dtype="int",
            ge=1,
            required=False,
            description="引用的模板版本号",
        ),
        FieldRule(
            "source",
            "取值来源",
            enum=INVENTORY_VALUE_SOURCES,
            default="user_entered",
            has_default=True,
            description="该行取值的来源标记",
        ),
        FieldRule("notes", "备注", required=False, default="", has_default=True),
    ),
)

INVENTORY_POLICY_EXTENSIONS = TableRule(
    name="inventory_policy_extensions",
    display_name="库存策略扩展行",
    entity="库存策略扩展",
    key_fields=("facility_id", "sku_id"),
    source="ORM inventory_policy_extensions 表列集合；docs/p3-inventory-policy-spec.md §1 Q13–Q16；枚举取自本模块",
    description=(
        "按（站点, 产品）登记独立策略参数；policy_type 留空表示继承，reorder_point 留空表示沿用旧 "
        "safety_stock_s；只新增列、不改旧 inventory_policies 表列"
    ),
    fields=(
        FieldRule("facility_id", "设施站点", key=True, description="站点编码"),
        FieldRule("sku_id", "物料编码", key=True, description="物料编码"),
        FieldRule(
            "policy_type",
            "补货策略类型",
            enum=INVENTORY_POLICY_TYPES,
            required=False,
            description="ss / rq / dos；留空表示继承上级配置",
        ),
        FieldRule(
            "policy_source",
            "策略类型来源",
            enum=INVENTORY_VALUE_SOURCES,
            default="inherited",
            has_default=True,
            description="策略类型取值的来源标记",
        ),
        FieldRule(
            "review_mode",
            "检查方式",
            enum=INVENTORY_REVIEW_MODES,
            required=False,
            description="continuous / periodic；留空表示继承上级配置",
        ),
        FieldRule(
            "review_period_days",
            "检查周期",
            dtype="int",
            unit="天",
            ge=0,
            required=False,
            description="周期检查的盘点周期天数；0 或留空表示未设置",
        ),
        FieldRule(
            "reorder_point",
            "再订货点",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="再订货点；留空表示沿用旧 safety_stock_s",
        ),
        FieldRule(
            "reorder_point_source",
            "再订货点来源",
            enum=INVENTORY_VALUE_SOURCES,
            default="migrated",
            has_default=True,
            description="再订货点取值的来源标记",
        ),
        FieldRule(
            "safety_stock",
            "安全库存",
            dtype="float",
            unit="件",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="安全库存；迁移缺省 0 且标记未确认",
        ),
        FieldRule(
            "safety_stock_source",
            "安全库存来源",
            enum=INVENTORY_VALUE_SOURCES,
            default="migrated_unconfirmed",
            has_default=True,
            description="安全库存取值的来源标记",
        ),
        FieldRule(
            "order_qty",
            "独立订货批量 Q",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="独立订货批量；留空或非正时引擎回退为推导值",
        ),
        FieldRule(
            "order_qty_source",
            "独立批量来源",
            enum=INVENTORY_VALUE_SOURCES,
            default="derived",
            has_default=True,
            description="独立批量取值的来源标记",
        ),
        FieldRule(
            "template_code",
            "引用模板编码",
            required=False,
            default="",
            has_default=True,
            description="引用的策略模板编码；空串表示不引用模板",
        ),
        FieldRule(
            "template_version",
            "引用模板版本",
            dtype="int",
            ge=1,
            required=False,
            description="引用的模板版本号",
        ),
        FieldRule("notes", "备注", required=False, default="", has_default=True),
    ),
)

INVENTORY_POLICY_FLOORS = TableRule(
    name="inventory_policy_floors",
    display_name="库存保底行",
    entity="库存策略保底",
    key_fields=("facility_id", "sku_id"),
    source="ORM inventory_policy_floors 表列集合；docs/p3-inventory-policy-spec.md §1；枚举取自本模块",
    description="按（站点, 产品）登记显式最低库存保底；只能用户显式录入，系统绝不隐式生成",
    fields=(
        FieldRule("facility_id", "设施站点", key=True, description="站点编码"),
        FieldRule("sku_id", "物料编码", key=True, description="物料编码"),
        FieldRule(
            "min_stock_floor",
            "最低库存保底",
            dtype="float",
            unit="件",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="显式最低库存保底（件）",
        ),
        FieldRule(
            "source",
            "取值来源",
            enum=INVENTORY_VALUE_SOURCES,
            default="user_entered",
            has_default=True,
            description="保底值来源标记；系统不隐式生成保底行",
        ),
        FieldRule("notes", "备注", required=False, default="", has_default=True),
    ),
)

#: 库存策略配置四表（已建库；写入接口与界面见 C3-3b，暂不纳入数据工坊对象树）
POLICY_CONFIG_TABLE_NAMES: tuple[str, ...] = (
    "inventory_policy_templates",
    "inventory_policy_assignments",
    "inventory_policy_extensions",
    "inventory_policy_floors",
)

TABLES.update(
    {
        t.name: t
        for t in (
            INVENTORY_POLICY_TEMPLATES,
            INVENTORY_POLICY_ASSIGNMENTS,
            INVENTORY_POLICY_EXTENSIONS,
            INVENTORY_POLICY_FLOORS,
        )
    }
)


# ---------------------------------------------------------------------------
# NO-L2 战略选址与资产约束（Phase 2 / 2.3）
# 规则来源：docs/no-first-architecture-v2.md §3.2–3.3、§8.3 与 ALX 3.4.3 Pro 实测口径。
# Q8-A：仅登记规范字段规则，暂不建库表、不改既有 sites 等库表列；
# 当前由案例数据包（bundle）直接提供同名列的 DataFrame。
# ---------------------------------------------------------------------------

#: 站点选址纳入类型：INCLUDE=强制开启；CONSIDER=由模型决定开闭；EXCLUDE=强制关闭
FACILITY_INCLUSION_TYPES: tuple[str, ...] = ("INCLUDE", "CONSIDER", "EXCLUDE")

SITE_FACILITY_OPTIONS = TableRule(
    name="site_facility_options",
    display_name="站点选址属性",
    entity="站点选址",
    key_fields=("site_id",),
    source="docs/no-first-architecture-v2.md §3.2–3.3、§8.3；ALX Distribution Centers / Facility Expenses 实测口径",
    description=(
        "按站点登记 Include/Consider/Exclude 三态、初始开闭状态与一次性/按日费用；"
        "未登记的站点视为常开且不参与开闭决策"
    ),
    fields=(
        FieldRule("site_id", "站点编码", key=True, references="sites.site_id", description="站点编码"),
        FieldRule(
            "inclusion_type",
            "选址纳入类型",
            enum=FACILITY_INCLUSION_TYPES,
            default="INCLUDE",
            has_default=True,
            description="INCLUDE=强制开启；CONSIDER=由模型决定开闭；EXCLUDE=强制关闭",
        ),
        FieldRule(
            "initially_open",
            "初始是否开启",
            dtype="bool",
            default=True,
            has_default=True,
            description="首期之前的开闭状态；Initially Open=True 的 Consider 站点可在首期关闭",
        ),
        FieldRule(
            "initial_cost",
            "一次性开办费",
            dtype="float",
            unit="元",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="Closed→Open 状态切换当期计提一次",
        ),
        FieldRule(
            "closing_cost",
            "一次性关闭费",
            dtype="float",
            unit="元",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="Open→Closed 状态切换当期计提一次",
        ),
        FieldRule(
            "other_cost_per_day",
            "按日固定运营费",
            dtype="float",
            unit="元/天",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="当期 Status=Open 时按当期天数计提，关仓当期停止",
        ),
    ),
)

ASSETS_CONSTRAINTS = TableRule(
    name="assets_constraints",
    display_name="资产数量约束",
    entity="资产数量约束",
    key_fields=("constraint_id",),
    source="docs/no-first-architecture-v2.md §3.2–3.3；ALX Assets Constraints + Groups Sites 实测口径",
    description="按站点组与期间范围约束开启设施总数落在 [min_open, max_open]",
    fields=(
        FieldRule("constraint_id", "约束编码", key=True, description="约束唯一编码"),
        FieldRule("group_name", "站点组名称", description="约束所作用的站点组名称"),
        FieldRule(
            "site_ids",
            "站点编码列表",
            dtype="json",
            description="JSON 数组，元素为 sites.site_id；也可由编译器接受逗号/分号分隔文本",
        ),
        FieldRule(
            "period_from",
            "起始期间",
            required=False,
            description="期间标签（如 P1）；留空表示从首期起",
        ),
        FieldRule(
            "period_to",
            "结束期间",
            required=False,
            description="期间标签（如 P12）；留空表示到末期止",
        ),
        FieldRule(
            "min_open",
            "最少开启数",
            dtype="int",
            ge=0,
            default=0,
            has_default=True,
            description="期间内该组至少开启的设施数",
        ),
        FieldRule(
            "max_open",
            "最多开启数",
            dtype="int",
            ge=0,
            required=False,
            description="期间内该组最多开启的设施数；留空表示不设上限",
        ),
    ),
)

FACILITY_CAPACITY_TIERS = TableRule(
    name="facility_capacity_tiers",
    display_name="离散仓容分档",
    entity="仓容分档",
    key_fields=("site_id", "tier_name"),
    source="docs/no-first-architecture-v2.md §8.3.3；ALX Step Functions 实测口径（不照搬 Step Functions）",
    description=(
        "站点可选的离散仓容档位；选中某档即生效该档容量上限，"
        "并计提一次性投资（档位首次生效当期）与按期维护固定费"
    ),
    fields=(
        FieldRule("site_id", "站点编码", key=True, references="sites.site_id", description="站点编码"),
        FieldRule("tier_name", "档位名称", key=True, description="档位唯一名称"),
        FieldRule(
            "capacity_pallets",
            "容量上限",
            dtype="float",
            unit="托",
            gt=0.0,
            description="选中该档时生效的库容上限",
        ),
        FieldRule(
            "capex",
            "一次性投资",
            dtype="float",
            unit="元",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="档位首次生效当期计提一次",
        ),
        FieldRule(
            "maintenance_per_period",
            "按期维护固定费",
            dtype="float",
            unit="元/期",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="档位生效的每个期间计提",
        ),
    ),
)

#: NO-L2 新增的三张规范字段表（仅登记规则，尚未建库表）
NO_L2_TABLE_NAMES: tuple[str, ...] = (
    "site_facility_options",
    "assets_constraints",
    "facility_capacity_tiers",
)

TABLES.update(
    {t.name: t for t in (SITE_FACILITY_OPTIONS, ASSETS_CONSTRAINTS, FACILITY_CAPACITY_TIERS)}
)


# ---------------------------------------------------------------------------
# NO-L3 商业规则、关税财务与分段费率（Phase 2 / 2.4）
# 规则来源：docs/no-first-architecture-v2.md §3.2–3.3、§8.2–8.3 与 ALX 3.4.3 Pro 实测口径。
# Q8-A：仅登记规范字段规则，暂不建库表、不改既有库表列（与 NO-L2 一致，留 2.5 统一建表）；
# 当前由案例数据包（bundle）直接提供同名列的 DataFrame。
# ---------------------------------------------------------------------------

#: 声明式业务规则类型（表驱动，取代手写 Python 钩子）
NO_L3_RULE_TYPES: tuple[str, ...] = (
    "MOQ",  # 最小起订量
    "SINGLE_SOURCE",  # 单客单品单源
    "SHARE_BOUNDS",  # 供应商/工厂份额上下限
    "CARBON_CAP",  # 碳排总量上限
    "WORKING_CAPITAL_CAP",  # 营运资金上限
    "SHARED_CAPACITY_CAP",  # 多方式共享运力上限
)
#: 关税类型：COMPOUND = ad_valorem × tax_base + fixed_per_unit
NO_L3_TARIFF_TYPES: tuple[str, ...] = ("COMPOUND",)
#: 计税基数：AUTO=设施间按单位成本、对客户按售价；COST / PRICE 为显式覆盖
NO_L3_TAX_BASES: tuple[str, ...] = ("AUTO", "COST", "PRICE")
#: 分段费率类型：阶梯费率 / 量价折扣
NO_L3_RATE_KINDS: tuple[str, ...] = ("TIERED_RATE", "VOLUME_DISCOUNT")
#: 分段费率作用域
NO_L3_RATE_SCOPES: tuple[str, ...] = ("LANE", "POOL", "SITE", "CUSTOMER")
#: 停线/停供事件作用对象
NO_L3_OUTAGE_TARGETS: tuple[str, ...] = ("LINE", "SUPPLIER", "SITE", "LANE")
#: 计划时间桶类型（支持周/月混合桶）
NO_L3_BUCKET_TYPES: tuple[str, ...] = ("WEEK", "MONTH")
#: 总量上限的计量单位
NO_L3_CAP_UNITS: tuple[str, ...] = ("KG_CO2E", "CNY")

NO_BUSINESS_RULES = TableRule(
    name="no_business_rules",
    display_name="声明式业务规则",
    entity="业务规则",
    key_fields=("rule_id",),
    source="docs/no-first-architecture-v2.md §3.3 NO-L3、§8.3.3；ALX Custom Constraints 实测口径",
    description=(
        "表驱动的声明式业务规则：MOQ、单客单品单源、供应商/工厂份额上下限、碳排总量上限、"
        "营运资金上限与多方式共享运力上限；由 custom_constraints 模块按 rule_type 解释，"
        "无需改 Python 代码即可增减规则"
    ),
    fields=(
        FieldRule("rule_id", "规则编码", key=True, description="规则唯一编码"),
        FieldRule(
            "rule_type",
            "规则类型",
            enum=NO_L3_RULE_TYPES,
            description="规则类型；参数列按类型解释，未使用的参数列留空",
        ),
        FieldRule(
            "enabled",
            "是否启用",
            dtype="bool",
            default=True,
            has_default=True,
            description="停用的规则不进入模型（仍在结果包 assumptions 中留痕）",
        ),
        FieldRule(
            "period_from",
            "起始期间",
            required=False,
            description="期间标签（如 P1）；留空表示从首期起",
        ),
        FieldRule(
            "period_to",
            "结束期间",
            required=False,
            description="期间标签（如 P12）；留空表示到末期止",
        ),
        FieldRule(
            "site_ids",
            "作用域站点",
            dtype="json",
            required=False,
            description="JSON 数组；MOQ=供应/生产站点，SHARE_BOUNDS=份额分子站点组，CARBON_CAP/WORKING_CAPITAL_CAP=统计范围",
        ),
        FieldRule(
            "sku_ids",
            "作用域物料",
            dtype="json",
            required=False,
            description="JSON 数组；留空表示全部物料",
        ),
        FieldRule(
            "customer_ids",
            "作用域客户",
            dtype="json",
            required=False,
            description="JSON 数组；SINGLE_SOURCE 必填（单客单品单源的作用客户）",
        ),
        FieldRule(
            "pool_id",
            "运力池编码",
            required=False,
            description="SHARED_CAPACITY_CAP 关联的运力池",
        ),
        FieldRule(
            "min_qty",
            "数量下限",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="MOQ 最小起订量；SHARED_CAPACITY_CAP 共享运力下限",
        ),
        FieldRule(
            "max_qty",
            "数量上限",
            dtype="float",
            unit="件",
            ge=0.0,
            required=False,
            description="SHARED_CAPACITY_CAP 共享运力上限",
        ),
        FieldRule(
            "min_share",
            "份额下限",
            dtype="float",
            unit="比率",
            ge=0.0,
            le=1.0,
            required=False,
            description="SHARE_BOUNDS：分子站点组占同物料当期总量的最小份额",
        ),
        FieldRule(
            "max_share",
            "份额上限",
            dtype="float",
            unit="比率",
            ge=0.0,
            le=1.0,
            required=False,
            description="SHARE_BOUNDS：分子站点组占同物料当期总量的最大份额",
        ),
        FieldRule(
            "max_value",
            "总量上限",
            dtype="float",
            ge=0.0,
            required=False,
            description="CARBON_CAP / WORKING_CAPITAL_CAP 的上限值（单位见 cap_unit）",
        ),
        FieldRule(
            "cap_unit",
            "上限单位",
            enum=NO_L3_CAP_UNITS,
            required=False,
            description="max_value 的计量单位：KG_CO2E=千克二氧化碳当量；CNY=元",
        ),
        FieldRule("description", "规则说明", required=False, description="业务说明与口径备注"),
    ),
    conditional_rules=(
        ConditionalRule(
            code="E_CONDITIONAL",
            when_field="rule_type",
            when_equals="MOQ",
            then_field="min_qty",
            then_gt=0.0,
            severity=ERROR,
            message="MOQ 规则必须给出大于 0 的最小起订量",
            hint="补充 min_qty",
        ),
        ConditionalRule(
            code="E_CONDITIONAL",
            when_field="rule_type",
            when_equals="CARBON_CAP",
            then_field="max_value",
            then_gt=0.0,
            severity=ERROR,
            message="碳排总量上限规则必须给出大于 0 的 max_value",
            hint="补充 max_value 与 cap_unit=KG_CO2E",
        ),
        ConditionalRule(
            code="E_CONDITIONAL",
            when_field="rule_type",
            when_equals="WORKING_CAPITAL_CAP",
            then_field="max_value",
            then_gt=0.0,
            severity=ERROR,
            message="营运资金上限规则必须给出大于 0 的 max_value",
            hint="补充 max_value 与 cap_unit=CNY",
        ),
        ConditionalRule(
            code="E_CONDITIONAL",
            when_field="rule_type",
            when_equals="SHARED_CAPACITY_CAP",
            then_field="max_qty",
            then_gt=0.0,
            severity=ERROR,
            message="共享运力上限规则必须给出大于 0 的 max_qty",
            hint="补充 max_qty 与 pool_id",
        ),
    ),
)

NO_TARIFFS = TableRule(
    name="no_tariffs",
    display_name="关税",
    entity="关税",
    key_fields=("tariff_id",),
    source="docs/no-first-architecture-v2.md §8.3.2；ALX Tariffs 实测口径（COMPOUND 双科目）",
    description=(
        "跨区关税：COMPOUND = ad_valorem × tax_base + fixed_per_unit；"
        "tax_base=AUTO 时设施间调拨按单位成本计入 Tariffs、面向客户按售价计入 Customer Tariffs，"
        "输出时两个科目分列"
    ),
    fields=(
        FieldRule("tariff_id", "关税编码", key=True, description="关税条目唯一编码"),
        FieldRule(
            "from_scope",
            "起点范围",
            description="站点编码、站点组名或位置编码；* 表示全部",
        ),
        FieldRule(
            "to_scope",
            "终点范围",
            description="站点编码、站点组名、位置编码或客户组名；* 表示全部",
        ),
        FieldRule(
            "sku_id",
            "物料编码",
            required=False,
            description="留空表示适用全部物料",
        ),
        FieldRule(
            "tariff_type",
            "关税类型",
            enum=NO_L3_TARIFF_TYPES,
            default="COMPOUND",
            has_default=True,
            description="COMPOUND = 从价 + 每件固定税额",
        ),
        FieldRule(
            "ad_valorem",
            "从价税率",
            dtype="float",
            unit="比率",
            ge=0.0,
            le=1.0,
            default=0.0,
            has_default=True,
            description="从价税率（乘以计税基数）",
        ),
        FieldRule(
            "fixed_per_unit",
            "每件固定税额",
            dtype="float",
            unit="元/件",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="每件固定税额（与从价税额相加）",
        ),
        FieldRule(
            "tax_base",
            "计税基数",
            enum=NO_L3_TAX_BASES,
            default="AUTO",
            has_default=True,
            description="AUTO=设施间按单位成本、对客户按售价；COST / PRICE 为显式覆盖",
        ),
        FieldRule("period_from", "起始期间", required=False, description="期间标签；留空表示从首期起"),
        FieldRule("period_to", "结束期间", required=False, description="期间标签；留空表示到末期止"),
        FieldRule("description", "关税说明", required=False, description="业务说明与口径备注"),
    ),
)

NO_PIECEWISE_RATES = TableRule(
    name="no_piecewise_rates",
    display_name="分段阶梯费率与量价折扣",
    entity="分段费率",
    key_fields=("rate_id",),
    source="docs/no-first-architecture-v2.md §3.3 NO-L3；ALX Step Functions 实测口径（不照搬阶跃表达式）",
    description=(
        "分段阶梯费率（区间内不同单价）与量价折扣（达到区间量给予折扣）；"
        "区间为左闭右开，tier_to 留空表示无上限"
    ),
    fields=(
        FieldRule("rate_id", "费率编码", key=True, description="分段费率条目唯一编码"),
        FieldRule(
            "rate_kind",
            "费率类型",
            enum=NO_L3_RATE_KINDS,
            description="TIERED_RATE=阶梯费率；VOLUME_DISCOUNT=量价折扣",
        ),
        FieldRule(
            "scope_type",
            "作用域类型",
            enum=NO_L3_RATE_SCOPES,
            description="费率作用对象类型",
        ),
        FieldRule("scope_id", "作用域编码", description="车道 / 运力池 / 站点 / 客户编码"),
        FieldRule("sku_id", "物料编码", required=False, description="留空表示适用全部物料"),
        FieldRule("period_from", "起始期间", required=False, description="期间标签；留空表示从首期起"),
        FieldRule("period_to", "结束期间", required=False, description="期间标签；留空表示到末期止"),
        FieldRule(
            "tier_from",
            "区间下限",
            dtype="float",
            ge=0.0,
            description="区间下限（含）",
        ),
        FieldRule(
            "tier_to",
            "区间上限",
            dtype="float",
            ge=0.0,
            required=False,
            description="区间上限（不含）；留空表示无上限",
        ),
        FieldRule(
            "unit_rate",
            "区间单价",
            dtype="float",
            unit="元/件",
            ge=0.0,
            required=False,
            description="TIERED_RATE：落在该区间内的每件费率",
        ),
        FieldRule(
            "discount_rate",
            "区间折扣率",
            dtype="float",
            unit="比率",
            ge=0.0,
            le=1.0,
            required=False,
            description="VOLUME_DISCOUNT：总量达到该区间时给予的折扣率",
        ),
        FieldRule(
            "fixed_fee",
            "区间固定费",
            dtype="float",
            unit="元",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="落在该区间时一次性计提的固定费",
        ),
        FieldRule("description", "费率说明", required=False, description="业务说明与口径备注"),
    ),
    conditional_rules=(
        ConditionalRule(
            code="E_CONDITIONAL",
            when_field="rate_kind",
            when_equals="TIERED_RATE",
            then_field="unit_rate",
            then_gt=0.0,
            severity=ERROR,
            message="阶梯费率必须给出大于 0 的区间单价",
            hint="补充 unit_rate",
        ),
        ConditionalRule(
            code="E_CONDITIONAL",
            when_field="rate_kind",
            when_equals="VOLUME_DISCOUNT",
            then_field="discount_rate",
            then_gt=0.0,
            severity=ERROR,
            message="量价折扣必须给出大于 0 的区间折扣率",
            hint="补充 discount_rate",
        ),
    ),
)

NO_REVENUE_RATES = TableRule(
    name="no_revenue_rates",
    display_name="收入单价",
    entity="收入核算",
    key_fields=("rate_id",),
    source="docs/no-first-architecture-v2.md §3.2 切流要素；ALX Products.Selling Price 实测口径",
    description=(
        "收入与毛利核算的销售单价（可按客户与期间细化）；单位成本沿用 products.unit_value，"
        "不改既有库表列"
    ),
    fields=(
        FieldRule("rate_id", "收入单价编码", key=True, description="条目唯一编码"),
        FieldRule("sku_id", "物料编码", references="products.sku_id", description="物料编码"),
        FieldRule(
            "customer_id",
            "客户编码",
            required=False,
            description="留空表示适用全部客户",
        ),
        FieldRule("period_from", "起始期间", required=False, description="期间标签；留空表示从首期起"),
        FieldRule("period_to", "结束期间", required=False, description="期间标签；留空表示到末期止"),
        FieldRule(
            "selling_price",
            "销售单价",
            dtype="float",
            unit="元/件",
            ge=0.0,
            description="每件销售单价（收入 = 送达量 × 销售单价）",
        ),
        FieldRule("description", "口径说明", required=False, description="业务说明与口径备注"),
    ),
)

NO_SAFETY_STOCK_TARGETS = TableRule(
    name="no_safety_stock_targets",
    display_name="安全库存软约束",
    entity="安全库存",
    key_fields=("target_id",),
    source="docs/no-first-architecture-v2.md §3.2 切流要素；ALX Product Storages.Safety Stock 实测口径",
    description=(
        "安全库存软约束：期末库存低于目标时按缺口计提罚金（不硬性阻断），"
        "与 inventory_policies 的硬性策略并存时以本表罚金口径为准"
    ),
    fields=(
        FieldRule("target_id", "目标编码", key=True, description="条目唯一编码"),
        FieldRule("site_id", "站点编码", references="sites.site_id", description="设施站点编码"),
        FieldRule("sku_id", "物料编码", references="products.sku_id", description="物料编码"),
        FieldRule(
            "period",
            "期间",
            required=False,
            description="期间标签；留空表示全部期间",
        ),
        FieldRule(
            "min_qty",
            "目标库存",
            dtype="float",
            unit="件",
            ge=0.0,
            description="期末库存目标下限",
        ),
        FieldRule(
            "penalty_per_unit",
            "缺口罚金",
            dtype="float",
            unit="元/件",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="低于目标的每件罚金（软约束）",
        ),
        FieldRule("description", "口径说明", required=False, description="业务说明与口径备注"),
    ),
)

NO_OUTAGE_WINDOWS = TableRule(
    name="no_outage_windows",
    display_name="停线停供事件窗口",
    entity="事件窗口",
    key_fields=("event_id",),
    source="docs/no-first-architecture-v2.md §3.2 切流要素；ALX 事件窗口实测口径",
    description=(
        "停线/停供事件窗口：在期间范围内按 capacity_factor 折减目标对象可用能力"
        "（0 表示完全停线/停供）"
    ),
    fields=(
        FieldRule("event_id", "事件编码", key=True, description="事件唯一编码"),
        FieldRule(
            "target_type",
            "作用对象类型",
            enum=NO_L3_OUTAGE_TARGETS,
            description="LINE=产线；SUPPLIER=供应边；SITE=站点；LANE=车道",
        ),
        FieldRule("target_id", "作用对象编码", description="产线 / 供应边 / 站点 / 车道编码"),
        FieldRule("period_from", "起始期间", description="期间标签（含端点）"),
        FieldRule("period_to", "结束期间", description="期间标签（含端点）"),
        FieldRule(
            "capacity_factor",
            "可用系数",
            dtype="float",
            unit="比率",
            ge=0.0,
            le=1.0,
            default=0.0,
            has_default=True,
            description="事件窗口内的可用能力系数；0 表示完全停线/停供",
        ),
        FieldRule("reason", "事件原因", required=False, description="业务原因说明"),
    ),
)

NO_PLANNING_BUCKETS = TableRule(
    name="no_planning_buckets",
    display_name="计划时间桶",
    entity="时间桶",
    key_fields=("bucket_id",),
    source="docs/no-first-architecture-v2.md §3.2 切流要素（周/月混合桶）",
    description=(
        "计划时间桶：支持周桶与月桶混合排布；周桶通过 parent_bucket_id 归属月桶，"
        "编译器据此生成 NO 期间（替代统一 period_days 切分）"
    ),
    fields=(
        FieldRule("bucket_id", "时间桶编码", key=True, description="时间桶唯一编码（如 2027-W01 / 2027-01）"),
        FieldRule(
            "bucket_type",
            "时间桶类型",
            enum=NO_L3_BUCKET_TYPES,
            description="WEEK=周桶；MONTH=月桶",
        ),
        FieldRule("start_date", "起始日期", dtype="datetime", description="ISO-8601 日期（含）"),
        FieldRule("end_date", "结束日期", dtype="datetime", description="ISO-8601 日期（含）"),
        FieldRule(
            "parent_bucket_id",
            "归属月桶",
            required=False,
            description="周桶归属的月桶编码；月桶本身留空",
        ),
        FieldRule(
            "sequence",
            "排序序号",
            dtype="int",
            ge=0.0,
            description="时间桶先后顺序（升序）",
        ),
    ),
)

NO_CARBON_FACTORS = TableRule(
    name="no_carbon_factors",
    display_name="碳排因子",
    entity="碳排因子",
    key_fields=("factor_id",),
    source="docs/no-first-architecture-v2.md §3.3 NO-L3（碳排总量上限）；ALX Paths CO2 实测口径",
    description=(
        "车道碳排因子：每件固定排放 + 每件每公里排放；"
        "碳排 = 流量 × (kg_co2e_per_unit + kg_co2e_per_unit_km × 距离)"
    ),
    fields=(
        FieldRule("factor_id", "因子编码", key=True, description="条目唯一编码"),
        FieldRule("lane_id", "车道编码", references="transport_lanes.lane_id", description="运输通道编码"),
        FieldRule("sku_id", "物料编码", required=False, description="留空表示适用全部物料"),
        FieldRule(
            "kg_co2e_per_unit",
            "每件固定排放",
            dtype="float",
            unit="kg CO2e/件",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="每件固定排放量",
        ),
        FieldRule(
            "kg_co2e_per_unit_km",
            "每件每公里排放",
            dtype="float",
            unit="kg CO2e/(件·km)",
            ge=0.0,
            default=0.0,
            has_default=True,
            description="每件每公里排放量",
        ),
        FieldRule(
            "distance_km",
            "计费距离",
            dtype="float",
            unit="km",
            ge=0.0,
            required=False,
            description="该车道的计费距离；登记了每件每公里排放时必填（缺失则约束引擎显式失败，不按 0 计）",
        ),
        FieldRule("description", "口径说明", required=False, description="排放因子来源与口径备注"),
    ),
)

#: NO-L3 新增的规范字段表（仅登记规则，尚未建库表；留 2.5 与 NO-L2 三表统一建表）
NO_L3_TABLE_NAMES: tuple[str, ...] = (
    "no_business_rules",
    "no_tariffs",
    "no_piecewise_rates",
    "no_revenue_rates",
    "no_safety_stock_targets",
    "no_outage_windows",
    "no_planning_buckets",
    "no_carbon_factors",
)

TABLES.update(
    {
        t.name: t
        for t in (
            NO_BUSINESS_RULES,
            NO_TARIFFS,
            NO_PIECEWISE_RATES,
            NO_REVENUE_RATES,
            NO_SAFETY_STOCK_TARGETS,
            NO_OUTAGE_WINDOWS,
            NO_PLANNING_BUCKETS,
            NO_CARBON_FACTORS,
        )
    }
)


# ---------------------------------------------------------------------------
# Phase 4 / 4.1-2：商业假设台账与 AOP 目标（Q8-A 新增独立表，不改任何既有表列）
# Phase 4 / 4.2-3：补齐乘子类假设类型（需求增减 / 关税）与两张非乘子类新表
# （候选站点取舍与初始状态 / 运行口径参数 WACC + 目标模式）。
# 规则唯一来源仍是本模块；执行统一在 engine/validation_service.py，API / CLI / SDK / MCP
# 一律不得另写第二套校验。
# ---------------------------------------------------------------------------

#: 假设集状态
ASSUMPTION_SET_STATUSES: tuple[str, ...] = ("DRAFT", "ACTIVE", "ARCHIVED")

#: 假设类型（4.2-3 补齐乘子类，全部零 DDL 复用 ``business_assumptions``）：
#: 原料价格波动 / 需求增减 / 关税税率。非乘子类（候选站点三态 + 初始开闭、WACC、经营目标模式）
#: 现有列无法承载，按 Q8-A 走下方两张独立新表，不改任何既有表列。
ASSUMPTION_TYPES: tuple[str, ...] = ("RAW_MATERIAL_PRICE", "DEMAND_CHANGE", "TARIFF_RATE")

#: 假设作用域：``GLOBAL``（``target_id`` 填 ``*``）/ ``BY_RAW_SKU``（填 ``raw_sku_id``）/
#: ``BY_PERIOD``（填 0 基期序，如 ``0`` / ``1``）
ASSUMPTION_SCOPES: tuple[str, ...] = ("GLOBAL", "BY_RAW_SKU", "BY_PERIOD")

#: 类型 ↔ 作用域配对（声明式唯一来源）：既生成 ``business_assumptions`` 的条件规则，
#: 也供 ``engine/assumption_compiler.py`` 编译时 fail-closed 复核（不写第二份规则）。
ASSUMPTION_TYPE_SCOPES: dict[str, tuple[str, ...]] = {
    "RAW_MATERIAL_PRICE": ("GLOBAL", "BY_RAW_SKU"),
    "DEMAND_CHANGE": ("GLOBAL", "BY_PERIOD"),
    "TARIFF_RATE": ("GLOBAL",),
}

#: 经营目标模式（与 ``engine.no.contracts._OBJECTIVE_MODES`` 一致；一致性由单测守护）
ASSUMPTION_OBJECTIVE_MODES: tuple[str, ...] = ("MIN_COST", "MAX_PROFIT")

#: AOP 目标指标（与 ``engine/no/postprocess/financial_gap.py`` 的 ``METRIC_*`` 常量一一对应；
#: 一致性由 tests/test_assumption_ledger.py 守护）
AOP_METRICS: tuple[str, ...] = (
    "revenue_cny",
    "gross_profit_cny",
    "working_capital_cny",
    "otif_ratio",
)

#: 由类型 ↔ 作用域配对派生的条件规则（``then_in`` 取值集合，ERROR 级）
_ASSUMPTION_SCOPE_RULES: tuple[ConditionalRule, ...] = tuple(
    ConditionalRule(
        code="E_CONDITIONAL",
        when_field="assumption_type",
        when_equals=assumption_type,
        then_field="scope",
        then_in=scopes,
        message=f"{assumption_type} 的作用域只能是 {' / '.join(scopes)}",
        hint="假设类型与作用域必须按 registry.ASSUMPTION_TYPE_SCOPES 配对",
        severity=ERROR,
    )
    for assumption_type, scopes in ASSUMPTION_TYPE_SCOPES.items()
)

BUSINESS_ASSUMPTION_SETS = TableRule(
    name="business_assumption_sets",
    display_name="商业假设集",
    entity="商业假设集",
    key_fields=("project_id", "scenario_id", "assumption_set_id"),
    source="docs/no-first-phase4-design.md ADR-P4-06（4.1-2 契约勘查定稿）",
    description="一次正式批跑 / 正式简报所依据的假设集头信息；版本哈希与确认记录见 assumption_set_confirmations",
    fields=(
        FieldRule("project_id", "工程编码", description="所属工程（与情景一起构成假设集作用域）"),
        FieldRule("scenario_id", "情景编码", description="所属情景"),
        FieldRule("assumption_set_id", "假设集编码", key=True, description="假设集业务主键"),
        FieldRule("name", "假设集名称", description="业务可读名称"),
        FieldRule("description", "口径说明", required=False, description="假设集口径与来源备注"),
        FieldRule(
            "version",
            "版本号",
            dtype="int",
            ge=1.0,
            required=False,
            default=1,
            has_default=True,
            description="人工版本号（≥1，缺省 1）；内容变化必须递增",
        ),
        FieldRule(
            "status",
            "状态",
            enum=ASSUMPTION_SET_STATUSES,
            required=False,
            default="DRAFT",
            has_default=True,
            description="DRAFT 草稿 / ACTIVE 生效 / ARCHIVED 归档（缺省 DRAFT）",
        ),
    ),
)

BUSINESS_ASSUMPTIONS = TableRule(
    name="business_assumptions",
    display_name="商业假设明细",
    entity="商业假设",
    key_fields=("assumption_set_id", "assumption_type", "scope", "target_id"),
    source="docs/no-first-phase4-design.md ADR-P4-01 / ADR-P4-06",
    description="假设集内的逐条假设；同一假设集内（类型, 作用域, 作用目标）唯一",
    fields=(
        FieldRule(
            "assumption_set_id",
            "假设集编码",
            references="business_assumption_sets.assumption_set_id",
            description="所属假设集（外键）",
        ),
        FieldRule(
            "assumption_type",
            "假设类型",
            enum=ASSUMPTION_TYPES,
            description="RAW_MATERIAL_PRICE 原料价格 / DEMAND_CHANGE 需求增减 / TARIFF_RATE 关税税率",
        ),
        FieldRule(
            "scope",
            "作用域",
            enum=ASSUMPTION_SCOPES,
            description="GLOBAL 全局 / BY_RAW_SKU 按原材料物料 / BY_PERIOD 按期序（配对见 ASSUMPTION_TYPE_SCOPES）",
        ),
        FieldRule(
            "target_id",
            "作用目标",
            pattern=r"^(\*|[A-Za-z0-9_.\-]+)$",
            pattern_hint="GLOBAL 填 *；BY_RAW_SKU 填 raw_sku_id；BY_PERIOD 填 0 基期序",
            description="作用目标编码（GLOBAL 用 * 占位，避免可空字段带来的口径歧义）",
        ),
        FieldRule(
            "multiplier",
            "乘子",
            dtype="float",
            gt=0.0,
            required=False,
            default=1.0,
            has_default=True,
            description="乘子（>0，缺省 1.0；1.0 表示零变更）",
        ),
        FieldRule("note", "备注", required=False, description="假设口径备注"),
        FieldRule("source", "依据来源", required=False, description="假设依据（如行情编号 / 会议纪要）"),
    ),
    conditional_rules=_ASSUMPTION_SCOPE_RULES,
)

AOP_TARGETS = TableRule(
    name="aop_targets",
    display_name="AOP 目标",
    entity="AOP 目标",
    key_fields=("assumption_set_id", "metric"),
    source="docs/no-first-phase4-design.md ADR-P4-05 / ADR-P4-06",
    description="假设集对应的 AOP 经营目标；同一假设集内每个指标至多一条",
    fields=(
        FieldRule(
            "assumption_set_id",
            "假设集编码",
            references="business_assumption_sets.assumption_set_id",
            description="所属假设集（外键）",
        ),
        FieldRule(
            "metric",
            "指标",
            enum=AOP_METRICS,
            description="AOP 指标（与 financial_gap 的 METRIC_* 常量一致）",
        ),
        FieldRule(
            "target_value",
            "目标值",
            dtype="float",
            ge=0.0,
            description="目标值（非负；收入 / 毛利 / OTIF 为下限目标，库存资金占用为上限目标）",
        ),
        FieldRule("period", "目标期间", required=False, description="目标期间标签（如 FY2027 / 2027Q1）"),
        FieldRule("note", "备注", required=False, description="目标口径备注"),
    ),
    conditional_rules=(
        ConditionalRule(
            code="E_CONDITIONAL",
            when_field="metric",
            when_equals="otif_ratio",
            then_field="target_value",
            then_le=1.0,
            message="OTIF 目标值必须 ≤ 1.0（比率口径）",
            hint="OTIF 为比率指标，目标值取值范围 [0, 1]",
            severity=ERROR,
        ),
    ),
)

BUSINESS_ASSUMPTION_SITE_STATES = TableRule(
    name="business_assumption_site_states",
    display_name="商业假设·候选站点取舍",
    entity="商业假设",
    key_fields=("assumption_set_id", "site_id"),
    source="docs/no-first-phase4-design.md ADR-P4-01（候选站点取舍与初始状态）",
    description=(
        "假设集内逐站点的三态取舍与初始开闭状态；同一假设集内每个站点至多一条"
        "（编译为变体 candidate_site_states / initially_open）"
    ),
    fields=(
        FieldRule(
            "assumption_set_id",
            "假设集编码",
            references="business_assumption_sets.assumption_set_id",
            description="所属假设集（外键）",
        ),
        FieldRule(
            "site_id",
            "站点编码",
            references="sites.site_id",
            pattern=r"^[A-Za-z0-9_.\-]+$",
            pattern_hint="sites.site_id（不得填 *）",
            description="作用站点编码",
        ),
        FieldRule(
            "inclusion_type",
            "选址纳入类型",
            enum=FACILITY_INCLUSION_TYPES,
            description="INCLUDE=强制开启；CONSIDER=由模型决定开闭；EXCLUDE=强制关闭",
        ),
        FieldRule(
            "initially_open",
            "初始是否开启",
            dtype="bool",
            required=False,
            description=(
                "首期之前的开闭状态；**不设默认值**（缺省即「台账不改写库内既有开闭状态」，"
                "只有显式给出才编译为 initially_open 覆盖）"
            ),
        ),
        FieldRule("note", "备注", required=False, description="假设口径备注"),
        FieldRule("source", "依据来源", required=False, description="假设依据（如选址评审纪要）"),
    ),
)

BUSINESS_ASSUMPTION_RUN_PARAMS = TableRule(
    name="business_assumption_run_params",
    display_name="商业假设·运行口径参数",
    entity="商业假设",
    key_fields=("assumption_set_id",),
    source="docs/no-first-phase4-design.md ADR-P4-01（库存资金成本 WACC / 经营目标模式）",
    description=(
        "假设集对应的 NO 运行口径参数；同一假设集至多一行，"
        "wacc_annual_rate 与 objective_mode 各自可缺省（缺省即不覆盖）"
    ),
    fields=(
        FieldRule(
            "assumption_set_id",
            "假设集编码",
            references="business_assumption_sets.assumption_set_id",
            description="所属假设集（外键）",
        ),
        FieldRule(
            "wacc_annual_rate",
            "库存资金成本年化率",
            dtype="float",
            unit="年化率",
            ge=0.0,
            required=False,
            description="营运资金成本年化率（≥0；0 与缺省均表示不覆盖 / 不计）",
        ),
        FieldRule(
            "objective_mode",
            "经营目标模式",
            enum=ASSUMPTION_OBJECTIVE_MODES,
            required=False,
            description="MIN_COST=总成本最小化；MAX_PROFIT=总利润最大化（缺省不覆盖）",
        ),
        FieldRule("note", "备注", required=False, description="假设口径备注"),
        FieldRule("source", "依据来源", required=False, description="假设依据（如财务口径文件）"),
    ),
)

#: Phase 4 商业假设台账五张规范表（头 / 明细 / AOP 目标 / 站点取舍 / 运行口径参数）
BUSINESS_ASSUMPTION_TABLE_NAMES: tuple[str, ...] = (
    "business_assumption_sets",
    "business_assumptions",
    "aop_targets",
    "business_assumption_site_states",
    "business_assumption_run_params",
)

TABLES.update(
    {
        t.name: t
        for t in (
            BUSINESS_ASSUMPTION_SETS,
            BUSINESS_ASSUMPTIONS,
            AOP_TARGETS,
            BUSINESS_ASSUMPTION_SITE_STATES,
            BUSINESS_ASSUMPTION_RUN_PARAMS,
        )
    }
)


# ---------------------------------------------------------------------------
# 只读访问接口（供校验服务、仓储层、API 与前端元数据使用）
# ---------------------------------------------------------------------------
def has_table(name: str) -> bool:
    """该表是否已有规范字段模型条目。"""
    return name in TABLES


def get_table(name: str) -> TableRule:
    """取表级规则；未登记时抛 KeyError。"""
    if name not in TABLES:
        raise KeyError(f"规范字段模型未登记该表: {name}")
    return TABLES[name]


def get_field(table_name: str, field_name: str) -> FieldRule | None:
    """取字段规则；表或字段未登记时返回 None。"""
    rule = TABLES.get(table_name)
    if rule is None:
        return None
    return rule.field_map().get(field_name)


def list_table_names() -> tuple[str, ...]:
    return tuple(TABLES.keys())


def is_deferred(name: str) -> bool:
    return name in DEFERRED_ENTITIES


def describe_table(name: str) -> list[dict[str, Any]]:
    """导出字段元数据（供 ``get_scenario_table_schema`` 与前端渲染使用）。

    保留既有 ``name`` / ``type`` / ``nullable`` 三个键以兼容现有接口与前端。
    """
    rule = get_table(name)
    out: list[dict[str, Any]] = []
    for f in rule.fields:
        out.append(
            {
                "name": f.name,
                "type": f.legacy_type,
                "nullable": f.nullable,
                "display_name": f.display_name,
                "dtype": f.dtype,
                "required": f.required,
                "unit": f.unit,
                "enum": list(f.enum) if f.enum else None,
                "key": f.key,
                "references": f.references,
                "editable": f.editable,
                "description": f.description,
                "severity": f.severity,
                "validator": f.validator,
                "default": f.default if f.has_default else None,
                "has_default": f.has_default,
                "constraints": {
                    "ge": f.ge,
                    "gt": f.gt,
                    "le": f.le,
                    "lt": f.lt,
                    "pattern": f.pattern,
                    "pattern_hint": f.pattern_hint,
                    "item_table": f.item_table,
                },
                "in_registry": True,
            }
        )
    return out


def describe_table_meta(name: str) -> dict[str, Any]:
    """导出表级元数据（键、跨字段规则、条件规则、来源）。"""
    rule = get_table(name)
    return {
        "name": rule.name,
        "display_name": rule.display_name,
        "entity": rule.entity,
        "kind": rule.kind,
        "key_fields": list(rule.key_fields),
        "description": rule.description,
        "source": rule.source,
        "cross_field_rules": [
            {
                "code": r.code,
                "left": r.left,
                "right": r.right,
                "message": r.message,
                "hint": r.hint,
                "severity": r.severity,
            }
            for r in rule.cross_field_rules
        ],
        "conditional_rules": [
            {
                "code": r.code,
                "when_field": r.when_field,
                "when_equals": r.when_equals,
                "then_field": r.then_field,
                "then_gt": r.then_gt,
                "then_ge": r.then_ge,
                "then_le": r.then_le,
                "then_lt": r.then_lt,
                "then_in": list(r.then_in) if r.then_in else None,
                "message": r.message,
                "hint": r.hint,
                "severity": r.severity,
            }
            for r in rule.conditional_rules
        ],
    }


def enum_values(table_name: str, field_name: str) -> tuple[str, ...]:
    """取字段枚举值（供 Pydantic ``Literal`` 映射派生，避免第二份枚举定义）。"""
    field = get_field(table_name, field_name)
    if field is None or not field.enum:
        raise KeyError(f"规范字段模型未登记该枚举字段: {table_name}.{field_name}")
    return tuple(field.enum)


def pydantic_field_kwargs(table_name: str, field_name: str) -> dict[str, Any]:
    """由规范字段模型派生 Pydantic ``Field(...)`` 约束参数。

    本函数只是**映射派生**（不新增、不改写规则）：Pydantic 契约模型借此引用 registry，
    不再自行声明必填/范围/枚举，从而满足“校验器与契约模型不得维护第二份规则定义”。
    """
    field = get_field(table_name, field_name)
    if field is None:
        raise KeyError(f"规范字段模型未登记该字段: {table_name}.{field_name}")
    kwargs: dict[str, Any] = {}
    if field.dtype in ("int", "float"):
        if field.ge is not None:
            kwargs["ge"] = field.ge
        if field.gt is not None:
            kwargs["gt"] = field.gt
        if field.le is not None:
            kwargs["le"] = field.le
        if field.lt is not None:
            kwargs["lt"] = field.lt
    if field.dtype == "string" and field.required:
        kwargs["min_length"] = 1
    if field.has_default:
        if isinstance(field.default, dict):
            kwargs["default_factory"] = lambda d=field.default: dict(d)
        elif isinstance(field.default, list):
            kwargs["default_factory"] = lambda d=field.default: list(d)
        else:
            kwargs["default"] = field.default
    elif not field.required:
        # 可空且无显式默认：保持“缺省即 None”的映射语义
        kwargs["default"] = None
    return kwargs


__all__ = [
    "ERROR",
    "WARNING",
    "INFO",
    "SEVERITIES",
    "ErrorCodeSpec",
    "ERROR_CODES",
    "FieldRule",
    "CrossFieldRule",
    "ConditionalRule",
    "TableRule",
    "TABLES",
    "APPROVED_TABLE_NAMES",
    "DEFERRED_ENTITIES",
    "has_table",
    "get_table",
    "get_field",
    "list_table_names",
    "is_deferred",
    "describe_table",
    "describe_table_meta",
    "enum_values",
    "pydantic_field_kwargs",
    "INVENTORY_POLICY_TYPES",
    "INVENTORY_REVIEW_MODES",
    "INVENTORY_ASSIGNMENT_SCOPES",
    "INVENTORY_VALUE_SOURCES",
    "MIGRATED_REORDER_POINT_SOURCE",
    "MIGRATED_SAFETY_STOCK_SOURCE",
    "DERIVED_ORDER_QTY_SOURCE",
    "INHERITED_POLICY_SOURCE",
    "NO_FLOOR_SOURCE",
    "POLICY_CONFIG_TABLE_NAMES",
    "FACILITY_INCLUSION_TYPES",
    "SITE_FACILITY_OPTIONS",
    "ASSETS_CONSTRAINTS",
    "FACILITY_CAPACITY_TIERS",
    "NO_L2_TABLE_NAMES",
    "NO_L3_RULE_TYPES",
    "NO_L3_TARIFF_TYPES",
    "NO_L3_TAX_BASES",
    "NO_L3_RATE_KINDS",
    "NO_L3_RATE_SCOPES",
    "NO_L3_OUTAGE_TARGETS",
    "NO_L3_BUCKET_TYPES",
    "NO_L3_CAP_UNITS",
    "NO_BUSINESS_RULES",
    "NO_TARIFFS",
    "NO_PIECEWISE_RATES",
    "NO_REVENUE_RATES",
    "NO_SAFETY_STOCK_TARGETS",
    "NO_OUTAGE_WINDOWS",
    "NO_PLANNING_BUCKETS",
    "NO_CARBON_FACTORS",
    "NO_L3_TABLE_NAMES",
    "ASSUMPTION_SET_STATUSES",
    "ASSUMPTION_TYPES",
    "ASSUMPTION_SCOPES",
    "ASSUMPTION_TYPE_SCOPES",
    "ASSUMPTION_OBJECTIVE_MODES",
    "AOP_METRICS",
    "BUSINESS_ASSUMPTION_SETS",
    "BUSINESS_ASSUMPTIONS",
    "AOP_TARGETS",
    "BUSINESS_ASSUMPTION_SITE_STATES",
    "BUSINESS_ASSUMPTION_RUN_PARAMS",
    "BUSINESS_ASSUMPTION_TABLE_NAMES",
]
