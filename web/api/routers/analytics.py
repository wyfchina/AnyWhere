"""跨层分析接口：GIS 服务区、时序叠加、厂内车间对比、末端运营/碳排与四段式 trace_id 归因。"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from engine.etl.clustering import haversine_km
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

    arcs: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    if not bundle.transport_lanes.empty:
        for _, lr in bundle.transport_lanes.iterrows():
            org = str(lr["origin_site_id"])
            dst = str(lr["dest_site_id"])
            if (org, dst) in seen_pairs or org not in site_coords or dst not in site_coords:
                continue
            seen_pairs.add((org, dst))
            arcs.append(
                {
                    "origin_site_id": org,
                    "dest_site_id": dst,
                    "origin_coord": list(site_coords[org]),
                    "dest_coord": list(site_coords[dst]),
                    "transport_mode": str(lr["transport_mode"]),
                    "distance_km": round(float(lr["distance_km"]), 2),
                    "transit_hours": round(float(lr["transit_hours"]), 2),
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
    cb = fs.get("cost_breakdown_cny") or {}
    pnl = asj.get("pnl") or {}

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
        {"metric": f"生产加工成本 ({ccy})", "fast_loop": fast_prod, "alx_slow": alx_prod, "delta": round(fast_prod - alx_prod, 2)},
        {"metric": f"干线/物流运输成本 ({ccy})", "fast_loop": fast_tx, "alx_slow": alx_tx, "delta": round(fast_tx - alx_tx, 2)},
        {"metric": f"采购/原料支出 ({ccy})", "fast_loop": fast_rm, "alx_slow": alx_spend, "delta": round(fast_rm - alx_spend, 2)},
        {"metric": f"代理/实跑总成本 ({ccy})", "fast_loop": fast_total_nopen, "alx_slow": alx_total, "delta": round(fast_total_nopen - alx_total, 2)},
        {"metric": "产线换型累计耗时 (h)", "fast_loop": fast_co, "alx_slow": alx_co, "delta": round(fast_co - alx_co, 2)},
        {
            "metric": "服务水平对比",
            "fast_loop": fast_sl,
            "alx_slow": alx_sl,
            "delta": round(float(fast_sl) - float(alx_sl), 4) if (fast_sl is not None and alx_sl is not None) else None,
        },
    ]
    return {
        "project_id": project_id,
        "fast_run_id": fast_run_id,
        "alx_run_id": alx_run_id,
        "currency": ccy,
        "cny_per_usd": rate,
        "items": items,
        "attributions": [
            "车间排程与 WIP：L1 快循环启用了班次日历、WIP 缓冲阻塞与故障采样；ALX SIM 依据 PeriodicDemand 触发补货并执行默认生产。",
            "末端路径与月台：L1 快循环已内嵌 CVRPTW 与月台队列反馈；若 ALX 仅运行 SIM（未接 LMO），末端费用按策略统计。",
        ],
    }
