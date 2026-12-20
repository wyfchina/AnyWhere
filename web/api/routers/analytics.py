"""跨层分析接口：GIS 服务区、时序叠加、厂内车间对比、末端运营/碳排与四段式 trace_id 归因。"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from engine.etl.clustering import haversine_km
from engine.routing import CachedRoutingService, GraphHopperProvider, OsrmProvider
from engine.storage.models import (
    InterplantDcFlowRow,
    LastmileScheduleRow,
    OrderTraceRow,
    PlantProductionOrderRow,
    ProjectRow,
    RunTimeseriesRow,
    ShopfloorCapacityFeedbackRow,
    ShopfloorWoFeedbackRow,
    SimulationRunRow,
)
from engine.storage.repository import load_bundle_from_db
from web.api.config import AppConfig
from web.api.deps import get_app_config, get_db_session

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/gis")
def get_gis_network(
    project_id: str,
    scenario_id: str,
    run_id: str | None = None,
    service_area_hours: str = Query(default="4,8,12,16"),
    speed_kmh: float = Query(default=55.0, gt=5.0, le=120.0),
    circuity_factor: float = Query(default=1.25, ge=1.0, le=2.5),
    routing_mode: Literal["auto", "graphhopper", "osrm", "haversine"] = Query(default="haversine"),
    include_polylines: bool = Query(default=False),
    cfg: AppConfig = Depends(get_app_config),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    try:
        bundle = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    thresholds = []
    for tok in service_area_hours.split(","):
        tok_s = tok.strip()
        if tok_s:
            try:
                thresholds.append(float(tok_s))
            except ValueError:
                continue
    if not thresholds:
        thresholds = [4.0, 8.0, 12.0, 16.0]

    disrupted_targets: set[str] = set()
    if not bundle.events.empty and "target_object" in bundle.events.columns:
        disrupted_targets.update(bundle.events["target_object"].dropna().astype(str).tolist())

    sites_df = bundle.sites.copy()
    site_records: list[dict[str, Any]] = []
    site_coords: dict[str, tuple[float, float]] = {}
    for _, r in sites_df.iterrows():
        sid = str(r["site_id"])
        lat = float(r["latitude"])
        lon = float(r["longitude"])
        site_coords[sid] = (lat, lon)
        site_records.append(
            {
                "site_id": sid,
                "site_name": str(r["site_name"]),
                "site_type": str(r["site_type"]),
                "latitude": lat,
                "longitude": lon,
                "city": str(r["city"]) if pd.notna(r.get("city")) else "",
                "region": str(r["region"]) if pd.notna(r.get("region")) else "",
                "dock_gates_count": int(r["dock_gates_count"]) if pd.notna(r.get("dock_gates_count")) else None,
                "disrupted": sid in disrupted_targets,
            }
        )

    # 聚合运行实绩流量与运距（若传入 run_id）
    flow_by_pair: dict[tuple[str, str], float] = {}
    stockout_pairs: set[tuple[str, str]] = set()
    if run_id:
        flows = session.scalars(select(InterplantDcFlowRow).where(InterplantDcFlowRow.run_id == run_id)).all()
        for fl in flows:
            key = (fl.origin_site_id, fl.dest_site_id)
            flow_by_pair[key] = flow_by_pair.get(key, 0.0) + float(fl.ship_qty)
            if fl.stockout_flag:
                stockout_pairs.add(key)

    routing_svc: CachedRoutingService | None = None
    used_routing_backend = "haversine"
    if routing_mode != "haversine" or include_polylines:
        cache_db = cfg.routing_cache_db or (cfg.root_dir / "output" / "routing_cache.sqlite")
        routing_svc = CachedRoutingService(
            cache_db_path=cache_db,
            graphhopper=GraphHopperProvider(cfg.graphhopper_url, timeout=60.0, health_timeout=5.0),
            osrm=OsrmProvider(cfg.osrm_url),
            require_real_road=include_polylines,
            cache_namespace=cfg.routing_cache_namespace,
        )
        used_routing_backend = routing_svc.resolve_provider(routing_mode).name

    arcs: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    road_routes: dict[tuple[str, str], tuple[float | None, float | None, list[list[float]] | None, str | None]] = {}
    if routing_svc is not None and include_polylines and not bundle.transport_lanes.empty:
        route_pairs = list(
            dict.fromkeys(
                (str(lr["origin_site_id"]), str(lr["dest_site_id"]))
                for _, lr in bundle.transport_lanes.iterrows()
                if str(lr["origin_site_id"]) in site_coords and str(lr["dest_site_id"]) in site_coords
            )
        )

        def _fetch_route(pair: tuple[str, str]) -> tuple[str, str, float | None, float | None, list[list[float]] | None, str | None]:
            org, dst = pair
            try:
                rr = routing_svc.get_route(
                    site_coords[org],
                    site_coords[dst],
                    profile="truck",
                    mode=routing_mode,
                    include_geometry=True,
                )
                poly = (
                    [[round(pt[0], 5), round(pt[1], 5)] for pt in rr.geometry]
                    if rr.geometry and len(rr.geometry) >= 2
                    else None
                )
                return org, dst, round(rr.distance_km, 2), round(rr.duration_hours, 2), poly, None
            except Exception as exc:  # noqa: BLE001
                return org, dst, None, None, None, str(exc)[:240]

        # Bound parallel calls so opening the layer does not serialize every lane
        # or overload the self-hosted routing service.
        with ThreadPoolExecutor(max_workers=8) as executor:
            for org, dst, road_dist, road_hrs, poly, route_error in executor.map(_fetch_route, route_pairs):
                road_routes[(org, dst)] = (road_dist, road_hrs, poly, route_error)

    if not bundle.transport_lanes.empty:
        for _, lr in bundle.transport_lanes.iterrows():
            org = str(lr["origin_site_id"])
            dst = str(lr["dest_site_id"])
            if (org, dst) in seen_pairs or org not in site_coords or dst not in site_coords:
                continue
            seen_pairs.add((org, dst))
            road_dist: float | None = None
            road_hrs: float | None = None
            poly: list[list[float]] | None = None
            route_error: str | None = None
            if include_polylines:
                road_dist, road_hrs, poly, route_error = road_routes.get((org, dst), (None, None, None, "路线未返回"))
            elif routing_svc is not None:
                try:
                    rr = routing_svc.get_route(
                        site_coords[org],
                        site_coords[dst],
                        profile="truck",
                        mode=routing_mode,
                        include_geometry=include_polylines,
                    )
                    road_dist = round(rr.distance_km, 2)
                    road_hrs = round(rr.duration_hours, 2)
                    if rr.geometry and len(rr.geometry) >= 2:
                        poly = [[round(pt[0], 5), round(pt[1], 5)] for pt in rr.geometry]
                except Exception as exc:  # noqa: BLE001
                    if not include_polylines:
                        raise
                    route_error = str(exc)[:240]
            arcs.append(
                {
                    "origin_site_id": org,
                    "dest_site_id": dst,
                    "origin_coord": list(site_coords[org]),
                    "dest_coord": list(site_coords[dst]),
                    "transport_mode": str(lr["transport_mode"]),
                    "distance_km": round(float(lr["distance_km"]), 2),
                    "transit_hours": round(float(lr["transit_hours"]), 2),
                    "road_distance_km": road_dist,
                    "road_transit_hours": road_hrs,
                    "route_coords": poly,
                    "route_status": "available" if poly else "unavailable" if include_polylines else "not_requested",
                    "route_error": route_error,
                    "shipped_qty": round(flow_by_pair.get((org, dst), 0.0), 2),
                    "has_stockout": (org, dst) in stockout_pairs,
                    "disrupted": org in disrupted_targets or dst in disrupted_targets,
                }
            )

    # 计算 4h / 8h / 12h / 16h 公路服务覆盖圈及客户覆盖率
    hubs = [s for s in site_records if s["site_type"] in {"DC", "CROSS_DOCK"}]
    if not hubs:
        hubs = [s for s in site_records if s["site_type"] == "FACTORY"]
    customers = [s for s in site_records if s["site_type"] == "CUSTOMER"]

    dem_by_cust: dict[str, float] = {}
    if not bundle.demand_orders.empty:
        for cid, val in bundle.demand_orders.groupby("customer_id")["order_qty"].sum().items():
            dem_by_cust[str(cid)] = float(val)
    total_dem = sum(dem_by_cust.values())

    cust_nearest_hours: dict[str, float] = {}
    service_area_routing = "approximate"
    if routing_svc is not None and routing_mode != "haversine" and hubs and customers:
        h_coords = [(h["latitude"], h["longitude"]) for h in hubs]
        c_coords = [(c["latitude"], c["longitude"]) for c in customers]
        try:
            mat = routing_svc.get_matrix(h_coords, c_coords, profile="truck", mode=routing_mode)
            used_routing_backend = mat.provider
            service_area_routing = "road"
            for ci, c in enumerate(customers):
                best_h = min(float(mat.durations_hours[hi][ci]) for hi in range(len(hubs)))
                cust_nearest_hours[c["site_id"]] = best_h
        except Exception:  # noqa: BLE001
            service_area_routing = "approximate_fallback"
    if service_area_routing != "road":
        for c in customers:
            best_h = float("inf")
            for h in hubs:
                dkm = haversine_km(h["latitude"], h["longitude"], c["latitude"], c["longitude"]) * circuity_factor
                th = dkm / speed_kmh
                if th < best_h:
                    best_h = th
            cust_nearest_hours[c["site_id"]] = best_h

    coverage_bands: list[dict[str, Any]] = []
    for hr in sorted(thresholds):
        straight_radius_km = round(hr * speed_kmh / circuity_factor, 2)
        cov_custs = sum(1 for c in customers if cust_nearest_hours.get(c["site_id"], float("inf")) <= hr)
        cov_dem = sum(
            dem_by_cust.get(c["site_id"], 0.0)
            for c in customers
            if cust_nearest_hours.get(c["site_id"], float("inf")) <= hr
        )
        coverage_bands.append(
            {
                "hours": hr,
                "straight_radius_km": straight_radius_km,
                "road_radius_km": round(hr * speed_kmh, 2),
                "customers_covered": cov_custs,
                "customers_total": len(customers),
                "customer_coverage_pct": round(cov_custs / max(1, len(customers)) * 100.0, 2),
                "demand_coverage_pct": round(cov_dem / max(1e-9, total_dem) * 100.0, 2) if total_dem > 0 else 0.0,
            }
        )

    lats = [s["latitude"] for s in site_records] or [0.0]
    lons = [s["longitude"] for s in site_records] or [0.0]

    return {
        "project_id": project_id,
        "scenario_id": scenario_id,
        "bbox": {
            "min_lat": min(lats),
            "max_lat": max(lats),
            "min_lon": min(lons),
            "max_lon": max(lons),
        },
        "sites": site_records,
        "arcs": arcs,
        "hubs": [
            {
                "site_id": h["site_id"],
                "site_name": h["site_name"],
                "site_type": h["site_type"],
                "latitude": h["latitude"],
                "longitude": h["longitude"],
            }
            for h in hubs
        ],
        "service_areas": coverage_bands,
        "routing_backend": used_routing_backend,
        "service_area_routing": service_area_routing,
        "route_geometry_summary": {
            "available": sum(1 for arc in arcs if arc["route_status"] == "available"),
            "unavailable": sum(1 for arc in arcs if arc["route_status"] == "unavailable"),
        },
        "params": {"speed_kmh": speed_kmh, "circuity_factor": circuity_factor},
    }


@router.get("/timeseries")
def get_multi_run_timeseries(
    run_ids: str = Query(description="逗号分隔的 run_id 列表"),
    metric_name: str | None = None,
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    rids = [x.strip() for x in run_ids.split(",") if x.strip()]
    if not rids:
        raise HTTPException(status_code=400, detail="run_ids 不能为空")

    series_by_run: dict[str, dict[str, list[dict[str, Any]]]] = {}
    bands_by_run: dict[str, dict[str, list[dict[str, float]]]] = {}
    metrics_available: set[str] = set()

    for rid in rids:
        row = session.get(SimulationRunRow, rid)
        if row is None:
            continue
        sjson = json.loads(row.summary_json or "{}")
        rbands = sjson.get("replication_bands") or {}
        if metric_name and metric_name in rbands:
            bands_by_run[rid] = {metric_name: rbands[metric_name]}
        elif not metric_name:
            bands_by_run[rid] = rbands
        metrics_available.update(rbands.keys())

        stmt = select(RunTimeseriesRow).where(RunTimeseriesRow.run_id == rid)
        if metric_name:
            stmt = stmt.where(RunTimeseriesRow.metric_name == metric_name)
        stmt = stmt.order_by(RunTimeseriesRow.day_no)
        ts_rows = session.scalars(stmt).all()
        grouped: dict[str, list[dict[str, Any]]] = {}
        for pt in ts_rows:
            metrics_available.add(pt.metric_name)
            grouped.setdefault(pt.metric_name, []).append(
                {"day_no": pt.day_no, "object_id": pt.object_id, "value": pt.value}
            )
        series_by_run[rid] = grouped

    return {
        "run_ids": rids,
        "metrics_available": sorted(metrics_available),
        "series_by_run": series_by_run,
        "replication_bands_by_run": bands_by_run,
    }


@router.get("/shopfloor")
def get_shopfloor_comparison(
    run_ids: str = Query(description="逗号分隔的 run_id 列表"),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    rids = [x.strip() for x in run_ids.split(",") if x.strip()]
    if not rids:
        raise HTTPException(status_code=400, detail="run_ids 不能为空")

    runs_out: list[dict[str, Any]] = []
    for rid in rids:
        row = session.get(SimulationRunRow, rid)
        if row is None:
            continue
        sjson = json.loads(row.summary_json or "{}")
        line_stats = sjson.get("line_stats") or {}
        co_matrix = sjson.get("changeover_matrix_stats") or []

        # L1 延迟原因汇总（若存在 shopfloor_wo_feedback）
        delay_rows = session.execute(
            select(ShopfloorWoFeedbackRow.delay_reason_code, func.count(ShopfloorWoFeedbackRow.id))
            .where(ShopfloorWoFeedbackRow.run_id == rid)
            .group_by(ShopfloorWoFeedbackRow.delay_reason_code)
        ).all()
        delay_counts = {str(code): int(cnt) for code, cnt in delay_rows}

        # L1 周度产线有效产能折减曲线（若存在 shopfloor_capacity_feedback）
        cap_rows = session.scalars(
            select(ShopfloorCapacityFeedbackRow)
            .where(ShopfloorCapacityFeedbackRow.run_id == rid)
            .order_by(ShopfloorCapacityFeedbackRow.period_id)
        ).all()
        cap_timeline = [
            {
                "factory_id": c.factory_id,
                "period_id": c.period_id,
                "line_id": c.line_or_family_id,
                "nominal_cap_hours": c.nominal_cap_hours,
                "changeover_loss_hours": c.changeover_loss_hours,
                "downtime_loss_hours": c.downtime_loss_hours,
                "effective_cap_ratio": c.effective_cap_ratio,
            }
            for c in cap_rows
        ]

        runs_out.append(
            {
                "run_id": rid,
                "scenario_id": row.scenario_id,
                "backend": row.backend,
                "line_stats": line_stats,
                "changeover_matrix_stats": co_matrix,
                "delay_reason_counts": delay_counts,
                "capacity_timeline": cap_timeline,
                "changeover_total_hours": sjson.get("changeover_total_hours", sjson.get("changeover_hours", 0.0)),
                "total_produced_qty": sjson.get("total_produced_qty", 0.0),
                "backlog_orders_count": sjson.get("backlog_orders_count", 0),
                "max_backlog_hours": sjson.get("max_backlog_hours", 0.0),
            }
        )

    return {"runs": runs_out}


@router.get("/operations")
def get_operations_and_carbon(
    run_id: str,
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    row = session.get(SimulationRunRow, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"未找到运行记录: {run_id}")
    sjson = json.loads(row.summary_json or "{}")

    flows = session.scalars(select(InterplantDcFlowRow).where(InterplantDcFlowRow.run_id == run_id)).all()
    lm_rows = session.scalars(select(LastmileScheduleRow).where(LastmileScheduleRow.run_id == run_id)).all()

    bins = {"<50%": 0, "50%-75%": 0, "75%-90%": 0, "90%-100%": 0}
    mode_stats: dict[str, dict[str, float]] = {}
    for fl in flows:
        lf = float(fl.load_factor)
        if lf < 0.5:
            bins["<50%"] += 1
        elif lf < 0.75:
            bins["50%-75%"] += 1
        elif lf < 0.90:
            bins["75%-90%"] += 1
        else:
            bins["90%-100%"] += 1
        ms = mode_stats.setdefault(fl.transport_mode, {"trips": 0.0, "ship_qty": 0.0})
        ms["trips"] += 1.0
        ms["ship_qty"] += float(fl.ship_qty)

    dock_by_dc: dict[str, list[float]] = {}
    missed_cutoff_cnt = 0
    for lm in lm_rows:
        dock_by_dc.setdefault(lm.dc_id, []).append(float(lm.dock_wait_minutes))
        if lm.missed_cutoff:
            missed_cutoff_cnt += 1

    dock_summary = [
        {
            "dc_id": dc_id,
            "deliveries": len(vals),
            "avg_wait_minutes": round(sum(vals) / len(vals), 2),
            "max_wait_minutes": round(max(vals), 2),
        }
        for dc_id, vals in sorted(dock_by_dc.items())
    ]

    ship_sum = sjson.get("shipments_summary") or {}
    return {
        "run_id": run_id,
        "scenario_id": row.scenario_id,
        "backend": row.backend,
        "load_factor_bins": bins,
        "transport_modes": mode_stats,
        "dock_wait_by_dc": dock_summary,
        "missed_cutoff_count": missed_cutoff_cnt,
        "co2_total_kg": sjson.get("co2_total") if sjson.get("co2_total") is not None else sjson.get("total_co2_kg"),
        "lastmile_distance_km": sjson.get("total_distance_km") if sjson.get("total_distance_km") is not None else ship_sum.get("total_distance_km"),
        "milk_runs": ship_sum.get("milk_runs", []),
        "lead_time_summary": sjson.get("lead_time_summary"),
        "fulfillment_summary": sjson.get("fulfillment_summary"),
        "safety_stock_summary": sjson.get("safety_stock_summary"),
    }


@router.get("/traces")
def list_order_traces(
    run_id: str,
    root_cause: str | None = None,
    q: str | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    counts_raw = session.execute(
        select(OrderTraceRow.root_cause_tag, func.count(OrderTraceRow.id))
        .where(OrderTraceRow.run_id == run_id)
        .group_by(OrderTraceRow.root_cause_tag)
    ).all()
    root_cause_counts = {str(tag): int(cnt) for tag, cnt in counts_raw}

    stmt = select(OrderTraceRow).where(OrderTraceRow.run_id == run_id)
    if root_cause and root_cause != "ALL":
        stmt = stmt.where(OrderTraceRow.root_cause_tag == root_cause)
    if q:
        pat = f"%{q.strip()}%"
        stmt = stmt.where(
            (OrderTraceRow.trace_id.ilike(pat))
            | (OrderTraceRow.customer_id.ilike(pat))
            | (OrderTraceRow.sku_id.ilike(pat))
        )

    total = len(session.scalars(stmt).all())
    rows = session.scalars(stmt.order_by(OrderTraceRow.on_time_flag, OrderTraceRow.id).offset(offset).limit(limit)).all()

    return {
        "run_id": run_id,
        "total": total,
        "root_cause_counts": root_cause_counts,
        "items": [
            {
                "trace_id": r.trace_id,
                "customer_id": r.customer_id,
                "sku_id": r.sku_id,
                "order_qty": r.order_qty,
                "order_created_at": r.order_created_at,
                "customer_due_at": r.customer_due_at,
                "delivered_at": r.delivered_at,
                "assigned_dc_id": r.assigned_dc_id,
                "assigned_factory_id": r.assigned_factory_id,
                "linked_wo_id": r.linked_wo_id,
                "linked_flow_id": r.linked_flow_id,
                "linked_route_id": r.linked_route_id,
                "on_time_flag": r.on_time_flag,
                "root_cause_tag": r.root_cause_tag,
            }
            for r in rows
        ],
    }


@router.get("/traces/{run_id}/{trace_id}")
def get_trace_causal_chain(
    run_id: str,
    trace_id: str,
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    ot = session.scalar(
        select(OrderTraceRow).where(OrderTraceRow.run_id == run_id, OrderTraceRow.trace_id == trace_id)
    )
    if ot is None:
        raise HTTPException(status_code=404, detail=f"未找到订单追踪记录: {run_id}/{trace_id}")

    ppo = session.scalar(
        select(PlantProductionOrderRow).where(
            PlantProductionOrderRow.run_id == run_id, PlantProductionOrderRow.trace_id == trace_id
        )
    )
    wo = session.scalar(
        select(ShopfloorWoFeedbackRow).where(
            ShopfloorWoFeedbackRow.run_id == run_id, ShopfloorWoFeedbackRow.trace_id == trace_id
        )
    )
    fl = session.scalar(
        select(InterplantDcFlowRow).where(
            InterplantDcFlowRow.run_id == run_id, InterplantDcFlowRow.trace_id == trace_id
        )
    )
    lm = session.scalar(
        select(LastmileScheduleRow).where(
            LastmileScheduleRow.run_id == run_id, LastmileScheduleRow.trace_id == trace_id
        )
    )

    chain = [
        {
            "stage": "customer_delivery",
            "title": "客户交付结果",
            "status": "OK" if ot.on_time_flag else "DELAYED",
            "detail": {
                "customer_id": ot.customer_id,
                "sku_id": ot.sku_id,
                "order_qty": ot.order_qty,
                "customer_due_at": ot.customer_due_at,
                "delivered_at": ot.delivered_at,
                "root_cause_tag": ot.root_cause_tag,
            },
        },
        {
            "stage": "lastmile_dock",
            "title": "末端排线与月台排队",
            "status": "WARNING" if (lm and (lm.missed_cutoff or lm.dock_wait_minutes > 15)) else "OK",
            "detail": {
                "route_id": lm.route_id if lm else ot.linked_route_id,
                "dc_id": lm.dc_id if lm else ot.assigned_dc_id,
                "stop_seq": lm.stop_seq if lm else None,
                "planned_eta": lm.planned_eta if lm else None,
                "dock_wait_minutes": lm.dock_wait_minutes if lm else 0.0,
                "missed_cutoff": lm.missed_cutoff if lm else False,
            },
        },
        {
            "stage": "interplant_dc",
            "title": "DC 库存与厂际在途",
            "status": "ERROR" if (fl and fl.stockout_flag) else "OK",
            "detail": {
                "flow_id": fl.flow_id if fl else ot.linked_flow_id,
                "origin_site_id": fl.origin_site_id if fl else ot.assigned_factory_id,
                "dest_site_id": fl.dest_site_id if fl else ot.assigned_dc_id,
                "ship_qty": fl.ship_qty if fl else ot.order_qty,
                "dispatch_at": fl.dispatch_at if fl else None,
                "arrival_at": fl.arrival_at if fl else None,
                "transport_mode": fl.transport_mode if fl else None,
                "load_factor": fl.load_factor if fl else None,
                "stockout_flag": fl.stockout_flag if fl else False,
            },
        },
        {
            "stage": "shopfloor_execution",
            "title": "车间工单执行与损耗",
            "status": "WARNING" if (wo and wo.delay_reason_code != "NONE") else "OK",
            "detail": {
                "wo_id": ot.linked_wo_id,
                "factory_id": ppo.factory_id if ppo else ot.assigned_factory_id,
                "release_at": ppo.release_at if ppo else None,
                "shopfloor_due_at": ppo.due_at if ppo else None,
                "actual_start_at": wo.actual_start_at if wo else None,
                "actual_finish_at": wo.actual_finish_at if wo else None,
                "actual_qty": wo.actual_qty if wo else ot.order_qty,
                "changeover_minutes": wo.changeover_minutes if wo else 0.0,
                "queue_wait_minutes": wo.queue_wait_minutes if wo else 0.0,
                "delay_reason_code": wo.delay_reason_code if wo else "NONE",
            },
        },
    ]
    return {"run_id": run_id, "trace_id": trace_id, "root_cause_tag": ot.root_cause_tag, "chain": chain}


@router.get("/reconcile-engines")
def reconcile_engines(
    project_id: str,
    fast_run_id: str,
    alx_run_id: str,
    session: Session = Depends(get_db_session),
) -> dict[str, Any]:
    proj = session.get(ProjectRow, project_id)
    fast_row = session.get(SimulationRunRow, fast_run_id)
    alx_row = session.get(SimulationRunRow, alx_run_id)
    if proj is None or fast_row is None or alx_row is None:
        raise HTTPException(status_code=404, detail="工程或运行快照不存在")

    rate = float(proj.cny_per_usd)
    ccy = proj.alx_export_currency or "USD"
    fs = json.loads(fast_row.summary_json or "{}")
    asj = json.loads(alx_row.summary_json or "{}")
    pnl = asj.get("pnl") or {}

    def _pct_delta(a: float | None, b: float | None) -> float | None:
        if a is None or b is None or abs(b) < 1e-9:
            return None
        return round((a - b) / abs(b) * 100.0, 2)

    is_des = str(fast_row.backend).startswith("DES") or (bool(fs.get("pnl")) and not fs.get("cost_breakdown_cny"))
    if is_des:
        fpnl = fs.get("pnl") or {}
        scale = (1.0 / rate) if str(fs.get("native_currency", "CNY")).upper() == "CNY" and ccy.upper() == "USD" else 1.0

        def _row_money(label: str, f_key: str, a_key: str) -> dict[str, Any]:
            fv = round(float(fpnl.get(f_key, 0.0)) * scale, 2)
            av = round(float(pnl.get(a_key, 0.0)), 2)
            return {
                "metric": f"{label} ({ccy})",
                "fast_loop": fv,
                "alx_slow": av,
                "delta": round(fv - av, 2),
                "delta_pct": _pct_delta(fv, av),
            }

        des_tot = round(float(fs.get("total_cost", 0.0)) * scale, 2)
        alx_tot = round(float(asj.get("total_cost", 0.0)), 2)
        des_co = round(float(fs.get("changeover_total_hours", 0.0)), 2)
        alx_co = round(float(asj.get("changeover_total_hours", 0.0)), 2)
        des_otif = (fs.get("service_level_summary") or {}).get("orders_end_mean")
        alx_otif = (asj.get("service_level_summary") or {}).get("orders_end_mean")
        des_sl = (fs.get("service_level_summary") or {}).get("mean")
        alx_sl = (asj.get("service_level_summary") or {}).get("mean")
        des_inv = (fs.get("inventory_summary") or {}).get("mean")
        alx_inv = (asj.get("inventory_summary") or {}).get("mean")
        des_tot_inv = (fs.get("inventory_summary") or {}).get("total_network_mean")
        alx_tot_inv = (asj.get("inventory_summary") or {}).get("total_network_mean")
        des_prod_q = fs.get("total_produced_qty")
        alx_prod_q = asj.get("total_produced_qty")

        def _row_plain(label: str, fv: float | None, av: float | None, dec: int = 2) -> dict[str, Any]:
            fv_r = round(float(fv), dec) if fv is not None else None
            av_r = round(float(av), dec) if av is not None else None
            d = round(fv_r - av_r, dec) if (fv_r is not None and av_r is not None) else None
            return {
                "metric": label,
                "fast_loop": fv_r,
                "alx_slow": av_r,
                "delta": d,
                "delta_pct": _pct_delta(fv_r, av_r),
            }

        items = [
            _row_money("销售收入", "Revenue", "Revenue"),
            _row_money("采购/原料支出", "Inventory Spend", "Inventory Spend"),
            _row_money("加工生产成本", "Production Cost", "Production Cost"),
            _row_money("产线换型成本", "Changeover Cost", "Changeover Cost"),
            _row_money("干线/物流运输成本", "Transportation Cost", "Transportation Cost"),
            _row_money("库存持有成本", "Inventory Carrying Cost", "Inventory Carrying Cost"),
            _row_money("场地与仓储固定费", "Facility Cost", "Facility Cost"),
            _row_money("运营其他费用", "Other Cost", "Other Cost"),
            {
                "metric": f"总成本 ({ccy})",
                "fast_loop": des_tot,
                "alx_slow": alx_tot,
                "delta": round(des_tot - alx_tot, 2),
                "delta_pct": _pct_delta(des_tot, alx_tot),
            },
            _row_money("净利润", "Profit", "Profit"),
            _row_plain("订单准时履约率 (OTIF)", des_otif, alx_otif, 4),
            _row_plain("产品服务水平", des_sl, alx_sl, 4),
            _row_plain("产线换型累计耗时 (h)", des_co, alx_co, 2),
            _row_plain("全网总时均库存 (pcs)", des_tot_inv, alx_tot_inv, 2),
            _row_plain("单库位平均可用库存 (pcs)", des_inv, alx_inv, 2),
            _row_plain("工厂累计完工产量 (pcs)", des_prod_q, alx_prod_q, 1),
        ]
        return {
            "project_id": project_id,
            "fast_run_id": fast_run_id,
            "fast_backend": fast_row.backend,
            "alx_run_id": alx_run_id,
            "currency": ccy,
            "cny_per_usd": rate,
            "items": items,
            "attributions": [
                "物理机制与统计对齐：已对齐通配符(*)寻源展开、就近路由(closest)、无限欠单(AllowedTotal)、工厂待发成品持有计费、按件场地费高水位线(running_peak)与阶梯时间加权库存均值。",
                "计费与策略粒度差异：自主 DES 忠实执行 transport_lanes_and_rates 中的阶梯运费与主表 (s, S) 上下限；ALX 导出模板将运价简化为 VolumeDistance 且对 Min/Max 策略额外叠加 0.35×s 安全库存。",
            ],
        }

    cb = fs.get("cost_breakdown_cny") or {}

    fast_prod = round(float(cb.get("production_cost_cny", 0.0)) / rate, 2)
    fast_tx = round(float(cb.get("transport_cost_cny", 0.0)) / rate, 2)
    fast_rm = round(float(cb.get("procurement_cost_cny", 0.0)) / rate, 2)
    fast_hold = round(float(cb.get("holding_cost_cny", 0.0)) / rate, 2)
    fast_total_nopen = round(fast_prod + fast_tx + fast_rm + fast_hold, 2)

    alx_prod = round(float(pnl.get("Production Cost", 0.0)), 2)
    alx_tx = round(float(pnl.get("Transportation Cost", 0.0)), 2)
    alx_spend = round(float(pnl.get("Inventory Spend", 0.0)), 2)
    alx_total = round(float(asj.get("total_cost", 0.0)), 2)

    fast_co = round(float(fs.get("changeover_hours", 0.0)), 2)
    alx_co = round(float(asj.get("changeover_total_hours", 0.0)), 2)
    fast_sl = fs.get("otif_ratio")
    alx_sl = (asj.get("service_level_summary") or {}).get("mean")

    items = [
        {"metric": f"生产加工成本 ({ccy})", "fast_loop": fast_prod, "alx_slow": alx_prod, "delta": round(fast_prod - alx_prod, 2), "delta_pct": _pct_delta(fast_prod, alx_prod)},
        {"metric": f"干线/物流运输成本 ({ccy})", "fast_loop": fast_tx, "alx_slow": alx_tx, "delta": round(fast_tx - alx_tx, 2), "delta_pct": _pct_delta(fast_tx, alx_tx)},
        {"metric": f"采购/原料支出 ({ccy})", "fast_loop": fast_rm, "alx_slow": alx_spend, "delta": round(fast_rm - alx_spend, 2), "delta_pct": _pct_delta(fast_rm, alx_spend)},
        {"metric": f"代理/实跑总成本 ({ccy})", "fast_loop": fast_total_nopen, "alx_slow": alx_total, "delta": round(fast_total_nopen - alx_total, 2), "delta_pct": _pct_delta(fast_total_nopen, alx_total)},
        {"metric": "产线换型累计耗时 (h)", "fast_loop": fast_co, "alx_slow": alx_co, "delta": round(fast_co - alx_co, 2), "delta_pct": _pct_delta(fast_co, alx_co)},
        {
            "metric": "服务水平对比",
            "fast_loop": fast_sl,
            "alx_slow": alx_sl,
            "delta": round(float(fast_sl) - float(alx_sl), 4) if (fast_sl is not None and alx_sl is not None) else None,
            "delta_pct": _pct_delta(float(fast_sl), float(alx_sl)) if (fast_sl is not None and alx_sl is not None) else None,
        },
    ]
    return {
        "project_id": project_id,
        "fast_run_id": fast_run_id,
        "fast_backend": fast_row.backend,
        "alx_run_id": alx_run_id,
        "currency": ccy,
        "cny_per_usd": rate,
        "items": items,
        "attributions": [
            "车间排程与 WIP：L1 快循环启用了班次日历、WIP 缓冲阻塞与故障采样；ALX SIM 依据 PeriodicDemand 触发补货并执行默认生产。",
            "末端路径与月台：L1 快循环已内嵌 CVRPTW 与月台队列反馈；若 ALX 仅运行 SIM（未接 LMO），末端费用按策略统计。",
        ],
    }
