"""OR-Tools CVRPTW 最后一公里路径优化与多服务台月台排队仿真（零案例硬编码）。"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

import pandas as pd
from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from engine.adapters._calendar import parse_hours_span, resolve_tz, to_aware_dt
from engine.scenario_loader import CaseBundle


@dataclass
class LastmileVrpResult:
    """最后一公里 VRP 与月台排队输出包。"""

    run_id: str
    lastmile_schedule_df: pd.DataFrame
    routes_df: pd.DataFrame
    dc_lead_time_feedback_hours: dict[str, float]
    summary: dict[str, Any]


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """精确球面直线距离（km，对齐 ALX Straight=True）。"""
    r_km = 6371.0088
    phi1, lam1, phi2, lam2 = map(math.radians, (lat1, lon1, lat2, lon2))
    dphi = phi2 - phi1
    dlam = lam2 - lam1
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return 2.0 * r_km * math.asin(min(1.0, math.sqrt(a)))


def _road_distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    return math.hypot((lat1 - lat2) * 111.0, (lon1 - lon2) * 95.0) * 1.25


def _parse_hhmm(raw: str, default_h: int = 17, default_m: int = 0) -> tuple[int, int]:
    text = str(raw or "").strip()
    if ":" in text:
        try:
            hh, mm = text.split(":")[:2]
            return max(0, min(23, int(hh))), max(0, min(59, int(mm)))
        except ValueError:
            pass
    return default_h, default_m


def _solve_wave_cvrptw(
    dc_coord: tuple[float, float],
    stop_coords: list[tuple[float, float]],
    stop_demands_pcs: list[int],
    stop_due_offsets_min: list[int],
    vehicle_cap_pcs: int,
    num_vehicles: int,
    speed_kmh: float,
    max_solve_seconds: int = 2,
    routing_service: Any | None = None,
    routing_mode: str = "auto",
    distance_mode: Literal["road_detour", "straight_geodesic"] = "road_detour",
    stop_service_minutes: float = 10.0,
    first_solution_strategy: str = "PATH_CHEAPEST_ARC",
    enforce_time_windows: bool = False,
) -> tuple[list[list[int]], dict[tuple[tuple[float, float], tuple[float, float]], tuple[float, float]]]:
    """对单个 (DC, 波次) 调用 OR-Tools Routing 求解 CVRPTW，返回每辆车的订单索引列表及路网段缓存。"""
    if not stop_coords:
        return [], {}

    coords = [dc_coord, *stop_coords]
    n_orders = len(stop_coords)
    n_nodes = len(coords)
    demands = [0, *[max(1, d) for d in stop_demands_pcs]]
    cap = max(vehicle_cap_pcs, max(demands) + 1)
    n_veh = max(num_vehicles, int(math.ceil(sum(demands) / cap)) + 2)

    dist_m: list[list[int]] = [[0] * n_nodes for _ in range(n_nodes)]
    time_m: list[list[int]] = [[0] * n_nodes for _ in range(n_nodes)]
    od_lookup: dict[tuple[tuple[float, float], tuple[float, float]], tuple[float, float]] = {}

    if routing_service is not None and distance_mode != "straight_geodesic":
        uniq_coords = list(dict.fromkeys(coords))
        mat = routing_service.get_matrix(uniq_coords, uniq_coords, profile="van", mode=routing_mode)
        u_idx = {pt: idx for idx, pt in enumerate(uniq_coords)}
        for i in range(n_nodes):
            ui = u_idx[coords[i]]
            for j in range(n_nodes):
                if i == j:
                    continue
                uj = u_idx[coords[j]]
                dkm = float(mat.distances_km[ui][uj])
                dmin = max(5.0, float(mat.durations_hours[ui][uj]) * 60.0)
                od_lookup[(coords[i], coords[j])] = (dkm, dmin)
                dist_m[i][j] = max(1, int(round(dkm * 100.0)))
                service_min = int(round(stop_service_minutes)) if i > 0 else 0
                time_m[i][j] = int(round(dmin)) + service_min
    else:
        dist_fn = _haversine_km if distance_mode == "straight_geodesic" else _road_distance_km
        for i in range(n_nodes):
            for j in range(n_nodes):
                if i == j:
                    continue
                dkm = dist_fn(*coords[i], *coords[j])
                dist_m[i][j] = max(1, int(round(dkm * 100.0)))  # 0.01 km 精度
                travel_min_f = (dkm / max(15.0, speed_kmh)) * 60.0
                if distance_mode != "straight_geodesic":
                    travel_min_f = max(5.0, travel_min_f)
                od_lookup[(coords[i], coords[j])] = (dkm, travel_min_f)
                service_min = int(round(stop_service_minutes)) if i > 0 else 0
                time_m[i][j] = max(1, int(round(travel_min_f))) + service_min

    manager = pywrapcp.RoutingIndexManager(n_nodes, n_veh, 0)
    routing = pywrapcp.RoutingModel(manager)

    def dist_cb(from_index: int, to_index: int) -> int:
        return dist_m[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)]

    dist_cb_idx = routing.RegisterTransitCallback(dist_cb)
    routing.SetArcCostEvaluatorOfAllVehicles(dist_cb_idx)

    def demand_cb(from_index: int) -> int:
        return demands[manager.IndexToNode(from_index)]

    demand_cb_idx = routing.RegisterUnaryTransitCallback(demand_cb)
    routing.AddDimensionWithVehicleCapacity(
        demand_cb_idx,
        0,
        [cap] * n_veh,
        True,
        "Capacity",
    )

    def time_cb(from_index: int, to_index: int) -> int:
        return time_m[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)]

    time_cb_idx = routing.RegisterTransitCallback(time_cb)
    routing.AddDimension(
        time_cb_idx,
        120,  # 最大允许等待 2 小时
        4320,  # 单波次最大跨度 72 小时
        True,
        "Time",
    )
    time_dim = routing.GetDimensionOrDie("Time")
    for node_idx in range(1, n_nodes):
        r_idx = manager.NodeToIndex(node_idx)
        due_min = max(30, min(4200, int(stop_due_offsets_min[node_idx - 1])))
        if enforce_time_windows:
            time_dim.CumulVar(r_idx).SetRange(0, due_min)
        else:
            time_dim.SetCumulVarSoftUpperBound(r_idx, due_min, 50)

    params = pywrapcp.DefaultRoutingSearchParameters()
    fs_enum = getattr(
        routing_enums_pb2.FirstSolutionStrategy,
        first_solution_strategy,
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC,
    )
    params.first_solution_strategy = fs_enum
    if n_orders >= 4:
        params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
        params.time_limit.FromMilliseconds(min(max(100, int(max_solve_seconds * 150)), 1000))
        params.solution_limit = 50
    else:
        params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GREEDY_DESCENT
        params.solution_limit = 10
        params.time_limit.FromMilliseconds(50)

    solution = routing.SolveWithParameters(params)
    routes: list[list[int]] = []
    if solution is not None:
        for v in range(n_veh):
            idx = routing.Start(v)
            stops: list[int] = []
            while not routing.IsEnd(idx):
                node = manager.IndexToNode(idx)
                if node > 0:
                    stops.append(node - 1)
                idx = solution.Value(routing.NextVar(idx))
            if stops:
                routes.append(stops)

    if sum(len(r) for r in routes) != n_orders:
        # 极端兜底：按容量贪心切分保证不丢单
        routes = []
        cur: list[int] = []
        cur_load = 0
        for oi in range(n_orders):
            d = demands[oi + 1]
            if cur and cur_load + d > cap:
                routes.append(cur)
                cur = []
                cur_load = 0
            cur.append(oi)
            cur_load += d
        if cur:
            routes.append(cur)

    return routes, od_lookup


def solve_lastmile_vrp_and_gates(
    bundle: CaseBundle,
    run_id: str,
    orders_trace_df: pd.DataFrame,
    interplant_flows_df: pd.DataFrame,
    max_solve_seconds_per_wave: int = 2,
    routing_service: Any | None = None,
    routing_mode: str = "auto",
    distance_mode: Literal["road_detour", "straight_geodesic"] = "road_detour",
    stop_service_minutes: float = 10.0,
    first_solution_strategy: str = "PATH_CHEAPEST_ARC",
    enforce_time_windows: bool = False,
) -> LastmileVrpResult:
    """结合干线到货时间与月台队列，使用 OR-Tools CVRPTW 求解末端配发与多点拼车计划。"""
    tz = resolve_tz(bundle.manifest.timezone)

    site_map = {str(r["site_id"]): r for _, r in bundle.sites.iterrows()}
    site_coords = {sid: (float(r["latitude"]), float(r["longitude"])) for sid, r in site_map.items()}
    avg_upp = float(bundle.products["units_per_pallet"].mean()) if not bundle.products.empty else 30.0

    # 提取末端车辆规格、截单时间与车队数
    dc_vm_info: dict[str, dict[str, Any]] = {}
    for _, lr in bundle.transport_lanes.iterrows():
        org = str(lr["origin_site_id"])
        dst = str(lr["dest_site_id"])
        if org not in site_map or dst not in site_map:
            continue
        if str(site_map[org]["site_type"]) in {"DC", "CROSS_DOCK"} and str(site_map[dst]["site_type"]) == "CUSTOMER":
            dist = max(1.0, float(lr["distance_km"]))
            trs = max(0.25, float(lr["transit_hours"]))
            cap_pcs = max(50.0, float(lr["capacity_pallets"]) * avg_upp)
            vtype = str(lr["vehicle_type"])
            co2_rate = float(bundle.path_co2_per_unit.get(vtype, 0.00025))
            dc_vm_info.setdefault(
                org,
                {
                    "vehicle_type": vtype,
                    "cap_pcs": int(round(cap_pcs)),
                    "speed_kmh": max(20.0, min(80.0, dist / trs)),
                    "cutoff_hhmm": str(lr["cutoff_time_hhmm"]),
                    "co2_rate": co2_rate,
                },
            )

    fleet_qty_by_dc: dict[str, int] = {}
    if not bundle.fleets.empty:
        for _, fr in bundle.fleets.iterrows():
            fid = str(fr["facility_id"])
            fleet_qty_by_dc[fid] = fleet_qty_by_dc.get(fid, 0) + int(round(float(fr["quantity"])))

    # 客户收货窗口与 DC 装卸月台数量
    cust_tw_spans: dict[str, tuple[int, int]] = {}
    dc_gates_heap: dict[str, list[datetime]] = {}
    for sid, sr in site_map.items():
        stype = str(sr["site_type"])
        if stype == "CUSTOMER":
            cust_tw_spans[sid] = parse_hours_span(sr.get("open_hours_json"), ("receiving",), 480, 540)
        elif stype in {"DC", "CROSS_DOCK"}:
            raw_g = sr.get("dock_gates_count")
            g_cnt = max(1, int(raw_g)) if raw_g is not None and not pd.isna(raw_g) else 2
            dc_gates_heap[sid] = [to_aware_dt(bundle.manifest.horizon_start, tz)] * g_cnt

    flow_by_trace = {str(r["trace_id"]): r for r in interplant_flows_df.to_dict("records")}

    # 1. 截单判定与波次聚合
    order_items: list[dict[str, Any]] = []
    for _, tr in orders_trace_df.iterrows():
        tid = str(tr["trace_id"])
        cid = str(tr["customer_id"])
        qty = float(tr["order_qty"])
        due_dt = to_aware_dt(tr["customer_due_at"], tz)
        fl = flow_by_trace[tid]
        dc_id = str(fl["dest_site_id"])
        dc_ready = to_aware_dt(fl["dc_ready_at"], tz)

        vinfo = dc_vm_info.get(
            dc_id,
            {"vehicle_type": "VAN_STD", "cap_pcs": 600, "speed_kmh": 35.0, "cutoff_hhmm": "17:00", "co2_rate": 0.00025},
        )
        cut_h, cut_m = _parse_hhmm(vinfo["cutoff_hhmm"], 17, 0)
        cut_off_at = dc_ready.replace(hour=cut_h, minute=cut_m, second=0, microsecond=0)
        missed_cutoff = dc_ready > cut_off_at

        if missed_cutoff:
            wave_ready = (dc_ready + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
            if wave_ready < dc_ready:
                wave_ready = dc_ready + timedelta(minutes=30)
        else:
            wave_ready = cut_off_at

        order_items.append(
            {
                "trace_id": tid,
                "customer_id": cid,
                "qty": qty,
                "due_dt": due_dt,
                "dc_id": dc_id,
                "dc_ready": dc_ready,
                "cut_off_at": cut_off_at,
                "missed_cutoff": missed_cutoff,
                "wave_ready": wave_ready,
                "wave_date": wave_ready.date().isoformat(),
                "vinfo": vinfo,
            }
        )

    # 2. 按 (dc_id, wave_date) 求解 OR-Tools CVRPTW + 月台多服务台排队
    sched_rows: list[dict[str, Any]] = []
    route_rows: list[dict[str, Any]] = []
    routes_detail: list[dict[str, Any]] = []
    dc_dwell_samples: dict[str, list[float]] = {}
    multi_stop_routes = 0
    total_routes = 0
    total_dist_km = 0.0
    total_co2_kg = 0.0
    total_delivered_qty = 0.0
    route_counter = 0

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in order_items:
        grouped.setdefault((item["dc_id"], item["wave_date"]), []).append(item)

    for (dc_id, _wdate), wave_orders in sorted(grouped.items()):
        vinfo = wave_orders[0]["vinfo"]
        cap_pcs = int(vinfo["cap_pcs"])
        speed_kmh = float(vinfo["speed_kmh"])
        n_veh = fleet_qty_by_dc.get(dc_id, 4)

        wave_base_dt = max(o["wave_ready"] for o in wave_orders)
        stop_coords = [site_coords[o["customer_id"]] for o in wave_orders]
        stop_demands = [max(1, int(round(o["qty"]))) for o in wave_orders]
        stop_due_offsets = [int(round((o["due_dt"] - wave_base_dt).total_seconds() / 60.0)) for o in wave_orders]

        vrp_routes, od_lookup = _solve_wave_cvrptw(
            dc_coord=site_coords[dc_id],
            stop_coords=stop_coords,
            stop_demands_pcs=stop_demands,
            stop_due_offsets_min=stop_due_offsets,
            vehicle_cap_pcs=cap_pcs,
            num_vehicles=n_veh,
            speed_kmh=speed_kmh,
            max_solve_seconds=max_solve_seconds_per_wave,
            routing_service=routing_service,
            routing_mode=routing_mode,
            distance_mode=distance_mode,
            stop_service_minutes=stop_service_minutes,
            first_solution_strategy=first_solution_strategy,
            enforce_time_windows=enforce_time_windows,
        )

        gate_heap = dc_gates_heap.setdefault(dc_id, [wave_base_dt] * 2)
        for stops in vrp_routes:
            route_counter += 1
            total_routes += 1
            if len(stops) > 1:
                multi_stop_routes += 1
            route_id = f"LM_{route_counter:04d}"

            route_qty = sum(wave_orders[si]["qty"] for si in stops)
            route_pallets = max(1.0, route_qty / max(1.0, avg_upp))
            load_factor = round(min(1.0, route_qty / max(1.0, float(cap_pcs))), 4)

            # 多服务台月台排队：取最早空闲月台
            earliest_gate_free = heapq.heappop(gate_heap)
            dock_start = max(wave_base_dt, earliest_gate_free)
            gate_wait_mins = round(max(0.0, (dock_start - wave_base_dt).total_seconds() / 60.0), 2)
            load_mins = 15.0 + min(45.0, 2.0 * route_pallets)
            planned_depart_dt = dock_start + timedelta(minutes=load_mins)
            heapq.heappush(gate_heap, planned_depart_dt)

            # 沿 OR-Tools 路径顺序推进各停靠点交付时刻
            cur_t = planned_depart_dt
            prev_coord = site_coords[dc_id]
            route_dist_km = 0.0
            route_stops_ids: list[str] = []
            for seq_idx, order_idx in enumerate(stops, 1):
                o = wave_orders[order_idx]
                cid = o["customer_id"]
                route_stops_ids.append(cid)
                c_coord = site_coords[cid]
                if (prev_coord, c_coord) in od_lookup:
                    leg_km, leg_travel_min = od_lookup[(prev_coord, c_coord)]
                else:
                    dist_fn = _haversine_km if distance_mode == "straight_geodesic" else _road_distance_km
                    leg_km = dist_fn(*prev_coord, *c_coord)
                    leg_travel_min = (leg_km / max(15.0, speed_kmh)) * 60.0
                    if distance_mode != "straight_geodesic":
                        leg_travel_min = max(5.0, leg_travel_min)
                cur_t = cur_t + timedelta(minutes=leg_travel_min)
                actual_delivery_dt = cur_t
                route_dist_km += leg_km
                total_delivered_qty += o["qty"]

                c_s_m, c_e_m = cust_tw_spans.get(cid, (480, 1020))
                tw_start_dt = actual_delivery_dt.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=c_s_m)
                tw_end_dt = actual_delivery_dt.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=c_e_m)
                late_mins = round(max(0.0, (actual_delivery_dt - o["due_dt"]).total_seconds() / 60.0), 2)
                leg_co2 = round(leg_km * o["qty"] * float(vinfo["co2_rate"]), 3)

                total_dist_km += leg_km
                total_co2_kg += leg_co2
                dc_dwell_samples.setdefault(dc_id, []).append(
                    max(0.0, (planned_depart_dt - o["dc_ready"]).total_seconds() / 3600.0)
                )

                sched_rows.append(
                    {
                        "run_id": run_id,
                        "shipment_id": route_id,
                        "trace_id": o["trace_id"],
                        "dc_site_id": dc_id,
                        "customer_id": cid,
                        "vehicle_type": vinfo["vehicle_type"],
                        "cut_off_at": o["cut_off_at"].isoformat(),
                        "gate_wait_minutes": gate_wait_mins,
                        "planned_depart_at": planned_depart_dt.isoformat(),
                        "actual_delivery_at": actual_delivery_dt.isoformat(),
                        "missed_cutoff_flag": bool(o["missed_cutoff"]),
                        "late_minutes": late_mins,
                    }
                )
                route_rows.append(
                    {
                        "run_id": run_id,
                        "route_id": route_id,
                        "stop_seq": seq_idx,
                        "dc_site_id": dc_id,
                        "customer_id": cid,
                        "trace_id": o["trace_id"],
                        "vehicle_type": vinfo["vehicle_type"],
                        "leg_distance_km": round(leg_km, 2),
                        "load_factor": load_factor,
                        "gate_wait_minutes": gate_wait_mins,
                        "tw_start": tw_start_dt.isoformat(),
                        "tw_end": tw_end_dt.isoformat(),
                        "actual_delivery_at": actual_delivery_dt.isoformat(),
                        "co2_kg": leg_co2,
                    }
                )
                # 客户卸货耗时后前往下一站
                cur_t = cur_t + timedelta(minutes=stop_service_minutes)
                prev_coord = c_coord

            # 返程里程计入总行驶距离
            if (prev_coord, site_coords[dc_id]) in od_lookup:
                back_km = od_lookup[(prev_coord, site_coords[dc_id])][0]
            else:
                dist_fn = _haversine_km if distance_mode == "straight_geodesic" else _road_distance_km
                back_km = dist_fn(*prev_coord, *site_coords[dc_id])
            route_dist_km += back_km
            total_dist_km += back_km
            routes_detail.append(
                {
                    "route_id": route_id,
                    "dc_id": dc_id,
                    "stops": route_stops_ids,
                    "stop_count": len(route_stops_ids),
                    "qty_pcs": round(route_qty, 2),
                    "load_factor": load_factor,
                    "distance_km": round(route_dist_km, 2),
                }
            )

    sched_cols = [
        "run_id",
        "shipment_id",
        "trace_id",
        "dc_site_id",
        "customer_id",
        "vehicle_type",
        "cut_off_at",
        "gate_wait_minutes",
        "planned_depart_at",
        "actual_delivery_at",
        "missed_cutoff_flag",
        "late_minutes",
    ]
    sched_df = pd.DataFrame(sched_rows, columns=sched_cols)
    routes_df = pd.DataFrame(route_rows)
    dc_feedback = {
        dc_id: round(min(24.0, sum(vals) / len(vals)), 2)
        for dc_id, vals in dc_dwell_samples.items()
        if vals
    }
    avg_gate_wait = round(float(sched_df["gate_wait_minutes"].mean()), 2) if not sched_df.empty else 0.0
    missed_cnt = int(sched_df["missed_cutoff_flag"].sum()) if not sched_df.empty else 0
    late_cnt = int((sched_df["late_minutes"] > 0).sum()) if not sched_df.empty else 0

    return LastmileVrpResult(
        run_id=run_id,
        lastmile_schedule_df=sched_df,
        routes_df=routes_df,
        dc_lead_time_feedback_hours=dc_feedback,
        summary={
            "total_routes": total_routes,
            "multi_stop_routes": multi_stop_routes,
            "total_distance_km": round(total_dist_km, 2),
            "total_co2_kg": round(total_co2_kg, 2),
            "avg_gate_wait_minutes": avg_gate_wait,
            "missed_cutoff_count": missed_cnt,
            "late_delivery_count": late_cnt,
            "total_delivered_qty": round(total_delivered_qty, 2),
            "routes_detail": routes_detail,
        },
    )
