"""Anylo 真实路网（GraphHopper / OSRM / Haversine 兜底）与自主绿地选址（GFA）引擎包。"""

from engine.routing.cities import (
    LOGISTICS_HUB_CITIES,
    HubCity,
    find_nearest_hub_city,
    select_hub_candidates_in_bbox,
)
from engine.routing.gfa import (
    GfaConfig,
    GfaResult,
    run_gfa_k_sweep,
    run_greenfield_analysis,
)
from engine.routing.providers import (
    CachedRoutingService,
    GraphHopperProvider,
    HaversineFallbackProvider,
    MatrixResult,
    OsrmProvider,
    ProviderStatus,
    RouteResult,
    RoutingBackendName,
    RoutingProfile,
    RoutingProviderUnavailableError,
)

__all__ = [
    "CachedRoutingService",
    "GfaConfig",
    "GfaResult",
    "GraphHopperProvider",
    "HaversineFallbackProvider",
    "HubCity",
    "LOGISTICS_HUB_CITIES",
    "MatrixResult",
    "OsrmProvider",
    "ProviderStatus",
    "RouteResult",
    "RoutingBackendName",
    "RoutingProfile",
    "RoutingProviderUnavailableError",
    "find_nearest_hub_city",
    "run_gfa_k_sweep",
    "run_greenfield_analysis",
    "select_hub_candidates_in_bbox",
]
