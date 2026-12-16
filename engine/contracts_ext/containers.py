"""进阶行业契约扩展 1：循环载具 / 周转箱 / 托盘回流闭环引擎（零案例硬编码）。"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, Field

from engine.adapters._calendar import resolve_tz, to_aware_dt

ContainerShortagePolicy = Literal["WAIT_RETURN", "PARTIAL_OR_BLOCK", "EXPEDITE_BUY"]


class ContainerTypeRecord(BaseModel):
    """载具类型主数据契约。"""

    container_type_id: str = Field(min_length=1)
    description: str = ""
    units_per_container: float = Field(gt=0.0)
    tare_weight_kg: float = Field(default=0.0, ge=0.0)
    volume_m3: float = Field(default=0.0, ge=0.0)
    cleaning_hours: float = Field(default=0.0, ge=0.0)
    replacement_cost_cny: float = Field(default=0.0, ge=0.0)


class ContainerSkuBindingRecord(BaseModel):
    """SKU 与循环载具装箱数绑定契约。"""

    sku_id: str = Field(min_length=1)
    container_type_id: str = Field(min_length=1)
    units_per_container: float | None = Field(default=None, gt=0.0)


class ContainerPoolPolicyRecord(BaseModel):
    """站点载具空箱池策略契约。"""

    site_id: str = Field(min_length=1)
    container_type_id: str = Field(min_length=1)
    initial_empty_qty: int = Field(ge=0)
    safety_empty_qty: int = Field(default=0, ge=0)
    return_lead_time_hours: float = Field(ge=0.0)
    return_loss_rate: float = Field(default=0.0, ge=0.0, lt=1.0)


class ContainerLedgerEventRecord(BaseModel):
    """载具空箱池库存与回流流水账契约。"""

    run_id: str = Field(min_length=1)
    event_id: str = Field(min_length=1)
    timestamp: datetime
    site_id: str = Field(min_length=1)
    container_type_id: str = Field(min_length=1)
    event_type: Literal["DISPATCH_FULL", "RETURN_EMPTY", "SHORTAGE_WAIT", "SHORTAGE_BLOCK", "EXPEDITE_BUY"]
    qty_containers: int = Field(ge=0)
    empty_pool_after: int = Field(ge=0)
    linked_trace_id: str = ""
    delay_hours: float = Field(default=0.0, ge=0.0)


@dataclass
class ContainerLoopResult:
    """循环载具回流仿真结果包。"""

    adjusted_flows_df: pd.DataFrame
    ledger_df: pd.DataFrame
    ending_pools: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)


def _clean_opt_float(val: Any) -> float | None:
    if val is None or (isinstance(val, float) and math.isnan(val)) or str(val).strip() == "":
        return None
    return float(val)


def _disruption_extra_hours(
    windows: list[dict[str, Any]],
    site_id: str,
    dest_site_id: str,
    container_type_id: str,
    arrive_dt: datetime,
    tz: Any,
) -> float:
    extra = 0.0
    for w in windows:
        w_site = w.get("site_id")
        w_dest = w.get("dest_site_id")
        w_ctype = w.get("container_type_id")
        if w_site and str(w_site) != site_id:
            continue
        if w_dest and str(w_dest) != dest_site_id:
            continue
        if w_ctype and str(w_ctype) != container_type_id:
            continue
        s_dt = to_aware_dt(w["start_at"], tz) if w.get("start_at") else None
        e_dt = to_aware_dt(w["end_at"], tz) if w.get("end_at") else None
        if s_dt is not None and arrive_dt < s_dt:
            continue
        if e_dt is not None and arrive_dt > e_dt:
            continue
        extra += max(0.0, float(w.get("extra_hours", 0.0)))
    return extra


def simulate_returnable_container_loop(
    flows_df: pd.DataFrame,
    container_types_df: pd.DataFrame,
    sku_bindings_df: pd.DataFrame,
    pool_policies_df: pd.DataFrame,
    run_id: str = "RUN_CONT",
    shortage_policy: ContainerShortagePolicy = "WAIT_RETURN",
    return_delay_multiplier: float = 1.0,
    return_disruption_windows: list[dict[str, Any]] | None = None,
    timezone: str = "Asia/Shanghai",
) -> ContainerLoopResult:
    """按事件驱动方式模拟空周转箱发运占用、回流延迟与缺箱限发传导，并核对箱数守恒。"""
    tz = resolve_tz(timezone)
    mult = max(0.0, float(return_delay_multiplier))
    windows = list(return_disruption_windows or [])

    # 1. Pydantic 校验并构建索引
    ctypes: dict[str, ContainerTypeRecord] = {}
    for _, r in container_types_df.iterrows():
        rec = ContainerTypeRecord.model_validate(
            {
                "container_type_id": str(r["container_type_id"]),
                "description": str(r.get("description", "") or ""),
                "units_per_container": float(r["units_per_container"]),
                "tare_weight_kg": float(r.get("tare_weight_kg", 0.0) or 0.0),
                "volume_m3": float(r.get("volume_m3", 0.0) or 0.0),
                "cleaning_hours": float(r.get("cleaning_hours", 0.0) or 0.0),
                "replacement_cost_cny": float(r.get("replacement_cost_cny", 0.0) or 0.0),
            }
        )
        ctypes[rec.container_type_id] = rec

    bindings: dict[str, ContainerSkuBindingRecord] = {}
    for _, r in sku_bindings_df.iterrows():
        rec = ContainerSkuBindingRecord.model_validate(
            {
                "sku_id": str(r["sku_id"]),
                "container_type_id": str(r["container_type_id"]),
                "units_per_container": _clean_opt_float(r.get("units_per_container")),
            }
        )
        if rec.container_type_id not in ctypes:
            raise ValueError(f"SKU {rec.sku_id} 绑定了未知载具类型: {rec.container_type_id}")
        bindings[rec.sku_id] = rec

    policies: dict[tuple[str, str], ContainerPoolPolicyRecord] = {}
    empty_pool: dict[tuple[str, str], int] = {}
    in_transit_heap: dict[tuple[str, str], list[tuple[float, int, int]]] = {}
    loss_acc: dict[tuple[str, str], float] = {}
    attrition_by_pool: dict[tuple[str, str], int] = {}
    expedite_by_pool: dict[tuple[str, str], int] = {}
    breaches_by_pool: dict[tuple[str, str], int] = {}

    for _, r in pool_policies_df.iterrows():
        rec = ContainerPoolPolicyRecord.model_validate(
            {
                "site_id": str(r["site_id"]),
                "container_type_id": str(r["container_type_id"]),
                "initial_empty_qty": int(r["initial_empty_qty"]),
                "safety_empty_qty": int(r.get("safety_empty_qty", 0) or 0),
                "return_lead_time_hours": float(r["return_lead_time_hours"]),
                "return_loss_rate": float(r.get("return_loss_rate", 0.0) or 0.0),
            }
        )
        if rec.container_type_id not in ctypes:
            raise ValueError(f"空箱池 {rec.site_id} 引用了未知载具类型: {rec.container_type_id}")
        key = (rec.site_id, rec.container_type_id)
        policies[key] = rec
        empty_pool[key] = int(rec.initial_empty_qty)
        in_transit_heap[key] = []
        loss_acc[key] = 0.0
        attrition_by_pool[key] = 0
        expedite_by_pool[key] = 0
        breaches_by_pool[key] = 0

    ledger_rows: list[dict[str, Any]] = []
    ev_seq = 0

    def _append_ledger(
        ts_dt: datetime,
        site_id: str,
        ctype_id: str,
        ev_type: Literal["DISPATCH_FULL", "RETURN_EMPTY", "SHORTAGE_WAIT", "SHORTAGE_BLOCK", "EXPEDITE_BUY"],
        qty: int,
        pool_after: int,
        trace_id: str = "",
        delay_h: float = 0.0,
    ) -> None:
        nonlocal ev_seq
        ev_seq += 1
        rec = ContainerLedgerEventRecord.model_validate(
            {
                "run_id": run_id,
                "event_id": f"CEV_{ev_seq:06d}",
                "timestamp": ts_dt,
                "site_id": site_id,
                "container_type_id": ctype_id,
                "event_type": ev_type,
                "qty_containers": int(qty),
                "empty_pool_after": int(pool_after),
                "linked_trace_id": trace_id,
                "delay_hours": round(float(delay_h), 4),
            }
        )
        ledger_rows.append({**rec.model_dump(), "timestamp": rec.timestamp.isoformat()})

    def _settle_returns_until(key: tuple[str, str], up_to_ts: float) -> None:
        heap = in_transit_heap[key]
        pol = policies[key]
        site_id, ctype_id = key
        while heap and heap[0][0] <= up_to_ts + 1e-9:
            ready_ts, _, ret_qty = heapq.heappop(heap)
            exact_loss = ret_qty * pol.return_loss_rate + loss_acc[key]
            lost = min(ret_qty, int(math.floor(exact_loss + 1e-9)))
            loss_acc[key] = max(0.0, exact_loss - lost)
            usable = ret_qty - lost
            attrition_by_pool[key] += lost
            empty_pool[key] += usable
            ret_dt = datetime.fromtimestamp(ready_ts, tz=tz)
            _append_ledger(ret_dt, site_id, ctype_id, "RETURN_EMPTY", usable, empty_pool[key])

    # 2. 按发运时刻排序遍历流向表
    adjusted_rows: list[dict[str, Any]] = []
    heap_seq = 0
    total_dispatched_containers = 0
    emergency_cost_cny = 0.0

    if not flows_df.empty:
        work = flows_df.copy()
        work["_dep_dt"] = work["depart_at"].apply(lambda v: to_aware_dt(v, tz))
        work["_arr_dt"] = work["arrive_at"].apply(lambda v: to_aware_dt(v, tz))
        work = work.sort_values(["_dep_dt", "trace_id"]).reset_index(drop=True)

        for _, row in work.iterrows():
            raw_dict = {k: v for k, v in row.items() if k not in ("_dep_dt", "_arr_dt")}
            origin = str(row["origin_site_id"])
            dest = str(row["dest_site_id"])
            sku = str(row["sku_id"])
            trace_id = str(row["trace_id"])
            qty_units = float(row["shipped_qty"])
            dep_dt: datetime = row["_dep_dt"]
            arr_dt: datetime = row["_arr_dt"]
            transit_td = max(timedelta(0), arr_dt - dep_dt)

            bind = bindings.get(sku)
            key = (origin, bind.container_type_id) if bind is not None else None
            if bind is None or key is None or key not in policies:
                adjusted_rows.append(
                    {
                        **raw_dict,
                        "container_type_id": "",
                        "required_containers": 0,
                        "allocated_containers": 0,
                        "container_delay_hours": 0.0,
                        "blocked_by_container_flag": False,
                        "blocked_qty_units": 0.0,
                        "adjusted_depart_at": dep_dt.isoformat(),
                        "adjusted_arrive_at": arr_dt.isoformat(),
                    }
                )
                continue

            ctype = ctypes[bind.container_type_id]
            pol = policies[key]
            upp = float(bind.units_per_container or ctype.units_per_container)
            req_boxes = max(1, int(math.ceil(qty_units / upp)))

            _settle_returns_until(key, dep_dt.timestamp())
            actual_dep_dt = dep_dt
            alloc_boxes = req_boxes
            blocked_units = 0.0
            delay_h = 0.0
            blocked_flag = False

            if empty_pool[key] < req_boxes:
                blocked_flag = True
                if shortage_policy == "EXPEDITE_BUY":
                    buy_qty = req_boxes - empty_pool[key]
                    empty_pool[key] += buy_qty
                    expedite_by_pool[key] += buy_qty
                    emergency_cost_cny += buy_qty * ctype.replacement_cost_cny
                    _append_ledger(dep_dt, origin, ctype.container_type_id, "EXPEDITE_BUY", buy_qty, empty_pool[key], trace_id)
                elif shortage_policy == "WAIT_RETURN":
                    heap = in_transit_heap[key]
                    last_wait_dt = dep_dt
                    while empty_pool[key] < req_boxes and heap:
                        next_ts = heap[0][0]
                        _settle_returns_until(key, next_ts)
                        last_wait_dt = max(last_wait_dt, datetime.fromtimestamp(next_ts, tz=tz))
                    if empty_pool[key] >= req_boxes:
                        actual_dep_dt = last_wait_dt
                        delay_h = max(0.0, (actual_dep_dt - dep_dt).total_seconds() / 3600.0)
                        _append_ledger(
                            actual_dep_dt,
                            origin,
                            ctype.container_type_id,
                            "SHORTAGE_WAIT",
                            req_boxes,
                            empty_pool[key],
                            trace_id,
                            delay_h,
                        )
                    else:
                        alloc_boxes = empty_pool[key]
                        actual_dep_dt = last_wait_dt
                        delay_h = max(0.0, (actual_dep_dt - dep_dt).total_seconds() / 3600.0)
                        max_ship_units = alloc_boxes * upp
                        blocked_units = max(0.0, round(qty_units - max_ship_units, 4))
                        _append_ledger(
                            actual_dep_dt,
                            origin,
                            ctype.container_type_id,
                            "SHORTAGE_BLOCK",
                            req_boxes - alloc_boxes,
                            empty_pool[key],
                            trace_id,
                            delay_h,
                        )
                else:  # PARTIAL_OR_BLOCK
                    alloc_boxes = empty_pool[key]
                    max_ship_units = alloc_boxes * upp
                    blocked_units = max(0.0, round(qty_units - max_ship_units, 4))
                    _append_ledger(
                        dep_dt,
                        origin,
                        ctype.container_type_id,
                        "SHORTAGE_BLOCK",
                        req_boxes - alloc_boxes,
                        empty_pool[key],
                        trace_id,
                        0.0,
                    )

            empty_pool[key] -= alloc_boxes
            if empty_pool[key] < pol.safety_empty_qty:
                breaches_by_pool[key] += 1

            actual_arr_dt = actual_dep_dt + transit_td
            if alloc_boxes > 0:
                total_dispatched_containers += alloc_boxes
                _append_ledger(
                    actual_dep_dt,
                    origin,
                    ctype.container_type_id,
                    "DISPATCH_FULL",
                    alloc_boxes,
                    empty_pool[key],
                    trace_id,
                    delay_h,
                )
                extra_h = _disruption_extra_hours(windows, origin, dest, ctype.container_type_id, actual_arr_dt, tz)
                ret_h = pol.return_lead_time_hours * mult + ctype.cleaning_hours + extra_h
                ready_dt = actual_arr_dt + timedelta(hours=ret_h)
                heap_seq += 1
                heapq.heappush(in_transit_heap[key], (ready_dt.timestamp(), heap_seq, alloc_boxes))

            adjusted_rows.append(
                {
                    **raw_dict,
                    "container_type_id": ctype.container_type_id,
                    "required_containers": req_boxes,
                    "allocated_containers": alloc_boxes,
                    "container_delay_hours": round(delay_h, 4),
                    "blocked_by_container_flag": blocked_flag,
                    "blocked_qty_units": blocked_units,
                    "adjusted_depart_at": actual_dep_dt.isoformat(),
                    "adjusted_arrive_at": actual_arr_dt.isoformat(),
                }
            )

    # 3. 期末回流总账与箱数守恒校验
    ending_pools: dict[tuple[str, str], dict[str, Any]] = {}
    conservation_ok = True
    total_attrition = 0
    total_expedite = 0
    total_breaches = 0

    for key, pol in policies.items():
        in_transit_qty = sum(item[2] for item in in_transit_heap[key])
        end_empty = empty_pool[key]
        lhs = pol.initial_empty_qty + expedite_by_pool[key] - attrition_by_pool[key]
        rhs = end_empty + in_transit_qty
        if lhs != rhs:
            conservation_ok = False
        total_attrition += attrition_by_pool[key]
        total_expedite += expedite_by_pool[key]
        total_breaches += breaches_by_pool[key]
        ending_pools[key] = {
            "initial_empty_qty": pol.initial_empty_qty,
            "ending_empty_qty": end_empty,
            "ending_in_transit_qty": in_transit_qty,
            "attrition_qty": attrition_by_pool[key],
            "expedite_bought_qty": expedite_by_pool[key],
            "safety_breaches": breaches_by_pool[key],
            "conservation_balanced": lhs == rhs,
        }

    adj_df = pd.DataFrame(adjusted_rows)
    ledger_df = pd.DataFrame(
        ledger_rows,
        columns=[
            "run_id",
            "event_id",
            "timestamp",
            "site_id",
            "container_type_id",
            "event_type",
            "qty_containers",
            "empty_pool_after",
            "linked_trace_id",
            "delay_hours",
        ],
    )

    containerized_cnt = int((adj_df["required_containers"] > 0).sum()) if not adj_df.empty else 0
    blocked_cnt = int(adj_df["blocked_by_container_flag"].sum()) if not adj_df.empty else 0
    delays = adj_df.loc[adj_df["container_delay_hours"] > 0, "container_delay_hours"] if not adj_df.empty else pd.Series([], dtype=float)
    summary = {
        "run_id": run_id,
        "shortage_policy": shortage_policy,
        "return_delay_multiplier": mult,
        "total_shipments": int(len(adj_df)),
        "containerized_shipments": containerized_cnt,
        "blocked_shipments_count": blocked_cnt,
        "blocked_rate": round(blocked_cnt / max(1, containerized_cnt), 4),
        "total_blocked_units": round(float(adj_df["blocked_qty_units"].sum()), 4) if not adj_df.empty else 0.0,
        "avg_container_delay_hours": round(float(adj_df["container_delay_hours"].mean()), 4) if not adj_df.empty else 0.0,
        "max_container_delay_hours": round(float(delays.max()), 4) if not delays.empty else 0.0,
        "total_containers_dispatched": int(total_dispatched_containers),
        "container_attrition_count": int(total_attrition),
        "expedite_buy_containers": int(total_expedite),
        "emergency_cost_cny": round(emergency_cost_cny, 2),
        "safety_pool_breaches": int(total_breaches),
        "conservation_ok": conservation_ok,
    }
    return ContainerLoopResult(
        adjusted_flows_df=adj_df,
        ledger_df=ledger_df,
        ending_pools=ending_pools,
        summary=summary,
    )
