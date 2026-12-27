"""真实路网引擎适配器（GraphHopper / OSRM / 球面曲折兜底）与 SQLite 持久化 OD 缓存服务。"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from engine.etl.clustering import haversine_km

RoutingProfile = Literal["truck", "car", "van"]
RoutingBackendName = Literal["auto", "graphhopper", "osrm", "haversine"]


class RoutingProviderUnavailableError(RuntimeError):
    """调用方**显式指定**真实路网后端但服务不可达（fail-closed，绝不静默降级到球面近似）。"""

    def __init__(self, provider: str, reason: str) -> None:
        self.provider = provider
        self.reason = reason
        super().__init__(f"指定的真实路网后端 {provider} 不可达：{reason}")


def _is_loopback(base_url: str) -> bool:
    """判断目标地址是否为本机回环（``127.0.0.0/8`` / ``localhost`` / ``::1``）。"""
    host = (urlparse(base_url).hostname or "").strip().lower()
    return host in {"localhost", "::1"} or host.startswith("127.")


@dataclass
class RouteResult:
    """单条起讫点路径查询结果。"""

    distance_km: float
    duration_hours: float
    provider: str
    profile: str
    geometry: list[tuple[float, float]] | None = None
    from_cache: bool = False
    actual_profile: str | None = None
    #: auto 模式下允许回退时显式附带的降级告警（显式指定后端时不会降级，而是抛异常）
    degradation_warning: str | None = None


@dataclass
class MatrixResult:
    """批量 OD 距离与耗时矩阵结果。"""

    distances_km: list[list[float]]
    durations_hours: list[list[float]]
    provider: str
    profile: str
    cache_hits: int = 0
    cache_misses: int = 0
    actual_profile: str | None = None
    matrix_fallback: str | None = None
    matrix_fallback_reason: str | None = None
    route_requests: int = 0
    #: auto 模式下允许回退时显式附带的降级告警（显式指定后端时不会降级，而是抛异常）
    degradation_warning: str | None = None


@dataclass
class ProviderStatus:
    """路网服务探活状态。"""

    id: str
    label_zh: str
    available: bool
    base_url: str | None
    profiles: list[str]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label_zh": self.label_zh,
            "available": self.available,
            "base_url": self.base_url,
            "profiles": self.profiles,
            "reason": self.reason,
        }


class HaversineFallbackProvider:
    """零网络/零容器环境下的球面大圆距 × 曲折系数估算兜底后端。"""

    name = "haversine"

    def __init__(
        self,
        speed_kmh_by_profile: dict[str, float] | None = None,
        circuity_by_profile: dict[str, float] | None = None,
    ) -> None:
        self.speed_kmh = speed_kmh_by_profile or {"truck": 55.0, "van": 60.0, "car": 68.0}
        self.circuity = circuity_by_profile or {"truck": 1.25, "van": 1.22, "car": 1.18}

    def health_check(self) -> ProviderStatus:
        return ProviderStatus(
            id="haversine",
            label_zh="球面距×曲折系数（离线内置兜底）",
            available=True,
            base_url=None,
            profiles=["truck", "van", "car"],
            reason="就绪（无需外部容器，按 1.25 曲折系数估算）",
        )

    def route(
        self,
        origin: tuple[float, float],
        dest: tuple[float, float],
        profile: RoutingProfile = "truck",
        include_geometry: bool = True,
    ) -> RouteResult:
        lat1, lon1 = origin
        lat2, lon2 = dest
        if abs(lat1 - lat2) < 1e-6 and abs(lon1 - lon2) < 1e-6:
            return RouteResult(
                distance_km=0.0,
                duration_hours=0.0,
                provider=self.name,
                profile=profile,
                geometry=[(lat1, lon1), (lat2, lon2)] if include_geometry else None,
            )
        circ = float(self.circuity.get(profile, 1.25))
        spd = max(10.0, float(self.speed_kmh.get(profile, 55.0)))
        dkm = max(0.05, haversine_km(lat1, lon1, lat2, lon2) * circ)
        hrs = dkm / spd
        return RouteResult(
            distance_km=round(dkm, 3),
            duration_hours=round(hrs, 4),
            provider=self.name,
            profile=profile,
            geometry=[(lat1, lon1), (lat2, lon2)] if include_geometry else None,
        )

    def matrix(
        self,
        origins: list[tuple[float, float]],
        dests: list[tuple[float, float]],
        profile: RoutingProfile = "truck",
    ) -> MatrixResult:
        n_o, n_d = len(origins), len(dests)
        dists: list[list[float]] = [[0.0] * n_d for _ in range(n_o)]
        durs: list[list[float]] = [[0.0] * n_d for _ in range(n_o)]
        for i, orig in enumerate(origins):
            for j, dst in enumerate(dests):
                rr = self.route(orig, dst, profile=profile, include_geometry=False)
                dists[i][j] = rr.distance_km
                durs[i][j] = rr.duration_hours
        return MatrixResult(
            distances_km=dists,
            durations_hours=durs,
            provider=self.name,
            profile=profile,
        )

    def nearest_road(
        self,
        lat: float,
        lon: float,
        profile: RoutingProfile = "truck",
    ) -> tuple[float, float, bool]:
        _ = profile
        return float(lat), float(lon), False


class GraphHopperProvider:
    """GraphHopper + OSM 真实公路路网适配器（自动兼容 OSS 无 /matrix 端点场景）。"""

    name = "graphhopper"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8989",
        api_key: str | None = None,
        timeout: float = 10.0,
        health_timeout: float = 0.8,
        transport: httpx.BaseTransport | None = None,
        max_route_fallback_ods: int = 4096,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = float(timeout)
        self.health_timeout = float(health_timeout)
        self.transport = transport
        self.max_route_fallback_ods = int(max_route_fallback_ods)

    def _client(self, timeout_s: float) -> httpx.Client:
        kwargs: dict[str, Any] = {"base_url": self.base_url, "timeout": timeout_s}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        if _is_loopback(self.base_url):
            # 本机回环不走系统环境变量代理，避免本机开代理软件时健康检查被代理拦截（502）
            kwargs["trust_env"] = False
        return httpx.Client(**kwargs)

    def _map_profile(self, profile: RoutingProfile) -> str:
        # GraphHopper 9 deployment has car and truck profiles; vans use the
        # explicitly documented car profile until a dedicated van model exists.
        return {"van": "car", "car": "car", "truck": "truck"}[profile]

    def health_check(self) -> ProviderStatus:
        try:
            with self._client(self.health_timeout) as cli:
                resp = cli.get("/health")
                if resp.status_code == 200:
                    profiles = ["truck", "car"]
                    info_resp = cli.get("/info")
                    if info_resp.status_code == 200:
                        data = info_resp.json()
                        raw_profs = data.get("profiles") or []
                        if isinstance(raw_profs, list) and raw_profs:
                            profiles = [str(p.get("name", p)) if isinstance(p, dict) else str(p) for p in raw_profs]
                    return ProviderStatus(
                        id="graphhopper",
                        label_zh="GraphHopper + OSM 真实路网",
                        available=True,
                        base_url=self.base_url,
                        profiles=profiles,
                        reason="就绪",
                    )
                return ProviderStatus(
                    id="graphhopper",
                    label_zh="GraphHopper + OSM 真实路网",
                    available=False,
                    base_url=self.base_url,
                    profiles=[],
                    reason=f"HTTP {resp.status_code}",
                )
        except Exception as exc:  # noqa: BLE001
            return ProviderStatus(
                id="graphhopper",
                label_zh="GraphHopper + OSM 真实路网",
                available=False,
                base_url=self.base_url,
                profiles=[],
                reason=f"未连接 ({type(exc).__name__})",
            )

    def route(
        self,
        origin: tuple[float, float],
        dest: tuple[float, float],
        profile: RoutingProfile = "truck",
        include_geometry: bool = True,
    ) -> RouteResult:
        lat1, lon1 = origin
        lat2, lon2 = dest
        if abs(lat1 - lat2) < 1e-6 and abs(lon1 - lon2) < 1e-6:
            return RouteResult(
                distance_km=0.0,
                duration_hours=0.0,
                provider=self.name,
                profile=profile,
                geometry=[(lat1, lon1), (lat2, lon2)] if include_geometry else None,
            )

        gh_prof = self._map_profile(profile)
        with self._client(self.timeout) as cli:
            for cand_prof in (gh_prof,):
                params: list[tuple[str, str]] = [
                    ("point", f"{lat1},{lon1}"),
                    ("point", f"{lat2},{lon2}"),
                    ("profile", cand_prof),
                    ("points_encoded", "false"),
                    ("calc_points", "true" if include_geometry else "false"),
                    ("instructions", "false"),
                ]
                if self.api_key:
                    params.append(("key", self.api_key))
                if cand_prof == "truck":
                    params.append(("ch.disable", "true"))
                resp = cli.get("/route", params=params)
                resp.raise_for_status()
                payload = resp.json()
                paths = payload.get("paths") or []
                if not paths:
                    raise RuntimeError("GraphHopper /route 未返回有效路径")
                p0 = paths[0]
                dist_km = round(float(p0["distance"]) / 1000.0, 3)
                dur_h = round(float(p0["time"]) / 3_600_000.0, 4)
                geom: list[tuple[float, float]] | None = None
                if include_geometry:
                    raw_coords = ((p0.get("points") or {}).get("coordinates")) or []
                    if raw_coords:
                        geom = [(float(pt[1]), float(pt[0])) for pt in raw_coords]
                return RouteResult(
                    distance_km=dist_km,
                    duration_hours=dur_h,
                    provider=self.name,
                    profile=profile,
                    geometry=geom,
                    actual_profile=cand_prof,
                )
        raise RuntimeError("GraphHopper /route 请求失败")

    def matrix(
        self,
        origins: list[tuple[float, float]],
        dests: list[tuple[float, float]],
        profile: RoutingProfile = "truck",
    ) -> MatrixResult:
        n_o, n_d = len(origins), len(dests)
        if n_o == 0 or n_d == 0:
            return MatrixResult([], [], provider=self.name, profile=profile)

        gh_prof = self._map_profile(profile)
        body = {
            "from_points": [[lon, lat] for lat, lon in origins],
            "to_points": [[lon, lat] for lat, lon in dests],
            "out_arrays": ["distances", "times"],
            "profile": gh_prof,
        }
        fallback_reason: str | None = None
        try:
            with self._client(self.timeout) as cli:
                params = {"key": self.api_key} if self.api_key else None
                resp = cli.post("/matrix", json=body, params=params)
                if resp.status_code == 200:
                    data = resp.json()
                    raw_d = data.get("distances")
                    raw_t = data.get("times")
                    if raw_d and raw_t:
                        dists = [[round(float(v) / 1000.0, 3) for v in row] for row in raw_d]
                        durs = [[round(float(v) / 3600.0, 4) for v in row] for row in raw_t]
                        return MatrixResult(
                            distances_km=dists,
                            durations_hours=durs,
                            provider=self.name,
                            profile=profile,
                            actual_profile=gh_prof,
                        )
                    raise RuntimeError("GraphHopper /matrix 返回空矩阵")
                if resp.status_code not in {404, 405, 501}:
                    resp.raise_for_status()
                fallback_reason = f"HTTP {resp.status_code}: /matrix 不可用"
        except (httpx.TimeoutException, httpx.TransportError):
            raise

        # OSS GraphHopper 通常没有矩阵端点；只在明确不支持时逐 OD 查询。
        route_request_count = n_o * n_d
        if route_request_count > self.max_route_fallback_ods:
            raise RuntimeError(
                f"GraphHopper /matrix 不可用，逐 OD 回退需要 {route_request_count} 次请求，"
                f"超过上限 {self.max_route_fallback_ods}"
            )
        dists = [[0.0] * n_d for _ in range(n_o)]
        durs = [[0.0] * n_d for _ in range(n_o)]
        for i, orig in enumerate(origins):
            for j, dst in enumerate(dests):
                rr = self.route(orig, dst, profile=profile, include_geometry=False)
                dists[i][j] = rr.distance_km
                durs[i][j] = rr.duration_hours
        return MatrixResult(
            distances_km=dists,
            durations_hours=durs,
            provider=self.name,
            profile=profile,
            actual_profile=gh_prof,
            matrix_fallback="route_per_od",
            matrix_fallback_reason=fallback_reason,
            route_requests=route_request_count,
        )

    def nearest_road(
        self,
        lat: float,
        lon: float,
        profile: RoutingProfile = "truck",
    ) -> tuple[float, float, bool]:
        _ = profile
        try:
            with self._client(self.health_timeout) as cli:
                params: dict[str, str] = {"point": f"{lat},{lon}"}
                if self.api_key:
                    params["key"] = self.api_key
                resp = cli.get("/nearest", params=params)
                if resp.status_code == 200:
                    data = resp.json()
                    pts = data.get("coordinates") or []
                    if isinstance(pts, list) and len(pts) >= 2:
                        # GraphHopper /nearest 返回 [lon, lat]
                        return float(pts[1]), float(pts[0]), True
        except Exception:  # noqa: BLE001
            pass
        return float(lat), float(lon), False


class OsrmProvider:
    """OSRM 开源公路路网适配器。"""

    name = "osrm"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:5000",
        timeout: float = 10.0,
        health_timeout: float = 0.8,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.health_timeout = float(health_timeout)
        self.transport = transport

    def _client(self, timeout_s: float) -> httpx.Client:
        kwargs: dict[str, Any] = {"base_url": self.base_url, "timeout": timeout_s}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        if _is_loopback(self.base_url):
            # 本机回环不走系统环境变量代理，避免本机开代理软件时健康检查被代理拦截（502）
            kwargs["trust_env"] = False
        return httpx.Client(**kwargs)

    def _duration_scale(self, profile: RoutingProfile) -> float:
        return 1.15 if profile == "truck" else (1.06 if profile == "van" else 1.0)

    def health_check(self) -> ProviderStatus:
        try:
            with self._client(self.health_timeout) as cli:
                resp = cli.get("/nearest/v1/driving/121.4737,31.2304")
                if resp.status_code == 200:
                    return ProviderStatus(
                        id="osrm",
                        label_zh="OSRM 公路路网引擎",
                        available=True,
                        base_url=self.base_url,
                        profiles=["car", "truck", "van"],
                        reason="就绪",
                    )
                return ProviderStatus(
                    id="osrm",
                    label_zh="OSRM 公路路网引擎",
                    available=False,
                    base_url=self.base_url,
                    profiles=[],
                    reason=f"HTTP {resp.status_code}",
                )
        except Exception as exc:  # noqa: BLE001
            return ProviderStatus(
                id="osrm",
                label_zh="OSRM 公路路网引擎",
                available=False,
                base_url=self.base_url,
                profiles=[],
                reason=f"未连接 ({type(exc).__name__})",
            )

    def route(
        self,
        origin: tuple[float, float],
        dest: tuple[float, float],
        profile: RoutingProfile = "truck",
        include_geometry: bool = True,
    ) -> RouteResult:
        lat1, lon1 = origin
        lat2, lon2 = dest
        if abs(lat1 - lat2) < 1e-6 and abs(lon1 - lon2) < 1e-6:
            return RouteResult(
                distance_km=0.0,
                duration_hours=0.0,
                provider=self.name,
                profile=profile,
                geometry=[(lat1, lon1), (lat2, lon2)] if include_geometry else None,
            )
        with self._client(self.timeout) as cli:
            overview = "simplified" if include_geometry else "false"
            resp = cli.get(
                f"/route/v1/driving/{lon1},{lat1};{lon2},{lat2}",
                params={"overview": overview, "geometries": "geojson"},
            )
            resp.raise_for_status()
            payload = resp.json()
            routes = payload.get("routes") or []
            if not routes:
                raise RuntimeError("OSRM /route 未返回有效路径")
            r0 = routes[0]
            dist_km = round(float(r0["distance"]) / 1000.0, 3)
            dur_h = round(float(r0["duration"]) * self._duration_scale(profile) / 3600.0, 4)
            geom: list[tuple[float, float]] | None = None
            if include_geometry:
                raw_coords = ((r0.get("geometry") or {}).get("coordinates")) or []
                if raw_coords:
                    geom = [(float(pt[1]), float(pt[0])) for pt in raw_coords]
            return RouteResult(
                distance_km=dist_km,
                duration_hours=dur_h,
                provider=self.name,
                profile=profile,
                geometry=geom,
            )

    def matrix(
        self,
        origins: list[tuple[float, float]],
        dests: list[tuple[float, float]],
        profile: RoutingProfile = "truck",
    ) -> MatrixResult:
        n_o, n_d = len(origins), len(dests)
        if n_o == 0 or n_d == 0:
            return MatrixResult([], [], provider=self.name, profile=profile)
        all_pts = [*origins, *dests]
        coord_str = ";".join(f"{lon},{lat}" for lat, lon in all_pts)
        sources = ";".join(str(i) for i in range(n_o))
        dests_idx = ";".join(str(n_o + j) for j in range(n_d))
        scale = self._duration_scale(profile)
        with self._client(self.timeout) as cli:
            resp = cli.get(
                f"/table/v1/driving/{coord_str}",
                params={
                    "sources": sources,
                    "destinations": dests_idx,
                    "annotations": "distance,duration",
                },
            )
            resp.raise_for_status()
            data = resp.json()
            raw_d = data.get("distances") or []
            raw_t = data.get("durations") or []
            dists = [[round(float(v or 0.0) / 1000.0, 3) for v in row] for row in raw_d]
            durs = [[round(float(v or 0.0) * scale / 3600.0, 4) for v in row] for row in raw_t]
            return MatrixResult(
                distances_km=dists,
                durations_hours=durs,
                provider=self.name,
                profile=profile,
            )

    def nearest_road(
        self,
        lat: float,
        lon: float,
        profile: RoutingProfile = "truck",
    ) -> tuple[float, float, bool]:
        _ = profile
        try:
            with self._client(self.health_timeout) as cli:
                resp = cli.get(f"/nearest/v1/driving/{lon},{lat}")
                if resp.status_code == 200:
                    wps = resp.json().get("waypoints") or []
                    if wps and "location" in wps[0]:
                        loc = wps[0]["location"]
                        return float(loc[1]), float(loc[0]), True
        except Exception:  # noqa: BLE001
            pass
        return float(lat), float(lon), False


class CachedRoutingService:
    """带 SQLite OD 持久化缓存的多后端路网协调服务。"""

    def __init__(
        self,
        cache_db_path: Path | str | None = None,
        graphhopper: GraphHopperProvider | None = None,
        osrm: OsrmProvider | None = None,
        fallback: HaversineFallbackProvider | None = None,
        require_real_road: bool = False,
        cache_namespace: str = "default",
    ) -> None:
        self.cache_db_path = Path(cache_db_path) if cache_db_path is not None else None
        self.graphhopper = graphhopper or GraphHopperProvider()
        self.osrm = osrm or OsrmProvider()
        self.fallback = fallback or HaversineFallbackProvider()
        self.require_real_road = bool(require_real_road)
        self.cache_namespace = str(cache_namespace or "default")
        self._cache_hits = 0
        self._cache_misses = 0
        self._matrix_fallback_count = 0
        self._matrix_fallback_route_requests = 0
        self._last_matrix_fallback_reason: str | None = None
        if self.cache_db_path is not None:
            self._init_db()

    def _init_db(self) -> None:
        assert self.cache_db_path is not None
        self.cache_db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.cache_db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS od_cache (
                    provider TEXT NOT NULL,
                    profile TEXT NOT NULL,
                    o_lat REAL NOT NULL,
                    o_lon REAL NOT NULL,
                    d_lat REAL NOT NULL,
                    d_lon REAL NOT NULL,
                    distance_km REAL NOT NULL,
                    duration_hours REAL NOT NULL,
                    geometry_json TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (provider, profile, o_lat, o_lon, d_lat, d_lon)
                )
                """
            )
            conn.commit()

    def _key(self, lat: float, lon: float) -> tuple[float, float]:
        return round(float(lat), 4), round(float(lon), 4)

    def _cache_provider_key(self, provider_name: str) -> str:
        return f"{provider_name}|{self.cache_namespace}"

    def _lookup_cache(
        self,
        provider_name: str,
        profile: str,
        orig: tuple[float, float],
        dest: tuple[float, float],
        need_geometry: bool = False,
    ) -> RouteResult | None:
        if self.cache_db_path is None or not self.cache_db_path.exists():
            return None
        ol, og = self._key(*orig)
        dl, dg = self._key(*dest)
        with sqlite3.connect(self.cache_db_path) as conn:
            row = conn.execute(
                """
                SELECT distance_km, duration_hours, geometry_json
                FROM od_cache
                WHERE provider = ? AND profile = ?
                  AND o_lat = ? AND o_lon = ? AND d_lat = ? AND d_lon = ?
                """,
                (provider_name, profile, ol, og, dl, dg),
            ).fetchone()
        if row is None:
            return None
        geom: list[tuple[float, float]] | None = None
        if need_geometry:
            if row[2] is None:
                return None
            raw_geom = json.loads(row[2])
            geom = [(float(p[0]), float(p[1])) for p in raw_geom]
        return RouteResult(
            distance_km=float(row[0]),
            duration_hours=float(row[1]),
            provider=provider_name.split("|", 1)[0],
            profile=profile,
            geometry=geom,
            from_cache=True,
        )

    def _save_cache_rows(
        self,
        provider_name: str,
        profile: str,
        items: list[tuple[tuple[float, float], tuple[float, float], float, float, list[tuple[float, float]] | None]],
    ) -> None:
        if self.cache_db_path is None or not items:
            return
        now = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(self.cache_db_path) as conn:
            for orig, dst, dkm, dhr, geom in items:
                ol, og = self._key(*orig)
                dl, dg = self._key(*dst)
                gjson = json.dumps([[round(p[0], 5), round(p[1], 5)] for p in geom]) if geom else None
                conn.execute(
                    """
                    INSERT INTO od_cache (provider, profile, o_lat, o_lon, d_lat, d_lon, distance_km, duration_hours, geometry_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(provider, profile, o_lat, o_lon, d_lat, d_lon)
                    DO UPDATE SET
                        distance_km = excluded.distance_km,
                        duration_hours = excluded.duration_hours,
                        geometry_json = COALESCE(excluded.geometry_json, od_cache.geometry_json),
                        updated_at = excluded.updated_at
                    """,
                    (provider_name, profile, ol, og, dl, dg, float(dkm), float(dhr), gjson, now),
                )
            conn.commit()

    def cache_count(self) -> int:
        if self.cache_db_path is None or not self.cache_db_path.exists():
            return 0
        with sqlite3.connect(self.cache_db_path) as conn:
            row = conn.execute("SELECT COUNT(*) FROM od_cache").fetchone()
        return int(row[0]) if row else 0

    def routing_metadata(self, profile: RoutingProfile, mode: RoutingBackendName = "auto") -> dict[str, Any]:
        provider = self.resolve_provider(mode)
        actual_profile = (
            provider._map_profile(profile)
            if isinstance(provider, GraphHopperProvider)
            else ("driving" if isinstance(provider, OsrmProvider) else profile)
        )
        return {
            "provider": provider.name,
            "requested_profile": profile,
            "actual_profile": actual_profile,
            "map_snapshot": self.cache_namespace,
            "strict_real_road": self.require_real_road,
            "cache_hits": self._cache_hits,
            "cache_misses": self._cache_misses,
            "matrix_fallback_count": self._matrix_fallback_count,
            "matrix_fallback_route_requests": self._matrix_fallback_route_requests,
            "last_matrix_fallback_reason": self._last_matrix_fallback_reason,
            "routing_options_version": "graphhopper-defaults-v1",
        }

    def get_status(self) -> dict[str, Any]:
        gh_st = self.graphhopper.health_check()
        osrm_st = self.osrm.health_check()
        hav_st = self.fallback.health_check()
        if gh_st.available:
            active = "graphhopper"
        elif osrm_st.available:
            active = "osrm"
        else:
            active = "haversine"
        return {
            "active_provider": active,
            "providers": [gh_st.to_dict(), osrm_st.to_dict(), hav_st.to_dict()],
            "cache_entries": self.cache_count(),
            "cache_db_path": str(self.cache_db_path) if self.cache_db_path else None,
        }

    def resolve_provider(self, mode: RoutingBackendName = "auto") -> GraphHopperProvider | OsrmProvider | HaversineFallbackProvider:
        if self.require_real_road:
            if mode in {"auto", "graphhopper"}:
                # In strict mode, let the actual route request be the health probe.
                # This avoids two extra HTTP calls per OD while still failing closed.
                return self.graphhopper
            if mode == "osrm":
                raise RuntimeError("严格模式不接受 OSRM driving profile 代表 truck/van 车型")
            raise RuntimeError("严格路由模式禁止使用 Haversine 近似")
        if mode == "haversine":
            return self.fallback
        if mode == "graphhopper":
            status = self.graphhopper.health_check()
            if status.available:
                return self.graphhopper
            # 调用方显式指定真实路网：fail-closed，绝不静默降级到球面近似
            raise RoutingProviderUnavailableError("graphhopper", status.reason or "健康检查未通过")
        if mode == "osrm":
            status = self.osrm.health_check()
            if status.available:
                return self.osrm
            raise RoutingProviderUnavailableError("osrm", status.reason or "健康检查未通过")
        # auto：允许回退到球面近似，但结果中必须显式附降级告警（见 get_route / get_matrix）
        if self.graphhopper.health_check().available:
            return self.graphhopper
        if self.osrm.health_check().available:
            return self.osrm
        return self.fallback

    @staticmethod
    def _validate_coords(points: list[tuple[float, float]]) -> None:
        for lat, lon in points:
            try:
                lat_value, lon_value = float(lat), float(lon)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"路由坐标必须为数值: {(lat, lon)}") from exc
            if not math.isfinite(lat_value) or not math.isfinite(lon_value):
                raise ValueError("路由坐标必须为有限数值")
            if not -90 <= lat_value <= 90 or not -180 <= lon_value <= 180:
                raise ValueError(f"路由坐标超出 WGS84 范围: {(lat, lon)}")
            if lat_value == 0.0 and lon_value == 0.0:
                raise ValueError("拒绝使用占位坐标 (0, 0) 进行路由")

    def get_route(
        self,
        origin: tuple[float, float],
        dest: tuple[float, float],
        profile: RoutingProfile = "truck",
        mode: RoutingBackendName = "auto",
        include_geometry: bool = True,
    ) -> RouteResult:
        self._validate_coords([origin, dest])
        provider = self.resolve_provider(mode)
        if provider.name != "haversine":
            if self.cache_db_path is not None:
                cached = self._lookup_cache(self._cache_provider_key(provider.name), profile, origin, dest, need_geometry=include_geometry)
                if cached is not None:
                    self._cache_hits += 1
                    cached.actual_profile = provider._map_profile(profile) if isinstance(provider, GraphHopperProvider) else "driving"
                    return cached
                self._cache_misses += 1
        try:
            res = provider.route(origin, dest, profile=profile, include_geometry=include_geometry)
        except Exception as exc:  # noqa: BLE001
            if provider.name == "haversine" or self.require_real_road:
                raise
            if mode != "auto":
                # 调用方显式指定真实路网：fail-closed，绝不静默降级到球面近似
                raise RoutingProviderUnavailableError(
                    provider.name, f"{type(exc).__name__}: {exc}"
                ) from exc
            res = self.fallback.route(origin, dest, profile=profile, include_geometry=include_geometry)
            res.degradation_warning = (
                f"真实路网后端 {provider.name} 请求失败，已降级为球面近似（Haversine）："
                f"{type(exc).__name__}: {exc}"
            )
        if res.provider == "haversine" and mode == "auto" and not self.require_real_road:
            res.degradation_warning = (
                res.degradation_warning
                or "未探测到可用的真实路网后端（GraphHopper / OSRM 均不可达），已降级为球面近似（Haversine）"
            )
        if res.provider != "haversine":
            self._save_cache_rows(
                self._cache_provider_key(res.provider),
                profile,
                [(origin, dest, res.distance_km, res.duration_hours, res.geometry)],
            )
        if res.actual_profile is None:
            res.actual_profile = provider._map_profile(profile) if isinstance(provider, GraphHopperProvider) else ("driving" if isinstance(provider, OsrmProvider) else profile)
        return res

    def get_matrix(
        self,
        origins: list[tuple[float, float]],
        dests: list[tuple[float, float]],
        profile: RoutingProfile = "truck",
        mode: RoutingBackendName = "auto",
    ) -> MatrixResult:
        self._validate_coords([*origins, *dests])
        n_o, n_d = len(origins), len(dests)
        if n_o == 0 or n_d == 0:
            return MatrixResult([], [], provider="haversine", profile=profile)

        provider = self.resolve_provider(mode)
        if provider.name == "haversine":
            result = self.fallback.matrix(origins, dests, profile=profile)
            if mode == "auto" and not self.require_real_road:
                result.degradation_warning = (
                    "未探测到可用的真实路网后端（GraphHopper / OSRM 均不可达），已降级为球面近似（Haversine）"
                )
            return result

        dists = [[0.0] * n_d for _ in range(n_o)]
        durs = [[0.0] * n_d for _ in range(n_o)]
        missing_pairs: list[tuple[int, int]] = []
        hits = 0

        for i, orig in enumerate(origins):
            for j, dst in enumerate(dests):
                if abs(orig[0] - dst[0]) < 1e-6 and abs(orig[1] - dst[1]) < 1e-6:
                    dists[i][j] = 0.0
                    durs[i][j] = 0.0
                    continue
                cached = self._lookup_cache(self._cache_provider_key(provider.name), profile, orig, dst, need_geometry=False)
                if cached is not None:
                    dists[i][j] = cached.distance_km
                    durs[i][j] = cached.duration_hours
                    hits += 1
                    self._cache_hits += 1
                else:
                    missing_pairs.append((i, j))

        if self.cache_db_path is not None:
            self._cache_misses += len(missing_pairs)

        if not missing_pairs:
            return MatrixResult(
                distances_km=dists,
                durations_hours=durs,
                provider=provider.name,
                profile=profile,
                cache_hits=hits,
                cache_misses=0,
                actual_profile=provider._map_profile(profile) if isinstance(provider, GraphHopperProvider) else "driving",
            )

        miss_o_idx = sorted({i for i, _ in missing_pairs})
        miss_d_idx = sorted({j for _, j in missing_pairs})
        sub_o = [origins[i] for i in miss_o_idx]
        sub_d = [dests[j] for j in miss_d_idx]

        degradation_warning: str | None = None
        try:
            sub_mat = provider.matrix(sub_o, sub_d, profile=profile)
            used_provider = sub_mat.provider
            if sub_mat.matrix_fallback is not None:
                self._matrix_fallback_count += 1
                self._matrix_fallback_route_requests += sub_mat.route_requests
                self._last_matrix_fallback_reason = sub_mat.matrix_fallback_reason
        except Exception as exc:  # noqa: BLE001
            if self.require_real_road:
                raise
            if mode != "auto":
                # 调用方显式指定真实路网：fail-closed，绝不静默降级到球面近似
                raise RoutingProviderUnavailableError(
                    provider.name, f"{type(exc).__name__}: {exc}"
                ) from exc
            sub_mat = self.fallback.matrix(sub_o, sub_d, profile=profile)
            used_provider = sub_mat.provider
            degradation_warning = (
                f"真实路网后端 {provider.name} 请求失败，已降级为球面近似（Haversine）："
                f"{type(exc).__name__}: {exc}"
            )

        o_pos = {orig_i: sub_i for sub_i, orig_i in enumerate(miss_o_idx)}
        d_pos = {dst_j: sub_j for sub_j, dst_j in enumerate(miss_d_idx)}
        to_save: list[tuple[tuple[float, float], tuple[float, float], float, float, list[tuple[float, float]] | None]] = []
        for i, j in missing_pairs:
            si, sj = o_pos[i], d_pos[j]
            dkm = sub_mat.distances_km[si][sj]
            dhr = sub_mat.durations_hours[si][sj]
            dists[i][j] = dkm
            durs[i][j] = dhr
            to_save.append((origins[i], dests[j], dkm, dhr, None))

        if used_provider != "haversine":
            self._save_cache_rows(self._cache_provider_key(used_provider), profile, to_save)

        return MatrixResult(
            distances_km=dists,
            durations_hours=durs,
            provider=used_provider,
            profile=profile,
            cache_hits=hits,
            cache_misses=len(missing_pairs),
            actual_profile=getattr(sub_mat, "actual_profile", None) or (provider._map_profile(profile) if isinstance(provider, GraphHopperProvider) else "driving"),
            matrix_fallback=sub_mat.matrix_fallback,
            matrix_fallback_reason=sub_mat.matrix_fallback_reason,
            route_requests=sub_mat.route_requests,
            degradation_warning=degradation_warning,
        )

    def nearest_road(
        self,
        lat: float,
        lon: float,
        profile: RoutingProfile = "truck",
        mode: RoutingBackendName = "auto",
    ) -> tuple[float, float, bool]:
        provider = self.resolve_provider(mode)
        return provider.nearest_road(lat, lon, profile=profile)
