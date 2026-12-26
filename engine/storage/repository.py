"""Anylo 规范工程库仓储层（``cases/`` 双向同步 + ``CaseBundle`` 加载 + 仿真运行结果入库）。"""

from __future__ import annotations

import json
import math
import os
import uuid
from collections.abc import Mapping
from dataclasses import replace as dc_replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
from sqlalchemy import Engine, Float, Integer, create_engine, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from engine import schema_registry as registry
from engine.contracts import validate_graph_edges
from engine.scenario_loader import (
    DISTRIBUTION_EDGE_COLS,
    MANUFACTURING_EDGE_COLS,
    SUPPLY_EDGE_COLS,
    CaseBundle,
    CaseManifest,
    convert_legacy_to_graph_edges,
    load_case_scenario,
)
from engine.storage.models import (
    AopTargetRow,
    AssetsConstraintRow,
    AssumptionSetConfirmationRow,
    AsyncJobRow,
    Base,
    BomRow,
    BusinessAssumptionRow,
    BusinessAssumptionRunParamRow,
    BusinessAssumptionSetRow,
    BusinessAssumptionSiteStateRow,
    ChangeoverRow,
    DemandOrderRow,
    DistributionEdgeRow,
    EventRow,
    FacilityCapacityTierRow,
    FacilityExpenseRow,
    FleetRow,
    GovernanceReviewRow,
    GovernanceSignOffRow,
    HeadlessBatchItemRow,
    HeadlessBatchRow,
    HeadlessJobRow,
    InterplantDcFlowRow,
    InventoryPolicyAssignmentRow,
    InventoryPolicyExtensionRow,
    InventoryPolicyFloorRow,
    InventoryPolicyRow,
    InventoryPolicyTemplateRow,
    LastmileScheduleRow,
    ManufacturingEdgeRow,
    NoBusinessRuleRow,
    NoCarbonFactorRow,
    NoOutageWindowRow,
    NoPiecewiseRateRow,
    NoPlanningBucketRow,
    NoRevenueRateRow,
    NoSafetyStockTargetRow,
    NoTariffRow,
    OrderTraceRow,
    PlantProductionOrderRow,
    ProductionLineRow,
    ProductionShiftTierRow,
    ProductRow,
    ProjectRow,
    RunKpiRow,
    RunPolicySnapshotRow,
    RunTimeseriesRow,
    ScenarioConfirmationRow,
    ScenarioCsvSyncStateRow,
    ScenarioRow,
    ScenarioTableEditRow,
    ShopfloorCapacityFeedbackRow,
    ShopfloorWoFeedbackRow,
    SimulationRunRow,
    SiteFacilityOptionRow,
    SiteRow,
    SourcingRuleRow,
    SupplierCatalogRow,
    SupplyEdgeRow,
    TransportLaneRow,
)
from engine.validation_service import (
    ROW_LEVEL_CODES,
    InputValidationReport,
    coerce_rows,
    rebase_table_issues,
    validate_bundle,
    validate_frame,
)

if TYPE_CHECKING:
    from engine.des.contracts import DesExperimentResult
    from engine.parsers.alx_results import AlxScenarioMetrics
    from engine.sop.fast_loop import FastLoopResult


# CaseBundle 字段 <-> ORM 表与有序字段列表映射，避免重复 CRUD 样板代码
_SCENARIO_TABLE_BINDINGS: list[tuple[str, type[Base], list[str]]] = [
    (
        "sites",
        SiteRow,
        [
            "site_id",
            "site_name",
            "site_type",
            "latitude",
            "longitude",
            "timezone",
            "open_hours_json",
            "dock_gates_count",
            "city",
            "region",
            "country",
        ],
    ),
    (
        "products",
        ProductRow,
        [
            "sku_id",
            "sku_name",
            "product_family",
            "base_unit",
            "unit_weight_kg",
            "unit_volume_m3",
            "units_per_pallet",
            "unit_value",
        ],
    ),
    ("bom", BomRow, ["bom_id", "finished_sku_id", "component_sku_id", "component_qty"]),
    (
        "supplier_catalog",
        SupplierCatalogRow,
        ["supplier_id", "raw_sku_id", "supply_role", "lead_time_hours", "unit_cost_cny", "reliability_pct"],
    ),
    (
        "production_lines",
        ProductionLineRow,
        [
            "line_id",
            "factory_id",
            "line_name",
            "supported_families",
            "daily_shift_hours",
            "rate_units_per_hour",
            "processing_cost_cny_per_unit",
        ],
    ),
    (
        "changeover_matrix",
        ChangeoverRow,
        ["from_sku_id", "to_sku_id", "changeover_minutes", "changeover_cost_cny"],
    ),
    (
        "transport_lanes",
        TransportLaneRow,
        [
            "lane_id",
            "origin_site_id",
            "dest_site_id",
            "transport_mode",
            "vehicle_type",
            "rate_type",
            "distance_km",
            "capacity_weight_kg",
            "capacity_volume_m3",
            "capacity_pallets",
            "min_charge_cny",
            "fixed_trip_cost_cny",
            "rate_per_km_cny",
            "rate_per_kg_cny",
            "transit_hours",
            "cutoff_time_hhmm",
        ],
    ),
    ("fleets", FleetRow, ["facility_id", "vehicle_type", "quantity", "fixed_cost_cny", "cost_time_unit"]),
    (
        "inventory_policies",
        InventoryPolicyRow,
        [
            "facility_id",
            "sku_id",
            "initial_on_hand",
            "safety_stock_s",
            "target_max_S",
            "annual_holding_rate",
            "stockout_penalty_cny_per_unit",
        ],
    ),
    ("sourcing_rules", SourcingRuleRow, ["destination_id", "sku_id", "sourcing_type", "source_ids"]),
    (
        "demand_orders",
        DemandOrderRow,
        ["trace_id", "customer_id", "sku_id", "order_qty", "order_created_at", "customer_due_at"],
    ),
    (
        "facility_expenses",
        FacilityExpenseRow,
        ["facility_id", "expense_type", "value_cny", "time_unit", "product_unit", "time_period"],
    ),
    (
        "events",
        EventRow,
        [
            "event_id",
            "name",
            "event_type",
            "target_kind",
            "target_object",
            "new_state",
            "coefficient",
            "occurrence_type",
            "occurrence_at",
            "end_at",
            "delay_days",
            "trigger",
            "probability",
        ],
    ),
    ("supply_edges", SupplyEdgeRow, SUPPLY_EDGE_COLS),
    ("manufacturing_edges", ManufacturingEdgeRow, MANUFACTURING_EDGE_COLS),
    ("distribution_edges", DistributionEdgeRow, DISTRIBUTION_EDGE_COLS),
]

_BINDING_MAP: dict[str, tuple[type[Base], list[str]]] = {
    attr_name: (row_cls, cols) for attr_name, row_cls, cols in _SCENARIO_TABLE_BINDINGS
}

VALID_SCENARIO_TABLES: tuple[str, ...] = tuple(attr for attr, _, _ in _SCENARIO_TABLE_BINDINGS)

SCENARIO_TABLE_CSV_FILES: dict[str, str] = {
    "sites": "sites.csv",
    "products": "products.csv",
    "bom": "bom.csv",
    "supplier_catalog": "supplier_catalog.csv",
    "production_lines": "production_lines.csv",
    "changeover_matrix": "changeover_matrix.csv",
    "transport_lanes": "transport_lanes_and_rates.csv",
    "fleets": "fleets.csv",
    "inventory_policies": "inventory_policies.csv",
    "sourcing_rules": "sourcing_rules.csv",
    "demand_orders": "customer_demand_orders.csv",
    "facility_expenses": "facility_expenses.csv",
    "events": "events.csv",
    "supply_edges": "supply_edges.csv",
    "manufacturing_edges": "manufacturing_edges.csv",
    "distribution_edges": "distribution_edges.csv",
}

_PROTECTED_PREFIXES = ("data/raw", "data/alx_export_template")


def _to_sqlalchemy_url(db_url_or_path: str | Path) -> tuple[str, Path | None]:
    if isinstance(db_url_or_path, Path):
        db_url_or_path.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{db_url_or_path.as_posix()}", db_url_or_path
    text = str(db_url_or_path).strip()
    if "://" in text:
        return text, None
    p = Path(text)
    p.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{p.as_posix()}", p


def _sanitize_scalar(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, float) and math.isnan(val):
        return None
    if isinstance(val, pd.Timestamp):
        return None if pd.isna(val) else val.to_pydatetime().isoformat()
    if isinstance(val, datetime):
        return val.isoformat()
    if hasattr(val, "item"):
        return val.item()
    return val


def init_project_db(db_url_or_path: str | Path) -> Engine:
    """初始化规范工程库（SQLite 或 PostgreSQL），确保全部 ORM 表就绪。"""
    url, _ = _to_sqlalchemy_url(db_url_or_path)
    connect_args = {"check_same_thread": False} if url.startswith("sqlite:") else {}
    engine = create_engine(url, future=True, connect_args=connect_args)
    Base.metadata.create_all(engine)
    return engine


def _build_table_orm_objects(
    attr_name: str,
    row_cls: type[Base],
    cols: list[str],
    spk: int,
    df: pd.DataFrame,
) -> list[Any]:
    if df.empty:
        return []
    objs = []
    for rec in df.to_dict("records"):
        kwargs = {col: _sanitize_scalar(rec.get(col)) for col in cols}
        if attr_name == "production_lines" and kwargs.get("supported_families") is None:
            kwargs["supported_families"] = ""
        if attr_name == "facility_expenses" and kwargs.get("time_period") is None:
            kwargs["time_period"] = "(All periods)"
        if attr_name == "events":
            if kwargs.get("occurrence_type") is None:
                kwargs["occurrence_type"] = "Date"
            if kwargs.get("probability") is None:
                kwargs["probability"] = 1.0
        objs.append(row_cls(scenario_pk=spk, **kwargs))
    return objs


def _upsert_bundle_in_session(
    session: Session,
    bundle: CaseBundle,
    scenario_name: str,
    preserve_local_edits: bool = True,
) -> int:
    m = bundle.manifest
    proj = session.get(ProjectRow, m.case_id)
    manifest_json = m.model_dump_json()
    if proj is None:
        proj = ProjectRow(
            project_id=m.case_id,
            description=m.description,
            case_dir=str(bundle.case_dir),
            scenario_version=m.scenario_version,
            scenario_type=m.scenario_type,
            horizon_start=m.horizon_start,
            horizon_weeks=m.horizon_weeks,
            timezone=m.timezone,
            currency=m.currency,
            alx_export_currency=m.alx_export_currency,
            cny_per_usd=m.cny_per_usd,
            default_country=m.default_country,
            alx_template_path=m.alx_template_path,
            lmo_window_days=m.lmo_window_days,
            manifest_json=manifest_json,
        )
        session.add(proj)
    else:
        proj.description = m.description
        proj.case_dir = str(bundle.case_dir)
        proj.horizon_start = m.horizon_start
        proj.horizon_weeks = m.horizon_weeks
        proj.cny_per_usd = m.cny_per_usd
        proj.lmo_window_days = m.lmo_window_days
        proj.manifest_json = manifest_json

    scen = session.scalar(
        select(ScenarioRow).where(
            ScenarioRow.project_id == m.case_id,
            ScenarioRow.scenario_id == bundle.scenario_id,
        )
    )
    if scen is None:
        scen = ScenarioRow(
            project_id=m.case_id,
            scenario_id=bundle.scenario_id,
            scenario_name=scenario_name,
            description=bundle.scenario_description,
            parent_scenario_id="baseline" if scenario_name != "baseline" else None,
            period_demand_multipliers_json=json.dumps(bundle.period_demand_multipliers, ensure_ascii=False),
            path_co2_per_unit_json=json.dumps(bundle.path_co2_per_unit, ensure_ascii=False),
        )
        session.add(scen)
        session.flush()
    else:
        scen.scenario_name = scenario_name
        scen.description = bundle.scenario_description
        scen.period_demand_multipliers_json = json.dumps(bundle.period_demand_multipliers, ensure_ascii=False)
        scen.path_co2_per_unit_json = json.dumps(bundle.path_co2_per_unit, ensure_ascii=False)

    spk = scen.id
    edited_tables: set[str] = set()
    if preserve_local_edits:
        edited_tables = set(
            session.scalars(
                select(ScenarioTableEditRow.table_name).where(ScenarioTableEditRow.scenario_pk == spk)
            ).all()
        )

    for attr_name, row_cls, cols in _SCENARIO_TABLE_BINDINGS:
        if attr_name in edited_tables:
            continue
        session.execute(delete(row_cls).where(row_cls.scenario_pk == spk))  # type: ignore[attr-defined]
        df: pd.DataFrame = getattr(bundle, attr_name)
        objs = _build_table_orm_objects(attr_name, row_cls, cols, spk, df)
        if objs:
            session.add_all(objs)
    return spk


def sync_case_to_db(
    case_dir: Path,
    db_url_or_path: str | Path,
    scenario_names: list[str] | None = None,
    preserve_local_edits: bool = True,
) -> dict[str, Any]:
    """将声明式案例目录（含指定或全部场景补丁）幂等写入规范工程库。"""
    if scenario_names is None:
        scen_dir = case_dir / "scenarios"
        names = sorted(p.stem for p in scen_dir.glob("*.yaml")) if scen_dir.is_dir() else ["baseline"]
        if not names:
            names = ["baseline"]
    else:
        names = scenario_names

    engine = init_project_db(db_url_or_path)
    synced: list[str] = []
    project_id = ""
    try:
        with Session(engine) as session:
            for name in names:
                bundle = load_case_scenario(case_dir, name)
                project_id = bundle.manifest.case_id
                spk = _upsert_bundle_in_session(
                    session,
                    bundle,
                    name,
                    preserve_local_edits=preserve_local_edits,
                )
                _backfill_policy_extensions_in_session(session, spk)
                synced.append(bundle.scenario_id)
            session.commit()
    finally:
        engine.dispose()

    return {"project_id": project_id, "scenarios": synced}


# ---------------------------------------------------------------------------
# P3.2 Slice C3-1：库存策略扩展落库与旧 s 迁移（零 DDL，仅新增独立表）
# ---------------------------------------------------------------------------
INVENTORY_POLICY_EXTENSIONS_TABLE = "inventory_policy_extensions"
INVENTORY_POLICY_ASSIGNMENTS_TABLE = "inventory_policy_assignments"
INVENTORY_POLICY_TEMPLATES_TABLE = "inventory_policy_templates"
INVENTORY_POLICY_FLOORS_TABLE = "inventory_policy_floors"
RUN_POLICY_SNAPSHOTS_TABLE = "run_policy_snapshots"

_POLICY_FLOOR_COLUMNS: tuple[str, ...] = (
    "facility_id",
    "sku_id",
    "min_stock_floor",
    "source",
    "notes",
)

_POLICY_EXTENSION_COLUMNS: tuple[str, ...] = (
    "facility_id",
    "sku_id",
    "policy_type",
    "policy_source",
    "review_mode",
    "review_period_days",
    "reorder_point",
    "reorder_point_source",
    "safety_stock",
    "safety_stock_source",
    "order_qty",
    "order_qty_source",
    "template_code",
    "template_version",
    "notes",
)

_POLICY_ASSIGNMENT_COLUMNS: tuple[str, ...] = (
    "scope",
    "facility_id",
    "enabled",
    "policy_type",
    "review_mode",
    "review_period_days",
    "reorder_point",
    "order_up_to_S",
    "order_qty",
    "dos_target_days",
    "dos_rop_days",
    "safety_stock",
    "template_code",
    "template_version",
    "source",
    "notes",
)

_POLICY_TEMPLATE_COLUMNS: tuple[str, ...] = (
    "template_code",
    "version",
    "is_current",
    "template_name",
    "policy_type",
    "review_mode",
    "review_period_days",
    "reorder_point",
    "order_up_to_S",
    "order_qty",
    "dos_target_days",
    "dos_rop_days",
    "safety_stock",
    "safety_stock_method",
    "description",
)


def _backfill_policy_extensions_in_session(session: Session, scenario_pk: int) -> int:
    """为该情景缺失扩展行的库存策略行补齐「旧版迁移」扩展行（幂等，不改既有表）。

    迁移口径（差异方案 v4 ⑤）：旧 ``safety_stock_s`` 归位为再订货点（来源 ``migrated``，
    值仍留在基础行、扩展行留空表示沿用）；安全库存缺省 0 并标记 ``migrated_unconfirmed``；
    策略类型留空表示继承情景运行级策略，独立批量留空表示沿用推导值。
    """
    policy_rows = session.scalars(
        select(InventoryPolicyRow)
        .where(InventoryPolicyRow.scenario_pk == scenario_pk)
        .order_by(InventoryPolicyRow.id)
    ).all()
    if not policy_rows:
        return 0
    existing = {
        (str(facility_id), str(sku_id))
        for facility_id, sku_id in session.execute(
            select(
                InventoryPolicyExtensionRow.facility_id,
                InventoryPolicyExtensionRow.sku_id,
            ).where(InventoryPolicyExtensionRow.scenario_pk == scenario_pk)
        ).all()
    }
    created = 0
    for row in policy_rows:
        key = (str(row.facility_id), str(row.sku_id))
        if key in existing:
            continue
        session.add(
            InventoryPolicyExtensionRow(
                scenario_pk=scenario_pk,
                facility_id=row.facility_id,
                sku_id=row.sku_id,
                policy_type=None,
                policy_source=registry.INHERITED_POLICY_SOURCE,
                review_mode=None,
                review_period_days=None,
                reorder_point=None,
                reorder_point_source=registry.MIGRATED_REORDER_POINT_SOURCE,
                safety_stock=0.0,
                safety_stock_source=registry.MIGRATED_SAFETY_STOCK_SOURCE,
                order_qty=None,
                order_qty_source=registry.DERIVED_ORDER_QTY_SOURCE,
            )
        )
        existing.add(key)
        created += 1
    return created


def migrate_inventory_policy_extensions(db_url_or_path: str | Path) -> dict[str, Any]:
    """幂等补齐全部情景的库存策略扩展行（旧 s → 再订货点 + 安全库存 0）。

    - 只向新增的 ``inventory_policy_extensions`` 写行，**不修改既有 16 张表任何列与数据**；
    - 已有扩展行一律保留（用户录入与来源标记不被迁移覆盖）；
    - 可重复执行；返回扫描情景数与新建行数。
    """
    engine = init_project_db(db_url_or_path)
    scenarios = 0
    created = 0
    try:
        with Session(engine) as session:
            scenario_pks = session.scalars(select(ScenarioRow.id).order_by(ScenarioRow.id)).all()
            for scenario_pk in scenario_pks:
                created += _backfill_policy_extensions_in_session(session, int(scenario_pk))
                scenarios += 1
            session.commit()
    finally:
        engine.dispose()
    return {"scenarios": scenarios, "created": created}


def load_inventory_policy_extensions(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> pd.DataFrame:
    """读取某情景的库存策略扩展行（列顺序固定；无行时返回空表）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            rows = session.scalars(
                select(InventoryPolicyExtensionRow)
                .where(InventoryPolicyExtensionRow.scenario_pk == scen.id)
                .order_by(
                    InventoryPolicyExtensionRow.facility_id,
                    InventoryPolicyExtensionRow.sku_id,
                )
            ).all()
            data = [{col: getattr(r, col) for col in _POLICY_EXTENSION_COLUMNS} for r in rows]
            return pd.DataFrame(data, columns=list(_POLICY_EXTENSION_COLUMNS))
    finally:
        engine.dispose()


def get_inventory_policy_assignments(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> list[dict[str, Any]]:
    """读取某情景的策略分配行（运行级兜底 / 全局默认 / 站点默认），按作用域与站点排序。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            rows = session.scalars(
                select(InventoryPolicyAssignmentRow)
                .where(InventoryPolicyAssignmentRow.scenario_pk == scen.id)
                .order_by(
                    InventoryPolicyAssignmentRow.scope,
                    InventoryPolicyAssignmentRow.facility_id,
                    InventoryPolicyAssignmentRow.id,
                )
            ).all()
            return [{col: getattr(r, col) for col in _POLICY_ASSIGNMENT_COLUMNS} for r in rows]
    finally:
        engine.dispose()


def load_inventory_policy_templates(
    db_url_or_path: str | Path,
    project_id: str,
) -> list[dict[str, Any]]:
    """读取某工程的策略库模板（含全部历史版本），按模板编码与版本排序。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            rows = session.scalars(
                select(InventoryPolicyTemplateRow)
                .where(InventoryPolicyTemplateRow.project_id == project_id)
                .order_by(
                    InventoryPolicyTemplateRow.template_code,
                    InventoryPolicyTemplateRow.version,
                )
            ).all()
            return [{col: getattr(r, col) for col in _POLICY_TEMPLATE_COLUMNS} for r in rows]
    finally:
        engine.dispose()


def load_inventory_policy_floors(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> list[dict[str, Any]]:
    """读取某情景的显式最低库存保底行（无行时返回空列表）。

    保底只能由用户显式录入，系统不做迁移回填，因此旧案例恒为空列表。
    """
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            rows = session.scalars(
                select(InventoryPolicyFloorRow)
                .where(InventoryPolicyFloorRow.scenario_pk == scen.id)
                .order_by(
                    InventoryPolicyFloorRow.facility_id,
                    InventoryPolicyFloorRow.sku_id,
                )
            ).all()
            return [{col: getattr(r, col) for col in _POLICY_FLOOR_COLUMNS} for r in rows]
    finally:
        engine.dispose()


def save_run_policy_snapshot(
    db_url_or_path: str | Path,
    *,
    run_id: str,
    project_id: str,
    scenario_id: str,
    snapshot: dict[str, Any],
    template_versions: dict[str, Any] | None = None,
) -> None:
    """写入（或覆盖）某次运行当时生效的库存策略解析快照。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.scalar(
                select(RunPolicySnapshotRow).where(RunPolicySnapshotRow.run_id == run_id)
            )
            payload = json.dumps(snapshot, ensure_ascii=False, default=str)
            versions = json.dumps(template_versions or {}, ensure_ascii=False, default=str)
            if row is None:
                session.add(
                    RunPolicySnapshotRow(
                        run_id=run_id,
                        project_id=project_id,
                        scenario_id=scenario_id,
                        snapshot_json=payload,
                        template_versions_json=versions,
                    )
                )
            else:
                row.project_id = project_id
                row.scenario_id = scenario_id
                row.snapshot_json = payload
                row.template_versions_json = versions
            session.commit()
    finally:
        engine.dispose()


def get_run_policy_snapshot(
    db_url_or_path: str | Path,
    run_id: str,
) -> dict[str, Any] | None:
    """读取某次运行的库存策略快照；不存在时返回 ``None``。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.scalar(
                select(RunPolicySnapshotRow).where(RunPolicySnapshotRow.run_id == run_id)
            )
            if row is None:
                return None
            return {
                "run_id": row.run_id,
                "project_id": row.project_id,
                "scenario_id": row.scenario_id,
                "snapshot": json.loads(row.snapshot_json or "{}"),
                "template_versions": json.loads(row.template_versions_json or "{}"),
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
    finally:
        engine.dispose()


def load_inventory_policy_config(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> dict[str, Any]:
    """一次性读取某情景的库存策略配置（扩展行 / 分配行 / 模板库 / 保底行），供继承解析器使用。

    返回 ``{"extensions": [...], "assignments": [...], "templates": [...], "floors": [...]}``；
    四张表都为空时返回空列表，调用方据此跳过计划构建（等价于旧行为，旧案例结果不变）。
    """
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            ext_rows = session.scalars(
                select(InventoryPolicyExtensionRow)
                .where(InventoryPolicyExtensionRow.scenario_pk == scen.id)
                .order_by(
                    InventoryPolicyExtensionRow.facility_id,
                    InventoryPolicyExtensionRow.sku_id,
                )
            ).all()
            asg_rows = session.scalars(
                select(InventoryPolicyAssignmentRow)
                .where(InventoryPolicyAssignmentRow.scenario_pk == scen.id)
                .order_by(
                    InventoryPolicyAssignmentRow.scope,
                    InventoryPolicyAssignmentRow.facility_id,
                    InventoryPolicyAssignmentRow.id,
                )
            ).all()
            tpl_rows = session.scalars(
                select(InventoryPolicyTemplateRow)
                .where(InventoryPolicyTemplateRow.project_id == project_id)
                .order_by(
                    InventoryPolicyTemplateRow.template_code,
                    InventoryPolicyTemplateRow.version,
                )
            ).all()
            floor_rows = session.scalars(
                select(InventoryPolicyFloorRow)
                .where(InventoryPolicyFloorRow.scenario_pk == scen.id)
                .order_by(
                    InventoryPolicyFloorRow.facility_id,
                    InventoryPolicyFloorRow.sku_id,
                )
            ).all()
            return {
                "extensions": [
                    {col: getattr(r, col) for col in _POLICY_EXTENSION_COLUMNS} for r in ext_rows
                ],
                "assignments": [
                    {col: getattr(r, col) for col in _POLICY_ASSIGNMENT_COLUMNS} for r in asg_rows
                ],
                "templates": [
                    {col: getattr(r, col) for col in _POLICY_TEMPLATE_COLUMNS} for r in tpl_rows
                ],
                "floors": [
                    {col: getattr(r, col) for col in _POLICY_FLOOR_COLUMNS} for r in floor_rows
                ],
            }
    finally:
        engine.dispose()


def get_scenario_table_schema(table_name: str) -> list[dict[str, Any]]:
    """返回指定主数据表的列定义。

    已纳入规范字段模型（``engine/schema_registry.py``）的表以 registry 元数据为准，
    额外提供显示名、单位、枚举、必填、主键/外键、可编辑性与约束；未纳入首期的表回退到
    ORM 列推导（仅名称/类型/是否可空），并标记 ``in_registry=False``。
    """
    if table_name not in _BINDING_MAP:
        raise ValueError(f"未知表名: {table_name}")
    if registry.has_table(table_name):
        return registry.describe_table(table_name)
    row_cls, cols = _BINDING_MAP[table_name]
    table_cols = row_cls.__table__.columns  # type: ignore[attr-defined]
    schema: list[dict[str, Any]] = []
    for col in cols:
        sa_col = table_cols[col]
        col_type = sa_col.type
        if isinstance(col_type, Integer):
            kind = "int"
        elif isinstance(col_type, Float):
            kind = "float"
        else:
            kind = "string"
        schema.append(
            {
                "name": col,
                "type": kind,
                "nullable": bool(sa_col.nullable),
                "in_registry": False,
            }
        )
    return schema


def get_locally_edited_tables(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> list[str]:
    """查询某场景在工程库中存在未回写 CSV 的本地在线编辑表名列表。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = session.scalar(
                select(ScenarioRow).where(
                    ScenarioRow.project_id == project_id,
                    (ScenarioRow.scenario_id == scenario_id) | (ScenarioRow.scenario_name == scenario_id),
                )
            )
            if scen is None:
                return []
            return list(
                session.scalars(
                    select(ScenarioTableEditRow.table_name).where(
                        ScenarioTableEditRow.scenario_pk == scen.id
                    )
                ).all()
            )
    finally:
        engine.dispose()


def get_scenario_confirmation(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> dict[str, Any] | None:
    """读取某情景当前的输入版本确认记录（P3.3 运行门禁）；未确认或场景不存在时返回 ``None``。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = session.scalar(
                select(ScenarioRow).where(
                    ScenarioRow.project_id == project_id,
                    (ScenarioRow.scenario_id == scenario_id) | (ScenarioRow.scenario_name == scenario_id),
                )
            )
            if scen is None:
                return None
            row = session.scalar(
                select(ScenarioConfirmationRow).where(ScenarioConfirmationRow.scenario_pk == scen.id)
            )
            if row is None:
                return None
            return {
                "project_id": row.project_id,
                "scenario_id": row.scenario_id,
                "data_hash": row.data_hash,
                "validation_summary": json.loads(row.validation_summary_json or "{}"),
                "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
            }
    finally:
        engine.dispose()


def save_scenario_confirmation(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    *,
    data_hash: str,
    validation_summary: dict[str, Any],
) -> dict[str, Any]:
    """写入或覆盖某情景的输入版本确认记录（每情景至多一行；只写本表，不改既有表）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            row = session.scalar(
                select(ScenarioConfirmationRow).where(ScenarioConfirmationRow.scenario_pk == scen.id)
            )
            now = datetime.now()
            payload = json.dumps(validation_summary or {}, ensure_ascii=False, default=str)
            if row is None:
                row = ScenarioConfirmationRow(
                    scenario_pk=scen.id,
                    project_id=scen.project_id,
                    scenario_id=scen.scenario_id,
                    data_hash=data_hash,
                    validation_summary_json=payload,
                    confirmed_at=now,
                )
                session.add(row)
            else:
                row.project_id = scen.project_id
                row.scenario_id = scen.scenario_id
                row.data_hash = data_hash
                row.validation_summary_json = payload
                row.confirmed_at = now
            session.commit()
            return {
                "project_id": row.project_id,
                "scenario_id": row.scenario_id,
                "data_hash": row.data_hash,
                "validation_summary": json.loads(row.validation_summary_json or "{}"),
                "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
            }
    finally:
        engine.dispose()


def _audit_deferred_tables(bundle: CaseBundle) -> list[tuple[str, str]]:
    """未纳入首期规范字段模型的实体：保留遗留校验口径（规则迁移列第二批）。

    返回 ``(表名, 消息)`` 列表；消息文本保持不变以兼容既有接口与前端展示。
    已批准实体（站点/产品/运输车道/库存策略/客户订单）的规则一律由规范字段模型执行，
    不得在本函数中重复定义。
    """
    errs: list[tuple[str, str]] = []
    site_ids = (
        {str(x).strip() for x in bundle.sites["site_id"].tolist() if str(x).strip()}
        if not bundle.sites.empty
        else set()
    )
    sku_ids = (
        {str(x).strip() for x in bundle.products["sku_id"].tolist() if str(x).strip()}
        if not bundle.products.empty
        else set()
    )

    if not bundle.bom.empty:
        bad_fin = set(bundle.bom["finished_sku_id"].astype(str)) - sku_ids
        bad_comp = set(bundle.bom["component_sku_id"].astype(str)) - sku_ids
        if bad_fin:
            errs.append(("bom", f"bom 成品外键不存在于 products: {', '.join(sorted(bad_fin)[:5])}"))
        if bad_comp:
            errs.append(("bom", f"bom 子件外键不存在于 products: {', '.join(sorted(bad_comp)[:5])}"))
        qty = pd.to_numeric(bundle.bom["component_qty"], errors="coerce")
        if (qty.isna() | (qty <= 0.0)).any():
            errs.append(("bom", "bom 存在非正 component_qty"))

    if not bundle.production_lines.empty:
        bad_fac = set(bundle.production_lines["factory_id"].astype(str)) - site_ids
        if bad_fac:
            errs.append(("production_lines", f"production_lines 工厂外键不存在于 sites: {', '.join(sorted(bad_fac)[:5])}"))
        sh_h = pd.to_numeric(bundle.production_lines["daily_shift_hours"], errors="coerce")
        rate_u = pd.to_numeric(bundle.production_lines["rate_units_per_hour"], errors="coerce")
        if (sh_h.isna() | (sh_h <= 0.0)).any():
            errs.append(("production_lines", "production_lines 存在非正 daily_shift_hours"))
        if (rate_u.isna() | (rate_u <= 0.0)).any():
            errs.append(("production_lines", "production_lines 存在非正 rate_units_per_hour"))

    if (
        not bundle.supply_edges.empty
        or not bundle.manufacturing_edges.empty
        or not bundle.distribution_edges.empty
    ):
        for msg in validate_graph_edges(
            bundle.sites,
            bundle.products,
            bundle.production_lines,
            bundle.bom,
            bundle.supply_edges,
            bundle.manufacturing_edges,
            bundle.distribution_edges,
        ):
            errs.append(("graph_edges", msg))
    return errs


def audit_case_bundle_report(bundle: CaseBundle) -> InputValidationReport:
    """对规范 CaseBundle 执行统一校验，返回结构化报告。

    - 已批准实体：由 ``engine/schema_registry`` 规则执行（含外键、主键、跨字段与条件规则）。
    - 未纳入首期的实体：沿用遗留校验器，问题以 ``E_LEGACY_RULE`` 归集（规则迁移列第二批）。
    """
    frames: dict[str, pd.DataFrame] = {}
    for name in registry.APPROVED_TABLE_NAMES:
        df = getattr(bundle, name, None)
        if isinstance(df, pd.DataFrame):
            frames[name] = df
    report = validate_bundle(frames)
    for table_name, msg in _audit_deferred_tables(bundle):
        report.add(
            table=table_name,
            severity=registry.ERROR,
            code="E_LEGACY_RULE",
            message=msg,
        )
    return report


def audit_case_bundle(bundle: CaseBundle) -> list[str]:
    """对规范 CaseBundle 执行全量体检（兼容接口：仅返回 ``ERROR`` 字符串列表）。"""
    return audit_case_bundle_report(bundle).error_messages()


def _coerce_table_rows_legacy(
    table_name: str,
    rows: list[dict[str, Any]],
) -> tuple[pd.DataFrame, list[str]]:
    """未纳入首期规范字段模型的表：沿用 ORM 列推导的遗留行级校验（规则迁移列第二批）。"""
    schema = get_scenario_table_schema(table_name)
    cols = [c["name"] for c in schema]
    cleaned_rows: list[dict[str, Any]] = []
    errors: list[str] = []

    for r_idx, raw in enumerate(rows, start=1):
        rec: dict[str, Any] = {}
        row_ok = True
        for spec in schema:
            cname = spec["name"]
            ctype = spec["type"]
            nullable = bool(spec["nullable"])
            val = raw.get(cname)
            if isinstance(val, str):
                val = val.strip()
            is_empty = val is None or val == ""
            if is_empty:
                if cname == "supported_families" and table_name == "production_lines":
                    rec[cname] = ""
                    continue
                if nullable:
                    rec[cname] = None
                    continue
                errors.append(f"第 {r_idx} 行字段 {cname} 不能为空")
                row_ok = False
                continue

            if ctype == "int":
                try:
                    num = float(val)
                    if math.isnan(num) or math.isinf(num) or not num.is_integer():
                        raise ValueError("not integer")
                    rec[cname] = int(num)
                except (TypeError, ValueError):
                    errors.append(f"第 {r_idx} 行字段 {cname} 必须为整数")
                    row_ok = False
            elif ctype == "float":
                try:
                    fval = float(val)
                    if math.isnan(fval) or math.isinf(fval):
                        raise ValueError("nan/inf")
                    rec[cname] = fval
                except (TypeError, ValueError):
                    errors.append(f"第 {r_idx} 行字段 {cname} 必须为有效数字")
                    row_ok = False
            else:
                rec[cname] = str(val)
        if row_ok:
            cleaned_rows.append(rec)

    df = pd.DataFrame(cleaned_rows, columns=cols)
    return df, errors


def _coerce_table_rows_with_report(
    table_name: str,
    rows: list[dict[str, Any]],
) -> tuple[pd.DataFrame, InputValidationReport]:
    """按规范字段模型（已批准表）或遗留校验器（未纳入首期的表）校验并规范化提交行。"""
    if registry.has_table(table_name):
        return coerce_rows(table_name, rows)
    df, errors = _coerce_table_rows_legacy(table_name, rows)
    report = InputValidationReport()
    for msg in errors:
        report.add(
            table=table_name,
            severity=registry.ERROR,
            code="E_LEGACY_RULE",
            message=msg,
        )
    return df, report


def _coerce_table_rows(
    table_name: str,
    rows: list[dict[str, Any]],
) -> tuple[pd.DataFrame, list[str]]:
    """兼容接口：返回（规范化数据框, ``ERROR`` 字符串列表）。"""
    df, report = _coerce_table_rows_with_report(table_name, rows)
    return df, report.error_messages()


def _resolve_safe_base_csv_path(case_dir_str: str, table_name: str) -> Path:
    if not case_dir_str:
        raise ValueError("当前工程未关联本地 cases 目录，无法回写 CSV")
    csv_name = SCENARIO_TABLE_CSV_FILES.get(table_name)
    if not csv_name:
        raise ValueError(f"表 {table_name} 未配置 CSV 映射")
    case_dir = Path(case_dir_str).resolve()
    norm_posix = case_dir.as_posix().lower()
    for protected in _PROTECTED_PREFIXES:
        if f"/{protected}" in norm_posix or norm_posix.endswith(protected):
            raise ValueError(f"禁止写入受保护目录: {case_dir}")
    base_dir = (case_dir / "base").resolve()
    if not base_dir.is_dir():
        raise ValueError(f"案例基础数据目录不存在: {base_dir}")
    target = (base_dir / csv_name).resolve()
    if target.parent != base_dir:
        raise ValueError(f"非法回写路径: {target}")
    return target


def _merge_unregistered_csv_columns(
    target_csv: Path,
    coerced_df: pd.DataFrame,
    table_name: str,
) -> pd.DataFrame:
    """回写 ``base/*.csv`` 时保留规范字段模型/ORM 未登记的列，避免静默丢字段。

    - 未登记列（如 ``demand_wave``）以磁盘现有 CSV 的原始文本为准，只读、不接受提交行覆盖，
      与行级 ``I_UNKNOWN_FIELD``（“未登记字段已忽略”）口径一致；
    - **只允许按主键对齐，任何情况下都不得退化为按行位置匹配**：行序一旦变化，按位置匹配会把
      未登记列错配到其他行且不会报错（评审 P1-01）；
    - 已纳入规范字段模型的表按 ``key_fields`` 对齐，新增行该列留空；
    - 现有 CSV 缺主键列、存在空主键或重复主键，或提交数据存在空主键/重复主键时，
      抛出 ``ValueError`` 阻止回写（宁可不写，也不删列、不串行）；
    - 未纳入规范字段模型的表没有可用主键，存在未登记列时一律阻止回写。
    """
    if not target_csv.is_file():
        return coerced_df
    try:
        existing = pd.read_csv(target_csv, encoding="utf-8", dtype=str, keep_default_na=False)
    except Exception as exc:  # noqa: BLE001 - 读取失败必须显式阻断，不能静默丢列
        raise ValueError(f"回写 CSV 前无法读取现有文件 {target_csv.name}：{exc}") from exc

    extra_cols = [c for c in existing.columns if c not in coerced_df.columns]
    if not extra_cols:
        return coerced_df

    out = coerced_df.copy()
    key_fields: tuple[str, ...] = ()
    if registry.has_table(table_name):
        key_fields = tuple(registry.get_table(table_name).key_fields)

    if not key_fields:
        raise ValueError(
            f"回写 CSV 时无法安全保留未登记列 {extra_cols}：表 {table_name} 未纳入规范字段模型，"
            f"没有可用于对齐的主键（禁止按行位置匹配），已阻止回写；"
            f"请先在规范字段模型登记该列，或移除 {target_csv.name} 中的未登记列"
        )

    missing_existing = [k for k in key_fields if k not in existing.columns]
    missing_coerced = [k for k in key_fields if k not in coerced_df.columns]
    if missing_existing or missing_coerced:
        detail = []
        if missing_existing:
            detail.append(f"现有文件 {target_csv.name} 缺主键列 {missing_existing}")
        if missing_coerced:
            detail.append(f"提交数据缺主键列 {missing_coerced}")
        raise ValueError(
            f"回写 CSV 时无法按主键 {list(key_fields)} 对齐未登记列 {extra_cols}："
            f"{'；'.join(detail)}（禁止按行位置匹配），已阻止回写"
        )

    def _keys(df: pd.DataFrame) -> list[tuple[str, ...]]:
        return [tuple(str(rec[f]).strip() for f in key_fields) for rec in df.to_dict("records")]

    for label, df in (("现有文件 " + target_csv.name, existing), ("提交数据", coerced_df)):
        keys = _keys(df)
        blank = [k for k in keys if any(part == "" for part in k)]
        if blank:
            raise ValueError(
                f"回写 CSV 时无法按主键 {list(key_fields)} 对齐未登记列 {extra_cols}："
                f"{label}存在空主键（{len(blank)} 行），已阻止回写"
            )
        seen: set[tuple[str, ...]] = set()
        for key in keys:
            if key in seen:
                raise ValueError(
                    f"回写 CSV 时无法按主键 {list(key_fields)} 对齐未登记列 {extra_cols}："
                    f"{label}存在重复主键 {key}"
                )
            seen.add(key)

    lookup: dict[tuple[str, ...], dict[str, str]] = {}
    for rec in existing.to_dict("records"):
        key = tuple(str(rec[f]).strip() for f in key_fields)
        lookup[key] = {c: rec[c] for c in extra_cols}
    coerced_records = coerced_df.to_dict("records")
    for col in extra_cols:
        out[col] = [
            lookup.get(tuple(str(rec[f]).strip() for f in key_fields), {}).get(col, "")
            for rec in coerced_records
        ]

    ordered = [c for c in existing.columns if c in out.columns]
    ordered += [c for c in out.columns if c not in existing.columns]
    return out[ordered]


def _atomic_write_csv(target_csv: Path, df: pd.DataFrame) -> None:
    """先写同目录临时文件，再用 ``os.replace`` 原子替换目标文件。

    直接 ``df.to_csv(target_csv)`` 会在写入中途失败（进程被杀、磁盘满、被占用）时把原文件
    截断成半截内容；临时文件 + 原子替换保证目标文件要么保持旧内容、要么是完整新内容。
    """
    tmp_path = target_csv.with_name(f".{target_csv.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        df.to_csv(tmp_path, index=False, encoding="utf-8")
        os.replace(tmp_path, target_csv)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _clear_scenario_table_edit_marker(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    table_name: str,
) -> None:
    """CSV 回写成功后清除“未回写 CSV”标记（独立小事务）。

    清除失败不影响数据一致性（CSV 与工程库已一致），只会让标记残留、同步更保守。
    """
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = session.scalar(
                select(ScenarioRow).where(
                    ScenarioRow.project_id == project_id,
                    (ScenarioRow.scenario_id == scenario_id) | (ScenarioRow.scenario_name == scenario_id),
                )
            )
            if scen is None:
                return
            session.execute(
                delete(ScenarioTableEditRow).where(
                    ScenarioTableEditRow.scenario_pk == scen.id,
                    ScenarioTableEditRow.table_name == table_name,
                )
            )
            session.commit()
    finally:
        engine.dispose()


class CsvResyncNotNeededError(RuntimeError):
    """工程库与案例 CSV 之间没有待同步差异时拒绝重新同步（避免覆盖案例目录的手工改动）。"""


def get_csv_sync_states(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> dict[str, dict[str, Any]]:
    """查询某场景各表持久化的「CSV 回写失败待同步」状态。

    返回 ``{表名: {pending, error, attempt_count, first_failed_at, last_attempt_at}}``；
    无待同步状态的表不出现在结果中（P3.2 Slice C2：有行即待同步）。
    """
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = session.scalar(
                select(ScenarioRow).where(
                    ScenarioRow.project_id == project_id,
                    (ScenarioRow.scenario_id == scenario_id) | (ScenarioRow.scenario_name == scenario_id),
                )
            )
            if scen is None:
                return {}
            rows = session.scalars(
                select(ScenarioCsvSyncStateRow).where(ScenarioCsvSyncStateRow.scenario_pk == scen.id)
            ).all()
            return {
                row.table_name: {
                    "pending": True,
                    "error": row.error_text,
                    "attempt_count": int(row.attempt_count or 0),
                    "first_failed_at": row.first_failed_at.isoformat() if row.first_failed_at else None,
                    "last_attempt_at": row.last_attempt_at.isoformat() if row.last_attempt_at else None,
                }
                for row in rows
            }
    finally:
        engine.dispose()


def _persisted_csv_sync_fields(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    table_name: str,
) -> dict[str, Any]:
    """按持久化状态返回 ``csv_sync_pending`` / ``csv_sync_error``（无待同步状态时为 False / None）。"""
    state = get_csv_sync_states(db_url_or_path, project_id, scenario_id).get(table_name)
    if state is None:
        return {"csv_sync_pending": False, "csv_sync_error": None}
    return {"csv_sync_pending": True, "csv_sync_error": state.get("error")}


def _record_csv_sync_failure(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    table_name: str,
    error_text: str | None,
) -> None:
    """写入/更新「CSV 回写失败待同步」状态（独立小事务；重复失败时次数递增、保留首次失败时间）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = session.scalar(
                select(ScenarioRow).where(
                    ScenarioRow.project_id == project_id,
                    (ScenarioRow.scenario_id == scenario_id) | (ScenarioRow.scenario_name == scenario_id),
                )
            )
            if scen is None:
                return
            row = session.scalar(
                select(ScenarioCsvSyncStateRow).where(
                    ScenarioCsvSyncStateRow.scenario_pk == scen.id,
                    ScenarioCsvSyncStateRow.table_name == table_name,
                )
            )
            now = datetime.now()
            if row is None:
                session.add(
                    ScenarioCsvSyncStateRow(
                        scenario_pk=scen.id,
                        table_name=table_name,
                        error_text=error_text,
                        attempt_count=1,
                        first_failed_at=now,
                        last_attempt_at=now,
                    )
                )
            else:
                row.error_text = error_text
                row.attempt_count = int(row.attempt_count or 0) + 1
                row.last_attempt_at = now
            session.commit()
    finally:
        engine.dispose()


def _clear_csv_sync_state(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    table_name: str,
) -> None:
    """CSV 与工程库已一致后清除待同步状态（独立小事务；清除失败只会让状态保守残留）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = session.scalar(
                select(ScenarioRow).where(
                    ScenarioRow.project_id == project_id,
                    (ScenarioRow.scenario_id == scenario_id) | (ScenarioRow.scenario_name == scenario_id),
                )
            )
            if scen is None:
                return
            session.execute(
                delete(ScenarioCsvSyncStateRow).where(
                    ScenarioCsvSyncStateRow.scenario_pk == scen.id,
                    ScenarioCsvSyncStateRow.table_name == table_name,
                )
            )
            session.commit()
    finally:
        engine.dispose()


def resync_scenario_table_csv(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    table_name: str,
) -> dict[str, Any]:
    """把工程库当前数据重新回写案例 CSV（**不改动工程库业务数据**），用于交接恢复。

    - 仅支持配置了 CSV 映射的 16 张主数据表；Q8-A 独立表无 CSV 映射，直接拒绝；
    - 仅在存在待同步差异（「库内已改、CSV 未回写」标记或待同步状态）时允许，
      否则抛 :class:`CsvResyncNotNeededError`，避免覆盖案例目录中的手工改动；
    - 复用保存链路的只读门禁与原子写盘：未登记列无法按主键对齐时整体拒绝，CSV 与库均不变；
    - 写盘失败时更新持久化状态（次数 + 错误文本），成功后清除标记与待同步状态。
    """
    if table_name not in _BINDING_MAP:
        raise ValueError(f"未知表名: {table_name}")
    if not SCENARIO_TABLE_CSV_FILES.get(table_name):
        raise ValueError(f"表 {table_name} 未配置 CSV 映射")

    row_cls, cols = _BINDING_MAP[table_name]
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            proj = session.get(ProjectRow, project_id)
            if proj is None:
                raise KeyError(f"未找到工程: {project_id}")
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            target_csv = _resolve_safe_base_csv_path(proj.case_dir, table_name)
            has_marker = session.scalar(
                select(ScenarioTableEditRow.id).where(
                    ScenarioTableEditRow.scenario_pk == scen.id,
                    ScenarioTableEditRow.table_name == table_name,
                )
            )
            has_state = session.scalar(
                select(ScenarioCsvSyncStateRow.id).where(
                    ScenarioCsvSyncStateRow.scenario_pk == scen.id,
                    ScenarioCsvSyncStateRow.table_name == table_name,
                )
            )
            db_rows = session.scalars(
                select(row_cls).where(row_cls.scenario_pk == scen.id).order_by(row_cls.id)  # type: ignore[attr-defined]
            ).all()
            db_df = pd.DataFrame(
                [{col: _sanitize_scalar(getattr(r, col)) for col in cols} for r in db_rows],
                columns=cols,
            )
    finally:
        engine.dispose()

    if has_marker is None and has_state is None:
        raise CsvResyncNotNeededError(
            f"表 {table_name} 没有待同步差异（工程库与案例 CSV 已一致），无需重新同步"
        )

    # 提交前只做只读门禁：未登记列无法按主键对齐时整体拒绝（CSV 与工程库均不变）
    out_df = _merge_unregistered_csv_columns(target_csv, db_df, table_name)

    warnings: list[str] = []
    written_csv_path: str | None = None
    csv_sync_error: str | None = None
    try:
        _atomic_write_csv(target_csv, out_df)
        written_csv_path = str(target_csv)
    except Exception as exc:  # noqa: BLE001 - 写盘失败必须转为可恢复的待同步状态
        csv_sync_error = f"案例 CSV 回写失败，工程库未变但 CSV 待同步：{exc}"
        try:
            _record_csv_sync_failure(db_url_or_path, project_id, scenario_id, table_name, csv_sync_error)
        except Exception as state_exc:  # noqa: BLE001 - 状态落库失败不得影响已返回的保存结果
            warnings.append(f"待同步状态落库失败（可重新同步一次以重试）：{state_exc}")

    marker_cleared = False
    if written_csv_path is not None:
        try:
            _clear_scenario_table_edit_marker(db_url_or_path, project_id, scenario_id, table_name)
            marker_cleared = True
        except Exception as exc:  # noqa: BLE001 - 数据已一致，仅标记残留
            csv_sync_error = f"案例 CSV 已回写，但清除未同步标记失败（可重新同步一次以清除）：{exc}"
        try:
            _clear_csv_sync_state(db_url_or_path, project_id, scenario_id, table_name)
        except Exception as exc:  # noqa: BLE001 - 数据已一致，仅状态保守残留
            warnings.append(f"CSV 已回写，但清除待同步状态失败（可重新同步一次以清除）：{exc}")

    if csv_sync_error is not None:
        warnings = [*warnings, csv_sync_error]

    return {
        "valid": True,
        "saved": False,  # 本操作不改动工程库业务数据，只回写案例 CSV 与同步状态
        "dry_run": False,
        "table_name": table_name,
        "row_count": int(len(db_df)),
        "errors": [],
        "warnings": warnings,
        "written_csv_path": written_csv_path,
        "locally_edited": not marker_cleared,
        "csv_sync_pending": written_csv_path is None,
        "csv_sync_error": csv_sync_error,
    }


def update_scenario_table_in_db(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    table_name: str,
    rows: list[dict[str, Any]],
    dry_run: bool = False,
    write_back_csv: bool = False,
) -> dict[str, Any]:
    """强校验并原子更新工程库中指定场景的主数据表，可选同步回写案例 ``base/*.csv``。

    跨存储一致性（评审 P1）：数据库提交是唯一真相点。
    - 提交前只做只读门禁（未登记列按主键对齐），门禁失败则库与 CSV 均不变；
    - “库内已改、CSV 待同步”标记与数据变更在**同一事务**提交；
    - CSV 在提交**之后**以“临时文件 + 原子替换”写盘，写盘成功才清除标记；
    - 写盘失败时工程库已保存、标记保留（界面可见、可重放），不会出现
      “CSV 已改而事务回滚”或“原 CSV 被截断”的静默不一致。
    """
    if table_name not in _BINDING_MAP:
        raise ValueError(f"未知表名: {table_name}")

    coerced_df, report = _coerce_table_rows_with_report(table_name, rows)
    base_bundle = load_bundle_from_db(db_url_or_path, project_id, scenario_id)
    if not report.blocking:
        candidate = dc_replace(base_bundle, **{table_name: coerced_df})
        bundle_report = audit_case_bundle_report(candidate)
        if registry.has_table(table_name):
            # 行级规则（字段/跨字段/条件/唯一键/未知列）已由行级报告覆盖，跨表体检只保留
            # 外键与遗留口径问题，避免同一问题重复计数；跨表问题行号映射回提交顺序
            bundle_report = rebase_table_issues(
                bundle_report,
                table_name=table_name,
                row_index_map=report.row_index_map,
                drop_codes=ROW_LEVEL_CODES,
            )
        report.extend(bundle_report)
    report.log_warnings()
    errors = report.error_messages()

    if report.blocking:
        return {
            "valid": False,
            "saved": False,
            "dry_run": dry_run,
            "errors": errors,
            "warnings": report.warning_messages(),
            "report": report.to_dict(),
            "row_count": len(rows),
            "locally_edited": table_name in get_locally_edited_tables(db_url_or_path, project_id, scenario_id),
            "written_csv_path": None,
            **_persisted_csv_sync_fields(db_url_or_path, project_id, scenario_id, table_name),
        }

    if dry_run:
        return {
            "valid": True,
            "saved": False,
            "dry_run": True,
            "errors": [],
            "warnings": report.warning_messages(),
            "report": report.to_dict(),
            "row_count": int(len(coerced_df)),
            "locally_edited": table_name in get_locally_edited_tables(db_url_or_path, project_id, scenario_id),
            "written_csv_path": None,
            **_persisted_csv_sync_fields(db_url_or_path, project_id, scenario_id, table_name),
        }

    row_cls, cols = _BINDING_MAP[table_name]
    engine = init_project_db(db_url_or_path)
    target_csv: Path | None = None
    pending_out_df: pd.DataFrame | None = None
    try:
        with Session(engine) as session:
            proj = session.get(ProjectRow, project_id)
            scen = session.scalar(
                select(ScenarioRow).where(
                    ScenarioRow.project_id == project_id,
                    (ScenarioRow.scenario_id == scenario_id) | (ScenarioRow.scenario_name == scenario_id),
                )
            )
            if proj is None or scen is None:
                raise KeyError(f"未找到工程或场景: {project_id}/{scenario_id}")

            if write_back_csv:
                target_csv = _resolve_safe_base_csv_path(proj.case_dir, table_name)
                # 提交前只做只读门禁：未登记列无法按主键对齐时整体阻断（库与 CSV 均不变）
                pending_out_df = _merge_unregistered_csv_columns(target_csv, coerced_df, table_name)

            session.execute(delete(row_cls).where(row_cls.scenario_pk == scen.id))  # type: ignore[attr-defined]
            objs = _build_table_orm_objects(table_name, row_cls, cols, scen.id, coerced_df)
            if objs:
                session.add_all(objs)

            # “库内已改、CSV 待同步”标记与数据变更同事务提交（唯一真相点）：
            #   - 不回写 CSV：标记即最终状态；
            #   - 回写 CSV：提交后写盘成功才清除标记；写盘失败则标记保留 → 可见、可重放。
            edit_row = session.scalar(
                select(ScenarioTableEditRow).where(
                    ScenarioTableEditRow.scenario_pk == scen.id,
                    ScenarioTableEditRow.table_name == table_name,
                )
            )
            if edit_row is None:
                session.add(ScenarioTableEditRow(scenario_pk=scen.id, table_name=table_name))
            else:
                edit_row.updated_at = datetime.now()

            session.commit()
    finally:
        engine.dispose()

    # 提交之后才写盘：写盘失败不得回滚已提交的库内数据，只保留“待同步”标记与待同步状态
    written_csv_path: str | None = None
    marker_cleared = False
    csv_sync_error: str | None = None
    state_pending: bool | None = None  # None 表示需按持久化状态回读
    extra_warnings: list[str] = []
    if write_back_csv and target_csv is not None and pending_out_df is not None:
        try:
            _atomic_write_csv(target_csv, pending_out_df)
            written_csv_path = str(target_csv)
        except Exception as exc:  # noqa: BLE001 - 写盘失败必须转为可恢复的待同步状态
            csv_sync_error = f"案例 CSV 回写失败，工程库已保存但 CSV 待同步：{exc}"
            state_pending = True
            try:
                _record_csv_sync_failure(db_url_or_path, project_id, scenario_id, table_name, csv_sync_error)
            except Exception as state_exc:  # noqa: BLE001 - 状态落库失败不得影响已提交的库内数据
                extra_warnings.append(f"待同步状态落库失败（可重新保存一次以重试）：{state_exc}")
        if written_csv_path is not None:
            try:
                _clear_scenario_table_edit_marker(db_url_or_path, project_id, scenario_id, table_name)
                marker_cleared = True
            except Exception as exc:  # noqa: BLE001 - 数据已一致，仅标记残留
                csv_sync_error = f"案例 CSV 已回写，但清除未同步标记失败（可重新保存一次以清除）：{exc}"
            try:
                _clear_csv_sync_state(db_url_or_path, project_id, scenario_id, table_name)
                state_pending = False
            except Exception as exc:  # noqa: BLE001 - 数据已一致，仅状态保守残留
                extra_warnings.append(f"CSV 已回写，但清除待同步状态失败（可重新保存一次以清除）：{exc}")
                state_pending = None

    if state_pending is None:
        persisted = _persisted_csv_sync_fields(db_url_or_path, project_id, scenario_id, table_name)
        state_pending = bool(persisted["csv_sync_pending"])
        if csv_sync_error is None:
            csv_sync_error = persisted["csv_sync_error"]

    warnings = [*report.warning_messages(), *extra_warnings]
    if csv_sync_error is not None:
        warnings = [*warnings, csv_sync_error]

    return {
        "valid": True,
        "saved": True,
        "dry_run": False,
        "errors": [],
        "warnings": warnings,
        "report": report.to_dict(),
        "row_count": int(len(coerced_df)),
        "locally_edited": not marker_cleared,
        "written_csv_path": written_csv_path,
        "csv_sync_pending": bool(state_pending),
        "csv_sync_error": csv_sync_error,
    }


#: Q8-A 新增独立表：产线班次阶梯（不参与 CaseBundle / Excel 模板 / 案例 CSV 双向同步）
PRODUCTION_SHIFT_TIERS_TABLE = "production_shift_tiers"


def _production_shift_tier_columns() -> list[str]:
    """规范字段模型声明的列顺序（唯一规则来源）。"""
    return [f.name for f in registry.get_table(PRODUCTION_SHIFT_TIERS_TABLE).fields]


def _resolve_scenario_row(session: Session, project_id: str, scenario_id: str) -> ScenarioRow:
    """按（项目, 场景 ID 或场景名）定位场景行；缺失时抛 ``KeyError``。"""
    scen = session.scalar(
        select(ScenarioRow).where(
            ScenarioRow.project_id == project_id,
            (ScenarioRow.scenario_id == scenario_id) | (ScenarioRow.scenario_name == scenario_id),
        )
    )
    if scen is None:
        raise KeyError(f"项目 {project_id} 中未找到场景: {scenario_id}")
    return scen


def load_production_shift_tiers(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> pd.DataFrame:
    """读取工程库中某场景的产线班次阶梯行（列顺序以规范字段模型为准）。"""
    cols = _production_shift_tier_columns()
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            rows = session.scalars(
                select(ProductionShiftTierRow)
                .where(ProductionShiftTierRow.scenario_pk == scen.id)
                .order_by(ProductionShiftTierRow.id)
            ).all()
            data = [{col: getattr(r, col) for col in cols} for r in rows]
            return pd.DataFrame(data, columns=cols)
    finally:
        engine.dispose()


def update_production_shift_tiers_in_db(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    rows: list[dict[str, Any]],
    dry_run: bool = False,
) -> dict[str, Any]:
    """强校验并原子替换某场景的产线班次阶梯行。

    - 规则一律来自 ``engine/schema_registry.py``，由统一校验服务执行；本函数不定义业务规则；
    - 主键（产线, 期间）冲突整批拒绝；存在 ``ERROR`` 时不写库；
    - 该表没有案例 CSV 映射，因此不写案例目录、不产生「待回写」标记；
    - 复合主键中的 ``period_id`` 可空且声明了默认值，提交时按规范字段模型回填。
    """
    table_name = PRODUCTION_SHIFT_TIERS_TABLE
    coerced_df, report = coerce_rows(table_name, rows, apply_defaults=True)
    if not report.blocking:
        base_bundle = load_bundle_from_db(db_url_or_path, project_id, scenario_id)
        fk_report = validate_frame(
            table_name,
            coerced_df,
            context={"production_lines": base_bundle.production_lines},
        )
        report.extend(
            rebase_table_issues(
                fk_report,
                table_name=table_name,
                row_index_map=report.row_index_map,
                drop_codes=ROW_LEVEL_CODES,
            )
        )
    report.log_warnings()
    errors = report.error_messages()

    if report.blocking:
        return {
            "valid": False,
            "saved": False,
            "dry_run": dry_run,
            "errors": errors,
            "warnings": report.warning_messages(),
            "report": report.to_dict(),
            "row_count": len(rows),
            "locally_edited": False,
            "written_csv_path": None,
            "csv_sync_pending": False,
            "csv_sync_error": None,
        }

    if dry_run:
        return {
            "valid": True,
            "saved": False,
            "dry_run": True,
            "errors": [],
            "warnings": report.warning_messages(),
            "report": report.to_dict(),
            "row_count": int(len(coerced_df)),
            "locally_edited": False,
            "written_csv_path": None,
            "csv_sync_pending": False,
            "csv_sync_error": None,
        }

    cols = _production_shift_tier_columns()
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            session.execute(
                delete(ProductionShiftTierRow).where(ProductionShiftTierRow.scenario_pk == scen.id)
            )
            objs = [
                ProductionShiftTierRow(
                    scenario_pk=scen.id,
                    **{col: _sanitize_scalar(rec.get(col)) for col in cols},
                )
                for rec in coerced_df.to_dict("records")
            ]
            if objs:
                session.add_all(objs)
            session.commit()
    finally:
        engine.dispose()

    return {
        "valid": True,
        "saved": True,
        "dry_run": False,
        "errors": [],
        "warnings": report.warning_messages(),
        "report": report.to_dict(),
        "row_count": int(len(coerced_df)),
        "locally_edited": False,
        "written_csv_path": None,
        "csv_sync_pending": False,
        "csv_sync_error": None,
    }


# ---------------------------------------------------------------------------
# 2.5a Q8-A 新增独立表：NO-L2 / NO-L3 规范表（11 张）
# ---------------------------------------------------------------------------
#: 表名 → ORM 行类；与 ``engine/schema_registry.py`` 登记的 11 张表一一对应。
#: 这些表**不参与** CaseBundle / Excel 模板 / 案例 CSV 双向同步（与班次阶梯一致），
#: 只在规范工程库内按情景存储，由 P3.3 运行前门禁与 ``compiler_l3`` 读取。
NO_SCENARIO_TABLES: dict[str, type[Base]] = {
    "site_facility_options": SiteFacilityOptionRow,
    "assets_constraints": AssetsConstraintRow,
    "facility_capacity_tiers": FacilityCapacityTierRow,
    "no_business_rules": NoBusinessRuleRow,
    "no_tariffs": NoTariffRow,
    "no_piecewise_rates": NoPiecewiseRateRow,
    "no_revenue_rates": NoRevenueRateRow,
    "no_safety_stock_targets": NoSafetyStockTargetRow,
    "no_outage_windows": NoOutageWindowRow,
    "no_planning_buckets": NoPlanningBucketRow,
    "no_carbon_factors": NoCarbonFactorRow,
}

#: 11 张表的稳定顺序（门禁校验与哈希按此顺序遍历，保证口径确定）
NO_SCENARIO_TABLE_NAMES: tuple[str, ...] = tuple(NO_SCENARIO_TABLES)


def _no_table_row_class(table_name: str) -> type[Base]:
    """按表名取 ORM 行类；未登记的表名直接拒绝（fail-closed）。"""
    row_cls = NO_SCENARIO_TABLES.get(table_name)
    if row_cls is None:
        raise KeyError(f"未登记的 NO 规范表: {table_name}（可选: {', '.join(NO_SCENARIO_TABLE_NAMES)}）")
    return row_cls


def _no_table_columns(table_name: str) -> list[str]:
    """规范字段模型声明的列顺序（唯一规则来源）。"""
    return [f.name for f in registry.get_table(table_name).fields]


def _no_table_has_references(table_name: str) -> bool:
    """该表是否声明了外键引用（决定是否需要装载 ``CaseBundle`` 作为外键上下文）。"""
    return any(bool(f.references) for f in registry.get_table(table_name).fields)


def load_no_scenario_table(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    table_name: str,
) -> pd.DataFrame:
    """读取工程库中某场景的一张 NO-L2/L3 规范表（列顺序以规范字段模型为准）。"""
    row_cls = _no_table_row_class(table_name)
    cols = _no_table_columns(table_name)
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            rows = session.scalars(
                select(row_cls).where(row_cls.scenario_pk == scen.id).order_by(row_cls.id)  # type: ignore[attr-defined]
            ).all()
            data = [{col: getattr(r, col) for col in cols} for r in rows]
            return pd.DataFrame(data, columns=cols)
    finally:
        engine.dispose()


def load_no_scenario_tables(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> dict[str, pd.DataFrame]:
    """一次读取某场景的全部 11 张 NO-L2/L3 规范表（门禁与 ``compiler_l3`` 共用）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            out: dict[str, pd.DataFrame] = {}
            for name, row_cls in NO_SCENARIO_TABLES.items():
                cols = _no_table_columns(name)
                rows = session.scalars(
                    select(row_cls).where(row_cls.scenario_pk == scen.id).order_by(row_cls.id)  # type: ignore[attr-defined]
                ).all()
                out[name] = pd.DataFrame([{col: getattr(r, col) for col in cols} for r in rows], columns=cols)
            return out
    finally:
        engine.dispose()


def update_no_scenario_table_in_db(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    table_name: str,
    rows: list[dict[str, Any]],
    dry_run: bool = False,
) -> dict[str, Any]:
    """强校验并原子替换某场景的一张 NO-L2/L3 规范表。

    - 规则一律来自 ``engine/schema_registry.py``，由统一校验服务执行；本函数不定义业务规则；
    - 业务主键冲突整批拒绝；存在 ``ERROR`` 时不写库；
    - 声明了外键的表会装载 ``CaseBundle`` 作为外键上下文（sites / products / transport_lanes）；
    - 这 11 张表没有案例 CSV 映射，因此不写案例目录、不产生「待回写」标记；
    - ``dtype=json`` 字段须按 JSON 文本提交，``dtype=datetime`` 字段按 ISO-8601 文本提交。
    """
    row_cls = _no_table_row_class(table_name)
    coerced_df, report = coerce_rows(table_name, rows, apply_defaults=True)
    if not report.blocking and _no_table_has_references(table_name):
        base_bundle = load_bundle_from_db(db_url_or_path, project_id, scenario_id)
        fk_report = validate_frame(
            table_name,
            coerced_df,
            context={
                "sites": base_bundle.sites,
                "products": base_bundle.products,
                "transport_lanes": base_bundle.transport_lanes,
                "production_lines": base_bundle.production_lines,
            },
        )
        report.extend(
            rebase_table_issues(
                fk_report,
                table_name=table_name,
                row_index_map=report.row_index_map,
                drop_codes=ROW_LEVEL_CODES,
            )
        )
    report.log_warnings()
    errors = report.error_messages()

    if report.blocking:
        return {
            "valid": False,
            "saved": False,
            "dry_run": dry_run,
            "errors": errors,
            "warnings": report.warning_messages(),
            "report": report.to_dict(),
            "row_count": len(rows),
            "locally_edited": False,
            "written_csv_path": None,
            "csv_sync_pending": False,
            "csv_sync_error": None,
        }

    if dry_run:
        return {
            "valid": True,
            "saved": False,
            "dry_run": True,
            "errors": [],
            "warnings": report.warning_messages(),
            "report": report.to_dict(),
            "row_count": int(len(coerced_df)),
            "locally_edited": False,
            "written_csv_path": None,
            "csv_sync_pending": False,
            "csv_sync_error": None,
        }

    cols = _no_table_columns(table_name)
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scen = _resolve_scenario_row(session, project_id, scenario_id)
            session.execute(delete(row_cls).where(row_cls.scenario_pk == scen.id))  # type: ignore[attr-defined]
            objs = [
                row_cls(  # type: ignore[call-arg]
                    scenario_pk=scen.id,
                    **{col: _sanitize_scalar(rec.get(col)) for col in cols},
                )
                for rec in coerced_df.to_dict("records")
            ]
            if objs:
                session.add_all(objs)
            session.commit()
    finally:
        engine.dispose()

    return {
        "valid": True,
        "saved": True,
        "dry_run": False,
        "errors": [],
        "warnings": report.warning_messages(),
        "report": report.to_dict(),
        "row_count": int(len(coerced_df)),
        "locally_edited": False,
        "written_csv_path": None,
        "csv_sync_pending": False,
        "csv_sync_error": None,
    }


def load_bundle_from_db(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
) -> CaseBundle:
    """从规范工程库读取指定项目与场景，完整重构 ``CaseBundle`` 对象。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            proj = session.get(ProjectRow, project_id)
            if proj is None:
                raise KeyError(f"规范工程库中未找到项目: {project_id}")
            scen = session.scalar(
                select(ScenarioRow).where(
                    ScenarioRow.project_id == project_id,
                    (ScenarioRow.scenario_id == scenario_id) | (ScenarioRow.scenario_name == scenario_id),
                )
            )
            if scen is None:
                raise KeyError(f"项目 {project_id} 中未找到场景: {scenario_id}")

            manifest = CaseManifest.model_validate_json(proj.manifest_json)
            frames: dict[str, pd.DataFrame] = {}
            for attr_name, row_cls, cols in _SCENARIO_TABLE_BINDINGS:
                rows = session.scalars(
                    select(row_cls).where(row_cls.scenario_pk == scen.id).order_by(row_cls.id)  # type: ignore[attr-defined]
                ).all()
                data = [{col: getattr(r, col) for col in cols} for r in rows]
                frames[attr_name] = pd.DataFrame(data, columns=cols)

            sup_edges = frames["supply_edges"]
            mfg_edges = frames["manufacturing_edges"]
            dist_edges = frames["distribution_edges"]
            if sup_edges.empty and mfg_edges.empty and dist_edges.empty:
                sup_edges, mfg_edges, dist_edges = convert_legacy_to_graph_edges(
                    frames["sites"],
                    frames["products"],
                    frames["bom"],
                    frames["supplier_catalog"],
                    frames["production_lines"],
                    frames["sourcing_rules"],
                    frames["transport_lanes"],
                )

            return CaseBundle(
                case_dir=Path(proj.case_dir) if proj.case_dir else Path("."),
                manifest=manifest,
                scenario_id=scen.scenario_id,
                scenario_description=scen.description,
                sites=frames["sites"],
                products=frames["products"],
                bom=frames["bom"],
                supplier_catalog=frames["supplier_catalog"],
                production_lines=frames["production_lines"],
                changeover_matrix=frames["changeover_matrix"],
                transport_lanes=frames["transport_lanes"],
                inventory_policies=frames["inventory_policies"],
                sourcing_rules=frames["sourcing_rules"],
                demand_orders=frames["demand_orders"],
                facility_expenses=frames["facility_expenses"],
                events=frames["events"],
                supply_edges=sup_edges,
                manufacturing_edges=mfg_edges,
                distribution_edges=dist_edges,
                period_demand_multipliers=json.loads(scen.period_demand_multipliers_json or "{}"),
                path_co2_per_unit=json.loads(scen.path_co2_per_unit_json or "{}"),
                fleets=frames["fleets"],
            )
    finally:
        engine.dispose()


def save_alx_run_to_db(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    metrics: AlxScenarioMetrics,
    run_id: str | None = None,
    backend: str = "ALX_SIM",
) -> str:
    """将解析得到的 ALX 实跑结果与时序写入 ``simulation_runs``、``run_kpis`` 与 ``run_timeseries``。"""
    rid = run_id or f"RUN_{scenario_id}_{uuid.uuid4().hex[:8]}"
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            existing = session.get(SimulationRunRow, rid)
            if existing is not None:
                session.delete(existing)
                session.flush()

            summary_payload = {
                "scope": "coupled",
                "native_currency": "USD",
                "pnl": metrics.pnl,
                "total_cost": metrics.total_cost,
                "pnl_balanced": metrics.pnl_balanced,
                "production_orders_total": metrics.production_orders_total,
                "production_orders_completed": metrics.production_orders_completed,
                "production_orders_pending": metrics.production_orders_pending,
                "total_produced_qty": metrics.total_produced_qty,
                "total_processing_hours": metrics.total_processing_hours,
                "backlog_orders_count": metrics.backlog_orders_count,
                "total_backlog_hours": metrics.total_backlog_hours,
                "max_backlog_hours": metrics.max_backlog_hours,
                "monotonic_violations": metrics.monotonic_violations,
                "changeover_total_hours": metrics.changeover_total_hours,
                "changeover_total_cost": metrics.changeover_total_cost,
                "line_stats": metrics.line_stats,
                "changeover_matrix_stats": getattr(metrics, "changeover_matrix_stats", []),
                "service_level_summary": metrics.service_level_summary,
                "inventory_summary": metrics.inventory_summary,
                "safety_stock_summary": getattr(metrics, "safety_stock_summary", None),
                "lead_time_summary": getattr(metrics, "lead_time_summary", None),
                "fulfillment_summary": getattr(metrics, "fulfillment_summary", None),
                "shipments_summary": getattr(metrics, "shipments_summary", None),
                "orders_summary": getattr(metrics, "orders_summary", None),
                "bullwhip_summary": getattr(metrics, "bullwhip_summary", None),
                "events_triggered_count": getattr(metrics, "events_triggered_count", 0),
                "recovery_summary": getattr(metrics, "recovery_summary", None),
                "co2_total": getattr(metrics, "co2_total", None),
                "replication_bands": getattr(metrics, "replication_bands", {}),
                "capabilities": getattr(metrics, "capabilities", []),
                "parsed_files": metrics.parsed_files,
            }
            session.add(
                SimulationRunRow(
                    run_id=rid,
                    project_id=project_id,
                    scenario_id=scenario_id,
                    backend=backend,
                    seed=0,
                    iter_no=1,
                    status="COMPLETED",
                    converged=True,
                    source_dir=metrics.source_dir,
                    summary_json=json.dumps(summary_payload, ensure_ascii=False),
                )
            )

            kpi_rows: list[RunKpiRow] = [
                RunKpiRow(run_id=rid, metric_group="pnl", metric_key=k, metric_value=float(v), unit="USD")
                for k, v in metrics.pnl.items()
            ]
            kpi_rows.extend(
                [
                    RunKpiRow(run_id=rid, metric_group="summary", metric_key="total_cost", metric_value=float(metrics.total_cost), unit="USD"),
                    RunKpiRow(run_id=rid, metric_group="summary", metric_key="changeover_hours", metric_value=float(metrics.changeover_total_hours), unit="hour"),
                    RunKpiRow(run_id=rid, metric_group="summary", metric_key="changeover_cost", metric_value=float(metrics.changeover_total_cost), unit="USD"),
                    RunKpiRow(run_id=rid, metric_group="summary", metric_key="total_produced_qty", metric_value=float(metrics.total_produced_qty), unit="pcs"),
                ]
            )
            if metrics.service_level_summary:
                for sk, sv in metrics.service_level_summary.items():
                    kpi_rows.append(
                        RunKpiRow(run_id=rid, metric_group="service_level", metric_key=sk, metric_value=float(sv), unit="ratio")
                    )
            session.add_all(kpi_rows)

            ts_points = getattr(metrics, "timeseries", [])
            if ts_points:
                session.add_all(
                    [
                        RunTimeseriesRow(
                            run_id=rid,
                            metric_name=str(pt["metric_name"]),
                            object_id=str(pt["object_id"]),
                            day_no=float(pt["day_no"]),
                            value=float(pt["value"]),
                        )
                        for pt in ts_points
                    ]
                )

            session.commit()
    finally:
        engine.dispose()
    return rid


def _build_shopfloor_line_stats(capacity_feedback_df: pd.DataFrame) -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    if capacity_feedback_df is None or capacity_feedback_df.empty:
        return stats
    for lid, grp in capacity_feedback_df.groupby("line_or_family_id"):
        nom = float(grp["nominal_cap_hours"].sum())
        coh = float(grp["changeover_loss_hours"].sum())
        dth = float(grp["downtime_loss_hours"].sum())
        eff_mean = float(grp["effective_cap_ratio"].mean())
        stats[str(lid)] = {
            "factory": str(grp["factory_id"].iloc[0]),
            "orders": 0,
            "completed_qty": 0.0,
            "backlog_hours": 0.0,
            "processing_hours": round(max(0.0, nom - coh - dth), 4),
            "changeover_hours": round(coh, 4),
            "downtime_hours": round(dth, 4),
            "utilization": round(eff_mean, 4),
            "changeover_cost": 0.0,
        }
    return stats


def save_fast_loop_run_to_db(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    fast_result: FastLoopResult,
    backend: str = "L1_FAST",
) -> str:
    """将快循环最终收敛结果、KPI、4 张契约表与四段式 ``orders_trace`` 写入规范工程库。"""
    rid = fast_result.run_id
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            for tbl in (
                PlantProductionOrderRow,
                ShopfloorWoFeedbackRow,
                ShopfloorCapacityFeedbackRow,
                InterplantDcFlowRow,
                LastmileScheduleRow,
                OrderTraceRow,
            ):
                session.execute(delete(tbl).where(tbl.run_id == rid))  # type: ignore[attr-defined]

            existing = session.get(SimulationRunRow, rid)
            if existing is not None:
                session.delete(existing)
                session.flush()

            # 从快循环反馈构建与 ALX 同结构的 line_stats 及能力清单，实现多引擎同一面板对比
            fl_line_stats = _build_shopfloor_line_stats(fast_result.capacity_feedback_df)
            fl_caps = sorted(
                {
                    "pnl",
                    "service_level",
                    "bullwhip",
                    "shopfloor_lines",
                    "shopfloor_changeovers",
                    "shopfloor_schedule",
                    "lastmile_routes",
                    "carbon",
                    "trace_attribution",
                }
            )
            total_prod_qty = (
                round(float(fast_result.wo_feedback_df["completed_qty"].sum()), 4)
                if not fast_result.wo_feedback_df.empty and "completed_qty" in fast_result.wo_feedback_df.columns
                else 0.0
            )
            total_proc_h = round(sum(float(v["processing_hours"]) for v in fl_line_stats.values()), 4)
            fl_summary_payload = {
                **fast_result.summary,
                "scope": "coupled",
                "native_currency": "CNY",
                "total_produced_qty": total_prod_qty,
                "total_processing_hours": total_proc_h,
                "production_orders_total": int(len(fast_result.plant_orders_df)),
                "production_orders_completed": int(len(fast_result.wo_feedback_df)),
                "production_orders_pending": max(0, int(len(fast_result.plant_orders_df)) - int(len(fast_result.wo_feedback_df))),
                "backlog_orders_count": int(
                    (fast_result.wo_feedback_df["queue_wait_minutes"] > 0).sum()
                )
                if not fast_result.wo_feedback_df.empty and "queue_wait_minutes" in fast_result.wo_feedback_df.columns
                else 0,
                "max_backlog_hours": round(
                    float(fast_result.wo_feedback_df["queue_wait_minutes"].max()) / 60.0, 4
                )
                if not fast_result.wo_feedback_df.empty and "queue_wait_minutes" in fast_result.wo_feedback_df.columns
                else 0.0,
                "cost_breakdown_cny": fast_result.cost_breakdown_cny,
                "line_stats": fl_line_stats,
                "capabilities": fl_caps,
            }

            session.add(
                SimulationRunRow(
                    run_id=rid,
                    project_id=project_id,
                    scenario_id=scenario_id,
                    backend=backend,
                    seed=int(fast_result.seed),
                    iter_no=len(fast_result.iterations),
                    status="COMPLETED" if fast_result.validation_passed else "VALIDATION_FAILED",
                    converged=bool(fast_result.converged),
                    source_dir="",
                    summary_json=json.dumps(fl_summary_payload, ensure_ascii=False),
                )
            )

            kpi_rows = [
                RunKpiRow(
                    run_id=rid,
                    metric_group="fast_loop",
                    metric_key=str(k),
                    metric_value=float(v),
                    unit="",
                )
                for k, v in fast_result.summary.items()
                if isinstance(v, (int, float))
            ]
            session.add_all(kpi_rows)

            ppo_by_trace = {str(r["trace_id"]): r for r in fast_result.plant_orders_df.to_dict("records")}
            wo_by_trace = {str(r["trace_id"]): r for r in fast_result.wo_feedback_df.to_dict("records")}
            fl_by_trace = {str(r["trace_id"]): r for r in fast_result.interplant_flows_df.to_dict("records")}
            lm_by_trace = {str(r["trace_id"]): r for r in fast_result.lastmile_schedule_df.to_dict("records")}
            rt_by_trace = {str(r["trace_id"]): r for r in fast_result.routes_df.to_dict("records")}

            session.add_all(
                [
                    PlantProductionOrderRow(
                        run_id=rid,
                        wo_id=str(r["wo_id"]),
                        trace_id=str(r["trace_id"]),
                        factory_id=str(r["factory_id"]),
                        sku_id=str(r["sku_id"]),
                        qty=float(r["planned_qty"]),
                        release_at=str(r["earliest_start_at"]),
                        due_at=str(r["shopfloor_due_at"]),
                        priority=int(r["priority"]),
                    )
                    for r in ppo_by_trace.values()
                ]
            )
            session.add_all(
                [
                    ShopfloorWoFeedbackRow(
                        run_id=rid,
                        wo_id=str(r["wo_id"]),
                        trace_id=str(r["trace_id"]),
                        line_id=str(r.get("adapter_level", "L1_PYTHON")),
                        actual_start_at=str(r["actual_start_at"]),
                        actual_finish_at=str(r["actual_finish_at"]),
                        actual_qty=float(r["completed_qty"]),
                        scrap_qty=0.0,
                        changeover_minutes=float(r["changeover_minutes"]),
                        downtime_minutes=0.0,
                        queue_wait_minutes=float(r["queue_wait_minutes"]),
                        delay_reason_code=str(r["delay_reason_code"]),
                    )
                    for r in wo_by_trace.values()
                ]
            )
            session.add_all(
                [
                    ShopfloorCapacityFeedbackRow(
                        run_id=rid,
                        factory_id=str(r["factory_id"]),
                        period_id=str(r["period_id"]),
                        line_or_family_id=str(r["line_or_family_id"]),
                        nominal_cap_hours=float(r["nominal_cap_hours"]),
                        changeover_loss_hours=float(r["changeover_loss_hours"]),
                        downtime_loss_hours=float(r["downtime_loss_hours"]),
                        effective_cap_ratio=float(r["effective_cap_ratio"]),
                    )
                    for r in fast_result.capacity_feedback_df.to_dict("records")
                ]
            )
            session.add_all(
                [
                    InterplantDcFlowRow(
                        run_id=rid,
                        flow_id=str(r["flow_id"]),
                        trace_id=str(r["trace_id"]),
                        origin_site_id=str(r["origin_site_id"]),
                        dest_site_id=str(r["dest_site_id"]),
                        sku_id=str(r["sku_id"]),
                        ship_qty=float(r["shipped_qty"]),
                        dispatch_at=str(r["depart_at"]),
                        arrival_at=str(r["arrive_at"]),
                        transport_mode=str(r["transport_mode"]),
                        vehicle_type=str(rt_by_trace.get(str(r["trace_id"]), {}).get("vehicle_type", r["transport_mode"])),
                        load_factor=float(rt_by_trace.get(str(r["trace_id"]), {}).get("load_factor", 1.0)),
                        stockout_flag=bool(r["stockout_flag"]),
                        freight_cost_cny=0.0,
                    )
                    for r in fl_by_trace.values()
                ]
            )
            session.add_all(
                [
                    LastmileScheduleRow(
                        run_id=rid,
                        route_id=str(r["shipment_id"]),
                        stop_seq=int(rt_by_trace.get(str(r["trace_id"]), {}).get("stop_seq", 1)),
                        dc_id=str(r["dc_site_id"]),
                        customer_id=str(r["customer_id"]),
                        trace_id=str(r["trace_id"]),
                        planned_eta=str(r["actual_delivery_at"]),
                        tw_start=str(rt_by_trace.get(str(r["trace_id"]), {}).get("tw_start", r["cut_off_at"])),
                        tw_end=str(rt_by_trace.get(str(r["trace_id"]), {}).get("tw_end", r["actual_delivery_at"])),
                        dock_wait_minutes=float(r["gate_wait_minutes"]),
                        missed_cutoff=bool(r["missed_cutoff_flag"]),
                    )
                    for r in lm_by_trace.values()
                ]
            )

            trace_objs: list[OrderTraceRow] = []
            for tr in fast_result.orders_trace_df.to_dict("records"):
                tid = str(tr["trace_id"])
                ppo = ppo_by_trace.get(tid)
                wo = wo_by_trace.get(tid)
                fl = fl_by_trace[tid]
                lm = lm_by_trace[tid]
                on_time = float(lm["late_minutes"]) <= 0.0
                if not on_time:
                    if wo is not None and str(wo["delay_reason_code"]) != "NONE":
                        rc = f"SHOPFLOOR_{wo['delay_reason_code']}"
                    elif bool(fl["stockout_flag"]):
                        rc = "DC_STOCKOUT"
                    elif bool(lm["missed_cutoff_flag"]):
                        rc = "MISSED_CUTOFF"
                    else:
                        rc = "LASTMILE_LATE"
                else:
                    rc = "ON_TIME"

                assigned_fac = str(ppo["factory_id"]) if ppo is not None else str(fl["origin_site_id"])
                linked_wo = str(ppo["wo_id"]) if ppo is not None else ""
                trace_objs.append(
                    OrderTraceRow(
                        run_id=rid,
                        trace_id=tid,
                        customer_id=str(tr["customer_id"]),
                        sku_id=str(tr["sku_id"]),
                        order_qty=float(tr["order_qty"]),
                        order_created_at=str(tr["order_created_at"]),
                        customer_due_at=str(tr["customer_due_at"]),
                        assigned_dc_id=str(fl["dest_site_id"]),
                        assigned_factory_id=assigned_fac,
                        linked_wo_id=linked_wo,
                        linked_flow_id=str(fl["flow_id"]),
                        linked_route_id=str(lm["shipment_id"]),
                        delivered_at=str(lm["actual_delivery_at"]),
                        on_time_flag=on_time,
                        root_cause_tag=rc,
                    )
                )
            session.add_all(trace_objs)

            if fast_result.weekly_bullwhip_series:
                session.add_all(
                    [
                        RunTimeseriesRow(
                            run_id=rid,
                            metric_name="bullwhip_demand_vs_order",
                            object_id=str(pt["sku_id"]),
                            day_no=float(int(str(pt["period_id"]).lstrip("W")) * 7),
                            value=float(pt["upstream_order"]),
                        )
                        for pt in fast_result.weekly_bullwhip_series
                    ]
                )

            session.commit()
    finally:
        engine.dispose()
    return rid


def save_shopfloor_run_to_db(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    run_id: str,
    orders_df: pd.DataFrame,
    wo_feedback_df: pd.DataFrame,
    capacity_feedback_df: pd.DataFrame,
    backend: str = "L2_SIMIO",
    source_dir: str = "",
    seed: int = 0,
    extra_summary: dict[str, Any] | None = None,
) -> str:
    """将独立车间仿真/排程运行（如 L2 Simio）的工单与产能反馈写入规范工程库。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            for tbl in (
                PlantProductionOrderRow,
                ShopfloorWoFeedbackRow,
                ShopfloorCapacityFeedbackRow,
            ):
                session.execute(delete(tbl).where(tbl.run_id == run_id))  # type: ignore[attr-defined]

            existing = session.get(SimulationRunRow, run_id)
            if existing is not None:
                session.delete(existing)
                session.flush()

            line_stats = _build_shopfloor_line_stats(capacity_feedback_df)
            total_prod_qty = (
                round(float(wo_feedback_df["completed_qty"].sum()), 4)
                if not wo_feedback_df.empty and "completed_qty" in wo_feedback_df.columns
                else 0.0
            )
            co_total_h = (
                round(float(wo_feedback_df["changeover_minutes"].sum()) / 60.0, 4)
                if not wo_feedback_df.empty and "changeover_minutes" in wo_feedback_df.columns
                else 0.0
            )
            total_proc_h = round(sum(float(v["processing_hours"]) for v in line_stats.values()), 4)
            n_wo = len(wo_feedback_df)
            on_time_cnt = (
                int((wo_feedback_df["delay_minutes"] <= 0.0).sum())
                if not wo_feedback_df.empty and "delay_minutes" in wo_feedback_df.columns
                else 0
            )
            otif_ratio = round(on_time_cnt / max(1, n_wo), 4) if n_wo else 1.0
            avg_eff_cap = (
                round(float(capacity_feedback_df["effective_cap_ratio"].mean()), 4)
                if not capacity_feedback_df.empty
                else 1.0
            )
            reason_counts: dict[str, int] = {}
            if not wo_feedback_df.empty and "delay_reason_code" in wo_feedback_df.columns:
                for rc, cnt in wo_feedback_df["delay_reason_code"].value_counts().items():
                    reason_counts[str(rc)] = int(cnt)

            summary_payload = {
                "run_id": run_id,
                "scenario_id": scenario_id,
                "scope": "shopfloor",
                "native_currency": "CNY",
                "otif_ratio": otif_ratio,
                "avg_effective_cap_ratio": avg_eff_cap,
                "changeover_hours": co_total_h,
                "changeover_total_hours": co_total_h,
                "total_produced_qty": total_prod_qty,
                "total_processing_hours": total_proc_h,
                "production_orders_total": int(len(orders_df)),
                "production_orders_completed": int(n_wo),
                "production_orders_pending": max(0, int(len(orders_df)) - int(n_wo)),
                "backlog_orders_count": int((wo_feedback_df["queue_wait_minutes"] > 0).sum())
                if not wo_feedback_df.empty and "queue_wait_minutes" in wo_feedback_df.columns
                else 0,
                "max_backlog_hours": round(float(wo_feedback_df["queue_wait_minutes"].max()) / 60.0, 4)
                if not wo_feedback_df.empty and "queue_wait_minutes" in wo_feedback_df.columns
                else 0.0,
                "delay_reason_counts": reason_counts,
                "line_stats": line_stats,
                "capabilities": ["shopfloor_lines", "shopfloor_changeovers", "shopfloor_schedule"],
                **(extra_summary or {}),
            }

            session.add(
                SimulationRunRow(
                    run_id=run_id,
                    project_id=project_id,
                    scenario_id=scenario_id,
                    backend=backend,
                    seed=int(seed),
                    iter_no=1,
                    status="COMPLETED",
                    converged=True,
                    source_dir=source_dir,
                    summary_json=json.dumps(summary_payload, ensure_ascii=False),
                )
            )

            kpi_rows = [
                RunKpiRow(run_id=run_id, metric_group="shopfloor", metric_key="total_produced_qty", metric_value=total_prod_qty, unit="pcs"),
                RunKpiRow(run_id=run_id, metric_group="shopfloor", metric_key="changeover_hours", metric_value=co_total_h, unit="hour"),
                RunKpiRow(run_id=run_id, metric_group="shopfloor", metric_key="avg_effective_cap_ratio", metric_value=avg_eff_cap, unit="ratio"),
                RunKpiRow(run_id=run_id, metric_group="shopfloor", metric_key="otif_ratio", metric_value=otif_ratio, unit="ratio"),
            ]
            session.add_all(kpi_rows)

            if not orders_df.empty:
                session.add_all(
                    [
                        PlantProductionOrderRow(
                            run_id=run_id,
                            wo_id=str(r["wo_id"]),
                            trace_id=str(r["trace_id"]),
                            factory_id=str(r["factory_id"]),
                            sku_id=str(r["sku_id"]),
                            qty=float(r["planned_qty"]),
                            release_at=str(r["earliest_start_at"]),
                            due_at=str(r["shopfloor_due_at"]),
                            priority=int(r.get("priority", 1)),
                        )
                        for r in orders_df.to_dict("records")
                    ]
                )
            if not wo_feedback_df.empty:
                session.add_all(
                    [
                        ShopfloorWoFeedbackRow(
                            run_id=run_id,
                            wo_id=str(r["wo_id"]),
                            trace_id=str(r["trace_id"]),
                            line_id=str(r.get("adapter_level", backend)),
                            actual_start_at=str(r["actual_start_at"]),
                            actual_finish_at=str(r["actual_finish_at"]),
                            actual_qty=float(r["completed_qty"]),
                            scrap_qty=0.0,
                            changeover_minutes=float(r["changeover_minutes"]),
                            downtime_minutes=0.0,
                            queue_wait_minutes=float(r["queue_wait_minutes"]),
                            delay_reason_code=str(r["delay_reason_code"]),
                        )
                        for r in wo_feedback_df.to_dict("records")
                    ]
                )
            if not capacity_feedback_df.empty:
                session.add_all(
                    [
                        ShopfloorCapacityFeedbackRow(
                            run_id=run_id,
                            factory_id=str(r["factory_id"]),
                            period_id=str(r["period_id"]),
                            line_or_family_id=str(r["line_or_family_id"]),
                            nominal_cap_hours=float(r["nominal_cap_hours"]),
                            changeover_loss_hours=float(r["changeover_loss_hours"]),
                            downtime_loss_hours=float(r["downtime_loss_hours"]),
                            effective_cap_ratio=float(r["effective_cap_ratio"]),
                        )
                        for r in capacity_feedback_df.to_dict("records")
                    ]
                )

            session.commit()
    finally:
        engine.dispose()
    return run_id


def save_des_run_to_db(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    des_result: DesExperimentResult,
    backend: str = "DES_NATIVE",
) -> str:
    """将自主表驱动 DES 实验结果、置信带、KPI 与订单追溯写入规范工程库。"""
    rid = des_result.run_id
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            for tbl in (InterplantDcFlowRow, OrderTraceRow):
                session.execute(delete(tbl).where(tbl.run_id == rid))  # type: ignore[attr-defined]

            existing = session.get(SimulationRunRow, rid)
            if existing is not None:
                session.delete(existing)
                session.flush()

            caps = [
                "pnl",
                "service_level",
                "inventory",
                "lead_time",
                "fulfillment",
                "shipments",
                "orders",
                "bullwhip",
                "shopfloor_lines",
                "shopfloor_changeovers",
                "carbon",
                "trace_attribution",
            ]
            if des_result.events_triggered_count > 0:
                caps.append("events_recovery")

            audit_dict = {
                "passed": des_result.conservation_audit.passed,
                "max_abs_error": des_result.conservation_audit.max_abs_error,
                "min_on_hand": des_result.conservation_audit.min_on_hand,
                "checked_pairs": des_result.conservation_audit.checked_pairs,
                "violations": des_result.conservation_audit.violations,
            }

            summary_payload = {
                "run_id": rid,
                "scenario_id": scenario_id,
                "scope": "coupled",
                "native_currency": "CNY",
                "pnl": des_result.pnl,
                "total_cost": des_result.total_cost,
                "pnl_balanced": des_result.pnl_balanced,
                "production_orders_total": des_result.production_orders_total,
                "production_orders_completed": des_result.production_orders_completed,
                "production_orders_pending": des_result.production_orders_pending,
                "total_produced_qty": des_result.total_produced_qty,
                "total_processing_hours": des_result.total_processing_hours,
                "backlog_orders_count": des_result.backlog_orders_count,
                "max_backlog_hours": des_result.max_backlog_hours,
                "changeover_total_hours": des_result.changeover_total_hours,
                "changeover_total_cost": des_result.changeover_total_cost,
                "line_stats": des_result.line_stats,
                "changeover_matrix_stats": des_result.changeover_matrix_stats,
                "service_level_summary": des_result.service_level_summary,
                "inventory_summary": des_result.inventory_summary,
                "safety_stock_summary": des_result.safety_stock_summary,
                "lead_time_summary": des_result.lead_time_summary,
                "fulfillment_summary": des_result.fulfillment_summary,
                "shipments_summary": des_result.shipments_summary,
                "orders_summary": des_result.orders_summary,
                "bullwhip_summary": des_result.bullwhip_summary,
                "events_triggered_count": des_result.events_triggered_count,
                "recovery_summary": des_result.recovery_summary,
                "co2_total": des_result.co2_total,
                "replication_bands": des_result.replication_bands,
                "des_config": des_result.config.model_dump(),
                "conservation_audit": audit_dict,
                "carrying_cost_summary": des_result.carrying_cost_summary,
                "policy_summary": des_result.policy_summary,
                "elapsed_seconds": des_result.elapsed_seconds,
                "orders_per_second": des_result.orders_per_second,
                "capabilities": sorted(caps),
                "parsed_files": [f"DES_NATIVE({des_result.n_replications} reps)"],
            }

            session.add(
                SimulationRunRow(
                    run_id=rid,
                    project_id=project_id,
                    scenario_id=scenario_id,
                    backend=backend,
                    seed=int(des_result.config.base_seed),
                    iter_no=des_result.n_replications,
                    status="COMPLETED" if des_result.conservation_audit.passed else "CONSERVATION_FAILED",
                    converged=bool(des_result.conservation_audit.passed),
                    source_dir="",
                    summary_json=json.dumps(summary_payload, ensure_ascii=False),
                )
            )

            # 运行快照（P3.2 Slice C3-2）：记录本次运行当时生效的库存策略解析结果
            if des_result.policy_snapshot is not None:
                snap = session.scalar(
                    select(RunPolicySnapshotRow).where(RunPolicySnapshotRow.run_id == rid)
                )
                snap_payload = json.dumps(
                    des_result.policy_snapshot, ensure_ascii=False, default=str
                )
                snap_versions = json.dumps(
                    des_result.policy_snapshot.get("template_versions", {}) or {},
                    ensure_ascii=False,
                    default=str,
                )
                if snap is None:
                    session.add(
                        RunPolicySnapshotRow(
                            run_id=rid,
                            project_id=project_id,
                            scenario_id=scenario_id,
                            snapshot_json=snap_payload,
                            template_versions_json=snap_versions,
                        )
                    )
                else:
                    snap.project_id = project_id
                    snap.scenario_id = scenario_id
                    snap.snapshot_json = snap_payload
                    snap.template_versions_json = snap_versions

            kpi_rows: list[RunKpiRow] = [
                RunKpiRow(run_id=rid, metric_group="pnl", metric_key=k, metric_value=float(v), unit="CNY")
                for k, v in des_result.pnl.items()
            ]
            kpi_rows.extend(
                [
                    RunKpiRow(run_id=rid, metric_group="summary", metric_key="total_cost", metric_value=float(des_result.total_cost), unit="CNY"),
                    RunKpiRow(run_id=rid, metric_group="summary", metric_key="otif", metric_value=float(des_result.service_level_summary["orders_end_mean"]), unit="ratio"),
                    RunKpiRow(run_id=rid, metric_group="summary", metric_key="available_inventory_mean", metric_value=float(des_result.inventory_summary["mean"]), unit="pcs"),
                    RunKpiRow(run_id=rid, metric_group="summary", metric_key="co2_total", metric_value=float(des_result.co2_total), unit="kg"),
                ]
            )
            session.add_all(kpi_rows)

            if des_result.daily_timeseries:
                session.add_all(
                    [
                        RunTimeseriesRow(
                            run_id=rid,
                            metric_name=str(pt["metric_name"]),
                            object_id=str(pt["object_id"]),
                            day_no=float(pt["day_no"]),
                            value=float(pt["value"]),
                        )
                        for pt in des_result.daily_timeseries
                    ]
                )

            if des_result.representative_flows:
                session.add_all(
                    [
                        InterplantDcFlowRow(
                            run_id=rid,
                            flow_id=str(fl["flow_id"]),
                            trace_id=str(fl["trace_id"]),
                            origin_site_id=str(fl["origin_site_id"]),
                            dest_site_id=str(fl["dest_site_id"]),
                            sku_id=str(fl["sku_id"]),
                            ship_qty=float(fl["ship_qty"]),
                            dispatch_at=str(fl["dispatch_at"]),
                            arrival_at=str(fl["arrival_at"]),
                            transport_mode=str(fl["transport_mode"]),
                            vehicle_type=str(fl["vehicle_type"]),
                            load_factor=float(fl["load_factor"]),
                            stockout_flag=bool(fl["stockout_flag"]),
                            freight_cost_cny=float(fl["freight_cost_cny"]),
                        )
                        for fl in des_result.representative_flows
                    ]
                )

            if des_result.representative_traces:
                session.add_all(
                    [
                        OrderTraceRow(
                            run_id=rid,
                            trace_id=str(tr["trace_id"]),
                            customer_id=str(tr["customer_id"]),
                            sku_id=str(tr["sku_id"]),
                            order_qty=float(tr["order_qty"]),
                            order_created_at=str(tr["order_created_at"]),
                            customer_due_at=str(tr["customer_due_at"]),
                            assigned_dc_id=str(tr["assigned_dc_id"]),
                            assigned_factory_id=str(tr["assigned_factory_id"]),
                            linked_wo_id=str(tr["linked_wo_id"]),
                            linked_flow_id=str(tr["linked_flow_id"]),
                            linked_route_id=str(tr["linked_route_id"]),
                            delivered_at=tr["delivered_at"],
                            on_time_flag=bool(tr["on_time_flag"]),
                            root_cause_tag=str(tr["root_cause_tag"]),
                        )
                        for tr in des_result.representative_traces
                    ]
                )

            session.commit()
    finally:
        engine.dispose()
    return rid


def save_governance_review_to_db(
    db_url_or_path: str | Path,
    packet: dict[str, Any],
) -> str:
    """持久化分权治理审查完整报告包。"""
    review_id = str(packet["review_id"])
    gate = packet.get("gate_summary") or {}
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            existing = session.get(GovernanceReviewRow, review_id)
            payload_str = json.dumps(packet, ensure_ascii=False, default=str)
            if existing is not None:
                existing.gate_status = str(gate.get("gate_status", "CLEAR"))
                existing.mandatory_challenges_count = int(gate.get("mandatory_count", 0))
                existing.packet_json = payload_str
            else:
                session.add(
                    GovernanceReviewRow(
                        review_id=review_id,
                        project_id=str(packet["project_id"]),
                        scenario_id=str(packet["scenario_id"]),
                        run_id=str(packet["run_id"]),
                        benchmark_run_id=packet.get("benchmark_run_id"),
                        gate_status=str(gate.get("gate_status", "CLEAR")),
                        mandatory_challenges_count=int(gate.get("mandatory_count", 0)),
                        packet_json=payload_str,
                    )
                )
            session.commit()
    finally:
        engine.dispose()
    return review_id


def list_governance_reviews_from_db(
    db_url_or_path: str | Path,
    project_id: str | None = None,
    run_id: str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """按工程或运行批次查询历史治理审查摘要列表。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            stmt = select(GovernanceReviewRow).order_by(GovernanceReviewRow.created_at.desc())
            if project_id:
                stmt = stmt.where(GovernanceReviewRow.project_id == project_id)
            if run_id:
                stmt = stmt.where(GovernanceReviewRow.run_id == run_id)
            rows = session.scalars(stmt.limit(max(1, int(limit)))).all()
            out: list[dict[str, Any]] = []
            for r in rows:
                pkt = json.loads(r.packet_json or "{}")
                gate = pkt.get("gate_summary") or {}
                out.append(
                    {
                        "review_id": r.review_id,
                        "project_id": r.project_id,
                        "scenario_id": r.scenario_id,
                        "run_id": r.run_id,
                        "benchmark_run_id": r.benchmark_run_id,
                        "gate_status": r.gate_status,
                        "gate_label": gate.get("gate_label", r.gate_status),
                        "mandatory_challenges_count": r.mandatory_challenges_count,
                        "anomaly_count": len(pkt.get("anomalies", [])),
                        "signoffs_count": len(pkt.get("signoffs", [])),
                        "created_at": r.created_at.isoformat() if r.created_at else None,
                    }
                )
            return out
    finally:
        engine.dispose()


def get_governance_review_from_db(
    db_url_or_path: str | Path,
    review_id: str,
) -> dict[str, Any]:
    """读取单次治理审查完整报告及已签署的责任放行记录。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.get(GovernanceReviewRow, review_id)
            if row is None:
                raise KeyError(f"治理审查记录不存在: {review_id}")
            pkt = json.loads(row.packet_json or "{}")
            signoffs = session.scalars(
                select(GovernanceSignOffRow)
                .where(GovernanceSignOffRow.review_id == review_id)
                .order_by(GovernanceSignOffRow.created_at.desc())
            ).all()
            pkt["signoffs"] = [
                {
                    "signoff_id": s.signoff_id,
                    "review_id": s.review_id,
                    "decision": s.decision,
                    "decider_name": s.decider_name,
                    "decider_role": s.decider_role,
                    "rationale": s.rationale,
                    "accepted_risk_statement": s.accepted_risk_statement,
                    "responses": json.loads(s.responses_json or "[]"),
                    "created_at": s.created_at.isoformat() if s.created_at else None,
                }
                for s in signoffs
            ]
            if isinstance(pkt.get("gate_summary"), dict):
                pkt["gate_summary"]["gate_status"] = row.gate_status
            return pkt
    finally:
        engine.dispose()


def save_governance_signoff_to_db(
    db_url_or_path: str | Path,
    review_id: str,
    signoff_record: dict[str, Any],
    new_gate_status: str,
    new_gate_label: str,
) -> dict[str, Any]:
    """写入人工质询回应与责任签批记录，并同步更新审查门控状态。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.get(GovernanceReviewRow, review_id)
            if row is None:
                raise KeyError(f"治理审查记录不存在: {review_id}")
            session.add(
                GovernanceSignOffRow(
                    signoff_id=str(signoff_record["signoff_id"]),
                    review_id=review_id,
                    decision=str(signoff_record["decision"]),
                    decider_name=str(signoff_record["decider_name"]),
                    decider_role=str(signoff_record["decider_role"]),
                    rationale=str(signoff_record.get("rationale", "")),
                    accepted_risk_statement=str(signoff_record.get("accepted_risk_statement", "")),
                    responses_json=json.dumps(
                        signoff_record.get("responses", []), ensure_ascii=False, default=str
                    ),
                )
            )
            pkt = json.loads(row.packet_json or "{}")
            gate = pkt.setdefault("gate_summary", {})
            gate["gate_status"] = new_gate_status
            gate["gate_label"] = new_gate_label
            gate["released_by"] = str(signoff_record["decider_name"])
            gate["released_at"] = str(signoff_record.get("created_at", ""))
            existing_signoffs = list(pkt.get("signoffs", []))
            existing_signoffs.insert(0, signoff_record)
            pkt["signoffs"] = existing_signoffs

            row.gate_status = new_gate_status
            row.packet_json = json.dumps(pkt, ensure_ascii=False, default=str)
            session.commit()
            return pkt
    finally:
        engine.dispose()


def delete_project_from_db(db_url_or_path: str | Path, project_id: str) -> dict[str, Any]:
    """从规范工程库彻底移出指定工程及其全部场景、运行、任务与治理记录（不删源文件）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            proj = session.get(ProjectRow, project_id)
            if proj is None:
                raise KeyError(f"规范工程库中未找到工程: {project_id}")

            scen_pks = list(
                session.scalars(select(ScenarioRow.id).where(ScenarioRow.project_id == project_id)).all()
            )
            run_ids = list(
                session.scalars(select(SimulationRunRow.run_id).where(SimulationRunRow.project_id == project_id)).all()
            )
            review_ids = list(
                session.scalars(
                    select(GovernanceReviewRow.review_id).where(GovernanceReviewRow.project_id == project_id)
                ).all()
            )

            if review_ids:
                session.execute(delete(GovernanceSignOffRow).where(GovernanceSignOffRow.review_id.in_(review_ids)))
            session.execute(delete(GovernanceReviewRow).where(GovernanceReviewRow.project_id == project_id))
            session.execute(delete(AsyncJobRow).where(AsyncJobRow.project_id == project_id))

            if run_ids:
                for run_child_cls in (
                    RunKpiRow,
                    RunTimeseriesRow,
                    PlantProductionOrderRow,
                    ShopfloorWoFeedbackRow,
                    ShopfloorCapacityFeedbackRow,
                    InterplantDcFlowRow,
                    LastmileScheduleRow,
                    OrderTraceRow,
                ):
                    session.execute(delete(run_child_cls).where(run_child_cls.run_id.in_(run_ids)))
                session.execute(delete(SimulationRunRow).where(SimulationRunRow.run_id.in_(run_ids)))

            if scen_pks:
                for _, row_cls, _ in _SCENARIO_TABLE_BINDINGS:
                    session.execute(delete(row_cls).where(row_cls.scenario_pk.in_(scen_pks)))  # type: ignore[attr-defined]
                for row_cls in NO_SCENARIO_TABLES.values():
                    session.execute(delete(row_cls).where(row_cls.scenario_pk.in_(scen_pks)))  # type: ignore[attr-defined]
                session.execute(delete(ScenarioTableEditRow).where(ScenarioTableEditRow.scenario_pk.in_(scen_pks)))
                session.execute(
                    delete(ScenarioConfirmationRow).where(ScenarioConfirmationRow.scenario_pk.in_(scen_pks))
                )
                session.execute(delete(ScenarioRow).where(ScenarioRow.id.in_(scen_pks)))

            session.delete(proj)
            session.commit()
            return {
                "project_id": project_id,
                "deleted_scenarios": len(scen_pks),
                "deleted_runs": len(run_ids),
                "deleted_reviews": len(review_ids),
            }
    finally:
        engine.dispose()


# ---------------------------------------------------------------- Headless 任务状态机（Phase 3 / 3.1）
#
# Q8-A：只增新表（``headless_jobs`` / ``headless_batches`` / ``headless_batch_items``），
# 不改任何既有表列；本节函数**只由父进程协调器调用**（子进程不写 SQLite）。

#: ``headless_jobs.job_type`` 取值
HEADLESS_JOB_TYPES: tuple[str, ...] = ("NO_SOLVE", "NO_VALIDATE", "DES_STRESS", "BATCH_SWEEP")

#: ``headless_jobs.status`` 取值
HEADLESS_JOB_STATUSES: tuple[str, ...] = (
    "QUEUED",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "CANCELLED",
    "TIMED_OUT",
)

#: 终态（不再派发、不再改写）
HEADLESS_TERMINAL_STATUSES: tuple[str, ...] = ("SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT")

_HEADLESS_JOB_UPDATABLE: tuple[str, ...] = (
    "status",
    "pid",
    "timeout_seconds",
    "max_threads",
    "artifact_dir",
    "manifest_path",
    "error_code",
    "error_message",
    "started_at",
    "finished_at",
)

_HEADLESS_BATCH_UPDATABLE: tuple[str, ...] = ("status", "total_items", "started_at", "finished_at")


def _headless_row_dict(row: Any) -> dict[str, Any]:
    """把 ORM 行转成普通字典（列名稳定，便于协调器与 3.2 路由直接使用）。"""
    return {name: getattr(row, name) for name in row.__table__.columns.keys()}


def create_headless_job(
    db_url_or_path: str | Path,
    *,
    job_id: str,
    job_type: str,
    batch_id: str | None = None,
    idempotency_key: str | None = None,
    timeout_seconds: float | None = None,
    max_threads: int | None = None,
    artifact_dir: str = "",
    manifest_path: str = "",
) -> dict[str, Any]:
    """登记一个 ``QUEUED`` 任务；``idempotency_key`` 已存在时返回既有任务（幂等，不重复登记）。

    返回值附加 ``created`` 键：``True`` = 本次新建；``False`` = 命中幂等键。
    """
    if job_type not in HEADLESS_JOB_TYPES:
        raise ValueError(f"不支持的 headless 任务类型：{job_type}")
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            if idempotency_key:
                existing = session.scalars(
                    select(HeadlessJobRow).where(HeadlessJobRow.idempotency_key == idempotency_key)
                ).first()
                if existing is not None:
                    return {**_headless_row_dict(existing), "created": False}
            row = HeadlessJobRow(
                job_id=job_id,
                batch_id=batch_id,
                job_type=job_type,
                status="QUEUED",
                idempotency_key=idempotency_key,
                timeout_seconds=timeout_seconds,
                max_threads=max_threads,
                artifact_dir=artifact_dir,
                manifest_path=manifest_path,
            )
            try:
                session.add(row)
                session.commit()
            except IntegrityError:
                # 并发提交同一幂等键：回滚后返回既有任务（不重复求解）
                session.rollback()
                if not idempotency_key:
                    raise
                existing = session.scalars(
                    select(HeadlessJobRow).where(HeadlessJobRow.idempotency_key == idempotency_key)
                ).first()
                if existing is None:
                    raise
                return {**_headless_row_dict(existing), "created": False}
            return {**_headless_row_dict(row), "created": True}
    finally:
        engine.dispose()


def get_headless_job(db_url_or_path: str | Path, job_id: str) -> dict[str, Any] | None:
    """按 ``job_id`` 读取任务；不存在返回 ``None``。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.get(HeadlessJobRow, job_id)
            return _headless_row_dict(row) if row is not None else None
    finally:
        engine.dispose()


def find_headless_job_by_idempotency_key(
    db_url_or_path: str | Path, idempotency_key: str
) -> dict[str, Any] | None:
    """按幂等键查询任务；不存在返回 ``None``。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.scalars(
                select(HeadlessJobRow).where(HeadlessJobRow.idempotency_key == idempotency_key)
            ).first()
            return _headless_row_dict(row) if row is not None else None
    finally:
        engine.dispose()


def update_headless_job(
    db_url_or_path: str | Path, job_id: str, **fields: Any
) -> dict[str, Any] | None:
    """改写任务字段（仅允许白名单列）；任务不存在返回 ``None``。"""
    unknown = sorted(set(fields) - set(_HEADLESS_JOB_UPDATABLE))
    if unknown:
        raise ValueError(f"不允许改写的 headless 任务列：{unknown}")
    if "status" in fields and fields["status"] not in HEADLESS_JOB_STATUSES:
        raise ValueError(f"不支持的 headless 任务状态：{fields['status']}")
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.get(HeadlessJobRow, job_id)
            if row is None:
                return None
            for name, value in fields.items():
                setattr(row, name, value)
            session.commit()
            return _headless_row_dict(row)
    finally:
        engine.dispose()


def list_headless_jobs(
    db_url_or_path: str | Path,
    *,
    status: str | None = None,
    batch_id: str | None = None,
) -> list[dict[str, Any]]:
    """按创建顺序列出任务（可按状态 / 批次过滤）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            stmt = select(HeadlessJobRow)
            if status is not None:
                stmt = stmt.where(HeadlessJobRow.status == status)
            if batch_id is not None:
                stmt = stmt.where(HeadlessJobRow.batch_id == batch_id)
            stmt = stmt.order_by(HeadlessJobRow.created_at, HeadlessJobRow.job_id)
            return [_headless_row_dict(row) for row in session.scalars(stmt).all()]
    finally:
        engine.dispose()


def fail_stale_headless_jobs(
    db_url_or_path: str | Path,
    *,
    error_code: str = "PROCESS_INTERRUPTED",
    error_message: str = "服务重启：残留的 QUEUED / RUNNING 任务标记为失败（进程意外中断）",
) -> int:
    """把残留的 ``QUEUED`` / ``RUNNING`` 脏任务显式标为 ``FAILED``，返回受影响行数。

    服务重启后调用：不静默悬挂、不重放未确认的输入。
    """
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            rows = session.scalars(
                select(HeadlessJobRow).where(HeadlessJobRow.status.in_(("QUEUED", "RUNNING")))
            ).all()
            now = datetime.now(timezone.utc)
            for row in rows:
                row.status = "FAILED"
                row.error_code = error_code
                row.error_message = error_message
                row.pid = None
                row.finished_at = now
            session.commit()
            return len(rows)
    finally:
        engine.dispose()


def create_headless_batch(
    db_url_or_path: str | Path,
    *,
    batch_id: str,
    batch_type: str = "BATCH_SWEEP",
    total_items: int = 0,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """登记一个批次；``idempotency_key`` 已存在时返回既有批次（附加 ``created`` 键）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            if idempotency_key:
                existing = session.scalars(
                    select(HeadlessBatchRow).where(
                        HeadlessBatchRow.idempotency_key == idempotency_key
                    )
                ).first()
                if existing is not None:
                    return {**_headless_row_dict(existing), "created": False}
            row = HeadlessBatchRow(
                batch_id=batch_id,
                batch_type=batch_type,
                status="QUEUED",
                total_items=total_items,
                idempotency_key=idempotency_key,
            )
            session.add(row)
            session.commit()
            return {**_headless_row_dict(row), "created": True}
    finally:
        engine.dispose()


def update_headless_batch(
    db_url_or_path: str | Path, batch_id: str, **fields: Any
) -> dict[str, Any] | None:
    """改写批次字段（仅允许白名单列）；批次不存在返回 ``None``。"""
    unknown = sorted(set(fields) - set(_HEADLESS_BATCH_UPDATABLE))
    if unknown:
        raise ValueError(f"不允许改写的 headless 批次列：{unknown}")
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.get(HeadlessBatchRow, batch_id)
            if row is None:
                return None
            for name, value in fields.items():
                setattr(row, name, value)
            session.commit()
            return _headless_row_dict(row)
    finally:
        engine.dispose()


def get_headless_batch(db_url_or_path: str | Path, batch_id: str) -> dict[str, Any] | None:
    """按 ``batch_id`` 读取批次；不存在返回 ``None``。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.get(HeadlessBatchRow, batch_id)
            return _headless_row_dict(row) if row is not None else None
    finally:
        engine.dispose()


def add_headless_batch_item(
    db_url_or_path: str | Path, *, batch_id: str, job_id: str, sequence: int = 0
) -> None:
    """登记批次子任务关联（同一 ``(batch_id, job_id)`` 重复登记时忽略）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            existing = session.scalars(
                select(HeadlessBatchItemRow).where(
                    HeadlessBatchItemRow.batch_id == batch_id,
                    HeadlessBatchItemRow.job_id == job_id,
                )
            ).first()
            if existing is not None:
                return
            session.add(
                HeadlessBatchItemRow(batch_id=batch_id, job_id=job_id, sequence=sequence)
            )
            session.commit()
    finally:
        engine.dispose()


def list_headless_batch_items(db_url_or_path: str | Path, batch_id: str) -> list[dict[str, Any]]:
    """按 ``sequence`` 顺序列出批次子任务关联。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            rows = session.scalars(
                select(HeadlessBatchItemRow)
                .where(HeadlessBatchItemRow.batch_id == batch_id)
                .order_by(HeadlessBatchItemRow.sequence, HeadlessBatchItemRow.id)
            ).all()
            return [_headless_row_dict(row) for row in rows]
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# Phase 4 / 4.1-2：商业假设台账与 AOP 目标（Q8-A 新增独立表；不改任何既有表列）
# 字段规则唯一来源为 engine/schema_registry.py；本节只做持久化映射。
# ---------------------------------------------------------------------------

#: 假设集规范表名（与 registry.BUSINESS_ASSUMPTION_TABLE_NAMES 一致；4.2-3 扩到五张）
ASSUMPTION_SET_TABLE = "business_assumption_sets"
ASSUMPTION_DETAIL_TABLE = "business_assumptions"
AOP_TARGET_TABLE = "aop_targets"
ASSUMPTION_SITE_STATE_TABLE = "business_assumption_site_states"
ASSUMPTION_RUN_PARAM_TABLE = "business_assumption_run_params"

_ASSUMPTION_SET_COLUMNS: tuple[str, ...] = (
    "project_id",
    "scenario_id",
    "assumption_set_id",
    "name",
    "description",
    "version",
    "status",
)
_ASSUMPTION_DETAIL_COLUMNS: tuple[str, ...] = (
    "assumption_set_id",
    "assumption_type",
    "scope",
    "target_id",
    "multiplier",
    "note",
    "source",
)
_AOP_TARGET_COLUMNS: tuple[str, ...] = (
    "assumption_set_id",
    "metric",
    "target_value",
    "period",
    "note",
)
_ASSUMPTION_SITE_STATE_COLUMNS: tuple[str, ...] = (
    "assumption_set_id",
    "site_id",
    "inclusion_type",
    "initially_open",
    "note",
    "source",
)
_ASSUMPTION_RUN_PARAM_COLUMNS: tuple[str, ...] = (
    "assumption_set_id",
    "wacc_annual_rate",
    "objective_mode",
    "note",
    "source",
)


def _assumption_set_row_dict(row: BusinessAssumptionSetRow) -> dict[str, Any]:
    return {
        "project_id": row.project_id,
        "scenario_id": row.scenario_id,
        "assumption_set_id": row.assumption_set_id,
        "name": row.name,
        "description": row.description,
        "version": int(row.version),
        "status": row.status,
    }


def _assumption_detail_row_dict(row: BusinessAssumptionRow) -> dict[str, Any]:
    return {
        "assumption_set_id": row.assumption_set_id,
        "assumption_type": row.assumption_type,
        "scope": row.scope,
        "target_id": row.target_id,
        "multiplier": float(row.multiplier),
        "note": row.note,
        "source": row.source,
    }


def _aop_target_row_dict(row: AopTargetRow) -> dict[str, Any]:
    return {
        "assumption_set_id": row.assumption_set_id,
        "metric": row.metric,
        "target_value": float(row.target_value),
        "period": row.period,
        "note": row.note,
    }


def _assumption_site_state_row_dict(row: BusinessAssumptionSiteStateRow) -> dict[str, Any]:
    return {
        "assumption_set_id": row.assumption_set_id,
        "site_id": row.site_id,
        "inclusion_type": row.inclusion_type,
        "initially_open": None if row.initially_open is None else bool(row.initially_open),
        "note": row.note,
        "source": row.source,
    }


def _assumption_run_param_row_dict(row: BusinessAssumptionRunParamRow) -> dict[str, Any]:
    return {
        "assumption_set_id": row.assumption_set_id,
        "wacc_annual_rate": None if row.wacc_annual_rate is None else float(row.wacc_annual_rate),
        "objective_mode": row.objective_mode,
        "note": row.note,
        "source": row.source,
    }


def load_business_assumption_set(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
) -> dict[str, pd.DataFrame] | None:
    """读取假设集五张表（头 / 明细 / AOP 目标 / 站点取舍 / 运行口径参数）；不存在返回 ``None``。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            headers = session.scalars(
                select(BusinessAssumptionSetRow).where(
                    BusinessAssumptionSetRow.project_id == project_id,
                    BusinessAssumptionSetRow.scenario_id == scenario_id,
                    BusinessAssumptionSetRow.assumption_set_id == assumption_set_id,
                )
            ).all()
            if not headers:
                return None
            details = session.scalars(
                select(BusinessAssumptionRow)
                .where(
                    BusinessAssumptionRow.project_id == project_id,
                    BusinessAssumptionRow.scenario_id == scenario_id,
                    BusinessAssumptionRow.assumption_set_id == assumption_set_id,
                )
                .order_by(BusinessAssumptionRow.id)
            ).all()
            targets = session.scalars(
                select(AopTargetRow)
                .where(
                    AopTargetRow.project_id == project_id,
                    AopTargetRow.scenario_id == scenario_id,
                    AopTargetRow.assumption_set_id == assumption_set_id,
                )
                .order_by(AopTargetRow.id)
            ).all()
            site_states = session.scalars(
                select(BusinessAssumptionSiteStateRow)
                .where(
                    BusinessAssumptionSiteStateRow.project_id == project_id,
                    BusinessAssumptionSiteStateRow.scenario_id == scenario_id,
                    BusinessAssumptionSiteStateRow.assumption_set_id == assumption_set_id,
                )
                .order_by(BusinessAssumptionSiteStateRow.id)
            ).all()
            run_params = session.scalars(
                select(BusinessAssumptionRunParamRow)
                .where(
                    BusinessAssumptionRunParamRow.project_id == project_id,
                    BusinessAssumptionRunParamRow.scenario_id == scenario_id,
                    BusinessAssumptionRunParamRow.assumption_set_id == assumption_set_id,
                )
                .order_by(BusinessAssumptionRunParamRow.id)
            ).all()
            return {
                ASSUMPTION_SET_TABLE: pd.DataFrame(
                    [_assumption_set_row_dict(row) for row in headers],
                    columns=list(_ASSUMPTION_SET_COLUMNS),
                ),
                ASSUMPTION_DETAIL_TABLE: pd.DataFrame(
                    [_assumption_detail_row_dict(row) for row in details],
                    columns=list(_ASSUMPTION_DETAIL_COLUMNS),
                ),
                AOP_TARGET_TABLE: pd.DataFrame(
                    [_aop_target_row_dict(row) for row in targets],
                    columns=list(_AOP_TARGET_COLUMNS),
                ),
                ASSUMPTION_SITE_STATE_TABLE: pd.DataFrame(
                    [_assumption_site_state_row_dict(row) for row in site_states],
                    columns=list(_ASSUMPTION_SITE_STATE_COLUMNS),
                ),
                ASSUMPTION_RUN_PARAM_TABLE: pd.DataFrame(
                    [_assumption_run_param_row_dict(row) for row in run_params],
                    columns=list(_ASSUMPTION_RUN_PARAM_COLUMNS),
                ),
            }
    finally:
        engine.dispose()


def save_business_assumption_set(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
    *,
    frames: Mapping[str, pd.DataFrame],
) -> dict[str, Any]:
    """整集覆盖写入假设集（头一行 + 明细 + AOP 目标 + 站点取舍 + 运行口径参数）。

    只写本切片新增的独立表；作用域字段与请求不一致时 **fail-closed**（抛 ``ValueError``），
    不做静默改写。
    """
    header_df = frames.get(ASSUMPTION_SET_TABLE)
    if header_df is None or len(header_df) != 1:
        raise ValueError("假设集头必须恰好一行")
    header = header_df.iloc[0].to_dict()
    for field, expected in (
        ("project_id", project_id),
        ("scenario_id", scenario_id),
        ("assumption_set_id", assumption_set_id),
    ):
        actual = str(header.get(field) or "").strip()
        if actual and actual != expected:
            raise ValueError(f"假设集头 {field}={actual!r} 与请求作用域 {expected!r} 不一致")

    detail_df = frames.get(ASSUMPTION_DETAIL_TABLE)
    target_df = frames.get(AOP_TARGET_TABLE)
    site_state_df = frames.get(ASSUMPTION_SITE_STATE_TABLE)
    run_param_df = frames.get(ASSUMPTION_RUN_PARAM_TABLE)
    for name, frame in (
        (ASSUMPTION_DETAIL_TABLE, detail_df),
        (AOP_TARGET_TABLE, target_df),
        (ASSUMPTION_SITE_STATE_TABLE, site_state_df),
        (ASSUMPTION_RUN_PARAM_TABLE, run_param_df),
    ):
        if frame is None or frame.empty or "assumption_set_id" not in frame.columns:
            continue
        mismatched = {str(value) for value in frame["assumption_set_id"].tolist()} - {
            assumption_set_id
        }
        if mismatched:
            raise ValueError(f"{name} 含不属于本假设集的 assumption_set_id：{sorted(mismatched)}")

    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            scope = (
                BusinessAssumptionRow.project_id == project_id,
                BusinessAssumptionRow.scenario_id == scenario_id,
                BusinessAssumptionRow.assumption_set_id == assumption_set_id,
            )
            session.execute(delete(BusinessAssumptionRow).where(*scope))
            session.execute(
                delete(AopTargetRow).where(
                    AopTargetRow.project_id == project_id,
                    AopTargetRow.scenario_id == scenario_id,
                    AopTargetRow.assumption_set_id == assumption_set_id,
                )
            )
            session.execute(
                delete(BusinessAssumptionSiteStateRow).where(
                    BusinessAssumptionSiteStateRow.project_id == project_id,
                    BusinessAssumptionSiteStateRow.scenario_id == scenario_id,
                    BusinessAssumptionSiteStateRow.assumption_set_id == assumption_set_id,
                )
            )
            session.execute(
                delete(BusinessAssumptionRunParamRow).where(
                    BusinessAssumptionRunParamRow.project_id == project_id,
                    BusinessAssumptionRunParamRow.scenario_id == scenario_id,
                    BusinessAssumptionRunParamRow.assumption_set_id == assumption_set_id,
                )
            )
            session.execute(
                delete(BusinessAssumptionSetRow).where(
                    BusinessAssumptionSetRow.project_id == project_id,
                    BusinessAssumptionSetRow.scenario_id == scenario_id,
                    BusinessAssumptionSetRow.assumption_set_id == assumption_set_id,
                )
            )
            session.add(
                BusinessAssumptionSetRow(
                    project_id=project_id,
                    scenario_id=scenario_id,
                    assumption_set_id=assumption_set_id,
                    name=str(header.get("name")),
                    description=_sanitize_scalar(header.get("description")),
                    version=int(header.get("version") or 1),
                    status=str(header.get("status") or "DRAFT"),
                )
            )
            detail_count = 0
            if detail_df is not None and not detail_df.empty:
                for record in detail_df.to_dict("records"):
                    session.add(
                        BusinessAssumptionRow(
                            project_id=project_id,
                            scenario_id=scenario_id,
                            **{
                                column: _sanitize_scalar(record.get(column))
                                for column in _ASSUMPTION_DETAIL_COLUMNS
                            },
                        )
                    )
                    detail_count += 1
            target_count = 0
            if target_df is not None and not target_df.empty:
                for record in target_df.to_dict("records"):
                    session.add(
                        AopTargetRow(
                            project_id=project_id,
                            scenario_id=scenario_id,
                            **{
                                column: _sanitize_scalar(record.get(column))
                                for column in _AOP_TARGET_COLUMNS
                            },
                        )
                    )
                    target_count += 1
            site_state_count = 0
            if site_state_df is not None and not site_state_df.empty:
                for record in site_state_df.to_dict("records"):
                    session.add(
                        BusinessAssumptionSiteStateRow(
                            project_id=project_id,
                            scenario_id=scenario_id,
                            **{
                                column: _sanitize_scalar(record.get(column))
                                for column in _ASSUMPTION_SITE_STATE_COLUMNS
                            },
                        )
                    )
                    site_state_count += 1
            run_param_count = 0
            if run_param_df is not None and not run_param_df.empty:
                for record in run_param_df.to_dict("records"):
                    session.add(
                        BusinessAssumptionRunParamRow(
                            project_id=project_id,
                            scenario_id=scenario_id,
                            **{
                                column: _sanitize_scalar(record.get(column))
                                for column in _ASSUMPTION_RUN_PARAM_COLUMNS
                            },
                        )
                    )
                    run_param_count += 1
            session.commit()
            return {
                "project_id": project_id,
                "scenario_id": scenario_id,
                "assumption_set_id": assumption_set_id,
                "assumptions": detail_count,
                "aop_targets": target_count,
                "site_states": site_state_count,
                "run_params": run_param_count,
            }
    finally:
        engine.dispose()


def get_assumption_set_confirmation(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
) -> dict[str, Any] | None:
    """读取假设集版本确认记录；未确认返回 ``None``。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.scalar(
                select(AssumptionSetConfirmationRow).where(
                    AssumptionSetConfirmationRow.project_id == project_id,
                    AssumptionSetConfirmationRow.scenario_id == scenario_id,
                    AssumptionSetConfirmationRow.assumption_set_id == assumption_set_id,
                )
            )
            if row is None:
                return None
            return {
                "project_id": row.project_id,
                "scenario_id": row.scenario_id,
                "assumption_set_id": row.assumption_set_id,
                "version_hash": row.version_hash,
                "validation_summary": json.loads(row.validation_summary_json or "{}"),
                "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
            }
    finally:
        engine.dispose()


def save_assumption_set_confirmation(
    db_url_or_path: str | Path,
    project_id: str,
    scenario_id: str,
    assumption_set_id: str,
    *,
    version_hash: str,
    validation_summary: dict[str, Any],
) -> dict[str, Any]:
    """写入或覆盖假设集版本确认记录（每个假设集至多一行；只写本表）。"""
    engine = init_project_db(db_url_or_path)
    try:
        with Session(engine) as session:
            row = session.scalar(
                select(AssumptionSetConfirmationRow).where(
                    AssumptionSetConfirmationRow.project_id == project_id,
                    AssumptionSetConfirmationRow.scenario_id == scenario_id,
                    AssumptionSetConfirmationRow.assumption_set_id == assumption_set_id,
                )
            )
            now = datetime.now()
            payload = json.dumps(validation_summary or {}, ensure_ascii=False, default=str)
            if row is None:
                row = AssumptionSetConfirmationRow(
                    project_id=project_id,
                    scenario_id=scenario_id,
                    assumption_set_id=assumption_set_id,
                    version_hash=version_hash,
                    validation_summary_json=payload,
                    confirmed_at=now,
                )
                session.add(row)
            else:
                row.version_hash = version_hash
                row.validation_summary_json = payload
                row.confirmed_at = now
            session.commit()
            return {
                "project_id": row.project_id,
                "scenario_id": row.scenario_id,
                "assumption_set_id": row.assumption_set_id,
                "version_hash": row.version_hash,
                "validation_summary": json.loads(row.validation_summary_json or "{}"),
                "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
            }
    finally:
        engine.dispose()
