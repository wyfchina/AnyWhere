"""自主绿地选址（GFA）核心求解引擎（连续 Weiszfeld 几何重心 + 精确 p-Median / 时效覆盖 MILP）。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field

from engine.routing.cities import find_nearest_hub_city, select_hub_candidates_in_bbox
from engine.routing.providers import CachedRoutingService, RoutingBackendName, RoutingProfile
from engine.scenario_loader import CaseBundle
from engine.sop.solver_backend import MipModel, SolverOptions, SolverPreference, resolve_solver_backend


class GfaConfig(BaseModel):
    """独立绿地选址（GFA）配置契约。"""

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
    include_route_polylines: bool = False
    seed: int = 42


@dataclass
class GfaResult:
    """单次 GFA 选址求解结果包。"""

    mode: str
    solver_name: str
    solver_status: str
    routing_provider: str
    elapsed_seconds: float
    facilities: list[dict[str, Any]]
    assignments: list[dict[str, Any]]
    service_coverage: list[dict[str, Any]]
    summary: dict[str, Any]
    notes: list[str] = field(default_factory=list)
    degradation_warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "solver_name": self.solver_name,
            "solver_status": self.solver_status,
            "routing_provider": self.routing_provider,
            "elapsed_seconds": self.elapsed_seconds,
            "facilities": self.facilities,
            "assignments": self.assignments,
            "service_coverage": self.service_coverage,
            "summary": self.summary,
            "notes": self.notes,
            "degradation_warning": self.degradation_warning,
        }


def _extract_customer_demands(bundle: CaseBundle) -> list[dict[str, Any]]:
    sites_df = bundle.sites
    cust_sites = sites_df[sites_df["site_type"] == "CUSTOMER"]
    if cust_sites.empty:
        raise ValueError("GFA 选址至少需要 1 个 CUSTOMER 客户节点")

    sku_weight_kg: dict[str, float] = {}
    if not bundle.products.empty:
        for _, pr in bundle.products.iterrows():
            sku_weight_kg[str(pr["sku_id"])] = max(0.05, float(pr.get("unit_weight_kg", 10.0) or 10.0))

    scale_to_year = 52.0 / max(1.0, float(bundle.manifest.horizon_weeks or 24))
    qty_by_cust: dict[str, float] = {}
    tons_by_cust: dict[str, float] = {}

    if not bundle.demand_orders.empty:
        for _, dr in bundle.demand_orders.iterrows():
            cid = str(dr["customer_id"])
            q = float(dr["order_qty"]) * scale_to_year
            w_kg = sku_weight_kg.get(str(dr["sku_id"]), 10.0)
            qty_by_cust[cid] = qty_by_cust.get(cid, 0.0) + q
            tons_by_cust[cid] = tons_by_cust.get(cid, 0.0) + (q * w_kg / 1000.0)

    out: list[dict[str, Any]] = []
    for _, cr in cust_sites.iterrows():
        cid = str(cr["site_id"])
        qty = qty_by_cust.get(cid, 1.0 if bundle.demand_orders.empty else 0.0)
        tons = tons_by_cust.get(cid, qty * 0.01)
        if qty <= 0.0:
            qty = 1.0
            tons = 0.01
        out.append(
            {
                "customer_id": cid,
                "customer_name": str(cr.get("site_name") or cid),
                "city": str(cr.get("city") or ""),
                "latitude": float(cr["latitude"]),
                "longitude": float(cr["longitude"]),
                "annual_qty": round(qty, 2),
                "annual_tons": round(max(0.01, tons), 4),
            }
        )
    return out


def _weiszfeld_centroids(
    points: np.ndarray,
    weights: np.ndarray,
    k: int,
    seed: int = 42,
    max_iters: int = 25,
) -> list[tuple[float, float]]:
    """带加权 K-Means++ 初始化与 Weiszfeld 几何中位数更新的连续选址质心。"""
    n = len(points)
    if n == 0:
        return []
    k_eff = min(max(1, k), n)
    rng = np.random.default_rng(seed)

    # K-Means++ 选初始重心
    centers = [points[int(np.argmax(weights))].copy()]
    while len(centers) < k_eff:
        d2 = np.min(
            np.stack([np.sum((points - c) ** 2, axis=1) for c in centers], axis=1),
            axis=1,
        )
        probs = weights * d2
        tot = float(np.sum(probs))
        if tot <= 1e-12:
            idx = int(rng.integers(0, n))
        else:
            probs = probs / tot
            idx = int(rng.choice(n, p=probs))
        centers.append(points[idx].copy())
    c_arr = np.array(centers, dtype=float)

    for _ in range(max_iters):
        dmat = np.linalg.norm(points[:, None, :] - c_arr[None, :, :], axis=2)
        labels = np.argmin(dmat, axis=1)
        next_c = c_arr.copy()
        for j in range(k_eff):
            mask = labels == j
            if not np.any(mask):
                continue
            pts_j = points[mask]
            wts_j = weights[mask]
            # Weiszfeld 迭代 8 步求欧氏加权几何中位数（抗异常离群点偏置）
            cur = np.average(pts_j, axis=0, weights=wts_j)
            for _ in range(8):
                dists = np.linalg.norm(pts_j - cur, axis=1)
                dists = np.maximum(dists, 1e-5)
                inv_w = wts_j / dists
                cur = np.sum(pts_j * inv_w[:, None], axis=0) / np.sum(inv_w)
            next_c[j] = cur
        if np.max(np.abs(next_c - c_arr)) < 1e-5:
            c_arr = next_c
            break
        c_arr = next_c

    return [(round(float(lat), 5), round(float(lon), 5)) for lat, lon in c_arr]


def _build_candidate_pool(
    bundle: CaseBundle,
    customers: list[dict[str, Any]],
    k_values: list[int],
    routing_service: CachedRoutingService,
    cfg: GfaConfig,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []

    def _too_close(lat: float, lon: float, thresh_deg: float = 0.03) -> bool:
        return any(
            abs(lat - c["latitude"]) < thresh_deg and abs(lon - c["longitude"]) < thresh_deg
            for c in candidates
        )

    # 1. 现有 DC / 越库中心（仅在保留现有仓模式作为强制/优先备选，或供对比参考）
    if cfg.include_existing_dcs:
        for _, dr in bundle.sites[bundle.sites["site_type"].isin(["DC", "CROSS_DOCK"])].iterrows():
            lat, lon = float(dr["latitude"]), float(dr["longitude"])
            city_info, dist_hub = find_nearest_hub_city(lat, lon)
            candidates.append(
                {
                    "candidate_id": str(dr["site_id"]),
                    "label_zh": f"{dr['site_name']}（现状仓）",
                    "source_type": "EXISTING_DC",
                    "is_existing": True,
                    "latitude": lat,
                    "longitude": lon,
                    "nearest_hub_zh": city_info.name_zh,
                    "nearest_hub_km": dist_hub,
                }
            )

    # 2. 多尺度 Weiszfeld 连续几何中位数质心（附路网吸附）
    pts = np.array([[c["latitude"], c["longitude"]] for c in customers], dtype=float)
    wts = np.array([c["annual_tons"] for c in customers], dtype=float)
    centroid_no = 1
    for k_v in sorted(set(k_values)):
        if k_v > len(customers):
            continue
        for clat, clon in _weiszfeld_centroids(pts, wts, k_v, seed=cfg.seed):
            snapped_lat, snapped_lon, _ = routing_service.nearest_road(
                clat,
                clon,
                profile=cfg.profile,
                mode=cfg.routing_mode,
            )
            if _too_close(snapped_lat, snapped_lon, thresh_deg=0.015):
                continue
            city_info, dist_hub = find_nearest_hub_city(snapped_lat, snapped_lon)
            label_loc = city_info.name_zh if dist_hub <= 45.0 else f"{city_info.name_zh}周边"
            candidates.append(
                {
                    "candidate_id": f"GFA_OPT_{centroid_no}",
                    "label_zh": f"{label_loc}重心仓 #{centroid_no}",
                    "source_type": "WEISZFELD_CENTROID",
                    "is_existing": False,
                    "latitude": round(snapped_lat, 5),
                    "longitude": round(snapped_lon, 5),
                    "nearest_hub_zh": city_info.name_zh,
                    "nearest_hub_km": dist_hub,
                }
            )
            centroid_no += 1

    # 3. 客户同址点（兼容客户极少或离散节点聚集场景）
    for cust in customers:
        if not _too_close(cust["latitude"], cust["longitude"], thresh_deg=0.03):
            city_info, dist_hub = find_nearest_hub_city(cust["latitude"], cust["longitude"])
            candidates.append(
                {
                    "candidate_id": f"GFA_SITE_{cust['customer_id']}",
                    "label_zh": f"{cust['city'] or cust['customer_name']}节点仓",
                    "source_type": "CUSTOMER_COLOCATE",
                    "is_existing": False,
                    "latitude": cust["latitude"],
                    "longitude": cust["longitude"],
                    "nearest_hub_zh": city_info.name_zh,
                    "nearest_hub_km": dist_hub,
                }
            )

    # 4. 地理包络框内的标准物流枢纽城市
    lats = [c["latitude"] for c in customers]
    lons = [c["longitude"] for c in customers]
    hub_cities = select_hub_candidates_in_bbox(min(lats), max(lats), min(lons), max(lons), pad_deg=1.5, limit=20)
    for hc in hub_cities:
        if len(candidates) >= 44:
            break
        if _too_close(hc.latitude, hc.longitude, thresh_deg=0.08):
            continue
        candidates.append(
            {
                "candidate_id": f"GFA_HUB_{hc.city_en.upper().replace(' ', '_')}",
                "label_zh": f"{hc.name_zh}枢纽仓",
                "source_type": "HUB_CITY",
                "is_existing": False,
                "latitude": hc.latitude,
                "longitude": hc.longitude,
                "nearest_hub_zh": hc.name_zh,
                "nearest_hub_km": 0.0,
            }
        )

    return candidates


def _solve_gfa_from_matrix(
    cfg: GfaConfig,
    customers: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    dist_mat: list[list[float]],
    dur_mat: list[list[float]],
    routing_provider: str,
    routing_service: CachedRoutingService,
    t0: float,
    degradation_warning: str | None = None,
) -> GfaResult:
    n_cand = len(candidates)
    n_cust = len(customers)
    notes: list[str] = []
    if degradation_warning:
        # 降级告警同时写入 notes，便于已读取 notes 的前端 / 日志自动呈现
        notes.append(f"路网降级告警：{degradation_warning}")

    solver_name, is_mip, solver_warnings = resolve_solver_backend(
        cfg.solver_preference,
        require_mip=True,
    )
    notes.extend(solver_warnings)

    model = MipModel(
        backend_name=solver_name,
        is_mip=is_mip,
        options=SolverOptions(mip_gap=0.001, time_limit_seconds=30.0),
    )

    try:
        obj = model.Objective()
        obj.SetMinimization()

        z_vars: list[Any] = []
        existing_indices = [j for j, c in enumerate(candidates) if c["is_existing"]]
        n_existing = len(existing_indices)

        for j, cand in enumerate(candidates):
            if cand["is_existing"] and cfg.include_existing_dcs:
                zv = model.IntVar(1, 1, f"Z_{j}")
            else:
                zv = model.IntVar(0, 1, f"Z_{j}")
            z_vars.append(zv)

        y_vars: dict[tuple[int, int], Any] = {}
        pair_cost: dict[tuple[int, int], float] = {}
        max_cost_sum = 0.0
        for i, cust in enumerate(customers):
            row_max = 0.0
            for j in range(n_cand):
                c_val = float(cust["annual_tons"]) * float(dist_mat[j][i]) * float(cfg.transport_rate_cny_per_ton_km)
                pair_cost[(j, i)] = c_val
                row_max = max(row_max, c_val)
                yv = model.NumVar(0.0, 1.0, f"Y_{j}_{i}")
                y_vars[(j, i)] = yv
            max_cost_sum += row_max

        # 每个客户全额分配给选定仓库，且只能由已开仓库服务
        for i in range(n_cust):
            ct_assign = model.Constraint(1.0, 1.0, f"ASSIGN_{i}")
            for j in range(n_cand):
                ct_assign.SetCoefficient(y_vars[(j, i)], 1.0)
                ct_link = model.Constraint(-model.infinity(), 0.0, f"LINK_{j}_{i}")
                ct_link.SetCoefficient(y_vars[(j, i)], 1.0)
                ct_link.SetCoefficient(z_vars[j], -1.0)

        if cfg.mode == "fixed_k":
            if cfg.include_existing_dcs and cfg.new_facilities_count is not None:
                target_k = min(n_cand, n_existing + int(cfg.new_facilities_count))
            elif cfg.include_existing_dcs:
                target_k = min(n_cand, max(n_existing, int(cfg.k_facilities)))
            else:
                target_k = min(n_cand, int(cfg.k_facilities))
            ct_k = model.Constraint(float(target_k), float(target_k), "OPEN_K")
            for j in range(n_cand):
                ct_k.SetCoefficient(z_vars[j], 1.0)
            for (j, i), yv in y_vars.items():
                obj.SetCoefficient(yv, pair_cost[(j, i)])
            for j, cand in enumerate(candidates):
                # 极小确定性打破对称：优先现状仓与 Weiszfeld 精确重心
                tie = 0.0 if cand["is_existing"] else (0.01 if cand["source_type"] == "WEISZFELD_CENTROID" else 0.05)
                obj.SetCoefficient(z_vars[j], tie)
        else:
            # service_radius 模式：最少新建设施数量为主目标，最小年化运费为次级目标
            tot_dem = sum(float(c["annual_qty"]) for c in customers)
            achievable_dem = sum(
                float(customers[i]["annual_qty"])
                for i in range(n_cust)
                if any(dur_mat[j][i] <= cfg.max_service_hours + 1e-6 for j in range(n_cand))
            )
            desired_dem = tot_dem * (float(cfg.min_demand_coverage_pct) / 100.0)
            req_dem = min(desired_dem, achievable_dem)
            if achievable_dem < desired_dem - 1e-4:
                notes.append(
                    f"部分偏远客户距离最近候选点超过 {cfg.max_service_hours:.1f}h，"
                    f"已按可达上限 {achievable_dem / max(1e-6, tot_dem) * 100:.1f}% 求解覆盖方案。"
                )

            ct_cov = model.Constraint(req_dem, model.infinity(), "COV_RADIUS")
            for i, cust in enumerate(customers):
                for j in range(n_cand):
                    if dur_mat[j][i] <= cfg.max_service_hours + 1e-6:
                        ct_cov.SetCoefficient(y_vars[(j, i)], float(cust["annual_qty"]))

            for j in range(n_cand):
                obj.SetCoefficient(z_vars[j], 1.0)
            cost_scale = 0.01 / max(1.0, max_cost_sum)
            for (j, i), yv in y_vars.items():
                obj.SetCoefficient(yv, max(1e-9, pair_cost[(j, i)] * cost_scale))

        solver_status = model.Solve()
        if solver_status not in ("OPTIMAL", "FEASIBLE"):
            raise RuntimeError(f"GFA 选址 MILP 未找到可行解: {solver_status}")

        open_indices = [j for j in range(n_cand) if z_vars[j].solution_value() > 0.5]
        assignments: list[dict[str, Any]] = []
        fac_load: dict[int, dict[str, Any]] = {
            j: {
                "customers_served": 0,
                "demand_qty": 0.0,
                "annual_tons": 0.0,
                "transport_cost_cny": 0.0,
                "weighted_dist_num": 0.0,
            }
            for j in open_indices
        }

        weighted_dist_sum = 0.0
        weighted_time_sum = 0.0
        total_tons = 0.0
        total_qty = 0.0
        total_trans_cost = 0.0

        for i, cust in enumerate(customers):
            # 取分配份额最大的主服务仓库（通常精确为 1.0）
            best_j = max(open_indices, key=lambda j: y_vars[(j, i)].solution_value())
            cand = candidates[best_j]
            dkm = float(dist_mat[best_j][i])
            dhr = float(dur_mat[best_j][i])
            tcost = pair_cost[(best_j, i)]

            poly: list[list[float]] | None = None
            if cfg.include_route_polylines and routing_provider != "haversine":
                rr = routing_service.get_route(
                    (cand["latitude"], cand["longitude"]),
                    (cust["latitude"], cust["longitude"]),
                    profile=cfg.profile,
                    mode=cfg.routing_mode,
                    include_geometry=True,
                )
                if rr.geometry:
                    poly = [[round(pt[0], 5), round(pt[1], 5)] for pt in rr.geometry]

            assignments.append(
                {
                    "facility_id": cand["candidate_id"],
                    "facility_label": cand["label_zh"],
                    "facility_coord": [cand["latitude"], cand["longitude"]],
                    "customer_id": cust["customer_id"],
                    "customer_name": cust["customer_name"],
                    "customer_coord": [cust["latitude"], cust["longitude"]],
                    "annual_qty": cust["annual_qty"],
                    "annual_tons": cust["annual_tons"],
                    "distance_km": round(dkm, 2),
                    "transit_hours": round(dhr, 2),
                    "annual_transport_cost_cny": round(tcost, 2),
                    "route_coords": poly,
                }
            )
            fl = fac_load[best_j]
            fl["customers_served"] += 1
            fl["demand_qty"] += cust["annual_qty"]
            fl["annual_tons"] += cust["annual_tons"]
            fl["transport_cost_cny"] += tcost
            fl["weighted_dist_num"] += dkm * cust["annual_tons"]

            weighted_dist_sum += dkm * cust["annual_tons"]
            weighted_time_sum += dhr * cust["annual_tons"]
            total_tons += cust["annual_tons"]
            total_qty += cust["annual_qty"]
            total_trans_cost += tcost
    finally:
        model.close()

    facilities_out: list[dict[str, Any]] = []
    for j in open_indices:
        cand = candidates[j]
        fl = fac_load[j]
        # 仅保留实际分配了客户或现状保留的设施
        if fl["customers_served"] == 0 and not cand["is_existing"]:
            continue
        avg_d = fl["weighted_dist_num"] / max(1e-6, fl["annual_tons"]) if fl["annual_tons"] > 0 else 0.0
        facilities_out.append(
            {
                "facility_id": cand["candidate_id"],
                "label_zh": cand["label_zh"],
                "source_type": cand["source_type"],
                "is_existing": cand["is_existing"],
                "latitude": cand["latitude"],
                "longitude": cand["longitude"],
                "nearest_hub_zh": cand["nearest_hub_zh"],
                "nearest_hub_km": cand["nearest_hub_km"],
                "customers_served": fl["customers_served"],
                "demand_qty": round(fl["demand_qty"], 2),
                "demand_share_pct": round(fl["demand_qty"] / max(1e-6, total_qty) * 100.0, 1),
                "annual_tons": round(fl["annual_tons"], 2),
                "avg_distance_km": round(avg_d, 2),
                "annual_transport_cost_cny": round(fl["transport_cost_cny"], 2),
            }
        )

    facilities_out.sort(key=lambda f: f["demand_qty"], reverse=True)
    new_count = sum(1 for f in facilities_out if not f["is_existing"])
    total_fac_cost = len(facilities_out) * float(cfg.fixed_facility_cost_cny_per_year)
    total_annual_cost = total_trans_cost + total_fac_cost

    # 统计 4h / 8h / 12h / 16h 覆盖率
    service_cov: list[dict[str, Any]] = []
    for hr in (4.0, 8.0, 12.0, 16.0):
        cov_c = sum(1 for a in assignments if a["transit_hours"] <= hr + 1e-6)
        cov_q = sum(a["annual_qty"] for a in assignments if a["transit_hours"] <= hr + 1e-6)
        service_cov.append(
            {
                "hours": hr,
                "customers_covered": cov_c,
                "customers_total": n_cust,
                "customer_coverage_pct": round(cov_c / max(1, n_cust) * 100.0, 2),
                "demand_coverage_pct": round(cov_q / max(1e-6, total_qty) * 100.0, 2),
            }
        )

    cov_8h = next((s["demand_coverage_pct"] for s in service_cov if s["hours"] == 8.0), 0.0)
    elapsed = round(time.monotonic() - t0, 3)

    summary = {
        "mode": cfg.mode,
        "facilities_count": len(facilities_out),
        "new_facilities_count": new_count,
        "existing_facilities_kept": len(facilities_out) - new_count,
        "total_annual_demand_qty": round(total_qty, 2),
        "total_annual_tons": round(total_tons, 2),
        "weighted_avg_distance_km": round(weighted_dist_sum / max(1e-6, total_tons), 2),
        "weighted_avg_transit_hours": round(weighted_time_sum / max(1e-6, total_tons), 2),
        "annual_transport_cost_cny": round(total_trans_cost, 2),
        "annual_facility_cost_cny": round(total_fac_cost, 2),
        "total_annual_cost_cny": round(total_annual_cost, 2),
        "coverage_8h_pct": cov_8h,
        "candidate_pool_size": n_cand,
        "solver_name": solver_name,
        "routing_provider": routing_provider,
    }

    return GfaResult(
        mode=cfg.mode,
        solver_name=solver_name,
        solver_status=solver_status,
        routing_provider=routing_provider,
        elapsed_seconds=elapsed,
        facilities=facilities_out,
        assignments=assignments,
        service_coverage=service_cov,
        summary=summary,
        notes=notes,
        degradation_warning=degradation_warning,
    )


def run_greenfield_analysis(
    bundle: CaseBundle,
    config: GfaConfig | None = None,
    routing_service: CachedRoutingService | None = None,
) -> GfaResult:
    """执行自主绿地选址（p-Median 固定仓数或服务半径最小仓数 MILP）。"""
    t0 = time.monotonic()
    cfg = config or GfaConfig()
    rsvc = routing_service or CachedRoutingService()
    customers = _extract_customer_demands(bundle)
    candidates = _build_candidate_pool(bundle, customers, [cfg.k_facilities], rsvc, cfg)

    orig_coords = [(c["latitude"], c["longitude"]) for c in candidates]
    cust_coords = [(c["latitude"], c["longitude"]) for c in customers]
    mat = rsvc.get_matrix(orig_coords, cust_coords, profile=cfg.profile, mode=cfg.routing_mode)

    return _solve_gfa_from_matrix(
        cfg=cfg,
        customers=customers,
        candidates=candidates,
        dist_mat=mat.distances_km,
        dur_mat=mat.durations_hours,
        routing_provider=mat.provider,
        routing_service=rsvc,
        t0=t0,
        degradation_warning=mat.degradation_warning,
    )


def run_gfa_k_sweep(
    bundle: CaseBundle,
    config: GfaConfig | None = None,
    k_min: int = 1,
    k_max: int = 6,
    routing_service: CachedRoutingService | None = None,
) -> list[dict[str, Any]]:
    """一次测算 OD 矩阵并批量扫描不同仓数 K 的成本与 8h 覆盖率权衡曲线（肘部图）。"""
    base_cfg = config or GfaConfig()
    rsvc = routing_service or CachedRoutingService()
    customers = _extract_customer_demands(bundle)
    max_k = min(max(k_min, k_max), len(customers))
    k_list = list(range(max(1, k_min), max_k + 1))

    candidates = _build_candidate_pool(bundle, customers, k_list, rsvc, base_cfg)
    orig_coords = [(c["latitude"], c["longitude"]) for c in candidates]
    cust_coords = [(c["latitude"], c["longitude"]) for c in customers]
    mat = rsvc.get_matrix(orig_coords, cust_coords, profile=base_cfg.profile, mode=base_cfg.routing_mode)

    sweep_rows: list[dict[str, Any]] = []
    for k_val in k_list:
        t0 = time.monotonic()
        k_cfg = base_cfg.model_copy(
            update={
                "mode": "fixed_k",
                "k_facilities": k_val,
                "new_facilities_count": k_val if base_cfg.include_existing_dcs else None,
                "include_route_polylines": False,
            }
        )
        res = _solve_gfa_from_matrix(
            cfg=k_cfg,
            customers=customers,
            candidates=candidates,
            dist_mat=mat.distances_km,
            dur_mat=mat.durations_hours,
            routing_provider=mat.provider,
            routing_service=rsvc,
            t0=t0,
            degradation_warning=mat.degradation_warning,
        )
        sweep_rows.append(
            {
                "k": res.summary["facilities_count"],
                "annual_transport_cost_cny": res.summary["annual_transport_cost_cny"],
                "annual_facility_cost_cny": res.summary["annual_facility_cost_cny"],
                "total_annual_cost_cny": res.summary["total_annual_cost_cny"],
                "weighted_avg_distance_km": res.summary["weighted_avg_distance_km"],
                "coverage_8h_pct": res.summary["coverage_8h_pct"],
                "recommended": False,
            }
        )

    if sweep_rows:
        best_idx = min(range(len(sweep_rows)), key=lambda idx: sweep_rows[idx]["total_annual_cost_cny"])
        sweep_rows[best_idx]["recommended"] = True
    return sweep_rows
