"""Anylo 规范工程库仓储层（``cases/`` 双向同步 + ``CaseBundle`` 加载 + 仿真运行结果入库）。"""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
from sqlalchemy import Engine, create_engine, delete, select
from sqlalchemy.orm import Session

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
    Base,
    BomRow,
    ChangeoverRow,
    DemandOrderRow,
    DistributionEdgeRow,
    EventRow,
    FacilityExpenseRow,
    FleetRow,
    InterplantDcFlowRow,
    InventoryPolicyRow,
    LastmileScheduleRow,
    ManufacturingEdgeRow,
    OrderTraceRow,
    PlantProductionOrderRow,
    ProductionLineRow,
    ProductRow,
    ProjectRow,
    RunKpiRow,
    RunTimeseriesRow,
    ScenarioRow,
    ShopfloorCapacityFeedbackRow,
    ShopfloorWoFeedbackRow,
    SimulationRunRow,
    SiteRow,
    SourcingRuleRow,
    SupplierCatalogRow,
    SupplyEdgeRow,
    TransportLaneRow,
)

if TYPE_CHECKING:
    from engine.orchestrator import FastLoopResult
    from engine.parsers.alx_results import AlxScenarioMetrics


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


def _upsert_bundle_in_session(session: Session, bundle: CaseBundle, scenario_name: str) -> int:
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
    for attr_name, row_cls, cols in _SCENARIO_TABLE_BINDINGS:
        session.execute(delete(row_cls).where(row_cls.scenario_pk == spk))  # type: ignore[attr-defined]
        df: pd.DataFrame = getattr(bundle, attr_name)
        if df.empty:
            continue
        objs = []
        for rec in df.to_dict("records"):
            kwargs = {col: _sanitize_scalar(rec.get(col)) for col in cols}
            # 某些可选文本字段确保不为 None（例如 supported_families / time_period）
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
        session.add_all(objs)
    return spk


def sync_case_to_db(
    case_dir: Path,
    db_url_or_path: str | Path,
    scenario_names: list[str] | None = None,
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
                _upsert_bundle_in_session(session, bundle, name)
                synced.append(bundle.scenario_id)
            session.commit()
    finally:
        engine.dispose()

    return {"project_id": project_id, "scenarios": synced}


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
                ppo = ppo_by_trace[tid]
                wo = wo_by_trace[tid]
                fl = fl_by_trace[tid]
                lm = lm_by_trace[tid]
                on_time = float(lm["late_minutes"]) <= 0.0
                if not on_time:
                    if str(wo["delay_reason_code"]) != "NONE":
                        rc = f"SHOPFLOOR_{wo['delay_reason_code']}"
                    elif bool(fl["stockout_flag"]):
                        rc = "DC_STOCKOUT"
                    elif bool(lm["missed_cutoff_flag"]):
                        rc = "MISSED_CUTOFF"
                    else:
                        rc = "LASTMILE_LATE"
                else:
                    rc = "ON_TIME"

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
                        assigned_factory_id=str(ppo["factory_id"]),
                        linked_wo_id=str(ppo["wo_id"]),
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
