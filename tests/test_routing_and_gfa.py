"""工作包 3：GraphHopper / OSRM / Haversine 路网服务、SQLite OD 缓存、自主 GFA 选址与 VRP/API 集成测试。"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from engine.routing import (
    CachedRoutingService,
    GfaConfig,
    GraphHopperProvider,
    OsrmProvider,
    run_gfa_k_sweep,
    run_greenfield_analysis,
)
from engine.scenario_loader import CaseBundle, CaseManifest, load_case_scenario
from engine.solvers.lastmile_vrp import solve_lastmile_vrp_and_gates
from engine.sop.fast_loop import run_fast_loop
from engine.storage import load_bundle_from_db, sync_case_to_db
from tests.test_blackbox_invariants import _build_micro_3node_2period_bundle
from web.api.config import AppConfig
from web.api.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
SANDBOX_CASE = ROOT_DIR / "cases" / "examples" / "sandbox_24w"


def test_routing_providers_graphhopper_osrm_and_sqlite_cache(tmp_path: Path) -> None:
    """使用 httpx.MockTransport 验证 GraphHopper(含无 /matrix 回落)、OSRM 与 SQLite OD 缓存命中。"""
    gh_calls = {"route": 0, "matrix": 0, "nearest": 0}
    gh_route_params: list[dict[str, str]] = []

    def _gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/info":
            return httpx.Response(200, json={"profiles": [{"name": "truck"}, {"name": "car"}]})
        if path == "/nearest":
            gh_calls["nearest"] += 1
            return httpx.Response(200, json={"coordinates": [121.481, 31.235]})
        if path == "/matrix":
            gh_calls["matrix"] += 1
            # 模拟开源自托管 GraphHopper 不带付费 /matrix 端点
            return httpx.Response(404, json={"message": "Matrix API not enabled"})
        if path == "/route":
            gh_calls["route"] += 1
            gh_route_params.append(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "paths": [
                        {
                            "distance": 128500.0,
                            "time": 7_200_000,
                            "points": {"coordinates": [[121.47, 31.23], [120.9, 31.4], [120.58, 31.3]]},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    osrm_calls = {"table": 0, "route": 0}

    def _osrm_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/nearest/v1/driving/"):
            return httpx.Response(200, json={"code": "Ok", "waypoints": [{"location": [121.48, 31.23]}]})
        if path.startswith("/route/v1/driving/"):
            osrm_calls["route"] += 1
            return httpx.Response(
                200,
                json={
                    "code": "Ok",
                    "routes": [
                        {
                            "distance": 100000.0,
                            "duration": 3600.0,
                            "geometry": {"coordinates": [[121.47, 31.23], [120.58, 31.3]]},
                        }
                    ],
                },
            )
        if path.startswith("/table/v1/driving/"):
            osrm_calls["table"] += 1
            return httpx.Response(
                200,
                json={
                    "code": "Ok",
                    "distances": [[100000.0, 200000.0]],
                    "durations": [[3600.0, 7200.0]],
                },
            )
        return httpx.Response(404)

    gh = GraphHopperProvider(transport=httpx.MockTransport(_gh_handler))
    osrm = OsrmProvider(transport=httpx.MockTransport(_osrm_handler))
    cache_db = tmp_path / "routing_cache.sqlite"
    svc = CachedRoutingService(cache_db_path=cache_db, graphhopper=gh, osrm=osrm)

    status = svc.get_status()
    assert status["active_provider"] == "graphhopper"

    # 1. GraphHopper /nearest 路网吸附
    slat, slon, snapped = svc.nearest_road(31.23, 121.47, profile="truck", mode="graphhopper")
    assert snapped is True
    assert (round(slat, 3), round(slon, 3)) == (31.235, 121.481)

    # 2. 首次矩阵查询（/matrix 404 回落 /route），随后同坐标二次查询必须全量命中缓存（0 次额外 HTTP）
    pts_a = [(31.23, 121.47)]
    pts_b = [(31.30, 120.58), (32.06, 118.79)]
    mat1 = svc.get_matrix(pts_a, pts_b, profile="truck", mode="graphhopper")
    assert mat1.provider == "graphhopper"
    assert mat1.cache_misses == 2
    assert gh_calls["matrix"] == 1
    assert gh_calls["route"] == 2
    assert all(p["profile"] == "truck" and p["ch.disable"] == "true" for p in gh_route_params)
    assert mat1.distances_km[0][0] == pytest.approx(128.5)
    assert mat1.durations_hours[0][0] == pytest.approx(2.0)
    assert mat1.actual_profile == "truck"
    assert mat1.matrix_fallback == "route_per_od"
    assert mat1.matrix_fallback_reason == "HTTP 404: /matrix 不可用"
    assert mat1.route_requests == 2

    mat2 = svc.get_matrix(pts_a, pts_b, profile="truck", mode="graphhopper")
    assert mat2.cache_hits == 2
    assert mat2.cache_misses == 0
    assert gh_calls["route"] == 2  # 零额外网络调用
    route_meta = svc.routing_metadata("truck", "graphhopper")
    assert route_meta["cache_hits"] == 2
    assert route_meta["cache_misses"] == 2
    assert route_meta["actual_profile"] == "truck"
    assert route_meta["matrix_fallback_count"] == 1
    assert route_meta["matrix_fallback_route_requests"] == 2
    assert route_meta["routing_options_version"] == "graphhopper-defaults-v1"

    other_map_svc = CachedRoutingService(
        cache_db_path=cache_db,
        graphhopper=gh,
        osrm=osrm,
        cache_namespace="another-map-snapshot",
    )
    other_map = other_map_svc.get_matrix(pts_a, pts_b, profile="truck", mode="graphhopper")
    assert other_map.cache_misses == 2
    assert gh_calls["route"] == 4

    # 3. 含几何折线查询（先存几何，再查命中缓存返回 polyline）
    r_poly = svc.get_route(pts_a[0], pts_b[0], profile="truck", mode="graphhopper", include_geometry=True)
    assert r_poly.geometry is not None and len(r_poly.geometry) == 3
    assert r_poly.actual_profile == "truck"
    r_poly_cached = svc.get_route(pts_a[0], pts_b[0], profile="truck", mode="graphhopper", include_geometry=True)
    assert r_poly_cached.from_cache is True
    assert r_poly_cached.geometry == r_poly.geometry

    van_route = gh.route(pts_a[0], pts_b[0], profile="van", include_geometry=False)
    assert van_route.actual_profile == "car"
    assert gh_route_params[-1]["profile"] == "car"

    # 4. OSRM /table 与 truck 耗时折算
    omat = svc.get_matrix(pts_a, pts_b, profile="truck", mode="osrm")
    assert omat.provider == "osrm"
    assert omat.distances_km[0][0] == pytest.approx(100.0)
    assert omat.durations_hours[0][0] == pytest.approx(1.15)  # 1.0h * 1.15 truck scale

    # 5. 无容器连接时静默降级至 Haversine 球面兜底
    down_svc = CachedRoutingService(
        cache_db_path=tmp_path / "down_cache.sqlite",
        graphhopper=GraphHopperProvider("http://127.0.0.1:19991", health_timeout=0.1),
        osrm=OsrmProvider("http://127.0.0.1:19992", health_timeout=0.1),
    )
    hmat = down_svc.get_matrix(pts_a, pts_b, profile="truck", mode="auto")
    assert hmat.provider == "haversine"
    assert hmat.distances_km[0][0] > 50.0

    strict_svc = CachedRoutingService(
        graphhopper=GraphHopperProvider("http://127.0.0.1:19991", health_timeout=0.1),
        osrm=OsrmProvider("http://127.0.0.1:19992", health_timeout=0.1),
        require_real_road=True,
    )
    with pytest.raises(httpx.HTTPError):
        strict_svc.get_matrix(pts_a, pts_b, profile="truck", mode="auto")
    with pytest.raises(ValueError, match="占位坐标"):
        strict_svc.get_route((0.0, 0.0), pts_b[0], profile="truck")

    attempted_profiles: list[str] = []

    def _truck_unavailable(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/info":
            return httpx.Response(200, json={"profiles": [{"name": "car"}]})
        if request.url.path == "/matrix":
            return httpx.Response(404)
        if request.url.path == "/route":
            attempted_profiles.append(request.url.params.get("profile", ""))
            if request.url.params.get("profile") == "truck":
                return httpx.Response(400, json={"message": "unknown profile"})
            return httpx.Response(200, json={"paths": [{"distance": 1000, "time": 1000}]})
        return httpx.Response(404)

    strict_profile_svc = CachedRoutingService(
        graphhopper=GraphHopperProvider(transport=httpx.MockTransport(_truck_unavailable)),
        require_real_road=True,
    )
    with pytest.raises(httpx.HTTPStatusError):
        strict_profile_svc.get_matrix(pts_a, pts_b[:1], profile="truck")
    assert attempted_profiles == ["truck"]

    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/matrix":
            return httpx.Response(404)
        if request.url.path == "/route":
            raise httpx.ReadTimeout("simulated route timeout", request=request)
        return httpx.Response(200, json={"status": "ok"})

    timeout_svc = CachedRoutingService(
        graphhopper=GraphHopperProvider(transport=httpx.MockTransport(_timeout_handler)),
        require_real_road=True,
    )
    with pytest.raises(httpx.ReadTimeout):
        timeout_svc.get_matrix(pts_a, pts_b[:1], profile="truck")

    def _matrix_server_error(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/matrix":
            return httpx.Response(500, json={"message": "server error"})
        raise AssertionError("HTTP 500 must not silently trigger route-per-OD fallback")

    server_error_svc = CachedRoutingService(
        graphhopper=GraphHopperProvider(transport=httpx.MockTransport(_matrix_server_error)),
        require_real_road=True,
    )
    with pytest.raises(httpx.HTTPStatusError):
        server_error_svc.get_matrix(pts_a, pts_b[:1], profile="truck")

    bounded_provider = GraphHopperProvider(
        transport=httpx.MockTransport(_gh_handler), max_route_fallback_ods=1
    )
    with pytest.raises(RuntimeError, match="超过上限 1"):
        bounded_provider.matrix(pts_a, pts_b, profile="truck")


def _build_two_cluster_gfa_bundle(tmp_path: Path) -> CaseBundle:
    """构造京津（北）+ 长三角（南）双极点闭式 GFA 测试网络。"""
    sites = pd.DataFrame(
        [
            {"site_id": "DC_SH_EXIST", "site_name": "上海现状仓", "site_type": "DC", "latitude": 31.23, "longitude": 121.47, "timezone": "Asia/Shanghai"},
            {"site_id": "C_SH_1", "site_name": "上海浦东客", "site_type": "CUSTOMER", "latitude": 31.20, "longitude": 121.60, "timezone": "Asia/Shanghai"},
            {"site_id": "C_SH_2", "site_name": "苏州工业客", "site_type": "CUSTOMER", "latitude": 31.30, "longitude": 120.62, "timezone": "Asia/Shanghai"},
            {"site_id": "C_BJ_1", "site_name": "北京朝阳客", "site_type": "CUSTOMER", "latitude": 39.92, "longitude": 116.45, "timezone": "Asia/Shanghai"},
            {"site_id": "C_BJ_2", "site_name": "廊坊华北客", "site_type": "CUSTOMER", "latitude": 39.54, "longitude": 116.68, "timezone": "Asia/Shanghai"},
        ]
    )
    products = pd.DataFrame(
        [{"sku_id": "FG_1", "sku_name": "标品", "product_family": "FG", "base_unit": "pcs", "unit_weight_kg": 100.0, "unit_volume_m3": 0.2, "units_per_pallet": 10.0, "unit_value": 200.0}]
    )
    demand_orders = pd.DataFrame(
        [
            {"trace_id": "T1", "customer_id": "C_SH_1", "sku_id": "FG_1", "order_qty": 1000.0, "order_created_at": "2027-01-05T08:00:00", "customer_due_at": "2027-01-06T18:00:00"},
            {"trace_id": "T2", "customer_id": "C_SH_2", "sku_id": "FG_1", "order_qty": 1000.0, "order_created_at": "2027-01-05T08:00:00", "customer_due_at": "2027-01-06T18:00:00"},
            {"trace_id": "T3", "customer_id": "C_BJ_1", "sku_id": "FG_1", "order_qty": 1000.0, "order_created_at": "2027-01-05T08:00:00", "customer_due_at": "2027-01-06T18:00:00"},
            {"trace_id": "T4", "customer_id": "C_BJ_2", "sku_id": "FG_1", "order_qty": 1000.0, "order_created_at": "2027-01-05T08:00:00", "customer_due_at": "2027-01-06T18:00:00"},
        ]
    )
    empty_df = pd.DataFrame()
    return CaseBundle(
        manifest=CaseManifest(case_id="gfa_two_cluster", description="Two Cluster GFA", horizon_start=datetime(2027, 1, 1), horizon_weeks=52),
        case_dir=tmp_path,
        scenario_id="baseline",
        scenario_description="Two Cluster Closed-Form GFA",
        sites=sites,
        products=products,
        bom=empty_df,
        supplier_catalog=empty_df,
        production_lines=empty_df,
        changeover_matrix=empty_df,
        transport_lanes=empty_df,
        inventory_policies=empty_df,
        sourcing_rules=empty_df,
        fleets=empty_df,
        demand_orders=demand_orders,
        events=empty_df,
        facility_expenses=empty_df,
    )


def test_gfa_closed_form_two_cluster_and_service_radius(tmp_path: Path) -> None:
    """验证 GFA 双集群 p-Median 单调降本、4h 服务半径最少选址 2 仓及棕地增仓保留现状仓。"""
    bundle = _build_two_cluster_gfa_bundle(tmp_path)
    rsvc = CachedRoutingService(cache_db_path=tmp_path / "gfa_cache.sqlite")

    res_k1 = run_greenfield_analysis(
        bundle,
        config=GfaConfig(mode="fixed_k", k_facilities=1, solver_preference="AUTO"),
        routing_service=rsvc,
    )
    res_k2 = run_greenfield_analysis(
        bundle,
        config=GfaConfig(mode="fixed_k", k_facilities=2, solver_preference="AUTO"),
        routing_service=rsvc,
    )
    assert res_k1.summary["facilities_count"] == 1
    assert res_k2.summary["facilities_count"] == 2
    assert res_k2.summary["weighted_avg_distance_km"] < 65.0
    assert res_k2.summary["annual_transport_cost_cny"] < res_k1.summary["annual_transport_cost_cny"] * 0.25

    # 服务半径 Set-Cover：4h 全覆盖至少需南北各设 1 仓（= 2 仓）
    res_cov = run_greenfield_analysis(
        bundle,
        config=GfaConfig(mode="service_radius", max_service_hours=4.0, min_demand_coverage_pct=100.0),
        routing_service=rsvc,
    )
    assert res_cov.summary["facilities_count"] == 2
    assert res_cov.summary["coverage_8h_pct"] == pytest.approx(100.0)

    # 棕地增仓：强制保留 DC_SH_EXIST 并新增 1 仓，新增仓必落在北方京津集群（lat > 37）
    res_brown = run_greenfield_analysis(
        bundle,
        config=GfaConfig(mode="fixed_k", include_existing_dcs=True, new_facilities_count=1),
        routing_service=rsvc,
    )
    fac_ids = {f["facility_id"]: f for f in res_brown.facilities}
    assert "DC_SH_EXIST" in fac_ids
    new_facs = [f for f in res_brown.facilities if not f["is_existing"]]
    assert len(new_facs) == 1
    assert new_facs[0]["latitude"] > 37.0


def test_gfa_k_sweep_monotonicity_on_sandbox(tmp_path: Path) -> None:
    """验证 sandbox_24w 上 GFA K=1..4 扫描满足运费单调下降、建仓费单调上升且仅推荐唯一最优 K。"""
    bundle = load_case_scenario(SANDBOX_CASE, "baseline")
    rsvc = CachedRoutingService(cache_db_path=tmp_path / "sb_gfa.sqlite")
    sweep = run_gfa_k_sweep(bundle, config=GfaConfig(), k_min=1, k_max=4, routing_service=rsvc)
    assert len(sweep) == 4
    for idx in range(1, len(sweep)):
        assert sweep[idx]["annual_transport_cost_cny"] <= sweep[idx - 1]["annual_transport_cost_cny"] + 1e-3
        assert sweep[idx]["annual_facility_cost_cny"] > sweep[idx - 1]["annual_facility_cost_cny"]
        assert sweep[idx]["coverage_8h_pct"] >= 0.0 and sweep[idx]["coverage_8h_pct"] <= 100.0
    assert sum(1 for s in sweep if s["recommended"]) == 1


def test_lastmile_vrp_with_routing_service(tmp_path: Path) -> None:
    """验证末端 CVRPTW 求解器接入 CachedRoutingService OD 矩阵可端到端求解。"""
    bundle, _ = _build_micro_3node_2period_bundle(tmp_path / "vrp_case")
    fast_res = run_fast_loop(bundle, run_id="vrp_route_test", max_iters=1)

    class RoutingSpy:
        matrix_calls = 0
        route_calls = 0

        def get_matrix(self, origins, dests, profile="van", mode="auto"):
            self.matrix_calls += 1
            return SimpleNamespace(
                distances_km=[[0.0 if o == d else 10.0 for d in dests] for o in origins],
                durations_hours=[[0.0 if o == d else 0.25 for d in dests] for o in origins],
                provider="test-road",
                profile=profile,
                actual_profile="car",
            )

        def get_route(self, origin, dest, profile="truck", mode="auto", include_geometry=False):
            self.route_calls += 1
            return SimpleNamespace(
                distance_km=20.0,
                duration_hours=0.5,
                provider="test-road",
                profile=profile,
                actual_profile="truck",
            )

        def routing_metadata(self, profile, mode="auto"):
            actual = "car" if profile == "van" else profile
            return {
                "provider": "test-road",
                "requested_profile": profile,
                "actual_profile": actual,
                "map_snapshot": "test-snapshot",
                "strict_real_road": True,
                "cache_hits": 0,
                "cache_misses": 0,
            }

    spy = RoutingSpy()
    main_result = run_fast_loop(bundle, run_id="orchestrator_route_test", max_iters=1, routing_service=spy)
    assert spy.matrix_calls > 0
    assert spy.route_calls > 0
    assert main_result.summary["routing"]["lastmile"]["actual_profile"] == "car"

    rsvc = CachedRoutingService(cache_db_path=tmp_path / "vrp_cache.sqlite")
    vrp_res = solve_lastmile_vrp_and_gates(
        bundle=bundle,
        run_id="vrp_route_test",
        orders_trace_df=fast_res.orders_trace_df,
        interplant_flows_df=fast_res.interplant_flows_df,
        routing_service=rsvc,
    )
    assert not vrp_res.routes_df.empty
    assert vrp_res.summary["total_distance_km"] > 0.0


def test_routing_and_gfa_api_endpoints(tmp_path: Path) -> None:
    """端到端验证 /api/routing/status、/od-matrix（含入库保护 CSV）、/gfa 与 /analytics/gis 扩展字段。"""
    case_copy = tmp_path / "sandbox_copy"
    shutil.copytree(SANDBOX_CASE, case_copy)
    orig_lanes_csv = (case_copy / "base" / "transport_lanes_and_rates.csv").read_text(encoding="utf-8")

    db_path = tmp_path / "project.sqlite"
    sync_case_to_db(case_copy, db_path, scenario_names=["baseline"])

    cfg = AppConfig(
        root_dir=tmp_path,
        cases_dir=tmp_path,
        project_db=db_path,
        runs_dir=tmp_path / "runs",
        exports_dir=tmp_path / "exports",
        ui_dist_dir=tmp_path / "ui_dist_missing",
        auto_bootstrap=False,
        routing_cache_db=tmp_path / "api_routing_cache.sqlite",
    )
    app = create_app(cfg)

    with TestClient(app) as client:
        st_resp = client.get("/api/routing/status")
        assert st_resp.status_code == 200
        st_data = st_resp.json()
        assert {p["id"] for p in st_data["providers"]} == {"graphhopper", "osrm", "haversine"}

        od_preview = client.post(
            "/api/routing/od-matrix",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "routing_mode": "auto",
                "apply_to_scenario": False,
            },
        )
        assert od_preview.status_code == 200
        od_data = od_preview.json()
        assert od_data["lanes_evaluated"] > 0
        assert od_data["applied"] is False

        od_apply = client.post(
            "/api/routing/od-matrix",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "routing_mode": "auto",
                "apply_to_scenario": True,
                "write_back_csv": False,
            },
        )
        assert od_apply.status_code == 200
        assert od_apply.json()["applied"] is True
        # 默认不回写磁盘 CSV，同时 DB 中已保存校准后距离
        assert (case_copy / "base" / "transport_lanes_and_rates.csv").read_text(encoding="utf-8") == orig_lanes_csv
        reloaded = load_bundle_from_db(db_path, "sandbox_24w", "Anylo_Sandbox_24W_SIM")
        first_lane = od_apply.json()["rows"][0]
        matched = reloaded.transport_lanes[reloaded.transport_lanes["lane_id"] == first_lane["lane_id"]]
        assert float(matched.iloc[0]["distance_km"]) == pytest.approx(first_lane["new_distance_km"], abs=0.05)

        # P3.3 运行前输入硬门禁：OD 校准写库后重新确认输入版本
        ok = client.post("/api/projects/sandbox_24w/scenarios/Anylo_Sandbox_24W_SIM/confirm")
        assert ok.status_code == 200, ok.text

        gfa_resp = client.post(
            "/api/routing/gfa",
            json={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "mode": "fixed_k",
                "k_facilities": 2,
                "run_k_sweep": True,
                "k_min": 1,
                "k_max": 4,
            },
        )
        assert gfa_resp.status_code == 200
        gfa_body = gfa_resp.json()
        assert gfa_body["result"]["summary"]["facilities_count"] == 2
        assert len(gfa_body["k_sweep"]) == 4

        gis_resp = client.get(
            "/api/analytics/gis",
            params={
                "project_id": "sandbox_24w",
                "scenario_id": "Anylo_Sandbox_24W_SIM",
                "routing_mode": "auto",
                "include_polylines": "true",
            },
        )
        assert gis_resp.status_code == 200
        gis_body = gis_resp.json()
        assert "routing_backend" in gis_body
        assert len(gis_body["arcs"]) > 0
        assert gis_body["arcs"][0]["route_coords"] is not None
        assert gis_body["arcs"][0]["route_status"] == "available"
        assert gis_body["route_geometry_summary"]["available"] >= 1
