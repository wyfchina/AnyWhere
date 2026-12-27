"""Anylo 规范工程库 SQLAlchemy 2.0 ORM 模型定义（SQLite 单文件优先，兼容 PostgreSQL）。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """ORM 统一基类。"""


class ProjectRow(Base):
    """项目工程元数据（``projects``）。"""

    __tablename__ = "projects"

    project_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    description: Mapped[str] = mapped_column(Text, default="")
    case_dir: Mapped[str] = mapped_column(Text, default="")
    scenario_version: Mapped[str] = mapped_column(String(32), default="3.4.3")
    scenario_type: Mapped[str] = mapped_column(String(16), default="SIM")
    horizon_start: Mapped[datetime] = mapped_column(DateTime)
    horizon_weeks: Mapped[int] = mapped_column(Integer)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Shanghai")
    currency: Mapped[str] = mapped_column(String(16), default="CNY")
    alx_export_currency: Mapped[str] = mapped_column(String(16), default="USD")
    cny_per_usd: Mapped[float] = mapped_column(Float, default=7.2)
    default_country: Mapped[str] = mapped_column(String(64), default="China")
    alx_template_path: Mapped[str] = mapped_column(Text, default="")
    lmo_window_days: Mapped[int] = mapped_column(Integer, default=7)
    manifest_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class ScenarioRow(Base):
    """场景定义与派生补丁快照（``scenarios``）。"""

    __tablename__ = "scenarios"
    __table_args__ = (UniqueConstraint("project_id", "scenario_id", name="uq_proj_scen"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("projects.project_id", ondelete="CASCADE"), index=True
    )
    scenario_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    parent_scenario_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    period_demand_multipliers_json: Mapped[str] = mapped_column(Text, default="{}")
    path_co2_per_unit_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class SiteRow(Base):
    __tablename__ = "sites"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    site_id: Mapped[str] = mapped_column(String(128))
    site_name: Mapped[str] = mapped_column(String(256))
    site_type: Mapped[str] = mapped_column(String(32))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    timezone: Mapped[str] = mapped_column(String(64))
    open_hours_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    dock_gates_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    region: Mapped[str | None] = mapped_column(String(128), nullable=True)
    country: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ProductRow(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    sku_id: Mapped[str] = mapped_column(String(128))
    sku_name: Mapped[str] = mapped_column(String(256))
    product_family: Mapped[str] = mapped_column(String(64))
    base_unit: Mapped[str] = mapped_column(String(32))
    unit_weight_kg: Mapped[float] = mapped_column(Float)
    unit_volume_m3: Mapped[float] = mapped_column(Float)
    units_per_pallet: Mapped[float] = mapped_column(Float)
    unit_value: Mapped[float | None] = mapped_column(Float, nullable=True)


class BomRow(Base):
    __tablename__ = "bom"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    bom_id: Mapped[str] = mapped_column(String(128))
    finished_sku_id: Mapped[str] = mapped_column(String(128))
    component_sku_id: Mapped[str] = mapped_column(String(128))
    component_qty: Mapped[float] = mapped_column(Float)


class SupplierCatalogRow(Base):
    __tablename__ = "supplier_catalog"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    supplier_id: Mapped[str] = mapped_column(String(128))
    raw_sku_id: Mapped[str] = mapped_column(String(128))
    supply_role: Mapped[str] = mapped_column(String(32))
    lead_time_hours: Mapped[float] = mapped_column(Float)
    unit_cost_cny: Mapped[float] = mapped_column(Float)
    reliability_pct: Mapped[float] = mapped_column(Float)


class ProductionLineRow(Base):
    __tablename__ = "production_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    line_id: Mapped[str] = mapped_column(String(128))
    factory_id: Mapped[str] = mapped_column(String(128))
    line_name: Mapped[str] = mapped_column(String(256))
    supported_families: Mapped[str] = mapped_column(Text, default="")
    daily_shift_hours: Mapped[float] = mapped_column(Float)
    rate_units_per_hour: Mapped[float] = mapped_column(Float)
    processing_cost_cny_per_unit: Mapped[float] = mapped_column(Float)


class ChangeoverRow(Base):
    __tablename__ = "changeover_matrix"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    from_sku_id: Mapped[str] = mapped_column(String(128))
    to_sku_id: Mapped[str] = mapped_column(String(128))
    changeover_minutes: Mapped[float] = mapped_column(Float)
    changeover_cost_cny: Mapped[float] = mapped_column(Float)


class ProductionShiftTierRow(Base):
    """产线班次阶梯与有效产能（``production_shift_tiers``，Q8-A 新增独立表）。

    业务主键为（产线, 期间），由规范字段模型与统一校验服务保证唯一；本表只新增，
    不修改任何既有表列。列集合与 ``engine/schema_registry.py::PRODUCTION_SHIFT_TIERS`` 对齐。
    """

    __tablename__ = "production_shift_tiers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    line_id: Mapped[str] = mapped_column(String(128))
    period_id: Mapped[str] = mapped_column(String(32), default="DEFAULT")
    season_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    base_shifts: Mapped[int] = mapped_column(Integer, default=2)
    max_shifts: Mapped[int] = mapped_column(Integer, default=3)
    hours_per_shift_month: Mapped[float] = mapped_column(Float, default=192.0)
    calibrated_effective_cap_ratio: Mapped[float] = mapped_column(Float, default=0.94)
    calibration_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    representative_weeks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extra_shift_fixed_cost_cny_per_month: Mapped[float] = mapped_column(Float, default=28000.0)
    max_overtime_hours_per_month: Mapped[float] = mapped_column(Float, default=60.0)
    overtime_cost_cny_per_hour: Mapped[float] = mapped_column(Float, default=180.0)
    subcontract_allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    subcontract_max_units_per_month: Mapped[float] = mapped_column(Float, default=0.0)
    subcontract_premium_cny_per_unit: Mapped[float] = mapped_column(Float, default=30.0)


class TransportLaneRow(Base):
    __tablename__ = "transport_lanes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    lane_id: Mapped[str] = mapped_column(String(128))
    origin_site_id: Mapped[str] = mapped_column(String(128))
    dest_site_id: Mapped[str] = mapped_column(String(128))
    transport_mode: Mapped[str] = mapped_column(String(32))
    vehicle_type: Mapped[str] = mapped_column(String(64))
    rate_type: Mapped[str] = mapped_column(String(32))
    distance_km: Mapped[float] = mapped_column(Float)
    capacity_weight_kg: Mapped[float] = mapped_column(Float)
    capacity_volume_m3: Mapped[float] = mapped_column(Float)
    capacity_pallets: Mapped[float] = mapped_column(Float)
    min_charge_cny: Mapped[float] = mapped_column(Float)
    fixed_trip_cost_cny: Mapped[float] = mapped_column(Float)
    rate_per_km_cny: Mapped[float] = mapped_column(Float)
    rate_per_kg_cny: Mapped[float] = mapped_column(Float)
    transit_hours: Mapped[float] = mapped_column(Float)
    cutoff_time_hhmm: Mapped[str] = mapped_column(String(16))


class FleetRow(Base):
    __tablename__ = "fleets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    facility_id: Mapped[str] = mapped_column(String(128))
    vehicle_type: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[float] = mapped_column(Float)
    fixed_cost_cny: Mapped[float] = mapped_column(Float, default=0.0)
    cost_time_unit: Mapped[str] = mapped_column(String(32), default="day")


class InventoryPolicyRow(Base):
    __tablename__ = "inventory_policies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    facility_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    initial_on_hand: Mapped[float] = mapped_column(Float)
    safety_stock_s: Mapped[float] = mapped_column(Float)
    target_max_S: Mapped[float] = mapped_column(Float)
    annual_holding_rate: Mapped[float] = mapped_column(Float)
    stockout_penalty_cny_per_unit: Mapped[float] = mapped_column(Float)


class SourcingRuleRow(Base):
    __tablename__ = "sourcing_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    destination_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    sourcing_type: Mapped[str] = mapped_column(String(64))
    source_ids: Mapped[str] = mapped_column(Text)


class DemandOrderRow(Base):
    __tablename__ = "demand_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    trace_id: Mapped[str] = mapped_column(String(128))
    customer_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    order_qty: Mapped[float] = mapped_column(Float)
    order_created_at: Mapped[str] = mapped_column(String(64))
    customer_due_at: Mapped[str] = mapped_column(String(64))


class FacilityExpenseRow(Base):
    __tablename__ = "facility_expenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    facility_id: Mapped[str] = mapped_column(String(128))
    expense_type: Mapped[str] = mapped_column(String(64))
    value_cny: Mapped[float] = mapped_column(Float)
    time_unit: Mapped[str] = mapped_column(String(32))
    product_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    time_period: Mapped[str] = mapped_column(String(64), default="(All periods)")


class EventRow(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    event_id: Mapped[str] = mapped_column(String(128))
    name: Mapped[str] = mapped_column(String(256))
    event_type: Mapped[str] = mapped_column(String(64))
    target_kind: Mapped[str] = mapped_column(String(64))
    target_object: Mapped[str] = mapped_column(String(128))
    new_state: Mapped[str | None] = mapped_column(String(64), nullable=True)
    coefficient: Mapped[float | None] = mapped_column(Float, nullable=True)
    occurrence_type: Mapped[str] = mapped_column(String(32), default="Date")
    occurrence_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    end_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    delay_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    trigger: Mapped[str | None] = mapped_column(String(128), nullable=True)
    probability: Mapped[float] = mapped_column(Float, default=1.0)


class SupplyEdgeRow(Base):
    """纯图边 1：供应商→工厂→原料供应资格边（``supply_edges``）。"""

    __tablename__ = "supply_edges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    edge_id: Mapped[str] = mapped_column(String(128))
    supplier_id: Mapped[str] = mapped_column(String(128))
    factory_id: Mapped[str] = mapped_column(String(128))
    raw_sku_id: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(32))
    priority_rank: Mapped[int] = mapped_column(Integer, default=1)
    unit_cost_cny: Mapped[float] = mapped_column(Float)
    lead_time_hours: Mapped[float] = mapped_column(Float)
    reliability_pct: Mapped[float] = mapped_column(Float)
    max_monthly_capacity_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_share_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_share_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_order_qty: Mapped[float | None] = mapped_column(Float, nullable=True)


class ManufacturingEdgeRow(Base):
    """纯图边 2：工厂→产线→成品 SKU 制造能力边（``manufacturing_edges``）。"""

    __tablename__ = "manufacturing_edges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    edge_id: Mapped[str] = mapped_column(String(128))
    factory_id: Mapped[str] = mapped_column(String(128))
    line_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    bom_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    role: Mapped[str] = mapped_column(String(32))
    priority_rank: Mapped[int] = mapped_column(Integer, default=1)
    rate_units_per_hour: Mapped[float] = mapped_column(Float)
    processing_cost_cny_per_unit: Mapped[float] = mapped_column(Float)
    yield_rate: Mapped[float] = mapped_column(Float, default=1.0)


class DistributionEdgeRow(Base):
    """纯图边 3：起运地→目的地→成品 SKU 流通路由边（``distribution_edges``）。"""

    __tablename__ = "distribution_edges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    edge_id: Mapped[str] = mapped_column(String(128))
    origin_site_id: Mapped[str] = mapped_column(String(128))
    dest_site_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(32))
    priority_rank: Mapped[int] = mapped_column(Integer, default=1)
    sourcing_policy: Mapped[str] = mapped_column(String(32), default="PRIORITY")
    split_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_share_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_share_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    lane_id: Mapped[str | None] = mapped_column(String(128), nullable=True)


class SimulationRunRow(Base):
    """仿真/优化执行批次台账（``simulation_runs``）。"""

    __tablename__ = "simulation_runs"

    run_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128), index=True)
    backend: Mapped[str] = mapped_column(String(64))
    seed: Mapped[int] = mapped_column(Integer, default=0)
    iter_no: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default="COMPLETED")
    converged: Mapped[bool] = mapped_column(Boolean, default=True)
    source_dir: Mapped[str] = mapped_column(Text, default="")
    summary_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class RunKpiRow(Base):
    """批次级标准化 KPI 指标（``run_kpis``）。"""

    __tablename__ = "run_kpis"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("simulation_runs.run_id", ondelete="CASCADE"), index=True
    )
    metric_group: Mapped[str] = mapped_column(String(64), default="summary")
    metric_key: Mapped[str] = mapped_column(String(128))
    metric_value: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(32), default="")


class RunTimeseriesRow(Base):
    """批次级日/周期时序指标（``run_timeseries``）。"""

    __tablename__ = "run_timeseries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("simulation_runs.run_id", ondelete="CASCADE"), index=True
    )
    metric_name: Mapped[str] = mapped_column(String(128), index=True)
    object_id: Mapped[str] = mapped_column(String(128), default="ALL")
    day_no: Mapped[float] = mapped_column(Float)
    value: Mapped[float] = mapped_column(Float)


class PlantProductionOrderRow(Base):
    """契约表 1：厂际向车间下发工单（``plant_production_orders``）。"""

    __tablename__ = "plant_production_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    wo_id: Mapped[str] = mapped_column(String(128), index=True)
    trace_id: Mapped[str] = mapped_column(String(128), index=True)
    factory_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    qty: Mapped[float] = mapped_column(Float)
    release_at: Mapped[str] = mapped_column(String(64))
    due_at: Mapped[str] = mapped_column(String(64))
    priority: Mapped[int] = mapped_column(Integer, default=1)


class ShopfloorWoFeedbackRow(Base):
    """契约表 2A：车间工单执行反馈（``shopfloor_wo_feedback``）。"""

    __tablename__ = "shopfloor_wo_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    wo_id: Mapped[str] = mapped_column(String(128), index=True)
    trace_id: Mapped[str] = mapped_column(String(128), index=True)
    line_id: Mapped[str] = mapped_column(String(128))
    actual_start_at: Mapped[str] = mapped_column(String(64))
    actual_finish_at: Mapped[str] = mapped_column(String(64))
    actual_qty: Mapped[float] = mapped_column(Float)
    scrap_qty: Mapped[float] = mapped_column(Float, default=0.0)
    changeover_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    downtime_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    queue_wait_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    delay_reason_code: Mapped[str] = mapped_column(String(64), default="NONE")


class ShopfloorCapacityFeedbackRow(Base):
    """契约表 2B：车间时段有效产能折减反馈（``shopfloor_capacity_feedback``）。"""

    __tablename__ = "shopfloor_capacity_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    factory_id: Mapped[str] = mapped_column(String(128))
    period_id: Mapped[str] = mapped_column(String(64))
    line_or_family_id: Mapped[str] = mapped_column(String(128))
    nominal_cap_hours: Mapped[float] = mapped_column(Float)
    changeover_loss_hours: Mapped[float] = mapped_column(Float)
    downtime_loss_hours: Mapped[float] = mapped_column(Float)
    effective_cap_ratio: Mapped[float] = mapped_column(Float)


class InterplantDcFlowRow(Base):
    """契约表 3：厂际调拨与 DC 衔接台账（``interplant_and_dc_flows``）。"""

    __tablename__ = "interplant_and_dc_flows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    flow_id: Mapped[str] = mapped_column(String(128), index=True)
    trace_id: Mapped[str] = mapped_column(String(128), index=True)
    origin_site_id: Mapped[str] = mapped_column(String(128))
    dest_site_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    ship_qty: Mapped[float] = mapped_column(Float)
    dispatch_at: Mapped[str] = mapped_column(String(64))
    arrival_at: Mapped[str] = mapped_column(String(64))
    transport_mode: Mapped[str] = mapped_column(String(32))
    vehicle_type: Mapped[str] = mapped_column(String(64))
    load_factor: Mapped[float] = mapped_column(Float)
    stockout_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    freight_cost_cny: Mapped[float] = mapped_column(Float, default=0.0)


class LastmileScheduleRow(Base):
    """契约表 4：最后一公里排班与反向约束（``lastmile_schedule_and_constraints``）。"""

    __tablename__ = "lastmile_schedule_and_constraints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    route_id: Mapped[str] = mapped_column(String(128), index=True)
    stop_seq: Mapped[int] = mapped_column(Integer)
    dc_id: Mapped[str] = mapped_column(String(128))
    customer_id: Mapped[str] = mapped_column(String(128))
    trace_id: Mapped[str] = mapped_column(String(128), index=True)
    planned_eta: Mapped[str] = mapped_column(String(64))
    tw_start: Mapped[str] = mapped_column(String(64))
    tw_end: Mapped[str] = mapped_column(String(64))
    dock_wait_minutes: Mapped[float] = mapped_column(Float, default=0.0)
    missed_cutoff: Mapped[bool] = mapped_column(Boolean, default=False)


class OrderTraceRow(Base):
    """全链路四段式归因追踪台账（``orders_trace``）。"""

    __tablename__ = "orders_trace"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    trace_id: Mapped[str] = mapped_column(String(128), index=True)
    customer_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    order_qty: Mapped[float] = mapped_column(Float)
    order_created_at: Mapped[str] = mapped_column(String(64))
    customer_due_at: Mapped[str] = mapped_column(String(64))
    assigned_dc_id: Mapped[str] = mapped_column(String(128))
    assigned_factory_id: Mapped[str] = mapped_column(String(128))
    linked_wo_id: Mapped[str] = mapped_column(String(128))
    linked_flow_id: Mapped[str] = mapped_column(String(128))
    linked_route_id: Mapped[str] = mapped_column(String(128))
    delivered_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    on_time_flag: Mapped[bool] = mapped_column(Boolean, default=True)
    root_cause_tag: Mapped[str] = mapped_column(String(64), default="ON_TIME")


class AsyncJobRow(Base):
    """Web 工作台本地异步任务队列表（``async_jobs``）。"""

    __tablename__ = "async_jobs"

    job_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    job_type: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(32), default="QUEUED", index=True)
    progress_pct: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str] = mapped_column(Text, default="")
    result_json: Mapped[str] = mapped_column(Text, default="{}")
    error_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class ScenarioTableEditRow(Base):
    """记录在 Web 工作台在线编辑过的主数据表，防止例行同步静默覆盖（``scenario_table_edits``）。"""

    __tablename__ = "scenario_table_edits"
    __table_args__ = (UniqueConstraint("scenario_pk", "table_name", name="uq_scen_table_edit"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    table_name: Mapped[str] = mapped_column(String(64), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class ScenarioCsvSyncStateRow(Base):
    """记录某场景某表「CSV 回写失败待同步」的持久化状态（``scenario_csv_sync_states``）。

    - **有行即待同步**：仅在 CSV 写盘失败（含重试仍失败）时写入/更新，回写成功后整行删除；
    - 与 ``scenario_table_edits``（库内已改、CSV 未回写）语义互补：后者覆盖「用户选择不回写」，
      本表只覆盖「尝试回写但失败」，因此可跨进程、跨交接如实展示失败原因与重试次数；
    - 供 P3.3 运行前硬门禁按「存在待同步状态即禁止启动」判定（Slice D）。
    """

    __tablename__ = "scenario_csv_sync_states"
    __table_args__ = (UniqueConstraint("scenario_pk", "table_name", name="uq_scen_csv_sync_state"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    table_name: Mapped[str] = mapped_column(String(64), index=True)
    error_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=1)
    first_failed_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    last_attempt_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class ScenarioConfirmationRow(Base):
    """情景输入版本确认记录（``scenario_confirmations``，P3.3 运行前硬门禁）。

    - 每个情景至多一行（唯一约束）；重新确认即覆盖 ``data_hash`` 与确认时间；
    - ``data_hash`` 为确认当时输入数据的确定性快照哈希（见 ``engine/run_gate.py``），
      运行入口据此判定「未确认 / 确认之后又被修改」；
    - ``validation_summary_json`` 记录确认当时的校验摘要（各级别条数与哈希口径版本）；
    - Q8-A：只增新表，不改任何既有表列。
    """

    __tablename__ = "scenario_confirmations"
    __table_args__ = (UniqueConstraint("scenario_pk", name="uq_scen_confirmation"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128))
    data_hash: Mapped[str] = mapped_column(String(64))
    validation_summary_json: Mapped[str] = mapped_column(Text, default="{}")
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class InventoryPolicyTemplateRow(Base):
    """库存策略库模板（含版本，追加式）（``inventory_policy_templates``）。

    - 按（工程, 模板编码, 版本）唯一；**修改模板只能追加新版本**，历史版本不可改写；
    - 运行记录通过 ``run_policy_snapshots`` 记下当时生效的模板版本，保证历史运行可复现解释；
    - 枚举取值（策略类型 / 检查方式）唯一来源为 ``engine/schema_registry.py``。
    """

    __tablename__ = "inventory_policy_templates"
    __table_args__ = (
        UniqueConstraint("project_id", "template_code", "version", name="uq_inv_policy_tpl_ver"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("projects.project_id", ondelete="CASCADE"), index=True
    )
    template_code: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    template_name: Mapped[str] = mapped_column(String(128), default="")
    policy_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    review_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    review_period_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reorder_point: Mapped[float | None] = mapped_column(Float, nullable=True)
    order_up_to_S: Mapped[float | None] = mapped_column(Float, nullable=True)
    order_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    dos_target_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    dos_rop_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    safety_stock: Mapped[float | None] = mapped_column(Float, nullable=True)
    safety_stock_method: Mapped[str] = mapped_column(String(32), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class InventoryPolicyAssignmentRow(Base):
    """库存策略作用域默认值与情景运行级兜底（``inventory_policy_assignments``）。

    - ``scope`` 取值：``run_fallback``（情景运行级兜底，Q1「存进情景」）/ ``global_default`` /
      ``site_default``；后两者 ``enabled`` **默认关闭**（Q2），无行组合仍不主动补货；
    - 任何作用域默认值都**不得覆盖** ``inventory_policy_extensions`` 中的独立配置；
    - ``facility_id`` 用空串（而非 NULL）表达「无站点」，保证唯一约束在 SQLite 下生效。
    """

    __tablename__ = "inventory_policy_assignments"
    __table_args__ = (
        UniqueConstraint("scenario_pk", "scope", "facility_id", name="uq_inv_policy_assign"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    scope: Mapped[str] = mapped_column(String(24))
    facility_id: Mapped[str] = mapped_column(String(128), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    policy_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    review_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    review_period_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reorder_point: Mapped[float | None] = mapped_column(Float, nullable=True)
    order_up_to_S: Mapped[float | None] = mapped_column(Float, nullable=True)
    order_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    dos_target_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    dos_rop_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    safety_stock: Mapped[float | None] = mapped_column(Float, nullable=True)
    template_code: Mapped[str] = mapped_column(String(64), default="")
    template_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(24), default="user_entered")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class InventoryPolicyExtensionRow(Base):
    """每行（站点×产品）库存策略扩展与来源标记（``inventory_policy_extensions``）。

    - 与既有 ``inventory_policies``（7 列不动）按（站点, 产品）关联，**不改旧表任何列**；
    - ``policy_type`` 为空表示「继承」（沿用情景运行级策略），保证旧案例行为不变；
    - ``reorder_point`` 为空表示沿用基础行旧 ``safety_stock_s``（来源标记 ``migrated``），
      独立配置需要覆盖时才填数值；
    - ``safety_stock`` 迁移缺省 0 并标记 ``migrated_unconfirmed``（旧 s 拆为再订货点 + 安全库存）；
    - 各 ``*_source`` 字段供界面如实标注「用户录入 / 旧版迁移 / 推导值」。
    """

    __tablename__ = "inventory_policy_extensions"
    __table_args__ = (
        UniqueConstraint("scenario_pk", "facility_id", "sku_id", name="uq_inv_policy_ext"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    facility_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    policy_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    policy_source: Mapped[str] = mapped_column(String(24), default="inherited")
    review_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    review_period_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reorder_point: Mapped[float | None] = mapped_column(Float, nullable=True)
    reorder_point_source: Mapped[str] = mapped_column(String(24), default="migrated")
    safety_stock: Mapped[float] = mapped_column(Float, default=0.0)
    safety_stock_source: Mapped[str] = mapped_column(String(24), default="migrated_unconfirmed")
    order_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    order_qty_source: Mapped[str] = mapped_column(String(24), default="derived")
    template_code: Mapped[str] = mapped_column(String(64), default="")
    template_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class InventoryPolicyFloorRow(Base):
    """显式最低库存保底（``inventory_policy_floors``，P3.2 Slice C3-2b）。

    - 只在「缺少需求依据」（DOS 零需求）时生效：库存位置低于保底值即补到保底值，
      不再隐式回退到基础行的 ``safety_stock_s`` / ``target_max_S``；
    - **只能由用户显式录入**（``source`` 默认 ``user_entered``）：系统绝不隐式生成，
      也不做迁移回填，因此旧案例行为不受影响；
    - 保底**不会激活**既无基础行、也无其他配置的组合（Q2 红线）；
    - 与既有 16 张表零 DDL，按（情景, 站点, 产品）唯一。
    """

    __tablename__ = "inventory_policy_floors"
    __table_args__ = (
        UniqueConstraint("scenario_pk", "facility_id", "sku_id", name="uq_inv_policy_floor"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    facility_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    min_stock_floor: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(24), default="user_entered")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)


class RunPolicySnapshotRow(Base):
    """运行记录当时生效的库存策略解析快照（``run_policy_snapshots``）。

    - 每次运行写入一条，记录各（站点, 产品）组合最终生效的来源、参数与模板版本；
    - 保证「后来修改模板或默认值」不改变历史运行的可复现解释；
    - 与 ``simulation_runs`` 一致按字符串记录工程/情景，不建外键，避免运行台账与配置表相互牵连。
    """

    __tablename__ = "run_policy_snapshots"
    __table_args__ = (UniqueConstraint("run_id", name="uq_run_policy_snapshot"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128), index=True)
    snapshot_json: Mapped[str] = mapped_column(Text, default="{}")
    template_versions_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class GovernanceReviewRow(Base):
    """分权式 AI 异常诊断、合规审计与前提证伪审查记录（``governance_reviews``）。"""

    __tablename__ = "governance_reviews"

    review_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128), index=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    benchmark_run_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    gate_status: Mapped[str] = mapped_column(String(64), default="CLEAR", index=True)
    mandatory_challenges_count: Mapped[int] = mapped_column(Integer, default=0)
    packet_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, onupdate=_utcnow)

    signoffs: Mapped[list["GovernanceSignOffRow"]] = relationship(
        back_populates="review", cascade="all, delete-orphan"
    )


class GovernanceSignOffRow(Base):
    """人工质询回应与责任签批留痕台账（``governance_signoffs``）。"""

    __tablename__ = "governance_signoffs"

    signoff_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    review_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("governance_reviews.review_id", ondelete="CASCADE"), index=True
    )
    decision: Mapped[str] = mapped_column(String(64))
    decider_name: Mapped[str] = mapped_column(String(128))
    decider_role: Mapped[str] = mapped_column(String(128), default="供应链决策人")
    rationale: Mapped[str] = mapped_column(Text, default="")
    accepted_risk_statement: Mapped[str] = mapped_column(Text, default="")
    responses_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)

    review: Mapped["GovernanceReviewRow"] = relationship(back_populates="signoffs")


# ---------------------------------------------------------------------------
# 2.5a Q8-A 新增独立表：NO-L2 / NO-L3 规范表（11 张）
# ---------------------------------------------------------------------------
# 列集合与 ``engine/schema_registry.py`` 登记的规范字段模型一一对应（唯一规则来源）；
# 业务主键唯一性由规范字段模型与统一校验服务保证（``E_DUPLICATE_KEY`` 整批拒绝），
# 与 ``production_shift_tiers`` 一致**不在库层另立唯一约束**，避免出现第二份业务规则。
# ``dtype=json`` 的字段按 JSON 文本存放，``dtype=datetime`` 的字段按 ISO-8601 文本存放
# （与 ``events.occurrence_at`` 一致），读写与校验口径由规范字段模型统一。


class SiteFacilityOptionRow(Base):
    """NO-L2 站点选址候选与开闭成本（``site_facility_options``）。"""

    __tablename__ = "site_facility_options"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    site_id: Mapped[str] = mapped_column(String(128))
    inclusion_type: Mapped[str] = mapped_column(String(32), default="INCLUDE")
    initially_open: Mapped[bool] = mapped_column(Boolean, default=True)
    initial_cost: Mapped[float] = mapped_column(Float, default=0.0)
    closing_cost: Mapped[float] = mapped_column(Float, default=0.0)
    other_cost_per_day: Mapped[float] = mapped_column(Float, default=0.0)


class AssetsConstraintRow(Base):
    """NO-L2 资产约束（按站点组限定每期开仓数上下限，``assets_constraints``）。"""

    __tablename__ = "assets_constraints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    constraint_id: Mapped[str] = mapped_column(String(128))
    group_name: Mapped[str] = mapped_column(String(128))
    site_ids: Mapped[str] = mapped_column(Text)
    period_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    period_to: Mapped[str | None] = mapped_column(String(32), nullable=True)
    min_open: Mapped[int] = mapped_column(Integer, default=0)
    max_open: Mapped[int | None] = mapped_column(Integer, nullable=True)


class FacilityCapacityTierRow(Base):
    """NO-L2 设施产能阶梯与投资/维护费（``facility_capacity_tiers``）。"""

    __tablename__ = "facility_capacity_tiers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    site_id: Mapped[str] = mapped_column(String(128))
    tier_name: Mapped[str] = mapped_column(String(128))
    capacity_pallets: Mapped[float] = mapped_column(Float)
    capex: Mapped[float] = mapped_column(Float, default=0.0)
    maintenance_per_period: Mapped[float] = mapped_column(Float, default=0.0)


class NoBusinessRuleRow(Base):
    """NO-L3 声明式业务规则（MOQ / 单源 / 份额 / 碳排 / 营运资金 / 共享运力，``no_business_rules``）。"""

    __tablename__ = "no_business_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    rule_id: Mapped[str] = mapped_column(String(128))
    rule_type: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    period_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    period_to: Mapped[str | None] = mapped_column(String(32), nullable=True)
    site_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    sku_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    pool_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    min_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_share: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    cap_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class NoTariffRow(Base):
    """NO-L3 关税（COMPOUND = 从价 × 税基 + 每件固定，``no_tariffs``）。"""

    __tablename__ = "no_tariffs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    tariff_id: Mapped[str] = mapped_column(String(128))
    from_scope: Mapped[str] = mapped_column(String(128))
    to_scope: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tariff_type: Mapped[str] = mapped_column(String(32), default="COMPOUND")
    ad_valorem: Mapped[float] = mapped_column(Float, default=0.0)
    fixed_per_unit: Mapped[float] = mapped_column(Float, default=0.0)
    tax_base: Mapped[str] = mapped_column(String(16), default="AUTO")
    period_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    period_to: Mapped[str | None] = mapped_column(String(32), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class NoPiecewiseRateRow(Base):
    """NO-L3 分段费率与量价折扣（``no_piecewise_rates``）。"""

    __tablename__ = "no_piecewise_rates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    rate_id: Mapped[str] = mapped_column(String(128))
    rate_kind: Mapped[str] = mapped_column(String(32))
    scope_type: Mapped[str] = mapped_column(String(32))
    scope_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    period_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    period_to: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tier_from: Mapped[float] = mapped_column(Float)
    tier_to: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    discount_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    fixed_fee: Mapped[float] = mapped_column(Float, default=0.0)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class NoRevenueRateRow(Base):
    """NO-L3 收入费率（售价，支撑 MAX_PROFIT 目标，``no_revenue_rates``）。"""

    __tablename__ = "no_revenue_rates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    rate_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    customer_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    period_from: Mapped[str | None] = mapped_column(String(32), nullable=True)
    period_to: Mapped[str | None] = mapped_column(String(32), nullable=True)
    selling_price: Mapped[float] = mapped_column(Float)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class NoSafetyStockTargetRow(Base):
    """NO-L3 安全库存目标与缺口罚金（``no_safety_stock_targets``）。"""

    __tablename__ = "no_safety_stock_targets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    target_id: Mapped[str] = mapped_column(String(128))
    site_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str] = mapped_column(String(128))
    period: Mapped[str | None] = mapped_column(String(32), nullable=True)
    min_qty: Mapped[float] = mapped_column(Float)
    penalty_per_unit: Mapped[float] = mapped_column(Float, default=0.0)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class NoOutageWindowRow(Base):
    """NO-L3 停线 / 停供 / 停站 / 停车道事件窗口（``no_outage_windows``）。"""

    __tablename__ = "no_outage_windows"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    event_id: Mapped[str] = mapped_column(String(128))
    target_type: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[str] = mapped_column(String(128))
    period_from: Mapped[str] = mapped_column(String(32))
    period_to: Mapped[str] = mapped_column(String(32))
    capacity_factor: Mapped[float] = mapped_column(Float, default=0.0)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class NoPlanningBucketRow(Base):
    """NO-L3 计划桶（周 / 月混合桶，``no_planning_buckets``）。"""

    __tablename__ = "no_planning_buckets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    bucket_id: Mapped[str] = mapped_column(String(128))
    bucket_type: Mapped[str] = mapped_column(String(16))
    start_date: Mapped[str] = mapped_column(String(64))
    end_date: Mapped[str] = mapped_column(String(64))
    parent_bucket_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sequence: Mapped[int] = mapped_column(Integer)


class NoCarbonFactorRow(Base):
    """NO-L3 碳排因子（每件固定 + 每件每公里，含距离，``no_carbon_factors``）。"""

    __tablename__ = "no_carbon_factors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scenario_pk: Mapped[int] = mapped_column(
        Integer, ForeignKey("scenarios.id", ondelete="CASCADE"), index=True
    )
    factor_id: Mapped[str] = mapped_column(String(128))
    lane_id: Mapped[str] = mapped_column(String(128))
    sku_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    kg_co2e_per_unit: Mapped[float] = mapped_column(Float, default=0.0)
    kg_co2e_per_unit_km: Mapped[float] = mapped_column(Float, default=0.0)
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)


class HeadlessJobRow(Base):
    """Headless Server 任务状态机（``headless_jobs``，Phase 3 / 3.1）。

    - 每个任务由协调器派发**独立子进程**执行；**子进程不写 SQLite**，本表只由父进程协调器读写
      （规避 Windows SQLite 写锁冲突），任务输入/结果/日志/清单落任务专属目录；
    - ``idempotency_key`` 唯一：重复提交返回同一 ``job_id``，不重复求解；
    - ``status`` 取值：``QUEUED`` / ``RUNNING`` / ``SUCCEEDED`` / ``FAILED`` / ``CANCELLED`` / ``TIMED_OUT``；
    - ``job_type`` 取值：``NO_SOLVE`` / ``NO_VALIDATE`` / ``DES_STRESS`` / ``BATCH_SWEEP``；
    - Q8-A：只增新表，不改任何既有表列。
    """

    __tablename__ = "headless_jobs"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_headless_job_idempotency"),)

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    batch_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    job_type: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(16), default="QUEUED", index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timeout_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_threads: Mapped[int | None] = mapped_column(Integer, nullable=True)
    artifact_dir: Mapped[str] = mapped_column(String(512), default="")
    manifest_path: Mapped[str] = mapped_column(String(512), default="")
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class HeadlessBatchRow(Base):
    """Headless 批处理（``headless_batches``，Phase 3 / 3.1；Q8-A：只增新表）。"""

    __tablename__ = "headless_batches"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_headless_batch_idempotency"),)

    batch_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    batch_type: Mapped[str] = mapped_column(String(32), default="BATCH_SWEEP", index=True)
    status: Mapped[str] = mapped_column(String(16), default="QUEUED", index=True)
    total_items: Mapped[int] = mapped_column(Integer, default=0)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class HeadlessBatchItemRow(Base):
    """批处理与子任务的关联（``headless_batch_items``，Phase 3 / 3.1；Q8-A：只增新表）。"""

    __tablename__ = "headless_batch_items"
    __table_args__ = (UniqueConstraint("batch_id", "job_id", name="uq_headless_batch_item"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("headless_batches.batch_id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("headless_jobs.job_id", ondelete="CASCADE"), index=True
    )
    sequence: Mapped[int] = mapped_column(Integer, default=0)


# ---------------------------------------------------------------------------
# Phase 4 / 4.1-2：商业假设台账与 AOP 目标（Q8-A：只增新表，不改任何既有表列）
# 字段规则唯一来源为 engine/schema_registry.py；本处只是持久化映射。
# ---------------------------------------------------------------------------


class BusinessAssumptionSetRow(Base):
    """商业假设集头（``business_assumption_sets``）。"""

    __tablename__ = "business_assumption_sets"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "scenario_id", "assumption_set_id", name="uq_business_assumption_set"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128), index=True)
    assumption_set_id: Mapped[str] = mapped_column(String(128), index=True)
    name: Mapped[str] = mapped_column(String(256))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class BusinessAssumptionRow(Base):
    """商业假设明细（``business_assumptions``）。"""

    __tablename__ = "business_assumptions"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "scenario_id",
            "assumption_set_id",
            "assumption_type",
            "scope",
            "target_id",
            name="uq_business_assumption",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128), index=True)
    assumption_set_id: Mapped[str] = mapped_column(String(128), index=True)
    assumption_type: Mapped[str] = mapped_column(String(32))
    scope: Mapped[str] = mapped_column(String(16))
    target_id: Mapped[str] = mapped_column(String(128))
    multiplier: Mapped[float] = mapped_column(Float, default=1.0)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str | None] = mapped_column(Text, nullable=True)


class AopTargetRow(Base):
    """AOP 经营目标（``aop_targets``）。"""

    __tablename__ = "aop_targets"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "scenario_id", "assumption_set_id", "metric", name="uq_aop_target"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128), index=True)
    assumption_set_id: Mapped[str] = mapped_column(String(128), index=True)
    metric: Mapped[str] = mapped_column(String(32))
    target_value: Mapped[float] = mapped_column(Float)
    period: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class BusinessAssumptionSiteStateRow(Base):
    """商业假设·候选站点取舍（``business_assumption_site_states``；4.2-3 Q8-A 新增表）。"""

    __tablename__ = "business_assumption_site_states"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "scenario_id",
            "assumption_set_id",
            "site_id",
            name="uq_business_assumption_site_state",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128), index=True)
    assumption_set_id: Mapped[str] = mapped_column(String(128), index=True)
    site_id: Mapped[str] = mapped_column(String(128))
    inclusion_type: Mapped[str] = mapped_column(String(16))
    initially_open: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str | None] = mapped_column(Text, nullable=True)


class BusinessAssumptionRunParamRow(Base):
    """商业假设·运行口径参数（``business_assumption_run_params``；4.2-3 Q8-A 新增表）。

    同一（工程, 情景, 假设集）至多一行；``wacc_annual_rate`` 与 ``objective_mode`` 各自可空。
    """

    __tablename__ = "business_assumption_run_params"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "scenario_id",
            "assumption_set_id",
            name="uq_business_assumption_run_param",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128), index=True)
    assumption_set_id: Mapped[str] = mapped_column(String(128), index=True)
    wacc_annual_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    objective_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str | None] = mapped_column(Text, nullable=True)


class AssumptionSetConfirmationRow(Base):
    """假设集版本确认记录（``assumption_set_confirmations``）。

    - 每个（工程, 情景, 假设集）至多一行；重新确认即覆盖 ``version_hash`` 与确认时间；
    - ``version_hash`` 为确认当时假设集内容（头 + 明细 + AOP 目标）的确定性快照哈希
      （见 ``engine/assumption_gate.py``），有状态运行 / 缺口评估据此判定
      「未确认 / 确认之后又被修改」；
    - Q8-A：只增新表，不改任何既有表列。
    """

    __tablename__ = "assumption_set_confirmations"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "scenario_id", "assumption_set_id", name="uq_assumption_set_confirmation"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(String(128), index=True)
    scenario_id: Mapped[str] = mapped_column(String(128))
    assumption_set_id: Mapped[str] = mapped_column(String(128))
    version_hash: Mapped[str] = mapped_column(String(64))
    validation_summary_json: Mapped[str] = mapped_column(Text, default="{}")
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
