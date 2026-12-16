"""阶段 6 运行快照同步器与短周期滚动预测引擎（零案例硬编码）。

将时点实态快照（站点库存、在途运单 ETA、车间 WIP 在制、锁定订单与滚动预测、活动风险事件）
非侵入地覆写至基准 ``CaseBundle`` 副本，驱动快循环仿真并输出库存投影与产线负荷台账。
"""

from __future__ import annotations

import copy
import json
import math
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from pydantic import BaseModel, Field, model_validator

from engine.adapters._calendar import extract_closed_intervals_by_object, resolve_tz, to_aware_dt
from engine.adapters.protocols import ShopfloorAdapter
from engine.orchestrator import FastLoopResult, run_fast_loop
from engine.scenario_loader import CaseBundle
from engine.storage import save_fast_loop_run_to_db


class InventorySnapshotRecord(BaseModel):
    """时点站点实时库存明细。"""

    site_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    on_hand_qty: float = Field(ge=0.0)
    reserved_qty: float = Field(default=0.0, ge=0.0)


class InTransitShipmentRecord(BaseModel):
    """时点在途调拨/采购运单明细。"""

    shipment_id: str = Field(min_length=1)
    origin_site_id: str = Field(min_length=1)
    dest_site_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    qty: float = Field(gt=0.0)
    eta_at: datetime


class WipOrderRecord(BaseModel):
    """时点车间在制工单明细。"""

    wo_id: str = Field(min_length=1)
    factory_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    remaining_qty: float = Field(gt=0.0)
    completed_qty: float = Field(default=0.0, ge=0.0)
    expected_finish_at: datetime
    line_id: str | None = None
    trace_id: str | None = None


class RollingDemandOrderRecord(BaseModel):
    """滚动窗口内已锁定订单与短期需求预测。"""

    trace_id: str = Field(min_length=1)
    customer_id: str = Field(min_length=1)
    sku_id: str = Field(min_length=1)
    order_qty: float = Field(gt=0.0)
    order_created_at: datetime
    customer_due_at: datetime
    is_locked: bool = True

    @model_validator(mode="after")
    def _check_due_after_create(self) -> RollingDemandOrderRecord:
        if self.customer_due_at < self.order_created_at:
            raise ValueError("customer_due_at 不得早于 order_created_at")
        return self


class OperationalSnapshot(BaseModel):
    """运营级数字孪生时点实态快照契约。"""

    snapshot_id: str = Field(min_length=1)
    as_of: datetime
    horizon_weeks: int = Field(default=4, ge=1, le=12)
    inventory: list[InventorySnapshotRecord] = Field(default_factory=list)
    in_transit: list[InTransitShipmentRecord] = Field(default_factory=list)
    wip_orders: list[WipOrderRecord] = Field(default_factory=list)
    rolling_orders: list[RollingDemandOrderRecord] = Field(default_factory=list)
    active_events: list[dict[str, Any]] = Field(default_factory=list)
    notes: str = ""


@dataclass
class RollingForecastResult:
    """单期数字孪生滚动预测完整结果包。"""

    snapshot_id: str
    as_of: str
    horizon_weeks: int
    run_id: str
    rolling_bundle: CaseBundle
    fast_result: FastLoopResult
    snapshot_meta: dict[str, Any] = field(default_factory=dict)
    projected_inventory_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    line_load_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    elapsed_seconds: float = 0.0


def load_snapshot(path: Path | str) -> OperationalSnapshot:
    """从 JSON 或 YAML 文件加载并校验 ``OperationalSnapshot``。"""
    fp = Path(path)
    if not fp.is_file():
        raise FileNotFoundError(f"快照文件不存在: {fp}")
    text = fp.read_text(encoding="utf-8")
    if fp.suffix.lower() in (".yaml", ".yml"):
        raw = yaml.safe_load(text) or {}
    else:
        raw = json.loads(text)
    return OperationalSnapshot.model_validate(raw)


def save_snapshot(snapshot: OperationalSnapshot, path: Path | str) -> Path:
    """将 ``OperationalSnapshot`` 持久化为 JSON 或 YAML 文件。"""
    fp = Path(path)
    fp.parent.mkdir(parents=True, exist_ok=True)
    payload = json.loads(snapshot.model_dump_json())
    if fp.suffix.lower() in (".yaml", ".yml"):
        fp.write_text(yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
    else:
        fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return fp


def _build_wip_table_for_simio(wip_orders: list[WipOrderRecord]) -> pd.DataFrame:
    cols = [
        "OrderId",
        "CurrentRouteNumber",
        "CurrentResource",
        "FractionOfSetupCompleted",
        "CompletedQuantity",
        "AccruedCost",
    ]
    rows = []
    for w in wip_orders:
        rows.append(
            {
                "OrderId": w.wo_id,
                "CurrentRouteNumber": 10,
                "CurrentResource": w.line_id or "",
                "FractionOfSetupCompleted": 1.0,
                "CompletedQuantity": float(w.completed_qty),
                "AccruedCost": 0.0,
            }
        )
    return pd.DataFrame(rows, columns=cols)


def apply_snapshot_to_bundle(
    base_bundle: CaseBundle,
    snapshot: OperationalSnapshot,
) -> tuple[CaseBundle, dict[str, Any]]:
    """以不可变深拷贝方式将时点快照覆写到基准 ``CaseBundle``，构造短周期滚动副本。"""
    tz = resolve_tz(base_bundle.manifest.timezone)
    as_of_dt = to_aware_dt(snapshot.as_of, tz)
    horizon_weeks = int(snapshot.horizon_weeks)
    horizon_end_dt = as_of_dt + timedelta(days=horizon_weeks * 7)

    # 1. 更新清单与深拷贝各主数据表（绝不污染 base_bundle）
    new_manifest = base_bundle.manifest.model_copy(
        update={
            "horizon_start": as_of_dt,
            "horizon_weeks": horizon_weeks,
        }
    )

    inv_df = base_bundle.inventory_policies.copy(deep=True)
    inv_index: dict[tuple[str, str], int] = {
        (str(r["facility_id"]), str(r["sku_id"])): int(idx)
        for idx, r in inv_df.iterrows()
    }

    overwritten_inv = 0
    added_inv = 0
    for rec in snapshot.inventory:
        net_qty = round(max(0.0, float(rec.on_hand_qty) - float(rec.reserved_qty)), 4)
        key = (rec.site_id, rec.sku_id)
        if key in inv_index:
            inv_df.at[inv_index[key], "initial_on_hand"] = net_qty
            overwritten_inv += 1
        else:
            new_row = {
                "facility_id": rec.site_id,
                "sku_id": rec.sku_id,
                "initial_on_hand": net_qty,
                "safety_stock_s": round(net_qty * 0.4, 2),
                "target_max_S": round(max(net_qty * 1.2, 10.0), 2),
                "annual_holding_rate": 0.15,
                "stockout_penalty_cny_per_unit": 100.0,
            }
            inv_df = pd.concat([inv_df, pd.DataFrame([new_row])], ignore_index=True)
            inv_index[key] = len(inv_df) - 1
            added_inv += 1

    # 2. 在途运单：落入首周的直接折入可用初态库存，跨周在途记入分周到达台账
    w1_in_transit: dict[tuple[str, str], float] = {}
    post_w1_in_transit: dict[tuple[str, str], float] = {}
    scheduled_arrivals: list[dict[str, Any]] = []
    w1_cutoff = as_of_dt + timedelta(days=7)

    for tr in snapshot.in_transit:
        eta_dt = to_aware_dt(tr.eta_at, tz)
        if eta_dt < as_of_dt or eta_dt >= horizon_end_dt:
            continue
        key = (tr.dest_site_id, tr.sku_id)
        qty = float(tr.qty)
        wk_no = min(horizon_weeks, max(1, int((eta_dt - as_of_dt).days // 7) + 1))
        scheduled_arrivals.append(
            {
                "shipment_id": tr.shipment_id,
                "origin_site_id": tr.origin_site_id,
                "dest_site_id": tr.dest_site_id,
                "sku_id": tr.sku_id,
                "qty": qty,
                "period_id": f"W{wk_no:02d}",
                "eta_at": eta_dt.isoformat(),
            }
        )
        if eta_dt < w1_cutoff:
            w1_in_transit[key] = w1_in_transit.get(key, 0.0) + qty
            if key in inv_index:
                inv_df.at[inv_index[key], "initial_on_hand"] = round(
                    float(inv_df.at[inv_index[key], "initial_on_hand"]) + qty, 4
                )
        else:
            post_w1_in_transit[key] = post_w1_in_transit.get(key, 0.0) + qty

    # 3. 车间在制 WIP 工时统计（供产线负荷叠加及 L2 Simio WorkInProcess 同步）
    line_rates = {
        str(r["line_id"]): max(1.0, float(r["rate_units_per_hour"]))
        for _, r in base_bundle.production_lines.iterrows()
    }
    fac_avg_rate: dict[str, float] = {}
    if not base_bundle.production_lines.empty:
        for fid, grp in base_bundle.production_lines.groupby("factory_id"):
            fac_avg_rate[str(fid)] = max(1.0, float(grp["rate_units_per_hour"].mean()))

    wip_hours_by_line: dict[str, float] = {}
    wip_hours_by_factory: dict[str, float] = {}
    for w in snapshot.wip_orders:
        rate = line_rates.get(w.line_id or "", fac_avg_rate.get(w.factory_id, 50.0))
        hrs = float(w.remaining_qty) / max(1.0, rate)
        wip_hours_by_factory[w.factory_id] = wip_hours_by_factory.get(w.factory_id, 0.0) + hrs
        if w.line_id:
            wip_hours_by_line[w.line_id] = wip_hours_by_line.get(w.line_id, 0.0) + hrs

    # 4. 滚动订单窗口对齐
    orders_source = "snapshot_rolling_orders"
    if snapshot.rolling_orders:
        dem_rows = [
            {
                "trace_id": o.trace_id,
                "customer_id": o.customer_id,
                "sku_id": o.sku_id,
                "order_qty": float(o.order_qty),
                "order_created_at": to_aware_dt(o.order_created_at, tz).isoformat(),
                "customer_due_at": to_aware_dt(o.customer_due_at, tz).isoformat(),
            }
            for o in snapshot.rolling_orders
        ]
        demand_df = pd.DataFrame(
            dem_rows,
            columns=["trace_id", "customer_id", "sku_id", "order_qty", "order_created_at", "customer_due_at"],
        )
    else:
        base_dem = base_bundle.demand_orders.copy()
        if not base_dem.empty:
            c_dts = base_dem["order_created_at"].apply(lambda v: to_aware_dt(v, tz))
            mask = (c_dts >= as_of_dt) & (c_dts < horizon_end_dt)
            sliced = base_dem[mask].copy()
            if not sliced.empty:
                orders_source = "baseline_window_slice"
                demand_df = sliced.reset_index(drop=True)
            else:
                # 若快照时间越出基准需求表窗口，则平移基准需求前 horizon_weeks 周以保持有效推演
                orders_source = "shifted_baseline"
                base_start = to_aware_dt(base_bundle.manifest.horizon_start, tz)
                shift_td = as_of_dt - base_start
                sub_mask = c_dts < (base_start + timedelta(days=horizon_weeks * 7))
                sub = base_dem[sub_mask].copy()
                if sub.empty:
                    sub = base_dem.head(min(20, len(base_dem))).copy()
                sub["order_created_at"] = sub["order_created_at"].apply(
                    lambda v: (to_aware_dt(v, tz) + shift_td).isoformat()
                )
                sub["customer_due_at"] = sub["customer_due_at"].apply(
                    lambda v: (to_aware_dt(v, tz) + shift_td).isoformat()
                )
                demand_df = sub.reset_index(drop=True)
        else:
            demand_df = base_dem

    # 5. 合并活动风险事件
    events_df = base_bundle.events.copy(deep=True)
    if snapshot.active_events:
        extra_events: list[dict[str, Any]] = []
        for idx_ev, ev in enumerate(snapshot.active_events, start=1):
            extra_events.append(
                {
                    "event_id": str(ev.get("event_id") or f"TWIN_EV_{idx_ev:03d}"),
                    "name": str(ev.get("name") or f"TwinEvent_{idx_ev}"),
                    "event_type": str(ev.get("event_type") or "FacilityStateChange"),
                    "target_kind": str(ev.get("target_kind") or "Facility"),
                    "target_object": str(ev.get("target_object") or ""),
                    "new_state": ev.get("new_state"),
                    "coefficient": ev.get("coefficient"),
                    "occurrence_type": str(ev.get("occurrence_type") or "Date"),
                    "occurrence_at": to_aware_dt(ev.get("occurrence_at") or as_of_dt, tz).isoformat(),
                    "end_at": to_aware_dt(ev["end_at"], tz).isoformat() if ev.get("end_at") else None,
                    "delay_days": ev.get("delay_days"),
                    "trigger": ev.get("trigger"),
                    "probability": float(ev.get("probability", 1.0)),
                }
            )
        extra_df = pd.DataFrame(extra_events)
        events_df = pd.concat([events_df, extra_df], ignore_index=True) if not events_df.empty else extra_df

    rolling_bundle = replace(
        base_bundle,
        manifest=new_manifest,
        scenario_id=f"{base_bundle.scenario_id}__{snapshot.snapshot_id}",
        scenario_description=f"Digital Twin Rolling Snapshot @ {as_of_dt.isoformat()}",
        sites=base_bundle.sites.copy(deep=True),
        products=base_bundle.products.copy(deep=True),
        bom=base_bundle.bom.copy(deep=True),
        supplier_catalog=base_bundle.supplier_catalog.copy(deep=True),
        production_lines=base_bundle.production_lines.copy(deep=True),
        changeover_matrix=base_bundle.changeover_matrix.copy(deep=True),
        transport_lanes=base_bundle.transport_lanes.copy(deep=True),
        inventory_policies=inv_df,
        sourcing_rules=base_bundle.sourcing_rules.copy(deep=True),
        demand_orders=demand_df,
        facility_expenses=base_bundle.facility_expenses.copy(deep=True),
        events=events_df,
        period_demand_multipliers=copy.deepcopy(base_bundle.period_demand_multipliers),
        path_co2_per_unit=copy.deepcopy(base_bundle.path_co2_per_unit),
        fleets=base_bundle.fleets.copy(deep=True),
    )

    meta = {
        "snapshot_id": snapshot.snapshot_id,
        "as_of": as_of_dt.isoformat(),
        "horizon_end": horizon_end_dt.isoformat(),
        "horizon_weeks": horizon_weeks,
        "orders_source": orders_source,
        "overwritten_inventory_count": overwritten_inv,
        "added_inventory_count": added_inv,
        "in_transit_count": len(scheduled_arrivals),
        "w1_in_transit_by_site_sku": w1_in_transit,
        "post_w1_in_transit_by_site_sku": post_w1_in_transit,
        "scheduled_arrivals": scheduled_arrivals,
        "wip_orders_count": len(snapshot.wip_orders),
        "wip_hours_by_line": wip_hours_by_line,
        "wip_hours_by_factory": wip_hours_by_factory,
        "wip_table": _build_wip_table_for_simio(snapshot.wip_orders),
    }
    return rolling_bundle, meta


def _build_projected_inventory_and_line_load(
    bundle: CaseBundle,
    fast_res: FastLoopResult,
    meta: dict[str, Any],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    horizon_weeks = int(bundle.manifest.horizon_weeks)
    horizon_end = horizon_start + timedelta(days=horizon_weeks * 7)

    site_types = {str(r["site_id"]): str(r["site_type"]) for _, r in bundle.sites.iterrows()}
    site_coords = {
        str(r["site_id"]): (float(r["latitude"]), float(r["longitude"]))
        for _, r in bundle.sites.iterrows()
    }
    dc_ids = [sid for sid, st in site_types.items() if st in ("DC", "CROSS_DOCK")]

    # 客户 -> DC 映射
    cust_dc: dict[str, str] = {}
    if not bundle.sourcing_rules.empty:
        for _, sr in bundle.sourcing_rules.iterrows():
            dest = str(sr["destination_id"])
            if site_types.get(dest) == "CUSTOMER":
                srcs = [x.strip() for x in str(sr["source_ids"]).split(";") if x.strip() in dc_ids]
                if srcs:
                    cust_dc[dest] = srcs[0]
    for cid, st in site_types.items():
        if st == "CUSTOMER" and cid not in cust_dc and dc_ids:
            clat, clon = site_coords[cid]
            cust_dc[cid] = min(
                dc_ids,
                key=lambda d: math.hypot((clat - site_coords[d][0]) * 111.0, (clon - site_coords[d][1]) * 95.0),
            )

    dc_sku_demand: dict[tuple[str, str], float] = {}
    for _, tr in fast_res.orders_trace_df.iterrows():
        did = cust_dc.get(str(tr["customer_id"]), dc_ids[0] if dc_ids else "")
        if did:
            key = (did, str(tr["sku_id"]))
            dc_sku_demand[key] = dc_sku_demand.get(key, 0.0) + float(tr["order_qty"])

    dc_sku_delivered: dict[tuple[str, str], float] = {}
    if not fast_res.interplant_flows_df.empty:
        for _, fl in fast_res.interplant_flows_df.iterrows():
            if not bool(fl.get("stockout_flag", False)):
                key = (str(fl["dest_site_id"]), str(fl["sku_id"]))
                dc_sku_delivered[key] = dc_sku_delivered.get(key, 0.0) + float(fl["shipped_qty"])

    # 工厂原材料 BOM 需求 & 供应商可用度（判断是否处于断供窗口）
    bom_map: dict[str, list[tuple[str, float]]] = {}
    for _, br in bundle.bom.iterrows():
        bom_map.setdefault(str(br["finished_sku_id"]), []).append(
            (str(br["component_sku_id"]), float(br["component_qty"]))
        )
    fac_rm_demand: dict[tuple[str, str], float] = {}
    for _, po in fast_res.plant_orders_df.iterrows():
        fid = str(po["factory_id"])
        sku = str(po["sku_id"])
        qty = float(po["planned_qty"])
        for comp, cqty in bom_map.get(sku, []):
            fac_rm_demand[(fid, comp)] = fac_rm_demand.get((fid, comp), 0.0) + qty * cqty

    closed_map = extract_closed_intervals_by_object(bundle.events, horizon_start, tz)
    rm_suppliers: dict[str, list[str]] = {}
    for _, sr in bundle.supplier_catalog.iterrows():
        rm_suppliers.setdefault(str(sr["raw_sku_id"]), []).append(str(sr["supplier_id"]))

    def _supplier_avail_ratio(rm_sku: str) -> float:
        sups = rm_suppliers.get(rm_sku, [])
        if not sups:
            return 1.0
        total_h = max(1.0, (horizon_end - horizon_start).total_seconds() / 3600.0)
        avail_scores = []
        for sup_id in sups:
            closed_h = 0.0
            for b_s, b_e in closed_map.get(sup_id, []):
                os_dt, oe_dt = max(horizon_start, b_s), min(horizon_end, b_e)
                if oe_dt > os_dt:
                    closed_h += (oe_dt - os_dt).total_seconds() / 3600.0
            avail_scores.append(max(0.0, 1.0 - closed_h / total_h))
        return max(avail_scores) if avail_scores else 1.0

    w1_tr_map: dict[tuple[str, str], float] = meta.get("w1_in_transit_by_site_sku", {})
    post_w1_tr_map: dict[tuple[str, str], float] = meta.get("post_w1_in_transit_by_site_sku", {})

    inv_proj_rows: list[dict[str, Any]] = []
    for _, ip in bundle.inventory_policies.iterrows():
        sid = str(ip["facility_id"])
        sku = str(ip["sku_id"])
        init_eff = float(ip["initial_on_hand"])
        ss = float(ip["safety_stock_s"])
        pen = float(ip.get("stockout_penalty_cny_per_unit", 0.0) or 0.0)
        post_tr = float(post_w1_tr_map.get((sid, sku), 0.0))
        tot_tr = float(w1_tr_map.get((sid, sku), 0.0)) + post_tr

        st = site_types.get(sid, "")
        if st in ("DC", "CROSS_DOCK"):
            dem_q = dc_sku_demand.get((sid, sku), 0.0)
            rep_q = dc_sku_delivered.get((sid, sku), 0.0)
            proj_end = max(0.0, init_eff + post_tr + rep_q - dem_q)
        elif st == "FACTORY":
            dem_q = fac_rm_demand.get((sid, sku), 0.0)
            sup_avail = _supplier_avail_ratio(sku)
            # 若存在可用供应且无长期断供，可按需求补货；若供应商闭厂断供，则仅消耗现有库存+在途
            rep_q = dem_q * sup_avail if sup_avail >= 0.85 else 0.0
            proj_end = max(0.0, init_eff + post_tr + rep_q - dem_q)
        else:
            dem_q = 0.0
            proj_end = init_eff + post_tr

        cov = round(proj_end / ss, 4) if ss > 1e-6 else 1.0
        inv_proj_rows.append(
            {
                "site_id": sid,
                "site_type": st,
                "sku_id": sku,
                "initial_effective_qty": round(init_eff, 2),
                "in_transit_qty": round(tot_tr, 2),
                "projected_demand_qty": round(dem_q, 2),
                "projected_ending_qty": round(proj_end, 2),
                "safety_stock_s": round(ss, 2),
                "ss_coverage_ratio": cov,
                "stockout_penalty_cny_per_unit": pen,
            }
        )

    proj_inv_df = pd.DataFrame(inv_proj_rows)

    # 构建产线分周负荷表
    line_rates = {
        str(r["line_id"]): max(1.0, float(r["rate_units_per_hour"]))
        for _, r in bundle.production_lines.iterrows()
    }
    line_fams = {
        str(r["line_id"]): {x.strip() for x in str(r.get("supported_families", "")).split(";") if x.strip()}
        for _, r in bundle.production_lines.iterrows()
    }
    sku_fam = {str(r["sku_id"]): str(r["product_family"]) for _, r in bundle.products.iterrows()}
    lines_by_fac: dict[str, list[str]] = {}
    for _, r in bundle.production_lines.iterrows():
        lines_by_fac.setdefault(str(r["factory_id"]), []).append(str(r["line_id"]))

    # 将计划工单按 (factory_id, period_id, compatible_line) 均摊估算负荷工时
    line_period_work_h: dict[tuple[str, str], float] = {}
    for _, po in fast_res.plant_orders_df.iterrows():
        fid = str(po["factory_id"])
        sku = str(po["sku_id"])
        qty = float(po["planned_qty"])
        est_dt = to_aware_dt(po["earliest_start_at"], tz)
        wk = min(horizon_weeks, max(1, int((est_dt - horizon_start).days // 7) + 1))
        pid = f"W{wk:02d}"
        fam = sku_fam.get(sku, "")
        compat = [lid for lid in lines_by_fac.get(fid, []) if not line_fams[lid] or fam in line_fams[lid]]
        if not compat:
            compat = lines_by_fac.get(fid, [])
        if not compat:
            continue
        share = qty / len(compat)
        for lid in compat:
            line_period_work_h[(lid, pid)] = line_period_work_h.get((lid, pid), 0.0) + share / line_rates[lid]

    wip_by_line: dict[str, float] = meta.get("wip_hours_by_line", {})
    wip_by_fac: dict[str, float] = meta.get("wip_hours_by_factory", {})

    load_rows: list[dict[str, Any]] = []
    for _, cr in fast_res.capacity_feedback_df.iterrows():
        fid = str(cr["factory_id"])
        pid = str(cr["period_id"])
        lid = str(cr["line_or_family_id"])
        nom_h = max(1.0, float(cr["nominal_cap_hours"]))
        co_h = float(cr["changeover_loss_hours"])
        dt_h = float(cr["downtime_loss_hours"])
        eff_ratio = float(cr["effective_cap_ratio"])

        wip_h = 0.0
        if pid == "W01":
            if lid in wip_by_line:
                wip_h = wip_by_line[lid]
            elif fid in wip_by_fac:
                n_lines = max(1, len(lines_by_fac.get(fid, [])))
                wip_h = wip_by_fac[fid] / n_lines

        proc_h = line_period_work_h.get((lid, pid), 0.0)
        util_proxy = round(min(2.0, (proc_h + wip_h + co_h + dt_h) / nom_h), 4)
        load_rows.append(
            {
                "factory_id": fid,
                "line_id": lid,
                "period_id": pid,
                "nominal_cap_hours": round(nom_h, 2),
                "processing_hours": round(proc_h, 2),
                "wip_load_hours": round(wip_h, 2),
                "changeover_loss_hours": round(co_h, 2),
                "downtime_loss_hours": round(dt_h, 2),
                "effective_cap_ratio": eff_ratio,
                "utilization_proxy": util_proxy,
            }
        )
    line_load_df = pd.DataFrame(load_rows)
    return proj_inv_df, line_load_df


def run_rolling_forecast(
    base_bundle: CaseBundle,
    snapshot: OperationalSnapshot,
    shopfloor_adapter: ShopfloorAdapter | None = None,
    max_iters: int = 3,
    seed: int = 42,
    info_delay_weeks: int = 0,
    run_id: str | None = None,
    project_db: Path | str | None = None,
    validate_contracts: bool = False,
) -> RollingForecastResult:
    """用最新时点快照覆写初态后执行短周期滚动推演，输出库存投影与产线负荷。"""
    t0 = time.monotonic()
    rolling_bundle, meta = apply_snapshot_to_bundle(base_bundle, snapshot)
    rid = run_id or f"TWIN_{snapshot.snapshot_id}_{uuid.uuid4().hex[:6]}"
    sf_overrides = {"wip_snapshot": meta["wip_table"]} if not meta["wip_table"].empty else None

    fast_res = run_fast_loop(
        bundle=rolling_bundle,
        shopfloor_adapter=shopfloor_adapter,
        max_iters=max_iters,
        seed=seed,
        info_delay_weeks=info_delay_weeks,
        shopfloor_overrides=sf_overrides,
        run_id=rid,
        project_db=None,
        validate_contracts=validate_contracts,
    )

    if project_db is not None:
        save_fast_loop_run_to_db(
            db_url_or_path=project_db,
            project_id=base_bundle.manifest.case_id,
            scenario_id=rolling_bundle.scenario_id,
            fast_result=fast_res,
            backend="L1_TWIN",
        )

    proj_inv_df, line_load_df = _build_projected_inventory_and_line_load(rolling_bundle, fast_res, meta)
    elapsed = round(time.monotonic() - t0, 3)

    return RollingForecastResult(
        snapshot_id=snapshot.snapshot_id,
        as_of=meta["as_of"],
        horizon_weeks=int(snapshot.horizon_weeks),
        run_id=rid,
        rolling_bundle=rolling_bundle,
        fast_result=fast_res,
        snapshot_meta=meta,
        projected_inventory_df=proj_inv_df,
        line_load_df=line_load_df,
        elapsed_seconds=elapsed,
    )


def run_rolling_horizon_series(
    base_bundle: CaseBundle,
    snapshots: list[OperationalSnapshot],
    shopfloor_adapter: ShopfloorAdapter | None = None,
    max_iters: int = 2,
    seed: int = 42,
    project_db: Path | str | None = None,
) -> list[RollingForecastResult]:
    """按时间先后连续注入多期时点快照，执行多期滚动推演序列。"""
    ordered = sorted(snapshots, key=lambda s: s.as_of)
    results: list[RollingForecastResult] = []
    for sn in ordered:
        results.append(
            run_rolling_forecast(
                base_bundle=base_bundle,
                snapshot=sn,
                shopfloor_adapter=shopfloor_adapter,
                max_iters=max_iters,
                seed=seed,
                project_db=project_db,
            )
        )
    return results
