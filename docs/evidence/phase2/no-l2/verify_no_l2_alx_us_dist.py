"""NO-L2 与 ALX 3.4.3 Pro 实跑样本（NO_US_Distribution_Network）的标杆对账。

对账目标：验证 NO-L2 在同一输入下的**选址结果**与核心成本科目（Initial Cost / Other Cost /
运输 / 装卸 / 总目标）与 ALX 一致，或全部差异可量化解释。

三种运行模式（同一套需求、费用与资产数量约束）：

* **A 逐迭代复算**：把 ALX 第 k 轮的实际弧集与实际距离原样喂给 NO，并把该轮选中的站点设为
  ``INCLUDE``、其余设为 ``EXCLUDE``，验证 NO 在固定网络下的成本口径与流量分配是否与 ALX 逐项一致；
* **B 观测弧集优选**：用 ALX 10 轮输出中出现过的全部弧（距离全部取 ALX 实测值），站点全部
  ``CONSIDER`` + 4 组资产数量约束，验证 NO 的最优解是否等于 ALX 第 1 轮（ALX 解池中的全局最优）；
* **C 全弧集优选 + Top-K**：补齐 4 条通道的全部弧，缺失距离用「球面距离 × 按通道标定的绕行系数」
  回填，站点全部 ``CONSIDER``，``solution_pool_size=10``，用于检验 Top-K 解池结构，
  差异按距离来源量化解释。

口径映射（NO 无币种与体积概念，金额按 1:1 数值对账，不做汇率换算）：

* ``products.unit_weight_kg`` ← Unit Conversions 的「每件 m³」；``units_per_pallet = 1 / 每件 m³``，
  使 NO 的托盘口径恒等于 ALX 的 m³ 口径；
* 车道 ``rate_type=PER_KG_WITH_MIN``、``rate_per_kg_cny = 每 m³ 每公里费率 × 距离``，
  于是单件运输成本 = 费率 × 距离 × 每件 m³，与 ALX ``TransportationCostCalculatorVolumeDistance`` 一致；
* ``warehouse_capacities`` 的入/出库装卸单价 = ALX Processing Cost 的 InShipmProc / OutShipmProc（每 m³）；
* ALX 的 Supply Cost 在 NO 中无法建模（无制造资质边即无 ``supply_edges``），作为**已解释常数项**；
* ALX 单期 2023-01-01~2023-12-31 → NO ``period_days=365, num_periods=1``，
  Other Cost = 每日报价 × 365 天，仅在运站点计提（与 §8.3 实测口径一致）。

运行：``python docs/evidence/phase2/no-l2/verify_no_l2_alx_us_dist.py``
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from engine.no.compiler import compile_no_model_input
from engine.no.compiler_l1 import attach_no_l1
from engine.no.compiler_l2 import attach_no_l2
from engine.no.contracts import NoPlanResult, NoRunConfig
from engine.no.kernel import run_no_plan

EVIDENCE_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVIDENCE_DIR.parents[3]
ALX_DIR = REPO_ROOT / "output" / "alx" / "no_benchmarks"
INPUT_XLSX = ALX_DIR / "inputs" / "NO_US_Distribution_Network.xlsx"
OUTPUT_XLSX = ALX_DIR / "outputs" / "NO US Distribution Network.xlsx"

START_DATE = date(2023, 1, 1)
DUE_DATE = "2023-12-31"
PERIOD_DAYS = 365
TIME_LIMIT_SECONDS = 300.0
EARTH_RADIUS_KM = 6378.137
SUPPLIER_SITE = "Supplier"
FLOW_TOLERANCE = 0.01
COST_ABS_TOLERANCE = 0.05
COST_REL_TOLERANCE = 1e-6

LAYER_SUPPLIER_TO_PORT = "SUPPLIER_TO_PORT"
LAYER_PORT_TO_DC = "PORT_TO_DC"
LAYER_DC_TO_CUSTOMER = "DC_TO_CUSTOMER"
LAYER_PORT_TO_CUSTOMER = "PORT_TO_CUSTOMER"
#: Paths 表中每 m³ 每公里费率（Cost Calculation = TransportationCostCalculatorVolumeDistance）
LAYER_RATE_PER_M3_KM = {
    LAYER_SUPPLIER_TO_PORT: 0.015,
    LAYER_PORT_TO_DC: 0.05,
    LAYER_DC_TO_CUSTOMER: 0.10,
    LAYER_PORT_TO_CUSTOMER: 0.18,
}
SOURCE_ALX = "ALX 实测距离"
SOURCE_GREAT_CIRCLE = "球面距离（Path1 Straight=True，R=6378.137）"
SOURCE_DETOUR = "球面距离 × 通道绕行系数"

NO_COST_LABELS = {
    "运输成本": "Total Transportation Cost",
    "入库装卸成本": "Total Inbound Cost",
    "出库装卸成本": "Total Outbound Cost",
    "站点开办费": "Total Initial Cost",
    "站点关闭费": "Total Closing Cost",
    "站点固定运营费": "Total Other Cost",
}


# ---------------------------------------------------------------- ALX 样本读取


def _input_records(name: str) -> list[dict[str, Any]]:
    frame = pd.read_excel(INPUT_XLSX, sheet_name=name, header=0)
    frame.columns = [str(column).strip() for column in frame.columns]
    return frame.to_dict(orient="records")


def _output_records(index: int) -> list[dict[str, Any]]:
    frame = pd.read_excel(OUTPUT_XLSX, sheet_name=f"Custom Table {index}", header=5)
    frame.columns = [str(column).strip() for column in frame.columns]
    return frame.to_dict(orient="records")


def _great_circle_km(origin: str, dest: str, coords: dict[str, tuple[float, float]]) -> float:
    lat1, lon1 = coords[origin]
    lat2, lon2 = coords[dest]
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


@dataclass(frozen=True)
class AlxReference:
    """ALX 样本的参考数据：站点、产品、需求、费用、资产约束与各轮解。"""

    supplier: str
    facilities: tuple[str, ...]
    ports: tuple[str, ...]
    dcs: tuple[str, ...]
    customers: tuple[str, ...]
    coords: dict[str, tuple[float, float]]
    m3_per_unit: dict[str, float]
    unit_cost: dict[str, float]
    demand: tuple[tuple[str, str, float], ...]
    initial_cost: dict[str, float]
    other_cost_per_day: dict[str, float]
    inbound_rate: dict[str, float]
    outbound_rate: dict[str, float]
    groups: dict[str, tuple[str, ...]]
    assets: tuple[tuple[str, str, int, int], ...]
    alx_distance: dict[tuple[str, str], float]
    iteration_sites: dict[int, tuple[str, ...]]
    iteration_costs: dict[int, dict[str, float]]
    iteration_arcs: dict[int, tuple[tuple[str, str], ...]]
    iteration_flows: dict[int, dict[tuple[str, str, str], float]]
    detour_factor: dict[str, float]
    detour_stats: dict[str, dict[str, float]]
    path1_max_abs_diff: float


def _layer_of(origin: str, dest: str, dcs: set[str], ports: set[str]) -> str:
    if origin == SUPPLIER_SITE:
        return LAYER_SUPPLIER_TO_PORT
    if origin in ports and dest in dcs:
        return LAYER_PORT_TO_DC
    if origin in dcs:
        return LAYER_DC_TO_CUSTOMER
    return LAYER_PORT_TO_CUSTOMER


def load_reference() -> AlxReference:
    lat_lon = {
        str(row["ID"]): (float(row["Latitude"]), float(row["Longitude"]))
        for row in _input_records("Locations")
    }
    coords: dict[str, tuple[float, float]] = {}
    for sheet_name in ("Distribution Centers", "Customers", "Suppliers"):
        for row in _input_records(sheet_name):
            coords[str(row["Name"])] = lat_lon[str(row["Location"])]

    facilities = tuple(str(row["Name"]) for row in _input_records("Distribution Centers"))
    ports = tuple(name for name in facilities if name.startswith("Port"))
    dcs = tuple(name for name in facilities if name.startswith("DC"))
    customers = tuple(str(row["Name"]) for row in _input_records("Customers"))
    supplier = str(_input_records("Suppliers")[0]["Name"])

    m3_per_unit = {
        str(row["Product"]): float(row["Amount to"]) for row in _input_records("Unit Conversions")
    }
    unit_cost = {str(row["Name"]): float(row["Cost"]) for row in _input_records("Products")}

    demand = tuple(
        (str(row["Customer"]), str(row["Product"]), float(row["Demand Max"]))
        for row in _output_records(10)
        if int(row["Iteration"]) == 1
    )

    initial_cost = dict.fromkeys(facilities, 0.0)
    other_cost_per_day = dict.fromkeys(facilities, 0.0)
    for row in _input_records("Facility Expenses"):
        site = str(row["Facility"])
        if str(row["Expense Type"]) == "initialCost":
            initial_cost[site] = float(row["Value"])
        elif str(row["Expense Type"]) == "otherCost":
            other_cost_per_day[site] = float(row["Value"])

    inbound_rate = dict.fromkeys(facilities, 0.0)
    outbound_rate = dict.fromkeys(facilities, 0.0)
    for row in _input_records("Processing Cost"):
        site = str(row["Facility"])
        if str(row["Type"]) == "InShipmProc":
            inbound_rate[site] = float(row["Cost"])
        elif str(row["Type"]) == "OutShipmProc":
            outbound_rate[site] = float(row["Cost"])

    groups: dict[str, list[str]] = {}
    for row in _input_records("Groups Sites"):
        groups.setdefault(str(row["Groups ID"]), []).append(str(row["Contents"]))

    assets = tuple(
        (str(row["ID"]), str(row["Group"]), int(row["Min"]), int(row["Max"]))
        for row in _input_records("Assets Constraints")
    )

    alx_distance: dict[tuple[str, str], float] = {}
    iteration_arcs: dict[int, set[tuple[str, str]]] = {}
    iteration_flows: dict[int, dict[tuple[str, str, str], float]] = {}
    for row in _output_records(1):
        iteration = int(row["Iteration"])
        origin, dest = str(row["From"]), str(row["To"])
        alx_distance[(origin, dest)] = float(row["Distance"])
        iteration_arcs.setdefault(iteration, set()).add((origin, dest))
        bucket = iteration_flows.setdefault(iteration, {})
        key = (origin, dest, str(row["Product"]))
        bucket[key] = bucket.get(key, 0.0) + float(row["Flow"])

    iteration_sites: dict[int, list[str]] = {}
    for row in _output_records(2):
        iteration_sites.setdefault(int(row["Iteration"]), []).append(str(row["Site"]))

    iteration_costs: dict[int, dict[str, float]] = {}
    for row in _output_records(12):
        iteration_costs.setdefault(int(row["Iteration"]), {})[str(row["Expression Name"])] = float(
            row["Value"]
        )

    dcs_set, ports_set = set(dcs), set(ports)
    ratios: dict[str, list[float]] = {}
    path1_diffs: list[float] = []
    for (origin, dest), distance in alx_distance.items():
        layer = _layer_of(origin, dest, dcs_set, ports_set)
        great_circle = _great_circle_km(origin, dest, coords)
        if layer == LAYER_SUPPLIER_TO_PORT:
            path1_diffs.append(abs(distance - great_circle))
        else:
            ratios.setdefault(layer, []).append(distance / great_circle)

    detour_stats: dict[str, dict[str, float]] = {}
    detour_factor: dict[str, float] = {}
    for layer, values in ratios.items():
        series = pd.Series(values)
        detour_factor[layer] = float(series.median())
        detour_stats[layer] = {
            "count": float(len(values)),
            "min": float(series.min()),
            "median": float(series.median()),
            "max": float(series.max()),
        }

    return AlxReference(
        supplier=supplier,
        facilities=facilities,
        ports=ports,
        dcs=dcs,
        customers=customers,
        coords=coords,
        m3_per_unit=m3_per_unit,
        unit_cost=unit_cost,
        demand=demand,
        initial_cost=initial_cost,
        other_cost_per_day=other_cost_per_day,
        inbound_rate=inbound_rate,
        outbound_rate=outbound_rate,
        groups={name: tuple(sites) for name, sites in groups.items()},
        assets=assets,
        alx_distance=alx_distance,
        iteration_sites={
            iteration: tuple(sorted(sites)) for iteration, sites in iteration_sites.items()
        },
        iteration_costs=iteration_costs,
        iteration_arcs={
            iteration: tuple(sorted(arcs)) for iteration, arcs in iteration_arcs.items()
        },
        iteration_flows=iteration_flows,
        detour_factor=detour_factor,
        detour_stats=detour_stats,
        path1_max_abs_diff=max(path1_diffs) if path1_diffs else 0.0,
    )


# ---------------------------------------------------------------- NO 输入构造


def _distance(reference: AlxReference, origin: str, dest: str) -> tuple[float, str]:
    observed = reference.alx_distance.get((origin, dest))
    if observed is not None:
        return observed, SOURCE_ALX
    great_circle = _great_circle_km(origin, dest, reference.coords)
    layer = _layer_of(origin, dest, set(reference.dcs), set(reference.ports))
    if layer == LAYER_SUPPLIER_TO_PORT:
        return great_circle, SOURCE_GREAT_CIRCLE
    return great_circle * reference.detour_factor[layer], SOURCE_DETOUR


def _lane_rows(
    reference: AlxReference, arcs: tuple[tuple[str, str], ...]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    rows: list[dict[str, Any]] = []
    lane_source: dict[str, str] = {}
    for index, (origin, dest) in enumerate(arcs, start=1):
        lane_id = f"L{index:04d}"
        distance, source = _distance(reference, origin, dest)
        layer = _layer_of(origin, dest, set(reference.dcs), set(reference.ports))
        rows.append(
            {
                "lane_id": lane_id,
                "origin_site_id": origin,
                "dest_site_id": dest,
                "transport_mode": "FTL",
                "rate_type": "PER_KG_WITH_MIN",
                "distance_km": distance,
                "min_charge_cny": 0.0,
                "fixed_trip_cost_cny": 0.0,
                "rate_per_km_cny": 0.0,
                "rate_per_kg_cny": LAYER_RATE_PER_M3_KM[layer] * distance,
            }
        )
        lane_source[lane_id] = source
    return rows, lane_source


def _build_bundle(
    reference: AlxReference,
    arcs: tuple[tuple[str, str], ...],
    inclusion: dict[str, str],
) -> tuple[dict[str, pd.DataFrame], dict[str, str]]:
    sites = [
        {"site_id": reference.supplier, "site_name": reference.supplier, "site_type": "SUPPLIER"}
    ]
    sites += [{"site_id": site, "site_name": site, "site_type": "DC"} for site in reference.facilities]
    sites += [
        {"site_id": site, "site_name": site, "site_type": "CUSTOMER"}
        for site in reference.customers
    ]

    products = [
        {
            "sku_id": sku,
            "sku_name": sku,
            "base_unit": "pcs",
            # 口径映射：unit_weight_kg ← 每件 m³，使「按公斤费率」等价于「按体积费率」
            "unit_weight_kg": m3,
            "unit_volume_m3": m3,
            # 托盘口径 ≡ m³ 口径：1 托 = 1 m³
            "units_per_pallet": 1.0 / m3,
            "unit_value": reference.unit_cost[sku],
        }
        for sku, m3 in sorted(reference.m3_per_unit.items())
    ]

    demand_rows = [
        {
            "trace_id": f"D{index:03d}",
            "customer_id": customer,
            "sku_id": sku,
            "order_qty": qty,
            "order_created_at": START_DATE.isoformat(),
            "customer_due_at": DUE_DATE,
        }
        for index, (customer, sku, qty) in enumerate(reference.demand, start=1)
    ]

    lane_rows, lane_source = _lane_rows(reference, arcs)

    total_volume_m3 = sum(qty * reference.m3_per_unit[sku] for _, sku, qty in reference.demand)
    throughput_cap = 2.0 * total_volume_m3
    warehouses = [
        {
            "site_id": site,
            "max_storage_pallets": 0.0,
            "intra_month_peak_factor": 1.0,
            "max_monthly_inbound_pallets": throughput_cap,
            "max_monthly_outbound_pallets": throughput_cap,
            "inbound_handling_cost_cny_per_pallet": reference.inbound_rate[site],
            "outbound_handling_cost_cny_per_pallet": reference.outbound_rate[site],
            "overflow_rental_max_pallets": 0.0,
        }
        for site in reference.facilities
    ]

    facility_options = [
        {
            "site_id": site,
            "inclusion_type": inclusion.get(site, "CONSIDER"),
            "initially_open": False,
            "initial_cost": reference.initial_cost[site],
            "closing_cost": 0.0,
            "other_cost_per_day": reference.other_cost_per_day[site],
        }
        for site in reference.facilities
    ]

    assets_rows = [
        {
            "constraint_id": constraint_id,
            "group_name": group_name,
            "site_ids": json.dumps(list(reference.groups[group_name]), ensure_ascii=False),
            "min_open": min_open,
            "max_open": max_open,
        }
        for constraint_id, group_name, min_open, max_open in reference.assets
    ]

    bundle = {
        "sites": pd.DataFrame(sites),
        "products": pd.DataFrame(products),
        "transport_lanes": pd.DataFrame(lane_rows),
        "demand_orders": pd.DataFrame(demand_rows),
        "warehouse_capacities": pd.DataFrame(warehouses),
        "site_facility_options": pd.DataFrame(facility_options),
        "assets_constraints": pd.DataFrame(assets_rows),
    }
    return bundle, lane_source


def _config(pool_size: int = 1) -> NoRunConfig:
    return NoRunConfig(
        period_days=PERIOD_DAYS,
        num_periods=1,
        start_date=START_DATE,
        solver_preference="AUTO",
        time_limit_seconds=TIME_LIMIT_SECONDS,
        solution_pool_size=pool_size,
    )


def _run(bundle: dict[str, pd.DataFrame], config: NoRunConfig) -> NoPlanResult:
    model_input = compile_no_model_input(bundle, config)
    model_input = attach_no_l1(model_input, bundle)
    model_input = attach_no_l2(model_input, bundle)
    return run_no_plan(model_input, config)


# ---------------------------------------------------------------- 结果比对


def _within_cost_tolerance(no_value: float, alx_value: float) -> bool:
    return abs(no_value - alx_value) <= max(
        COST_ABS_TOLERANCE, COST_REL_TOLERANCE * abs(alx_value)
    )


def _no_costs(result: NoPlanResult) -> dict[str, float]:
    return {label: float(result.cost_breakdown.get(label, 0.0)) for label in NO_COST_LABELS}


def _cost_rows(no_costs: dict[str, float], alx_costs: dict[str, float]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for label, alx_name in NO_COST_LABELS.items():
        no_value = no_costs[label]
        alx_value = float(alx_costs.get(alx_name, 0.0))
        rows.append(
            {
                "科目": label,
                "ALX 科目": alx_name,
                "NO": round(no_value, 6),
                "ALX": round(alx_value, 6),
                "差额": round(no_value - alx_value, 6),
                "一致": _within_cost_tolerance(no_value, alx_value),
            }
        )
    no_total = sum(no_costs.values())
    alx_total = sum(float(alx_costs.get(name, 0.0)) for name in NO_COST_LABELS.values())
    rows.append(
        {
            "科目": "合计（不含 Supply Cost）",
            "ALX 科目": "上述科目之和",
            "NO": round(no_total, 6),
            "ALX": round(alx_total, 6),
            "差额": round(no_total - alx_total, 6),
            "一致": _within_cost_tolerance(no_total, alx_total),
        }
    )
    return rows


def _open_sites(result: NoPlanResult) -> tuple[str, ...]:
    state = result.tables.get("site_state")
    if state is None or state.empty:
        return ()
    rows = state[state["new_state"] == "Open"]
    return tuple(sorted(str(value) for value in rows["site_id"]))


def _flow_map(result: NoPlanResult) -> dict[tuple[str, str, str], float]:
    flows = result.tables.get("flows")
    if flows is None or flows.empty:
        return {}
    active = flows[flows["qty"] > 1e-9]
    grouped = active.groupby(["origin_site_id", "dest_site_id", "sku_id"])["qty"].sum()
    return {
        (str(origin), str(dest), str(sku)): float(qty)
        for (origin, dest, sku), qty in grouped.items()
    }


def _flow_diff(
    no_flows: dict[tuple[str, str, str], float],
    alx_flows: dict[tuple[str, str, str], float],
) -> dict[str, Any]:
    keys = set(no_flows) | set(alx_flows)
    diffs = {key: no_flows.get(key, 0.0) - alx_flows.get(key, 0.0) for key in sorted(keys)}
    worst = max(diffs.items(), key=lambda item: abs(item[1]), default=((), 0.0))
    mismatched = {key: value for key, value in diffs.items() if abs(value) > FLOW_TOLERANCE}
    return {
        "arc_sku_pairs": len(keys),
        "mismatched_pairs": len(mismatched),
        "max_abs_diff": round(abs(worst[1]), 6),
        "max_abs_diff_key": list(worst[0]) if worst[0] else [],
        "no_total_qty": round(sum(no_flows.values()), 6),
        "alx_total_qty": round(sum(alx_flows.values()), 6),
    }


def _delivered_to_customers(result: NoPlanResult, reference: AlxReference) -> float:
    flows = result.tables.get("flows")
    if flows is None or flows.empty:
        return 0.0
    customers = set(reference.customers)
    inbound = flows[flows["dest_site_id"].isin(customers)]
    return float(inbound["qty"].sum())


def _assets_summary(result: NoPlanResult) -> list[dict[str, Any]]:
    table = result.tables.get("assets_constraints")
    if table is None or table.empty:
        return []
    rows: list[dict[str, Any]] = []
    for row in table.to_dict(orient="records"):
        max_open = row.get("max_open")
        rows.append(
            {
                "constraint_id": str(row["constraint_id"]),
                "group_name": str(row["group_name"]),
                "period": str(row["period"]),
                "open_count": float(row["open_count"]),
                "min_open": float(row["min_open"]),
                "max_open": None if max_open is None or pd.isna(max_open) else float(max_open),
                "satisfied": bool(row["satisfied"]),
            }
        )
    return rows


def _distance_source_share(
    result: NoPlanResult,
    lane_source: dict[str, str],
    reference: AlxReference,
) -> dict[str, Any]:
    flows = result.tables.get("flows")
    if flows is None or flows.empty:
        return {}
    active = flows[flows["qty"] > 1e-9]
    volume_by_source: dict[str, float] = {}
    lanes_by_source: dict[str, set[str]] = {}
    for row in active.to_dict(orient="records"):
        lane_id = str(row["lane_id"])
        source = lane_source.get(lane_id, "未知")
        volume = float(row["qty"]) * reference.m3_per_unit[str(row["sku_id"])]
        volume_by_source[source] = volume_by_source.get(source, 0.0) + volume
        lanes_by_source.setdefault(source, set()).add(lane_id)
    total = sum(volume_by_source.values()) or 1.0
    return {
        "used_lanes": sum(len(lanes) for lanes in lanes_by_source.values()),
        "lane_count_by_source": {key: len(value) for key, value in sorted(lanes_by_source.items())},
        "volume_m3_by_source": {key: round(value, 3) for key, value in sorted(volume_by_source.items())},
        "volume_share_by_source": {
            key: round(value / total, 6) for key, value in sorted(volume_by_source.items())
        },
    }


# ---------------------------------------------------------------- 三种模式


def run_mode_a(reference: AlxReference) -> list[dict[str, Any]]:
    """逐迭代复算：固定 ALX 第 k 轮的弧集与站点开闭，比对成本与流量。"""
    records: list[dict[str, Any]] = []
    for iteration in sorted(reference.iteration_arcs):
        selected = set(reference.iteration_sites[iteration])
        inclusion = {
            site: ("INCLUDE" if site in selected else "EXCLUDE") for site in reference.facilities
        }
        bundle, _lane_source = _build_bundle(
            reference, reference.iteration_arcs[iteration], inclusion
        )
        result = _run(bundle, _config())
        records.append(
            {
                "iteration": iteration,
                "status": result.status,
                "solver": result.solver,
                "mip_gap": result.mip_gap,
                "arcs": len(reference.iteration_arcs[iteration]),
                "alx_sites": list(reference.iteration_sites[iteration]),
                "no_sites": list(_open_sites(result)),
                "sites_match": set(_open_sites(result)) == selected,
                "no_objective_total": round(result.objective_total, 6),
                "objective_check_delta": result.objective_check_delta,
                "cost_rows": _cost_rows(_no_costs(result), reference.iteration_costs[iteration]),
                "flow_diff": _flow_diff(_flow_map(result), reference.iteration_flows[iteration]),
                "delivered_qty": round(_delivered_to_customers(result, reference), 6),
                "assets": _assets_summary(result),
                "warnings": list(result.warnings),
            }
        )
    return records


def _observed_union(reference: AlxReference) -> tuple[tuple[str, str], ...]:
    arcs: set[tuple[str, str]] = set()
    for iteration_arcs in reference.iteration_arcs.values():
        arcs.update(iteration_arcs)
    return tuple(sorted(arcs))


def _full_network(reference: AlxReference) -> tuple[tuple[str, str], ...]:
    arcs: set[tuple[str, str]] = set()
    for port in reference.ports:
        arcs.add((reference.supplier, port))
        for dc in reference.dcs:
            arcs.add((port, dc))
        for customer in reference.customers:
            arcs.add((port, customer))
    for dc in reference.dcs:
        for customer in reference.customers:
            arcs.add((dc, customer))
    return tuple(sorted(arcs))


def _selection_record(
    reference: AlxReference,
    result: NoPlanResult,
    lane_source: dict[str, str],
    best_iteration: int,
) -> dict[str, Any]:
    return {
        "status": result.status,
        "solver": result.solver,
        "mip_gap": result.mip_gap,
        "no_sites": list(_open_sites(result)),
        "alx_best_sites": list(reference.iteration_sites[best_iteration]),
        "sites_match": set(_open_sites(result)) == set(reference.iteration_sites[best_iteration]),
        "no_objective_total": round(result.objective_total, 6),
        "objective_check_delta": result.objective_check_delta,
        "cost_rows": _cost_rows(_no_costs(result), reference.iteration_costs[best_iteration]),
        "assets": _assets_summary(result),
        "delivered_qty": round(_delivered_to_customers(result, reference), 6),
        "distance_source": _distance_source_share(result, lane_source, reference),
        "warnings": list(result.warnings),
    }


def run_mode_b(reference: AlxReference) -> dict[str, Any]:
    """观测弧集优选：ALX 实测距离 + 全部站点 CONSIDER，验证最优解等于 ALX 第 1 轮。"""
    arcs = _observed_union(reference)
    bundle, lane_source = _build_bundle(reference, arcs, {})
    result = _run(bundle, _config())
    record = _selection_record(reference, result, lane_source, best_iteration=1)
    record["arcs"] = len(arcs)
    return record


def run_mode_c(reference: AlxReference, pool_size: int = 10) -> dict[str, Any]:
    """全弧集优选 + Top-K：缺失距离按绕行系数回填，检验解池结构。"""
    arcs = _full_network(reference)
    bundle, lane_source = _build_bundle(reference, arcs, {})
    result = _run(bundle, _config(pool_size=pool_size))
    record = _selection_record(reference, result, lane_source, best_iteration=1)
    record["arcs"] = len(arcs)
    record["lane_source_counts"] = {
        source: sum(1 for value in lane_source.values() if value == source)
        for source in sorted(set(lane_source.values()))
    }

    pool_rows: list[dict[str, Any]] = []
    for candidate in result.solution_pool:
        state = candidate.tables.get("site_state")
        sites: tuple[str, ...] = ()
        if state is not None and not state.empty:
            rows = state[state["new_state"] == "Open"]
            sites = tuple(sorted(str(value) for value in rows["site_id"]))
        pool_rows.append(
            {
                "iteration": candidate.iteration,
                "status": candidate.status,
                "objective_total": round(candidate.objective_total, 6),
                "mip_gap": candidate.mip_gap,
                "sites": list(sites),
            }
        )
    record["solution_pool"] = pool_rows
    record["pool_monotone"] = all(
        pool_rows[index]["objective_total"] < pool_rows[index + 1]["objective_total"]
        for index in range(len(pool_rows) - 1)
    )
    alx_sets = {frozenset(sites) for sites in reference.iteration_sites.values()}
    no_sets = {frozenset(row["sites"]) for row in pool_rows}
    record["alx_pool_site_sets"] = [
        list(reference.iteration_sites[iteration]) for iteration in sorted(reference.iteration_sites)
    ]
    record["pool_site_set_overlap"] = len(alx_sets & no_sets)
    record["pool_distinct_site_sets"] = len(no_sets)
    record["pool_verification"] = verify_pool_against_forced_sets(reference, pool_rows)
    return record


def verify_pool_against_forced_sets(
    reference: AlxReference, pool_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """把 ALX 10 轮与 NO 解池的选址集合逐一固定到全弧集模型上求最优，验证解池没有漏掉更优网络。

    解池每一轮都已按 MIP Gap = 0 证明最优，因此「不在解池内的选址集合」其最优目标值必须
    不优于解池最后一轮；否则说明解池漏掉了更优的备选网络。
    """
    arcs = _full_network(reference)
    pool_by_set = {frozenset(row["sites"]): row for row in pool_rows}
    tail = pool_rows[-1]["objective_total"] if pool_rows else None

    targets: list[tuple[str, tuple[str, ...]]] = [
        (f"ALX 第 {iteration} 轮", reference.iteration_sites[iteration])
        for iteration in sorted(reference.iteration_sites)
    ]
    for row in pool_rows:
        if frozenset(row["sites"]) not in {frozenset(sites) for _, sites in targets}:
            targets.append((f"NO 解池第 {row['iteration']} 套", tuple(row["sites"])))

    rows: list[dict[str, Any]] = []
    for label, sites in targets:
        selected = set(sites)
        inclusion = {
            site: ("INCLUDE" if site in selected else "EXCLUDE") for site in reference.facilities
        }
        bundle, _lane_source = _build_bundle(reference, arcs, inclusion)
        result = _run(bundle, _config())
        matched = pool_by_set.get(frozenset(selected))
        rows.append(
            {
                "label": label,
                "sites": sorted(selected),
                "status": result.status,
                "mip_gap": result.mip_gap,
                "no_objective_total": round(result.objective_total, 6),
                "in_pool_iteration": matched["iteration"] if matched else None,
                "objective_matches_pool": bool(
                    matched
                    and _within_cost_tolerance(
                        result.objective_total, matched["objective_total"]
                    )
                ),
                "better_than_pool_tail": bool(
                    tail is not None and result.objective_total < tail - COST_ABS_TOLERANCE
                ),
            }
        )

    missed = [
        row
        for row in rows
        if row["in_pool_iteration"] is None and row["better_than_pool_tail"]
    ]
    mismatched = [row for row in rows if row["in_pool_iteration"] and not row["objective_matches_pool"]]
    return {
        "pool_tail_objective": tail,
        "rows": rows,
        "missed_better_networks": len(missed),
        "pool_objective_mismatches": len(mismatched),
    }


# ---------------------------------------------------------------- 报告落盘


def _gap_text(value: float | None) -> str:
    return "—" if value is None else f"{value:.3e}"


def _render_markdown(payload: dict[str, Any]) -> str:
    reference = payload["reference"]
    lines: list[str] = []
    lines.append("# NO-L2 与 ALX 3.4.3 Pro 标杆对账（NO_US_Distribution_Network）")
    lines.append("")
    lines.append(
        "样本：`output/alx/no_benchmarks/inputs/NO_US_Distribution_Network.xlsx` 与 "
        "`output/alx/no_benchmarks/outputs/NO US Distribution Network.xlsx`（本地留存，不入 Git）。"
    )
    lines.append("")
    lines.append("## 一、口径映射与已解释项")
    lines.append("")
    lines.append("| 项目 | NO 侧 | ALX 侧 | 说明 |")
    lines.append("| --- | --- | --- | --- |")
    lines.append(
        "| 体积 | `products.unit_weight_kg` = 每件 m³ | Unit Conversions「Amount to」 | "
        "使「按公斤费率」等价于「按体积费率」 |"
    )
    lines.append("| 托盘 | `units_per_pallet = 1 / 每件 m³` | m³ | NO 托盘口径 ≡ ALX m³ 口径 |")
    lines.append(
        "| 运输 | `PER_KG_WITH_MIN`，`rate_per_kg_cny = 每 m³ 每公里费率 × 距离` | "
        "`TransportationCostCalculatorVolumeDistance` | 单件成本 = 费率 × 距离 × 每件 m³ |"
    )
    lines.append(
        "| 装卸 | `warehouse_capacities` 入/出库装卸单价（每托） | Processing Cost "
        "InShipmProc / OutShipmProc（每 m³） | 供应商与客户站点不登记仓库行，即无装卸费 |"
    )
    lines.append(
        "| 库容 | 不登记 `inventory_policies`（无期末库存变量） | Product Storages 全 0 | "
        "等价于禁止存储 |"
    )
    lines.append(
        f"| 期间 | `period_days={PERIOD_DAYS}, num_periods=1` | 单期 2023-01-01~2023-12-31 | "
        "Other Cost = 每日报价 × 365 天 |"
    )
    lines.append(
        f"| Supply Cost | 不建模 | {payload['explained_constants']['supply_cost']:,.2f} | "
        "NO 无制造资质边即无 `supply_edges`，作为已解释常数项，不影响选址 |"
    )
    lines.append(
        "| Top-K | `solution_pool_size=10`，每轮 MIP Gap 收紧为 0 | ALX 解池 Iteration 1..10 | "
        "解池每轮必须证明最优；沿用默认 0.005 会漏掉间隙内更优的备选网络 |"
    )
    lines.append("")
    lines.append("## 二、参考数据校验")
    lines.append("")
    lines.append(
        f"- Path1（Supplier→Ports，`Straight=True`）球面距离与 ALX 实测最大绝对差："
        f"`{reference['path1_max_abs_diff']:.3e} km`（地球半径取 {EARTH_RADIUS_KM} km）。"
    )
    for layer, stats in sorted(reference["detour_stats"].items()):
        lines.append(
            f"- {layer}：ALX 实测 {stats['count']:.0f} 条弧，绕行系数（实测/球面）"
            f"最小 {stats['min']:.4f}、中位 {stats['median']:.4f}、最大 {stats['max']:.4f}；"
            f"回填取中位 {stats['median']:.4f}。"
        )
    lines.append(
        f"- ALX 10 轮输出共出现 {reference['observed_arcs']} 条弧；"
        f"全弧集 {reference['full_arcs']} 条。"
    )
    lines.append("")
    lines.append("## 三、模式 A：逐迭代复算（固定 ALX 弧集与开闭）")
    lines.append("")
    lines.append("| 迭代 | 状态 | 求解器 | MIP Gap | 选址一致 | 合计差额（NO−ALX） | 流量不一致对数 | 流量最大差 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for record in payload["mode_a"]:
        total_row = record["cost_rows"][-1]
        lines.append(
            f"| {record['iteration']} | {record['status']} | {record['solver']} | "
            f"{_gap_text(record['mip_gap'])} | {'是' if record['sites_match'] else '否'} | "
            f"{total_row['差额']:,.6f} | {record['flow_diff']['mismatched_pairs']} | "
            f"{record['flow_diff']['max_abs_diff']:,.6f} |"
        )
    lines.append("")
    lines.append("模式 A 第 1 轮成本逐项：")
    lines.append("")
    lines.append("| 科目 | NO | ALX | 差额 | 一致 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for row in payload["mode_a"][0]["cost_rows"]:
        lines.append(
            f"| {row['科目']} | {row['NO']:,.6f} | {row['ALX']:,.6f} | {row['差额']:,.6f} | "
            f"{'是' if row['一致'] else '否'} |"
        )
    lines.append("")
    for title, key, section in (
        ("模式 B：观测弧集优选", "mode_b", "四"),
        ("模式 C：全弧集优选 + Top-K", "mode_c", "五"),
    ):
        record = payload[key]
        lines.append(f"## {section}、{title}")
        lines.append("")
        lines.append(
            f"- 弧数：{record['arcs']}；状态：{record['status']}；求解器：{record['solver']}；"
            f"MIP Gap：{_gap_text(record['mip_gap'])}"
        )
        lines.append(f"- NO 选址：{', '.join(record['no_sites'])}")
        lines.append(f"- ALX 第 1 轮选址：{', '.join(record['alx_best_sites'])}")
        lines.append(f"- 选址一致：{'是' if record['sites_match'] else '否'}")
        lines.append(f"- 送达客户总量：{record['delivered_qty']:,.0f} 件")
        lines.append("")
        lines.append("| 科目 | NO | ALX（第 1 轮） | 差额 | 一致 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for row in record["cost_rows"]:
            lines.append(
                f"| {row['科目']} | {row['NO']:,.6f} | {row['ALX']:,.6f} | {row['差额']:,.6f} | "
                f"{'是' if row['一致'] else '否'} |"
            )
        lines.append("")
        lines.append("资产数量约束：")
        lines.append("")
        lines.append("| 约束 | 组 | 期间 | 开启数 | 下限 | 上限 | 满足 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for row in record["assets"]:
            max_open = "不限" if row["max_open"] is None else f"{row['max_open']:.0f}"
            lines.append(
                f"| {row['constraint_id']} | {row['group_name']} | {row['period']} | "
                f"{row['open_count']:.0f} | {row['min_open']:.0f} | {max_open} | "
                f"{'是' if row['satisfied'] else '否'} |"
            )
        lines.append("")
        distance_source = record.get("distance_source") or {}
        if distance_source:
            lines.append("距离来源（按实际流量体积加权）：")
            lines.append("")
            for source, share in sorted(distance_source.get("volume_share_by_source", {}).items()):
                volume = distance_source["volume_m3_by_source"][source]
                lanes = distance_source["lane_count_by_source"].get(source, 0)
                lines.append(f"- {source}：{share:.2%}（{volume:,.1f} m³，{lanes} 条在用弧）")
            lines.append("")
        if key == "mode_c":
            lines.append(
                f"Top-K 解池（实际 {len(record['solution_pool'])} 套，"
                f"严格单调劣化：{'是' if record['pool_monotone'] else '否'}）："
            )
            lines.append("")
            lines.append("| iteration | 目标值 | 选址 |")
            lines.append("| --- | --- | --- |")
            for row in record["solution_pool"]:
                lines.append(
                    f"| {row['iteration']} | {row['objective_total']:,.6f} | "
                    f"{', '.join(row['sites'])} |"
                )
            lines.append("")
            lines.append(
                f"- NO 解池与 ALX 10 轮选址集合的交集：{record['pool_site_set_overlap']} 套；"
                f"NO 解池内不同选址组合数：{record['pool_distinct_site_sets']}。"
            )
            verification = record["pool_verification"]
            lines.append("")
            lines.append(
                "解池交叉验证（把 ALX 10 轮与 NO 解池的选址集合逐一固定到全弧集模型上求最优，"
                f"解池末位目标值 {verification['pool_tail_objective']:,.6f}）："
            )
            lines.append("")
            lines.append("| 选址集合 | 固定后最优目标值 | 状态 | 在解池中的序号 | 目标值一致 | 优于解池末位 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for row in verification["rows"]:
                in_pool = "—" if row["in_pool_iteration"] is None else row["in_pool_iteration"]
                lines.append(
                    f"| {row['label']}（{', '.join(row['sites'])}） | "
                    f"{row['no_objective_total']:,.6f} | {row['status']} | {in_pool} | "
                    f"{'是' if row['objective_matches_pool'] else '否'} | "
                    f"{'是' if row['better_than_pool_tail'] else '否'} |"
                )
            lines.append("")
            lines.append(
                f"- 漏掉的更优网络：{verification['missed_better_networks']} 套；"
                f"解池内目标值与固定求解不一致：{verification['pool_objective_mismatches']} 套。"
            )
            lines.append("")
    lines.append("## 六、结论")
    lines.append("")
    for line in payload["conclusion"]:
        lines.append(f"- {line}")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    reference = load_reference()
    total_demand = sum(qty for _, _, qty in reference.demand)
    payload: dict[str, Any] = {
        "case": "NO_US_Distribution_Network",
        "alx_version": "3.4.3 Pro",
        "generated_by": "docs/evidence/phase2/no-l2/verify_no_l2_alx_us_dist.py",
        "period": {"start": START_DATE.isoformat(), "period_days": PERIOD_DAYS, "num_periods": 1},
        "reference": {
            "facilities": list(reference.facilities),
            "ports": list(reference.ports),
            "dcs": list(reference.dcs),
            "customers": len(reference.customers),
            "demand_rows": len(reference.demand),
            "total_demand_qty": total_demand,
            "path1_max_abs_diff": reference.path1_max_abs_diff,
            "detour_stats": reference.detour_stats,
            "detour_factor": reference.detour_factor,
            "observed_arcs": len(_observed_union(reference)),
            "full_arcs": len(_full_network(reference)),
        },
        "explained_constants": {
            "supply_cost": reference.iteration_costs[1].get("Total Supply Cost", 0.0),
            "note": "NO 无制造资质边即无 supply_edges，Supply Cost 作为常数项不参与选址决策。",
        },
    }
    payload["mode_a"] = run_mode_a(reference)
    print(f"模式 A 完成：{len(payload['mode_a'])} 轮", flush=True)
    payload["mode_b"] = run_mode_b(reference)
    print("模式 B 完成", flush=True)
    payload["mode_c"] = run_mode_c(reference)
    print("模式 C 完成", flush=True)

    mode_a_ok = all(
        record["status"] == "OPTIMAL"
        and record["sites_match"]
        and all(row["一致"] for row in record["cost_rows"])
        and record["flow_diff"]["mismatched_pairs"] == 0
        and abs(record["delivered_qty"] - total_demand) <= FLOW_TOLERANCE
        for record in payload["mode_a"]
    )
    mode_b_ok = (
        payload["mode_b"]["status"] == "OPTIMAL"
        and payload["mode_b"]["sites_match"]
        and all(row["一致"] for row in payload["mode_b"]["cost_rows"])
    )
    payload["conclusion"] = [
        f"模式 A（10 轮逐迭代复算）成本、选址与流量"
        f"{'全部一致' if mode_a_ok else '存在差异，见上表'}。",
        f"模式 B（观测弧集优选）"
        f"{'选址与成本均等于 ALX 第 1 轮' if mode_b_ok else '与 ALX 第 1 轮存在差异，见上表'}。",
        f"模式 C（全弧集 + Top-K）最优解与 ALX 第 1 轮"
        f"{'一致' if payload['mode_c']['sites_match'] else '不一致'}；"
        f"解池交叉验证漏掉更优网络 {payload['mode_c']['pool_verification']['missed_better_networks']} 套、"
        f"解池内目标值不一致 {payload['mode_c']['pool_verification']['pool_objective_mismatches']} 套。",
        "模式 C 使用回填距离，属敏感性检验：回填弧的距离为「球面 × 绕行系数」，"
        "与 ALX 道路里程存在系统性偏差，差异按距离来源与体积占比量化。",
    ]

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    json_path = EVIDENCE_DIR / "alx-us-dist-reconciliation.json"
    md_path = EVIDENCE_DIR / "alx-us-dist-reconciliation.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(_render_markdown(payload), encoding="utf-8")
    print(f"mode A iterations: {len(payload['mode_a'])} ok={mode_a_ok}")
    print(f"mode B sites match: {payload['mode_b']['sites_match']} ok={mode_b_ok}")
    print(f"mode C sites: {payload['mode_c']['no_sites']}")
    print(f"wrote {json_path}")
    print(f"wrote {md_path}")


if __name__ == "__main__":
    main()
