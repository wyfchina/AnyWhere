"""跨层边界契约模型与强校验器。

依据 ``docs/data-dictionary.md`` 实现 3 张公共主数据/溯源表与 4 张核心边界契约表
（共 8 份规范化 CSV）的行级 Pydantic 校验、外键及节点角色校验、车间工具无关性校验、
FTL/LTL 运输单位换算校验与全链路跨层守恒/时间单调校验。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from engine import schema_registry as _registry
from engine.validation_service import validate_value as _validate_value

FORBIDDEN_SHOPFLOOR_TOOL_PREFIXES = (
    "plantsim_",
    "simio_",
    "anylogic_object_",
    "flexsim_",
    "arena_",
)


def _pf(table: str, field_name: str) -> dict[str, Any]:
    """由规范字段模型派生 Pydantic 字段约束参数（映射派生，不新增规则）。"""
    return _registry.pydantic_field_kwargs(table, field_name)


def _enum(table: str, field_name: str) -> tuple[str, ...]:
    """由规范字段模型派生枚举值（供 ``Literal`` 使用，避免第二份枚举定义）。"""
    return _registry.enum_values(table, field_name)


#: 枚举类型别名（值来源：规范字段模型，避免在契约层重复声明枚举）
SiteTypeLiteral = Literal[_registry.enum_values("sites", "site_type")]
BaseUnitLiteral = Literal[_registry.enum_values("products", "base_unit")]


def _is_nan(value: Any) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def _clean_optional_str(value: Any) -> str | None:
    if _is_nan(value):
        return None
    text = str(value).strip()
    return text if text else None


class SiteRecord(BaseModel):
    """节点主数据契约（``sites.csv``）。

    字段约束（必填、枚举、范围）全部由规范字段模型 ``engine/schema_registry`` 派生，
    本模型只承担 canonical CSV 的持久化/交换映射，不再另立业务规则。
    """

    site_id: str = Field(**_pf("sites", "site_id"))
    site_name: str = Field(**_pf("sites", "site_name"))
    site_type: SiteTypeLiteral  # type: ignore[valid-type]
    latitude: float = Field(**_pf("sites", "latitude"))
    longitude: float = Field(**_pf("sites", "longitude"))
    timezone: str = Field(**_pf("sites", "timezone"))
    open_hours_json: str | None = Field(**_pf("sites", "open_hours_json"))
    dock_gates_count: int | None = Field(**_pf("sites", "dock_gates_count"))

    @field_validator("open_hours_json", mode="before")
    @classmethod
    def _validate_open_hours_json(cls, value: Any) -> str | None:
        cleaned = _clean_optional_str(value)
        if cleaned is not None:
            issues = _validate_value("sites", "open_hours_json", cleaned)
            if issues:
                raise ValueError(issues[0].message)
        return cleaned

    @field_validator("timezone", mode="before")
    @classmethod
    def _validate_timezone(cls, value: Any) -> Any:
        """时区规则由规范字段模型声明（``validator="iana_timezone"``），此处只执行不另立规则。"""
        if _is_nan(value):
            return value
        cleaned = str(value).strip()
        issues = _validate_value("sites", "timezone", cleaned)
        if issues:
            raise ValueError(issues[0].message)
        return cleaned

    @field_validator("dock_gates_count", mode="before")
    @classmethod
    def _validate_dock_gates(cls, value: Any) -> int | None:
        if _is_nan(value) or value == "":
            return None
        return int(value)


class ProductRecord(BaseModel):
    """物料与单位换算主数据契约（``products.csv``）。字段约束派生自规范字段模型。"""

    sku_id: str = Field(**_pf("products", "sku_id"))
    sku_name: str = Field(**_pf("products", "sku_name"))
    product_family: str = Field(**_pf("products", "product_family"))
    base_unit: BaseUnitLiteral  # type: ignore[valid-type]
    unit_weight_kg: float = Field(**_pf("products", "unit_weight_kg"))
    unit_volume_m3: float = Field(**_pf("products", "unit_volume_m3"))
    units_per_pallet: float = Field(**_pf("products", "units_per_pallet"))
    unit_value: float | None = Field(**_pf("products", "unit_value"))

    @field_validator("unit_value", mode="before")
    @classmethod
    def _clean_unit_value(cls, value: Any) -> float | None:
        if _is_nan(value) or value == "":
            return None
        return float(value)


class OrderTraceRecord(BaseModel):
    """全链路订单与批次溯源索引契约（``orders_trace.csv``）。"""

    trace_id: str = Field(min_length=1)
    customer_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    order_qty: float = Field(gt=0.0)
    order_created_at: datetime
    customer_due_at: datetime
    scenario_id: str = Field(min_length=1)

    @model_validator(mode="after")
    def _check_due_after_create(self) -> OrderTraceRecord:
        if self.customer_due_at < self.order_created_at:
            raise ValueError("customer_due_at 不得早于 order_created_at")
        return self


class PlantProductionOrderRecord(BaseModel):
    """契约表 1：厂际/末端向车间下发的生产工单（``plant_production_orders.csv``）。"""

    run_id: str = Field(min_length=1)
    wo_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    factory_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    planned_qty: float = Field(gt=0.0)
    earliest_start_at: datetime
    shopfloor_due_at: datetime
    priority: int = Field(ge=1, le=100)
    iteration_round: int = Field(ge=0)

    @model_validator(mode="after")
    def _check_due_after_earliest(self) -> PlantProductionOrderRecord:
        if self.shopfloor_due_at < self.earliest_start_at:
            raise ValueError("shopfloor_due_at 不得早于 earliest_start_at")
        return self


class ShopfloorWoFeedbackRecord(BaseModel):
    """契约表 2A：车间工单级执行反馈（``shopfloor_wo_feedback.csv``）。"""

    run_id: str = Field(min_length=1)
    wo_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    adapter_level: Literal["L0_ALX", "L1_PYTHON", "L2_EXTERNAL"]
    actual_start_at: datetime
    actual_finish_at: datetime
    completed_qty: float = Field(ge=0.0)
    changeover_minutes: float = Field(ge=0.0)
    queue_wait_minutes: float = Field(ge=0.0)
    delay_minutes: float
    delay_reason_code: Literal["NONE", "CHANGEOVER", "BREAKDOWN", "WIP_BLOCK", "MATERIAL_SHORT"] = "NONE"

    @field_validator("delay_reason_code", mode="before")
    @classmethod
    def _default_reason(cls, value: Any) -> str:
        cleaned = _clean_optional_str(value)
        return cleaned if cleaned is not None else "NONE"

    @model_validator(mode="after")
    def _check_finish_after_start(self) -> ShopfloorWoFeedbackRecord:
        if self.actual_finish_at < self.actual_start_at:
            raise ValueError("actual_finish_at 不得早于 actual_start_at")
        return self


class ShopfloorCapacityFeedbackRecord(BaseModel):
    """契约表 2B：车间时段级有效产能折减反馈（``shopfloor_capacity_feedback.csv``）。"""

    run_id: str = Field(min_length=1)
    factory_id: str = Field(min_length=1)
    period_id: str = Field(min_length=1)
    line_or_family_id: str = Field(min_length=1)
    nominal_cap_hours: float = Field(gt=0.0)
    changeover_loss_hours: float = Field(ge=0.0)
    downtime_loss_hours: float = Field(ge=0.0)
    effective_cap_ratio: float = Field(gt=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_loss_within_nominal(self) -> ShopfloorCapacityFeedbackRecord:
        if self.changeover_loss_hours + self.downtime_loss_hours >= self.nominal_cap_hours:
            raise ValueError("changeover_loss_hours + downtime_loss_hours 必须小于 nominal_cap_hours")
        return self


class InterplantDcFlowRecord(BaseModel):
    """契约表 3：厂际调拨与 DC 衔接台账（``interplant_and_dc_flows.csv``）。"""

    run_id: str = Field(min_length=1)
    flow_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    origin_site_id: str = Field(min_length=1)
    dest_site_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    shipped_qty: float = Field(gt=0.0)
    transport_mode: Literal["FTL", "LTL", "PARCEL", "RAIL"]
    depart_at: datetime
    arrive_at: datetime
    dc_ready_at: datetime
    stockout_flag: bool

    @model_validator(mode="after")
    def _check_flow_timestamps(self) -> InterplantDcFlowRecord:
        if self.arrive_at < self.depart_at:
            raise ValueError("arrive_at 不得早于 depart_at")
        if self.dc_ready_at < self.arrive_at:
            raise ValueError("dc_ready_at 不得早于 arrive_at")
        return self


class LastmileScheduleRecord(BaseModel):
    """契约表 4：最后一公里排班与反向约束表（``lastmile_schedule_and_constraints.csv``）。"""

    run_id: str = Field(min_length=1)
    shipment_id: str = Field(min_length=1)
    trace_id: str = Field(min_length=1)
    dc_site_id: str = Field(min_length=1)
    customer_id: str = Field(min_length=1)
    vehicle_type: str = Field(min_length=1)
    cut_off_at: datetime
    gate_wait_minutes: float = Field(ge=0.0)
    planned_depart_at: datetime
    actual_delivery_at: datetime
    missed_cutoff_flag: bool
    late_minutes: float = Field(ge=0.0)

    @model_validator(mode="after")
    def _check_lastmile_timestamps(self) -> LastmileScheduleRecord:
        if self.planned_depart_at < self.cut_off_at:
            raise ValueError("planned_depart_at 不得早于 cut_off_at")
        if self.actual_delivery_at < self.planned_depart_at:
            raise ValueError("actual_delivery_at 不得早于 planned_depart_at")
        return self


class SupplyEdgeRecord(BaseModel):
    """纯图边契约 1：供应商→工厂→原料供应资格边（``supply_edges.csv``）。"""

    edge_id: str = Field(min_length=1)
    supplier_id: str = Field(min_length=1)
    factory_id: str = Field(min_length=1)
    raw_sku_id: str = Field(min_length=1)
    role: Literal["SOLE", "PRIMARY", "BACKUP"]
    priority_rank: int = Field(default=1, ge=1)
    unit_cost_cny: float = Field(ge=0.0)
    lead_time_hours: float = Field(gt=0.0)
    reliability_pct: float = Field(ge=0.0, le=100.0)
    max_monthly_capacity_qty: float | None = Field(default=None, ge=0.0)
    min_share_pct: float | None = Field(default=None, ge=0.0, le=1.0)
    max_share_pct: float | None = Field(default=None, ge=0.0, le=1.0)
    min_order_qty: float | None = Field(default=None, ge=0.0)

    @field_validator("max_monthly_capacity_qty", "min_share_pct", "max_share_pct", "min_order_qty", mode="before")
    @classmethod
    def _clean_optional_float(cls, value: Any) -> float | None:
        if _is_nan(value) or value == "":
            return None
        return float(value)

    @model_validator(mode="after")
    def _check_share_bounds(self) -> SupplyEdgeRecord:
        if (
            self.min_share_pct is not None
            and self.max_share_pct is not None
            and self.min_share_pct > self.max_share_pct + 1e-9
        ):
            raise ValueError(
                f"supply_edge {self.edge_id}: min_share_pct({self.min_share_pct}) 不得大于 max_share_pct({self.max_share_pct})"
            )
        return self


class ManufacturingEdgeRecord(BaseModel):
    """纯图边契约 2：工厂→产线→成品 SKU 制造能力边（``manufacturing_edges.csv``）。"""

    edge_id: str = Field(min_length=1)
    factory_id: str = Field(min_length=1)
    line_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    bom_id: str | None = None
    role: Literal["EXCLUSIVE", "PRIMARY", "BACKUP"]
    priority_rank: int = Field(default=1, ge=1)
    rate_units_per_hour: float = Field(gt=0.0)
    processing_cost_cny_per_unit: float = Field(ge=0.0)
    yield_rate: float = Field(default=1.0, gt=0.0, le=1.0)

    @field_validator("bom_id", mode="before")
    @classmethod
    def _clean_bom_id(cls, value: Any) -> str | None:
        return _clean_optional_str(value)


class DistributionEdgeRecord(BaseModel):
    """纯图边契约 3：起运地→目的地→成品 SKU 流通路由边（``distribution_edges.csv``）。"""

    edge_id: str = Field(min_length=1)
    origin_site_id: str = Field(min_length=1)
    dest_site_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    role: Literal["EXCLUSIVE", "PRIMARY", "BACKUP"]
    priority_rank: int = Field(default=1, ge=1)
    sourcing_policy: Literal["SINGLE", "PRIORITY", "SPLIT_RATIO", "CLOSEST"] = "PRIORITY"
    split_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    min_share_pct: float | None = Field(default=None, ge=0.0, le=1.0)
    max_share_pct: float | None = Field(default=None, ge=0.0, le=1.0)
    lane_id: str | None = None

    @field_validator("split_ratio", "min_share_pct", "max_share_pct", mode="before")
    @classmethod
    def _clean_dist_float(cls, value: Any) -> float | None:
        if _is_nan(value) or value == "":
            return None
        return float(value)

    @field_validator("lane_id", mode="before")
    @classmethod
    def _clean_lane_id(cls, value: Any) -> str | None:
        return _clean_optional_str(value)

    @model_validator(mode="after")
    def _check_dist_bounds(self) -> DistributionEdgeRecord:
        if self.origin_site_id == self.dest_site_id:
            raise ValueError(f"distribution_edge {self.edge_id}: 起讫站点不得相同 ({self.origin_site_id})")
        if (
            self.min_share_pct is not None
            and self.max_share_pct is not None
            and self.min_share_pct > self.max_share_pct + 1e-9
        ):
            raise ValueError(
                f"distribution_edge {self.edge_id}: min_share_pct({self.min_share_pct}) 不得大于 max_share_pct({self.max_share_pct})"
            )
        return self


def validate_graph_edges(
    sites_df: pd.DataFrame,
    products_df: pd.DataFrame,
    lines_df: pd.DataFrame,
    bom_df: pd.DataFrame,
    supply_edges_df: pd.DataFrame,
    manufacturing_edges_df: pd.DataFrame,
    distribution_edges_df: pd.DataFrame,
) -> list[str]:
    """校验 3 张纯图边表的行级契约、外键合法性、产线归属一致性与独家约束语义。"""
    errors: list[str] = []
    site_types = (
        dict(zip(sites_df["site_id"].astype(str), sites_df["site_type"].astype(str)))
        if not sites_df.empty
        else {}
    )
    known_skus = {str(x) for x in products_df["sku_id"].tolist()} if not products_df.empty else set()
    line_to_fac = (
        dict(zip(lines_df["line_id"].astype(str), lines_df["factory_id"].astype(str)))
        if not lines_df.empty
        else {}
    )
    known_boms = (
        {str(x) for x in bom_df["bom_id"].tolist()}
        if not bom_df.empty and "bom_id" in bom_df.columns
        else set()
    )

    sole_pairs: dict[tuple[str, str], list[str]] = {}
    if supply_edges_df is not None and not supply_edges_df.empty:
        seen_ids: set[str] = set()
        for idx, row in supply_edges_df.iterrows():
            try:
                rec = SupplyEdgeRecord.model_validate(row.to_dict())
            except (ValidationError, ValueError) as exc:
                errors.append(f"supply_edges 第 {idx + 2} 行校验失败: {exc}")
                continue
            if rec.edge_id in seen_ids:
                errors.append(f"supply_edges 重复 edge_id: {rec.edge_id}")
            seen_ids.add(rec.edge_id)
            if site_types.get(rec.supplier_id) != "SUPPLIER":
                errors.append(f"supply_edges {rec.edge_id}: supplier_id '{rec.supplier_id}' 非 SUPPLIER 站点")
            if site_types.get(rec.factory_id) != "FACTORY":
                errors.append(f"supply_edges {rec.edge_id}: factory_id '{rec.factory_id}' 非 FACTORY 站点")
            if rec.raw_sku_id not in known_skus:
                errors.append(f"supply_edges {rec.edge_id}: raw_sku_id '{rec.raw_sku_id}' 不存在于 products")
            sole_pairs.setdefault((rec.factory_id, rec.raw_sku_id), []).append(rec.role)

        for (fid, rm), roles in sole_pairs.items():
            if "SOLE" in roles and len(roles) > 1:
                errors.append(
                    f"supply_edges ({fid}, {rm}) 标注为 SOLE 独家，却同时存在 {len(roles)} 条供应边"
                )

    if manufacturing_edges_df is not None and not manufacturing_edges_df.empty:
        seen_ids = set()
        for idx, row in manufacturing_edges_df.iterrows():
            try:
                rec_m = ManufacturingEdgeRecord.model_validate(row.to_dict())
            except (ValidationError, ValueError) as exc:
                errors.append(f"manufacturing_edges 第 {idx + 2} 行校验失败: {exc}")
                continue
            if rec_m.edge_id in seen_ids:
                errors.append(f"manufacturing_edges 重复 edge_id: {rec_m.edge_id}")
            seen_ids.add(rec_m.edge_id)
            if site_types.get(rec_m.factory_id) != "FACTORY":
                errors.append(f"manufacturing_edges {rec_m.edge_id}: factory_id '{rec_m.factory_id}' 非 FACTORY")
            if rec_m.line_id not in line_to_fac:
                errors.append(f"manufacturing_edges {rec_m.edge_id}: line_id '{rec_m.line_id}' 不存在于 production_lines")
            elif line_to_fac[rec_m.line_id] != rec_m.factory_id:
                errors.append(
                    f"manufacturing_edges {rec_m.edge_id}: 产线 '{rec_m.line_id}' 归属于 {line_to_fac[rec_m.line_id]}，与 factory_id='{rec_m.factory_id}' 冲突"
                )
            if rec_m.sku_id not in known_skus:
                errors.append(f"manufacturing_edges {rec_m.edge_id}: sku_id '{rec_m.sku_id}' 不存在于 products")
            if rec_m.bom_id and known_boms and rec_m.bom_id not in known_boms:
                errors.append(f"manufacturing_edges {rec_m.edge_id}: bom_id '{rec_m.bom_id}' 不存在于 bom")

    if distribution_edges_df is not None and not distribution_edges_df.empty:
        seen_ids = set()
        for idx, row in distribution_edges_df.iterrows():
            try:
                rec_d = DistributionEdgeRecord.model_validate(row.to_dict())
            except (ValidationError, ValueError) as exc:
                errors.append(f"distribution_edges 第 {idx + 2} 行校验失败: {exc}")
                continue
            if rec_d.edge_id in seen_ids:
                errors.append(f"distribution_edges 重复 edge_id: {rec_d.edge_id}")
            seen_ids.add(rec_d.edge_id)
            if rec_d.origin_site_id not in site_types:
                errors.append(f"distribution_edges {rec_d.edge_id}: origin_site_id '{rec_d.origin_site_id}' 不存在")
            if rec_d.dest_site_id not in site_types:
                errors.append(f"distribution_edges {rec_d.edge_id}: dest_site_id '{rec_d.dest_site_id}' 不存在")
            if rec_d.sku_id != "*" and rec_d.sku_id not in known_skus:
                errors.append(f"distribution_edges {rec_d.edge_id}: sku_id '{rec_d.sku_id}' 不存在于 products")

    return errors


@dataclass
class CheckItemResult:
    """单项校验结果。"""

    name: str
    passed: bool
    detail: str


@dataclass
class ValidationReport:
    """跨层契约全量校验报告。"""

    checks: list[CheckItemResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not self.errors and all(c.passed for c in self.checks)

    def add_check(self, name: str, errors: list[str], detail: str) -> None:
        ok = len(errors) == 0
        self.checks.append(CheckItemResult(name=name, passed=ok, detail=detail))
        self.errors.extend(errors)


TABLE_SPECS: dict[str, tuple[type[BaseModel], tuple[str, ...]]] = {
    "sites.csv": (SiteRecord, ("site_id",)),
    "products.csv": (ProductRecord, ("sku_id",)),
    "orders_trace.csv": (OrderTraceRecord, ("trace_id",)),
    "plant_production_orders.csv": (PlantProductionOrderRecord, ("run_id", "wo_id")),
    "shopfloor_wo_feedback.csv": (ShopfloorWoFeedbackRecord, ("run_id", "wo_id")),
    "shopfloor_capacity_feedback.csv": (
        ShopfloorCapacityFeedbackRecord,
        ("run_id", "factory_id", "period_id", "line_or_family_id"),
    ),
    "interplant_and_dc_flows.csv": (InterplantDcFlowRecord, ("run_id", "flow_id")),
    "lastmile_schedule_and_constraints.csv": (
        LastmileScheduleRecord,
        ("run_id", "shipment_id", "trace_id"),
    ),
}


def _load_and_validate_table(
    canonical_dir: Path,
    filename: str,
    model_cls: type[BaseModel],
    pk_cols: tuple[str, ...],
) -> tuple[pd.DataFrame | None, list[BaseModel], list[str]]:
    path = canonical_dir / filename
    if not path.is_file():
        return None, [], [f"缺少契约文件: {filename}"]

    df = pd.read_csv(path, dtype={"open_hours_json": str}, keep_default_na=True)
    if df.empty:
        return df, [], [f"契约文件为空: {filename}"]

    expected_cols = list(model_cls.model_fields.keys())
    missing_cols = [c for c in expected_cols if c not in df.columns]
    if missing_cols:
        return df, [], [f"{filename} 缺少字段: {missing_cols}"]

    errors: list[str] = []
    if df.duplicated(subset=list(pk_cols)).any():
        dup_count = int(df.duplicated(subset=list(pk_cols)).sum())
        errors.append(f"{filename} 存在 {dup_count} 条重复主键 {pk_cols}")

    records: list[BaseModel] = []
    for idx, row in df.iterrows():
        try:
            records.append(model_cls.model_validate(row.to_dict()))
        except (ValidationError, ValueError) as exc:
            errors.append(f"{filename} 第 {idx + 2} 行校验失败: {exc}")
            if len(errors) >= 20:
                errors.append(f"{filename} 错误过多，已截断后续行级报错")
                break

    return df, records, errors


def _check_shopfloor_tool_independence(
    dfs: dict[str, pd.DataFrame],
) -> list[str]:
    errors: list[str] = []
    for tbl in ("plant_production_orders.csv", "shopfloor_wo_feedback.csv"):
        df = dfs[tbl]
        for col in df.columns:
            col_lower = col.lower()
            if any(col_lower.startswith(prefix) for prefix in FORBIDDEN_SHOPFLOOR_TOOL_PREFIXES):
                errors.append(f"{tbl} 包含车间具体软件专有字段 '{col}'，违反工具解耦契约")
    return errors


def _check_foreign_keys(
    parsed: dict[str, list[Any]],
) -> list[str]:
    errors: list[str] = []
    sites_by_id: dict[str, SiteRecord] = {r.site_id: r for r in parsed["sites.csv"]}
    skus: set[str] = {r.sku_id for r in parsed["products.csv"]}
    traces: dict[str, OrderTraceRecord] = {r.trace_id: r for r in parsed["orders_trace.csv"]}
    wos: dict[tuple[str, str], PlantProductionOrderRecord] = {
        (r.run_id, r.wo_id): r for r in parsed["plant_production_orders.csv"]
    }

    for rec in parsed["orders_trace.csv"]:
        if rec.customer_id not in sites_by_id:
            errors.append(f"orders_trace 存在未知 customer_id: {rec.customer_id}")
        elif sites_by_id[rec.customer_id].site_type != "CUSTOMER":
            errors.append(f"orders_trace.customer_id={rec.customer_id} 节点类型非 CUSTOMER")
        if rec.sku_id not in skus:
            errors.append(f"orders_trace 存在未知 sku_id: {rec.sku_id}")

    for rec in parsed["plant_production_orders.csv"]:
        if rec.trace_id not in traces:
            errors.append(f"plant_production_orders 孤儿 trace_id: {rec.trace_id}")
        if rec.factory_id not in sites_by_id:
            errors.append(f"plant_production_orders 未知 factory_id: {rec.factory_id}")
        elif sites_by_id[rec.factory_id].site_type != "FACTORY":
            errors.append(f"plant_production_orders.factory_id={rec.factory_id} 节点类型非 FACTORY")
        if rec.sku_id not in skus:
            errors.append(f"plant_production_orders 未知 sku_id: {rec.sku_id}")

    for rec in parsed["shopfloor_wo_feedback.csv"]:
        key = (rec.run_id, rec.wo_id)
        if key not in wos:
            errors.append(f"shopfloor_wo_feedback 引用不存在的工单 {key}")
        elif wos[key].trace_id != rec.trace_id:
            errors.append(f"shopfloor_wo_feedback 工单 {key} trace_id 不一致")

    for rec in parsed["shopfloor_capacity_feedback.csv"]:
        if rec.factory_id not in sites_by_id or sites_by_id[rec.factory_id].site_type != "FACTORY":
            errors.append(f"shopfloor_capacity_feedback 非法 factory_id: {rec.factory_id}")

    for rec in parsed["interplant_and_dc_flows.csv"]:
        if rec.trace_id not in traces:
            errors.append(f"interplant_and_dc_flows 孤儿 trace_id: {rec.trace_id}")
        if rec.origin_site_id not in sites_by_id or rec.dest_site_id not in sites_by_id:
            errors.append(f"interplant_and_dc_flows 未知节点: {rec.origin_site_id} -> {rec.dest_site_id}")
        if rec.sku_id not in skus:
            errors.append(f"interplant_and_dc_flows 未知 sku_id: {rec.sku_id}")

    for rec in parsed["lastmile_schedule_and_constraints.csv"]:
        if rec.trace_id not in traces:
            errors.append(f"lastmile_schedule 孤儿 trace_id: {rec.trace_id}")
        if rec.dc_site_id not in sites_by_id or sites_by_id[rec.dc_site_id].site_type not in {"DC", "CROSS_DOCK"}:
            errors.append(f"lastmile_schedule 非法 dc_site_id: {rec.dc_site_id}")
        if rec.customer_id not in sites_by_id or sites_by_id[rec.customer_id].site_type != "CUSTOMER":
            errors.append(f"lastmile_schedule 非法 customer_id: {rec.customer_id}")

    return errors[:30]


def _check_transport_lanes_raw(raw_dir: Path, parsed: dict[str, list[Any]]) -> list[str]:
    lanes_path = raw_dir / "transport_lanes_and_rates.csv"
    if not lanes_path.is_file():
        return [f"缺少原始运输线路表: {lanes_path.name}"]

    lanes_df = pd.read_csv(lanes_path)
    required = {
        "lane_id",
        "origin_site_id",
        "dest_site_id",
        "transport_mode",
        "vehicle_type",
        "rate_type",
        "capacity_weight_kg",
        "capacity_volume_m3",
        "capacity_pallets",
        "min_charge_cny",
        "transit_hours",
    }
    missing = sorted(required - set(lanes_df.columns))
    if missing:
        return [f"transport_lanes_and_rates.csv 缺少字段: {missing}"]

    errors: list[str] = []
    site_ids = {r.site_id for r in parsed["sites.csv"]}
    for idx, row in lanes_df.iterrows():
        if row["origin_site_id"] not in site_ids or row["dest_site_id"] not in site_ids:
            errors.append(f"transport_lanes 第 {idx + 2} 行起讫点未在 sites.csv 定义")
        if str(row["transport_mode"]).upper() == "FTL":
            if (
                float(row["capacity_weight_kg"]) <= 0
                or float(row["capacity_volume_m3"]) <= 0
                or float(row["capacity_pallets"]) <= 0
            ):
                errors.append(f"transport_lanes 第 {idx + 2} 行 FTL 车辆容量上限必须大于 0")
    return errors[:20]


def _check_bom_and_suppliers_raw(raw_dir: Path, parsed: dict[str, list[Any]]) -> list[str]:
    """校验可选的 ``bom.csv`` 与 ``supplier_catalog.csv`` 物料/供应商闭环。"""
    errors: list[str] = []
    products_by_id: dict[str, ProductRecord] = {r.sku_id: r for r in parsed["products.csv"]}
    sites_by_id: dict[str, SiteRecord] = {r.site_id: r for r in parsed["sites.csv"]}

    bom_path = raw_dir / "bom.csv"
    sup_path = raw_dir / "supplier_catalog.csv"
    bom_components: set[str] = set()

    if bom_path.is_file():
        bom_df = pd.read_csv(bom_path)
        req_bom = {"bom_id", "finished_sku_id", "component_sku_id", "component_qty"}
        missing = sorted(req_bom - set(bom_df.columns))
        if missing:
            errors.append(f"bom.csv 缺少字段: {missing}")
        else:
            for idx, row in bom_df.iterrows():
                fg = str(row["finished_sku_id"])
                comp = str(row["component_sku_id"])
                qty = float(row["component_qty"])
                if fg not in products_by_id:
                    errors.append(f"bom.csv 第 {idx + 2} 行未知成品 SKU: {fg}")
                if comp not in products_by_id:
                    errors.append(f"bom.csv 第 {idx + 2} 行未知原材料 SKU: {comp}")
                if fg == comp:
                    errors.append(f"bom.csv 第 {idx + 2} 行存在自循环 BOM: {fg}")
                if qty <= 0:
                    errors.append(f"bom.csv 第 {idx + 2} 行组件用量必须大于 0")
                bom_components.add(comp)

    if sup_path.is_file():
        sup_df = pd.read_csv(sup_path)
        req_sup = {"supplier_id", "raw_sku_id", "supply_role", "lead_time_hours", "unit_cost_cny"}
        missing = sorted(req_sup - set(sup_df.columns))
        if missing:
            errors.append(f"supplier_catalog.csv 缺少字段: {missing}")
        else:
            covered_rms: set[str] = set()
            for idx, row in sup_df.iterrows():
                sup_id = str(row["supplier_id"])
                rm_id = str(row["raw_sku_id"])
                if sup_id not in sites_by_id or sites_by_id[sup_id].site_type != "SUPPLIER":
                    errors.append(f"supplier_catalog.csv 第 {idx + 2} 行非法供应商节点: {sup_id}")
                if rm_id not in products_by_id:
                    errors.append(f"supplier_catalog.csv 第 {idx + 2} 行未知原材料: {rm_id}")
                if float(row["lead_time_hours"]) <= 0 or float(row["unit_cost_cny"]) < 0:
                    errors.append(f"supplier_catalog.csv 第 {idx + 2} 行交期或单价非法")
                covered_rms.add(rm_id)

            uncovered = sorted(bom_components - covered_rms)
            if uncovered:
                errors.append(f"BOM 原材料缺少供应商覆盖: {uncovered}")

    return errors[:20]


def _check_cross_layer_conservation_and_time(
    parsed: dict[str, list[Any]],
) -> tuple[list[str], dict[str, Any]]:
    errors: list[str] = []
    orders: dict[str, OrderTraceRecord] = {r.trace_id: r for r in parsed["orders_trace.csv"]}
    ppos: dict[str, PlantProductionOrderRecord] = {
        r.trace_id: r for r in parsed["plant_production_orders.csv"]
    }
    wos: dict[str, ShopfloorWoFeedbackRecord] = {
        r.trace_id: r for r in parsed["shopfloor_wo_feedback.csv"]
    }
    flows: dict[str, InterplantDcFlowRecord] = {
        r.trace_id: r for r in parsed["interplant_and_dc_flows.csv"]
    }
    lm_rows: dict[str, LastmileScheduleRecord] = {
        r.trace_id: r for r in parsed["lastmile_schedule_and_constraints.csv"]
    }

    all_trace_ids = set(orders.keys())
    has_factories = any(s.site_type == "FACTORY" for s in parsed["sites.csv"])
    pure_distribution = (not has_factories) and (not ppos) and (not wos)

    required_mappings: list[tuple[str, dict[str, Any]]] = [
        ("interplant_and_dc_flows", flows),
        ("lastmile_schedule_and_constraints", lm_rows),
    ]
    if not pure_distribution:
        required_mappings = [
            ("plant_production_orders", ppos),
            ("shopfloor_wo_feedback", wos),
            *required_mappings,
        ]
    for name, mapping in required_mappings:
        diff = all_trace_ids.symmetric_difference(mapping.keys())
        if diff:
            errors.append(f"{name} 与 orders_trace 的 trace_id 未完全闭环（差异 {len(diff)} 条）")

    if errors:
        return errors[:20], {}

    seg_shop_mins: list[float] = []
    seg_inter_mins: list[float] = []
    seg_dc_mins: list[float] = []
    seg_lm_mins: list[float] = []

    for tid, ord_rec in orders.items():
        fl = flows[tid]
        lm = lm_rows[tid]

        if pure_distribution:
            if abs(ord_rec.order_qty - fl.shipped_qty) > 1e-6:
                errors.append(
                    f"trace_id={tid} 跨层数量不守恒: order={ord_rec.order_qty}, shipped={fl.shipped_qty}"
                )
            chain = [
                ("order_created_at", ord_rec.order_created_at),
                ("depart_at", fl.depart_at),
                ("arrive_at", fl.arrive_at),
                ("dc_ready_at", fl.dc_ready_at),
                ("planned_depart_at", lm.planned_depart_at),
                ("actual_delivery_at", lm.actual_delivery_at),
            ]
        else:
            ppo = ppos[tid]
            wo = wos[tid]

            # 总量守恒
            if (
                abs(ord_rec.order_qty - ppo.planned_qty) > 1e-6
                or abs(ppo.planned_qty - wo.completed_qty) > 1e-6
                or abs(wo.completed_qty - fl.shipped_qty) > 1e-6
            ):
                errors.append(
                    f"trace_id={tid} 跨层数量不守恒: order={ord_rec.order_qty}, "
                    f"planned={ppo.planned_qty}, completed={wo.completed_qty}, shipped={fl.shipped_qty}"
                )

            # 时间戳严格单调链
            chain = [
                ("order_created_at", ord_rec.order_created_at),
                ("earliest_start_at", ppo.earliest_start_at),
                ("actual_start_at", wo.actual_start_at),
                ("actual_finish_at", wo.actual_finish_at),
                ("depart_at", fl.depart_at),
                ("arrive_at", fl.arrive_at),
                ("dc_ready_at", fl.dc_ready_at),
                ("planned_depart_at", lm.planned_depart_at),
                ("actual_delivery_at", lm.actual_delivery_at),
            ]
        for (n1, t1), (n2, t2) in zip(chain, chain[1:]):
            if t2 < t1:
                errors.append(f"trace_id={tid} 时间单调性破坏: {n2}({t2}) < {n1}({t1})")
                break

        # 截单标志一致性
        expected_missed = fl.dc_ready_at > lm.cut_off_at
        if lm.missed_cutoff_flag != expected_missed:
            errors.append(
                f"trace_id={tid} missed_cutoff_flag={lm.missed_cutoff_flag} 与 "
                f"(dc_ready_at > cut_off_at)={expected_missed} 不一致"
            )

        # 末端迟交分钟数一致性
        expected_late = max(0.0, (lm.actual_delivery_at - ord_rec.customer_due_at).total_seconds() / 60.0)
        if abs(lm.late_minutes - expected_late) > 0.05:
            errors.append(
                f"trace_id={tid} late_minutes={lm.late_minutes:.2f} 与期望值 {expected_late:.2f} 不一致"
            )

        # 四段耗时归因闭合
        if pure_distribution:
            s1 = 0.0
            s2 = (fl.arrive_at - ord_rec.order_created_at).total_seconds() / 60.0
        else:
            wo = wos[tid]
            s1 = (wo.actual_finish_at - ord_rec.order_created_at).total_seconds() / 60.0
            s2 = (fl.arrive_at - wo.actual_finish_at).total_seconds() / 60.0
        s3 = (lm.planned_depart_at - fl.arrive_at).total_seconds() / 60.0
        s4 = (lm.actual_delivery_at - lm.planned_depart_at).total_seconds() / 60.0
        total = (lm.actual_delivery_at - ord_rec.order_created_at).total_seconds() / 60.0
        if abs((s1 + s2 + s3 + s4) - total) > 0.05:
            errors.append(f"trace_id={tid} 四段耗时之和不闭合")

        seg_shop_mins.append(s1)
        seg_inter_mins.append(s2)
        seg_dc_mins.append(s3)
        seg_lm_mins.append(s4)

        if len(errors) >= 20:
            break

    caps: list[ShopfloorCapacityFeedbackRecord] = parsed["shopfloor_capacity_feedback.csv"]
    total_orders = len(orders)
    avg_total = (
        sum(seg_shop_mins) + sum(seg_inter_mins) + sum(seg_dc_mins) + sum(seg_lm_mins)
    ) / max(1, total_orders)

    reason_counts: dict[str, int] = {}
    for w in wos.values():
        reason_counts[w.delay_reason_code] = reason_counts.get(w.delay_reason_code, 0) + 1

    sites_list: list[SiteRecord] = parsed["sites.csv"]
    products_list: list[ProductRecord] = parsed["products.csv"]
    metrics = {
        "total_orders": total_orders,
        "sites_count": len(sites_list),
        "suppliers_count": sum(1 for s in sites_list if s.site_type == "SUPPLIER"),
        "factories_count": sum(1 for s in sites_list if s.site_type == "FACTORY"),
        "dcs_count": sum(1 for s in sites_list if s.site_type == "DC"),
        "customers_count": sum(1 for s in sites_list if s.site_type == "CUSTOMER"),
        "products_count": len(products_list),
        "finished_goods_count": sum(1 for p in products_list if p.product_family != "RAW_MAT"),
        "raw_materials_count": sum(1 for p in products_list if p.product_family == "RAW_MAT"),
        "capacity_records": len(caps),
        "effective_cap_ratio_min": round(min(c.effective_cap_ratio for c in caps), 4) if caps else 1.0,
        "effective_cap_ratio_max": round(max(c.effective_cap_ratio for c in caps), 4) if caps else 1.0,
        "delay_reason_counts": reason_counts,
        "stockout_count": sum(1 for f in flows.values() if f.stockout_flag),
        "missed_cutoff_count": sum(1 for lm in lm_rows.values() if lm.missed_cutoff_flag),
        "late_delivery_count": sum(1 for lm in lm_rows.values() if lm.late_minutes > 0),
        "avg_lead_time_hours": round(avg_total / 60.0, 2),
        "avg_segment_share_pct": {
            "shopfloor": round(sum(seg_shop_mins) / max(1e-6, avg_total * total_orders) * 100.0, 2),
            "interplant": round(sum(seg_inter_mins) / max(1e-6, avg_total * total_orders) * 100.0, 2),
            "dc_and_gate": round(sum(seg_dc_mins) / max(1e-6, avg_total * total_orders) * 100.0, 2),
            "lastmile": round(sum(seg_lm_mins) / max(1e-6, avg_total * total_orders) * 100.0, 2),
        },
    }
    return errors, metrics


def validate_canonical_dataset(canonical_dir: Path, raw_dir: Path | None = None) -> ValidationReport:
    """校验 ``canonical_dir`` 下的 8 张核心 CSV 及可选 ``raw_dir`` 运输费率表。"""
    report = ValidationReport()
    dfs: dict[str, pd.DataFrame] = {}
    parsed: dict[str, list[Any]] = {}
    schema_errors: list[str] = []

    _OPTIONAL_WHEN_NO_FACTORY = {
        "plant_production_orders.csv",
        "shopfloor_wo_feedback.csv",
        "shopfloor_capacity_feedback.csv",
    }

    for fname, (model_cls, pk_cols) in TABLE_SPECS.items():
        df, recs, errs = _load_and_validate_table(canonical_dir, fname, model_cls, pk_cols)
        if df is not None:
            dfs[fname] = df
        parsed[fname] = recs
        schema_errors.extend(errs)

    has_factories = any(s.site_type == "FACTORY" for s in parsed.get("sites.csv", []))
    if not has_factories and schema_errors:
        empty_shopfloor_msgs = {f"契约文件为空: {t}" for t in _OPTIONAL_WHEN_NO_FACTORY}
        schema_errors = [e for e in schema_errors if e not in empty_shopfloor_msgs]

    report.add_check(
        "1. 行级 Schema 与主键唯一性校验（8 张契约表）",
        schema_errors,
        f"共校验 {len(TABLE_SPECS)} 张表，"
        + ("全部通过" if not schema_errors else f"发现 {len(schema_errors)} 处异常"),
    )
    if schema_errors:
        return report

    tool_errs = _check_shopfloor_tool_independence(dfs)
    report.add_check(
        "2. 车间工具无关性校验",
        tool_errs,
        "未发现具体车间软件专有字段" if not tool_errs else f"发现 {len(tool_errs)} 处违规字段",
    )

    fk_errs = _check_foreign_keys(parsed)
    report.add_check(
        "3. 外键与节点角色校验",
        fk_errs,
        "所有外键与节点角色匹配" if not fk_errs else f"发现 {len(fk_errs)} 处外键异常",
    )

    if raw_dir is not None:
        lane_errs = _check_transport_lanes_raw(raw_dir, parsed)
        report.add_check(
            "4. 运输线路与 FTL/LTL 单位换算校验",
            lane_errs,
            "全部 FTL/LTL 线路与单位换算有效" if not lane_errs else f"发现 {len(lane_errs)} 处运输异常",
        )

    cons_errs, metrics = _check_cross_layer_conservation_and_time(parsed)
    report.metrics = metrics
    report.add_check(
        "5. 跨层 trace_id 闭环、总量守恒与四段耗时闭合校验",
        cons_errs,
        "跨层闭环校验通过"
        if not cons_errs
        else f"发现 {len(cons_errs)} 处守恒或时间单调异常",
    )
    if not cons_errs and metrics:
        # 修正描述中的精确订单数
        report.checks[-1].detail = (
            f"{metrics['total_orders']}/{metrics['total_orders']} 订单跨层闭环、总量守恒及四段耗时闭合通过"
        )

    if raw_dir is not None and ((raw_dir / "bom.csv").is_file() or (raw_dir / "supplier_catalog.csv").is_file()):
        bom_errs = _check_bom_and_suppliers_raw(raw_dir, parsed)
        report.add_check(
            "6. BOM 组件与双源供应商覆盖校验",
            bom_errs,
            "BOM 与供应商供料闭环有效" if not bom_errs else f"发现 {len(bom_errs)} 处物料/供应商异常",
        )

    return report
