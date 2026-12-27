"""第三方独立审计修复 v1 单测：P1-3 显式真实路网禁止静默降级 + 本机回环免走系统代理。

覆盖口径（全部为**新增**用例，不改动任何既有断言）：

* 调用方显式指定 ``mode="graphhopper"`` / ``mode="osrm"`` 且目标服务不可达时，
  一律 fail-closed 抛 ``RoutingProviderUnavailableError``，绝不静默回退到 Haversine；
* 显式模式下「健康检查通过但真实请求失败」同样 fail-closed；
* ``mode="auto"`` 且 ``require_real_road=False`` 时允许回退，但结果必须附中文降级告警；
* GraphHopper / OSRM 访问本机回环地址时 HTTP 客户端 ``trust_env=False``，
  不受 ``HTTP_PROXY`` / ``HTTPS_PROXY`` 环境变量干扰（远端后端仍按原口径走系统代理）；
* ``/api/v1/headless/gfa/apply`` 显式 ``routing_mode="graphhopper"`` 且不可达时返回 503，
  绝不以 haversine 返回 200 并写库。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from engine.routing import (
    CachedRoutingService,
    GraphHopperProvider,
    OsrmProvider,
    RoutingProviderUnavailableError,
)
from engine.storage.repository import load_bundle_from_db
from tests.headless_support import make_case_copy, prepare_project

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
