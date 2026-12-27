"""真实路网引擎（GraphHopper / OSRM / 球面兜底）、OD 矩阵校准与自主绿地选址（GFA）路由。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from engine.routing import (
    CachedRoutingService,
    GfaConfig,
    GraphHopperProvider,
    OsrmProvider,
    RoutingBackendName,
    RoutingProfile,
    RoutingProviderUnavailableError,
    run_gfa_k_sweep,
    run_greenfield_analysis,
)
from engine.sop.solver_backend import SolverPreference
from engine.storage.repository import load_bundle_from_db, update_scenario_table_in_db
from web.api.config import AppConfig
from web.api.deps import get_app_config
from web.api.run_gate import enforce_run_gate

router = APIRouter(prefix="/routing", tags=["routing"])


def _make_routing_service(
    cfg: AppConfig,
    graphhopper_url: str | None = None,
    osrm_url: str | None = None,
) -> CachedRoutingService:
    cache_db = cfg.routing_cache_db or (cfg.root_dir / "output" / "routing_cache.sqlite")
    return CachedRoutingService(
        cache_db_path=cache_db,
        graphhopper=GraphHopperProvider(
            base_url=(graphhopper_url or cfg.graphhopper_url).strip(), timeout=60.0, health_timeout=5.0
        ),
        osrm=OsrmProvider(base_url=(osrm_url or cfg.osrm_url).strip()),
        cache_namespace=cfg.routing_cache_namespace,
    )


class OdMatrixRequest(BaseModel):
    project_id: str
    scenario_id: str
    routing_mode: RoutingBackendName = "auto"
    profile: RoutingProfile = "truck"
    graphhopper_url: str | None = None
    osrm_url: str | None = None
    apply_to_scenario: bool = False
    write_back_csv: bool = False


class GfaRunRequest(BaseModel):
    project_id: str
    scenario_id: str
    mode: Literal["fixed_k", "service_radius"] = "fixed_k"
    k_facilities: int = Field(default=3, ge=1, le=20)
    max_service_hours: float = Field(default=8.0, gt=0.5, le=72.0)
    min_demand_coverage_pct: float = Field(default=95.0, gt=0.0, le=100.0)
    include_existing_dcs: bool = False
    new_facilities_count: int | None = Field(default=None, ge=0, le=20)
    transport_rate_cny_per_ton_km: float = Field(default=0.45, gt=0.0)
    fixed_facility_cost_cny_per_year: float = Field(default=1_200_000.0, ge=0.0)
    profile: RoutingProfile = "truck"
    routing_mode: RoutingBackendName = "auto"
    solver_preference: SolverPreference = "AUTO"
    run_k_sweep: bool = True
    k_min: int = Field(default=1, ge=1, le=12)
    k_max: int = Field(default=6, ge=1, le=12)
    include_route_polylines: bool = False
    graphhopper_url: str | None = None
    osrm_url: str | None = None


@router.get("/status")
def get_routing_status(
    graphhopper_url: str | None = Query(default=None),
    osrm_url: str | None = Query(default=None),
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """探测 GraphHopper / OSRM / 球面兜底引擎可用性及 SQLite OD 缓存状态。"""
    rsvc = _make_routing_service(cfg, graphhopper_url=graphhopper_url, osrm_url=osrm_url)
    return rsvc.get_status()


@router.post("/od-matrix")
def compute_and_optionally_apply_od_matrix(
    req: OdMatrixRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """测算当前场景全部运输通道的公路 OD 里程与耗时，并可选原子回写至工程库。"""
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    rsvc = _make_routing_service(cfg, graphhopper_url=req.graphhopper_url, osrm_url=req.osrm_url)
    coords_by_site = {
        str(r["site_id"]): (float(r["latitude"]), float(r["longitude"]))
        for _, r in bundle.sites.iterrows()
    }

    lanes_df = bundle.transport_lanes.copy()
    valid_indices: list[int] = []
    pairs: list[tuple[str, str]] = []
    for idx_r, row in lanes_df.iterrows():
        org = str(row["origin_site_id"])
        dst = str(row["dest_site_id"])
        if org in coords_by_site and dst in coords_by_site:
            valid_indices.append(int(idx_r))
            pairs.append((org, dst))

    uniq_sites = sorted({sid for pair in pairs for sid in pair})
    site_to_i = {sid: i for i, sid in enumerate(uniq_sites)}
    site_coords = [coords_by_site[sid] for sid in uniq_sites]

    try:
        mat = rsvc.get_matrix(site_coords, site_coords, profile=req.profile, mode=req.routing_mode)
    except RoutingProviderUnavailableError as exc:
        # 调用方显式指定真实路网但服务不可达：fail-closed，绝不静默降级为球面近似
        raise HTTPException(
            status_code=503,
            detail={
                "error": "ROUTING_PROVIDER_UNAVAILABLE",
                "message": str(exc),
                "provider": exc.provider,
                "reason": exc.reason,
            },
        ) from exc

    comparisons: list[dict[str, Any]] = []
    updated_rows = lanes_df.to_dict("records")
    for idx_r, (org, dst) in zip(valid_indices, pairs, strict=True):
        oi, di = site_to_i[org], site_to_i[dst]
        new_dist = round(float(mat.distances_km[oi][di]), 2)
        new_hrs = round(max(0.1, float(mat.durations_hours[oi][di])), 2)
        row_dict = updated_rows[idx_r]
        old_dist = round(float(row_dict.get("distance_km", 0.0) or 0.0), 2)
        old_hrs = round(float(row_dict.get("transit_hours", 0.0) or 0.0), 2)
        delta_km = round(new_dist - old_dist, 2)
        delta_pct = round((delta_km / max(0.1, old_dist)) * 100.0, 1) if old_dist > 0 else 0.0

        comparisons.append(
            {
                "lane_id": str(row_dict.get("lane_id") or f"{org}_{dst}"),
                "origin_site_id": org,
                "dest_site_id": dst,
                "transport_mode": str(row_dict.get("transport_mode") or ""),
                "old_distance_km": old_dist,
                "new_distance_km": new_dist,
                "delta_km": delta_km,
                "delta_pct": delta_pct,
                "old_transit_hours": old_hrs,
                "new_transit_hours": new_hrs,
            }
        )
        row_dict["distance_km"] = new_dist
        row_dict["transit_hours"] = new_hrs

    persisted_info: dict[str, Any] | None = None
    if req.apply_to_scenario and updated_rows:
        persisted_info = update_scenario_table_in_db(
            cfg.project_db,
            req.project_id,
            req.scenario_id,
            "transport_lanes",
            updated_rows,
            dry_run=False,
            write_back_csv=req.write_back_csv,
        )

    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "routing_provider": mat.provider,
        "profile": mat.profile,
        "cache_hits": mat.cache_hits,
        "cache_misses": mat.cache_misses,
        "degradation_warning": mat.degradation_warning,
        "lanes_evaluated": len(comparisons),
        "applied": bool(req.apply_to_scenario and persisted_info is not None),
        "write_back_csv": bool(req.write_back_csv),
        "rows": comparisons,
    }


@router.post("/gfa")
def run_standalone_gfa(
    req: GfaRunRequest,
    cfg: AppConfig = Depends(get_app_config),
) -> dict[str, Any]:
    """运行自主绿地选址（Weiszfeld 连续重心 + 精确 MILP）及可选仓数 K 肘部扫描。"""
    enforce_run_gate(cfg, req.project_id, req.scenario_id)
    try:
        bundle = load_bundle_from_db(cfg.project_db, req.project_id, req.scenario_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"未找到工程或场景: {exc}") from exc

    rsvc = _make_routing_service(cfg, graphhopper_url=req.graphhopper_url, osrm_url=req.osrm_url)
    gfa_cfg = GfaConfig(
        mode=req.mode,
        k_facilities=req.k_facilities,
        max_service_hours=req.max_service_hours,
        min_demand_coverage_pct=req.min_demand_coverage_pct,
        include_existing_dcs=req.include_existing_dcs,
        new_facilities_count=req.new_facilities_count,
        transport_rate_cny_per_ton_km=req.transport_rate_cny_per_ton_km,
        fixed_facility_cost_cny_per_year=req.fixed_facility_cost_cny_per_year,
        profile=req.profile,
        routing_mode=req.routing_mode,
        solver_preference=req.solver_preference,
        include_route_polylines=req.include_route_polylines,
    )
    try:
        res = run_greenfield_analysis(bundle, config=gfa_cfg, routing_service=rsvc)
        sweep = (
            run_gfa_k_sweep(bundle, config=gfa_cfg, k_min=req.k_min, k_max=req.k_max, routing_service=rsvc)
            if req.run_k_sweep
            else []
        )
    except RoutingProviderUnavailableError as exc:
        # 调用方显式指定真实路网但服务不可达：fail-closed，绝不静默降级为球面近似
        raise HTTPException(
            status_code=503,
            detail={
                "error": "ROUTING_PROVIDER_UNAVAILABLE",
                "message": str(exc),
                "provider": exc.provider,
                "reason": exc.reason,
            },
        ) from exc
    return {
        "project_id": req.project_id,
        "scenario_id": req.scenario_id,
        "result": res.to_dict(),
        "degradation_warning": res.degradation_warning,
        "k_sweep": sweep,
    }
