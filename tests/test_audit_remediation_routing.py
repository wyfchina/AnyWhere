"""第三方独立审计修复 v1 / v2 单测：P1-3 显式真实路网禁止静默降级 + 本机回环免走系统代理。

覆盖口径（全部为**新增**用例，不改动任何既有断言）：

* 调用方显式指定 ``mode="graphhopper"`` / ``mode="osrm"`` 且目标服务不可达时，
  一律 fail-closed 抛 ``RoutingProviderUnavailableError``，绝不静默回退到 Haversine；
* 显式模式下「健康检查通过但真实请求失败」同样 fail-closed；
* ``mode="auto"`` 且 ``require_real_road=False`` 时允许回退，但结果必须附中文降级告警；
* GraphHopper / OSRM 访问本机回环地址时 HTTP 客户端 ``trust_env=False``，
  不受 ``HTTP_PROXY`` / ``HTTPS_PROXY`` 环境变量干扰（远端后端仍按原口径走系统代理）；
* ``/api/v1/headless/gfa/apply`` 显式 ``routing_mode="graphhopper"`` 且不可达时返回 503，
  绝不以 haversine 返回 200 并写库。

v2（第二轮独立复验遗留项 P1-3「自动回退降级告警透传」）新增端点级 A / B / C 场景：

* 场景 A：存在代理环境变量 + 回环 mock GraphHopper 可达 → 两个端点均 200、
  ``routing_provider="graphhopper"``、``degradation_warning`` 为 ``None``；
* 场景 B：显式 ``routing_mode="graphhopper"`` 且不可达 → ``dry_run=false`` 返回 503
  ``ROUTING_PROVIDER_UNAVAILABLE``，且 ``sites`` / ``site_facility_options`` 零写入；
* 场景 C：``routing_mode="auto"`` 且不可达 → ``dry_run=true`` 与 ``dry_run=false``
  两条路径均 200、``routing_provider="haversine"``、``degradation_warning`` 非空；
* SDK 回环 ``base_url`` 在 ``HTTP_PROXY`` / ``HTTPS_PROXY`` 下不受代理干扰。
"""

from __future__ import annotations

import json
import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import HTTPException

from engine.routing import (
    CachedRoutingService,
    GraphHopperProvider,
    OsrmProvider,
    RoutingProviderUnavailableError,
)
from engine.storage.repository import load_bundle_from_db, load_no_scenario_table
from tests.headless_support import (
    make_case_copy,
    make_project_config,
    prepare_project,
    sync_and_confirm,
)

ORIGIN = (31.20, 121.40)
DEST = (31.30, 121.50)


def _service(handler) -> CachedRoutingService:
    transport = httpx.MockTransport(handler)
    return CachedRoutingService(
        cache_db_path=None,
        graphhopper=GraphHopperProvider(base_url="http://127.0.0.1:8989", transport=transport),
        osrm=OsrmProvider(base_url="http://127.0.0.1:5000", transport=transport),
    )


def _down(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(502, json={"message": "bad gateway"})


def _gh_healthy_but_route_fails(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/health":
        return httpx.Response(200, json={})
    if path == "/info":
        return httpx.Response(200, json={"profiles": [{"name": "truck"}, {"name": "car"}]})
    return httpx.Response(500, json={"message": "route failed"})


def _gh_healthy(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/health":
        return httpx.Response(200, json={})
    if path == "/info":
        return httpx.Response(200, json={"profiles": [{"name": "truck"}, {"name": "car"}]})
    if path == "/route":
        return httpx.Response(
            200,
            json={
                "paths": [
                    {
                        "distance": 12000.0,
                        "time": 1_800_000.0,
                        "points": {"coordinates": [[121.40, 31.20], [121.50, 31.30]]},
                    }
                ]
            },
        )
    return httpx.Response(404, json={"message": path})


# ---------------------------------------------------------------------------
# 显式指定真实路网：不可达一律 fail-closed
# ---------------------------------------------------------------------------


def test_p13_explicit_graphhopper_unreachable_fails_closed() -> None:
    service = _service(_down)

    with pytest.raises(RoutingProviderUnavailableError) as exc:
        service.resolve_provider("graphhopper")
    assert exc.value.provider == "graphhopper"

    with pytest.raises(RoutingProviderUnavailableError):
        service.get_route(ORIGIN, DEST, mode="graphhopper")
    with pytest.raises(RoutingProviderUnavailableError):
        service.get_matrix([ORIGIN], [DEST], mode="graphhopper")


def test_p13_explicit_osrm_unreachable_fails_closed() -> None:
    service = _service(_down)

    with pytest.raises(RoutingProviderUnavailableError) as exc:
        service.resolve_provider("osrm")
    assert exc.value.provider == "osrm"

    with pytest.raises(RoutingProviderUnavailableError):
        service.get_route(ORIGIN, DEST, mode="osrm")
    with pytest.raises(RoutingProviderUnavailableError):
        service.get_matrix([ORIGIN], [DEST], mode="osrm")


def test_p13_explicit_mode_request_failure_fails_closed() -> None:
    """健康检查通过但真实请求失败：显式模式仍 fail-closed，绝不回退球面近似。"""
    service = _service(_gh_healthy_but_route_fails)

    assert service.resolve_provider("graphhopper").name == "graphhopper"
    with pytest.raises(RoutingProviderUnavailableError):
        service.get_route(ORIGIN, DEST, mode="graphhopper")
    with pytest.raises(RoutingProviderUnavailableError):
        service.get_matrix([ORIGIN], [DEST], mode="graphhopper")


def test_p13_explicit_mode_success_has_no_degradation_warning() -> None:
    service = _service(_gh_healthy)

    route = service.get_route(ORIGIN, DEST, mode="graphhopper")
    assert route.provider == "graphhopper"
    assert route.degradation_warning is None


# ---------------------------------------------------------------------------
# auto 非严格模式：允许回退，但必须显式附降级告警
# ---------------------------------------------------------------------------


def test_p13_auto_fallback_carries_degradation_warning() -> None:
    service = _service(_down)

    route = service.get_route(ORIGIN, DEST, mode="auto")
    assert route.provider == "haversine"
    assert route.degradation_warning
    assert "降级" in route.degradation_warning

    matrix = service.get_matrix([ORIGIN], [DEST], mode="auto")
    assert matrix.provider == "haversine"
    assert matrix.degradation_warning
    assert "降级" in matrix.degradation_warning


def test_p13_auto_with_available_backend_has_no_warning() -> None:
    service = _service(_gh_healthy)

    route = service.get_route(ORIGIN, DEST, mode="auto")
    assert route.provider == "graphhopper"
    assert route.degradation_warning is None


# ---------------------------------------------------------------------------
# 本机回环免走系统环境变量代理
# ---------------------------------------------------------------------------


def test_p13_loopback_clients_ignore_env_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9")

    for provider in (
        GraphHopperProvider(base_url="http://127.0.0.1:8989"),
        GraphHopperProvider(base_url="http://localhost:8989"),
        OsrmProvider(base_url="http://127.0.0.1:5000"),
        OsrmProvider(base_url="http://[::1]:5000"),
    ):
        client = provider._client(1.0)  # noqa: SLF001 - 审计口径即为客户端构造参数
        assert client.trust_env is False
        assert not getattr(client, "_mounts", {})  # 未挂载任何环境变量代理
        client.close()


def test_p13_remote_backend_still_uses_env_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """远端后端不受影响（不改变既有行为）。"""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    client = GraphHopperProvider(base_url="https://routing.example.com")._client(1.0)  # noqa: SLF001
    assert client.trust_env is True
    client.close()


# ---------------------------------------------------------------------------
# /api/v1/headless/gfa/apply：显式真实路网不可达 → 503，且绝不写库
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def gfa_project(tmp_path_factory: pytest.TempPathFactory) -> Any:
    base = tmp_path_factory.mktemp("audit_gfa_apply")
    case_dir = make_case_copy(base / "case_src")
    return prepare_project(case_dir, base)


def test_p13_headless_gfa_apply_explicit_graphhopper_returns_503(gfa_project: Any) -> None:
    from web.api.routers.headless import gfa_apply_body

    cfg, project_id, scenario_id = gfa_project
    before = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    sites_before = list(before.sites["site_id"])
    lanes_before = before.transport_lanes.copy()

    with pytest.raises(HTTPException) as exc:
        gfa_apply_body(
            cfg,
            {
                "gfa": {"k_facilities": 1, "routing_mode": "graphhopper"},
                # 指向本机一个必然无监听的端口：健康检查立即失败
                "graphhopper_url": "http://127.0.0.1:1",
                "dry_run": False,
            },
            project_id=project_id,
            scenario_id=scenario_id,
        )

    assert exc.value.status_code == 503
    assert exc.value.detail["error"] == "ROUTING_PROVIDER_UNAVAILABLE"
    assert exc.value.detail["provider"] == "graphhopper"

    after = load_bundle_from_db(cfg.project_db, project_id, scenario_id)
    assert list(after.sites["site_id"]) == sites_before  # 绝不写库
    assert after.transport_lanes.equals(lanes_before)


# ---------------------------------------------------------------------------
# v2：P1-3 自动回退降级告警透传（端点级 A / B / C 场景）+ SDK 回环免走系统代理
# ---------------------------------------------------------------------------

HEADLESS_PREFIX = "/api/v1/headless"
#: 本机必然无监听的端口：显式真实路网 / auto 探测均立即失败（避免误连真实后端）
UNREACHABLE_URL = "http://127.0.0.1:1"
#: 指向必然不可达端口的代理环境变量（验证回环地址不被系统代理劫持）
DEAD_PROXY = "http://127.0.0.1:9"


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = math.sin(d_lat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(d_lon / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


class _MockGraphHopperHandler(BaseHTTPRequestHandler):
    """回环 mock GraphHopper：``/health`` + ``/info`` + ``/nearest`` + ``POST /matrix``。"""

    def log_message(self, *args: Any) -> None:
        return  # 静默测试日志

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        if parsed.path == "/info":
            self._send_json(200, {"profiles": [{"name": "truck"}, {"name": "car"}]})
            return
        if parsed.path == "/nearest":
            point = (parse_qs(parsed.query).get("point") or ["0,0"])[0].split(",")
            self._send_json(200, {"coordinates": [float(point[1]), float(point[0])]})
            return
        self._send_json(404, {"message": parsed.path})

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path != "/matrix":
            self._send_json(404, {"message": parsed.path})
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        from_points = body.get("from_points") or []
        to_points = body.get("to_points") or []
        distances: list[list[float]] = []
        times: list[list[float]] = []
        for origin in from_points:
            o_lon, o_lat = float(origin[0]), float(origin[1])
            dist_row: list[float] = []
            time_row: list[float] = []
            for dest in to_points:
                d_lon, d_lat = float(dest[0]), float(dest[1])
                meters = max(500.0, _haversine_meters(o_lat, o_lon, d_lat, d_lon) * 1.25)
                dist_row.append(round(meters, 1))
                time_row.append(round(meters / 16.6667, 1))  # 60 km/h
            distances.append(dist_row)
            times.append(time_row)
        self._send_json(200, {"distances": distances, "times": times})


class _EchoJsonHandler(BaseHTTPRequestHandler):
    """回环 JSON 兜底服务（SDK 单测用）：任意 GET 均返回 200。"""

    def log_message(self, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        raw = json.dumps({"ok": True, "job_id": "JOB_LOOPBACK", "path": urlsplit(self.path).path}).encode(
            "utf-8"
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@contextmanager
def _loopback_server(handler: type[BaseHTTPRequestHandler]) -> Iterator[str]:
    """在回环随机端口起一个真实 HTTP 服务，产出 base_url。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[0], server.server_address[1]
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


@dataclass
class _EndpointApi:
    """已启动 lifespan 的应用上下文（临时工程库，绝不指向 output/project.sqlite）。"""

    client: Any
    cfg: Any
    project_id: str
    scenario_id: str


@pytest.fixture()
def endpoint_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """临时工程库 + 临时案例目录 + 已确认输入版本（回环 TestClient）。"""
    from fastapi.testclient import TestClient

    from web.api.main import create_app

    monkeypatch.delenv("ANYLO_API_TOKENS", raising=False)
    case_dir = make_case_copy(tmp_path / "case_src")
    cfg = make_project_config(case_dir, tmp_path)
    app = create_app(cfg)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        project_id, scenario_id = sync_and_confirm(cfg)
        yield _EndpointApi(client=client, cfg=cfg, project_id=project_id, scenario_id=scenario_id)


def _headless_payload(
    api: _EndpointApi,
    *,
    routing_mode: str,
    graphhopper_url: str,
    osrm_url: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "project_id": api.project_id,
        "scenario_id": api.scenario_id,
        "gfa": {"k_facilities": 1, "routing_mode": routing_mode},
        "graphhopper_url": graphhopper_url,
        "dry_run": dry_run,
    }
    if osrm_url:
        payload["osrm_url"] = osrm_url
    return payload


def _routing_payload(
    api: _EndpointApi,
    *,
    routing_mode: str,
    graphhopper_url: str,
    osrm_url: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "project_id": api.project_id,
        "scenario_id": api.scenario_id,
        "k_facilities": 1,
        "routing_mode": routing_mode,
        "run_k_sweep": False,
        "graphhopper_url": graphhopper_url,
    }
    if osrm_url:
        payload["osrm_url"] = osrm_url
    return payload


def _set_dead_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, DEAD_PROXY)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)


def test_p13_v2_scenario_a_graphhopper_reachable_has_no_warning(
    endpoint_api: _EndpointApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """场景 A：存在代理环境变量 + 回环 mock GraphHopper 可达 → 200 / graphhopper / 告警为 None。"""
    _set_dead_proxy_env(monkeypatch)

    with _loopback_server(_MockGraphHopperHandler) as gh_url:
        applied = endpoint_api.client.post(
            f"{HEADLESS_PREFIX}/gfa/apply",
            json=_headless_payload(endpoint_api, routing_mode="graphhopper", graphhopper_url=gh_url),
        )
        assert applied.status_code == 200, applied.text
        body = applied.json()
        assert body["gfa"]["routing_provider"] == "graphhopper"
        assert body["gfa"]["degradation_warning"] is None
        assert body["degradation_warning"] is None

        routed = endpoint_api.client.post(
            "/api/routing/gfa",
            json=_routing_payload(endpoint_api, routing_mode="graphhopper", graphhopper_url=gh_url),
        )
        assert routed.status_code == 200, routed.text
        payload = routed.json()
        assert payload["result"]["routing_provider"] == "graphhopper"
        assert payload["result"]["degradation_warning"] is None
        assert payload["degradation_warning"] is None


def test_p13_v2_scenario_b_explicit_unreachable_503_and_zero_writes(
    endpoint_api: _EndpointApi,
) -> None:
    """场景 B：显式 graphhopper 且不可达 → dry_run=false 返回 503，且零写入。"""
    sites_before = load_bundle_from_db(endpoint_api.cfg.project_db, endpoint_api.project_id, endpoint_api.scenario_id).sites
    options_before = load_no_scenario_table(
        endpoint_api.cfg.project_db, endpoint_api.project_id, endpoint_api.scenario_id, "site_facility_options"
    )

    applied = endpoint_api.client.post(
        f"{HEADLESS_PREFIX}/gfa/apply",
        json=_headless_payload(
            endpoint_api,
            routing_mode="graphhopper",
            graphhopper_url=UNREACHABLE_URL,
            dry_run=False,
        ),
    )
    assert applied.status_code == 503, applied.text
    detail = applied.json()["detail"]
    assert detail["error"] == "ROUTING_PROVIDER_UNAVAILABLE"
    assert detail["provider"] == "graphhopper"

    routed = endpoint_api.client.post(
        "/api/routing/gfa",
        json=_routing_payload(endpoint_api, routing_mode="graphhopper", graphhopper_url=UNREACHABLE_URL),
    )
    assert routed.status_code == 503, routed.text
    assert routed.json()["detail"]["error"] == "ROUTING_PROVIDER_UNAVAILABLE"

    sites_after = load_bundle_from_db(endpoint_api.cfg.project_db, endpoint_api.project_id, endpoint_api.scenario_id).sites
    options_after = load_no_scenario_table(
        endpoint_api.cfg.project_db, endpoint_api.project_id, endpoint_api.scenario_id, "site_facility_options"
    )
    assert list(sites_after["site_id"]) == list(sites_before["site_id"])  # sites 零写入
    assert sorted(options_after["site_id"].astype(str)) == sorted(options_before["site_id"].astype(str))


def test_p13_v2_scenario_c_auto_fallback_carries_warning(
    endpoint_api: _EndpointApi,
) -> None:
    """场景 C：auto 且不可达 → dry_run 两条路径均 200 / haversine / 降级告警非空。"""
    routed = endpoint_api.client.post(
        "/api/routing/gfa",
        json=_routing_payload(
            endpoint_api,
            routing_mode="auto",
            graphhopper_url=UNREACHABLE_URL,
            osrm_url=UNREACHABLE_URL,
        ),
    )
    assert routed.status_code == 200, routed.text
    routed_payload = routed.json()
    assert routed_payload["result"]["routing_provider"] == "haversine"
    assert routed_payload["result"]["degradation_warning"]
    assert routed_payload["degradation_warning"] == routed_payload["result"]["degradation_warning"]
    assert any("降级" in note for note in routed_payload["result"]["notes"])

    dry = endpoint_api.client.post(
        f"{HEADLESS_PREFIX}/gfa/apply",
        json=_headless_payload(
            endpoint_api,
            routing_mode="auto",
            graphhopper_url=UNREACHABLE_URL,
            osrm_url=UNREACHABLE_URL,
            dry_run=True,
        ),
    )
    assert dry.status_code == 200, dry.text
    dry_body = dry.json()
    assert dry_body["applied"] is False
    assert dry_body["gfa"]["routing_provider"] == "haversine"
    assert dry_body["gfa"]["degradation_warning"]
    assert dry_body["degradation_warning"] == dry_body["gfa"]["degradation_warning"]
    assert any("降级" in note for note in dry_body["gfa"]["notes"])

    applied = endpoint_api.client.post(
        f"{HEADLESS_PREFIX}/gfa/apply",
        json=_headless_payload(
            endpoint_api,
            routing_mode="auto",
            graphhopper_url=UNREACHABLE_URL,
            osrm_url=UNREACHABLE_URL,
            dry_run=False,
        ),
    )
    assert applied.status_code == 200, applied.text
    applied_body = applied.json()
    assert applied_body["applied"] is True
    assert applied_body["gfa"]["routing_provider"] == "haversine"
    assert applied_body["gfa"]["degradation_warning"]
    assert applied_body["degradation_warning"] == applied_body["gfa"]["degradation_warning"]
    assert any("降级" in note for note in applied_body["gfa"]["notes"])


def test_sdk_loopback_base_url_ignores_env_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """SDK 回环 base_url 在 HTTP_PROXY / HTTPS_PROXY 下不受代理干扰（远端口径不变）。"""
    from engine.headless.client import AnyloHeadlessClient

    _set_dead_proxy_env(monkeypatch)

    with _loopback_server(_EchoJsonHandler) as base_url:
        with AnyloHeadlessClient(base_url, timeout=10.0) as client:
            assert client._client.trust_env is False  # noqa: SLF001 - 审计口径即为客户端构造参数
            body = client.get_job("JOB_LOOPBACK")
            assert body["job_id"] == "JOB_LOOPBACK"

    with AnyloHeadlessClient("https://headless.example.com") as remote:
        assert remote._client.trust_env is True  # noqa: SLF001 - 远端仍按原口径走系统代理
