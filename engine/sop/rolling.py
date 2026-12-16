"""阶段 S2 月末实态快照滚动承接 18 个月 S&OP（复用阶段 6 OperationalSnapshot 契约）。"""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pandas as pd

from engine.adapters._calendar import resolve_tz, to_aware_dt
from engine.scenario_loader import CaseBundle
from engine.sop.contracts import SopDataPackage, build_sop_data_package

if TYPE_CHECKING:
    from engine.twin.snapshot import OperationalSnapshot


def apply_monthly_snapshot_to_sop(
    bundle: CaseBundle,
    snapshot: OperationalSnapshot,
    horizon_months: int = 18,
    demand_version: str = "CONSENSUS",
    sop_package: SopDataPackage | None = None,
) -> tuple[CaseBundle, SopDataPackage, dict[str, Any]]:
    """将月末实态快照（现存库存、首月在途、首月 WIP、活动事件）注入 18 月 S&OP 基线。"""
    tz = resolve_tz(bundle.manifest.timezone)
    as_of_dt = to_aware_dt(snapshot.as_of, tz)
    m1_cutoff = as_of_dt + timedelta(days=31)

    inv_df = bundle.inventory_policies.copy(deep=True)
    inv_idx: dict[tuple[str, str], int] = {
        (str(r["facility_id"]), str(r["sku_id"])): int(i)
        for i, r in inv_df.iterrows()
    }

    # 1. 站点库存实态覆写
    overwritten_inv = 0
    for rec in snapshot.inventory:
        eff_q = round(max(0.0, float(rec.on_hand_qty) - float(rec.reserved_qty)), 2)
        key = (rec.site_id, rec.sku_id)
        if key in inv_idx:
            inv_df.at[inv_idx[key], "initial_on_hand"] = eff_q
        else:
            new_row = {
                "facility_id": rec.site_id,
                "sku_id": rec.sku_id,
                "initial_on_hand": eff_q,
                "safety_stock_s": 0.0,
                "target_max_S": max(eff_q, 100.0),
                "annual_holding_rate": 0.18,
                "stockout_penalty_cny_per_unit": 200.0,
            }
            inv_df = pd.concat([inv_df, pd.DataFrame([new_row])], ignore_index=True)
            inv_idx[key] = len(inv_df) - 1
        overwritten_inv += 1

    # 2. 首月（31 天内）到达在途运单 & 首月完工在制 WIP 折入 M01 期初可用供给
    in_transit_m1_qty = 0.0
    for tr in snapshot.in_transit:
        if to_aware_dt(tr.eta_at, tz) < m1_cutoff:
            key = (tr.dest_site_id, tr.sku_id)
            if key in inv_idx:
                inv_df.at[inv_idx[key], "initial_on_hand"] = round(
                    float(inv_df.at[inv_idx[key], "initial_on_hand"]) + float(tr.qty), 2
                )
            in_transit_m1_qty += float(tr.qty)

    wip_m1_qty = 0.0
    for w in snapshot.wip_orders:
        if to_aware_dt(w.expected_finish_at, tz) < m1_cutoff:
            key = (w.factory_id, w.sku_id)
            if key in inv_idx:
                inv_df.at[inv_idx[key], "initial_on_hand"] = round(
                    float(inv_df.at[inv_idx[key], "initial_on_hand"]) + float(w.remaining_qty), 2
                )
            else:
                new_row = {
                    "facility_id": w.factory_id,
                    "sku_id": w.sku_id,
                    "initial_on_hand": round(float(w.remaining_qty), 2),
                    "safety_stock_s": 0.0,
                    "target_max_S": round(float(w.remaining_qty) * 2.0, 2),
                    "annual_holding_rate": 0.18,
                    "stockout_penalty_cny_per_unit": 200.0,
                }
                inv_df = pd.concat([inv_df, pd.DataFrame([new_row])], ignore_index=True)
                inv_idx[key] = len(inv_df) - 1
            wip_m1_qty += float(w.remaining_qty)

    # 3. 叠加活动中断事件
    events_df = bundle.events.copy(deep=True)
    if snapshot.active_events:
        extra_rows: list[dict[str, Any]] = []
        for idx_ev, ev in enumerate(snapshot.active_events, start=1):
            start_s = str(ev.get("start_at") or as_of_dt.isoformat())
            start_dt = to_aware_dt(start_s, tz)
            dur = float(ev.get("duration_days", 10.0) or 10.0)
            end_dt = to_aware_dt(ev["end_at"], tz) if ev.get("end_at") else start_dt + timedelta(days=dur)
            extra_rows.append(
                {
                    "event_id": str(ev.get("event_id") or f"SOP_SNAP_EV_{idx_ev}"),
                    "name": str(ev.get("param_2") or ev.get("name") or "月末滚动事件"),
                    "event_type": str(ev.get("event_type") or "FacilityStateChange"),
                    "target_kind": str(ev.get("target_kind") or "Facility"),
                    "target_object": str(ev.get("target_id") or ev.get("target_object") or ""),
                    "new_state": str(ev.get("new_state") or "Closed"),
                    "coefficient": ev.get("coefficient"),
                    "occurrence_type": "Date",
                    "occurrence_at": start_dt.isoformat(),
                    "end_at": end_dt.isoformat(),
                    "delay_days": dur,
                    "trigger": None,
                    "probability": 1.0,
                }
            )
        events_df = pd.concat([events_df, pd.DataFrame(extra_rows)], ignore_index=True)

    # 4. 构造推进时间轴的 CaseBundle 副本并生成 S&OP 数据包
    new_manifest = bundle.manifest.model_copy(update={"horizon_start": as_of_dt.replace(tzinfo=None)})
    rolling_bundle = replace(
        copy.deepcopy(bundle),
        manifest=new_manifest,
        inventory_policies=inv_df,
        events=events_df,
    )
    if sop_package is not None:
        # 保留已标定好的 4 张 S&OP 表结构，仅将时间窗滚动推进到新月份
        next_pkg = build_sop_data_package(
            rolling_bundle,
            horizon_months=horizon_months,
            demand_version=demand_version,
        )
        next_pkg.warehouse_capacities = sop_package.warehouse_capacities.copy()
        next_pkg.production_shift_tiers = sop_package.production_shift_tiers.copy()
        next_pkg.transport_capacity_pools = sop_package.transport_capacity_pools.copy()
    else:
        next_pkg = build_sop_data_package(
            rolling_bundle,
            horizon_months=horizon_months,
            demand_version=demand_version,
        )

    meta = {
        "snapshot_id": snapshot.snapshot_id,
        "as_of": as_of_dt.isoformat(),
        "overwritten_inventory_rows": overwritten_inv,
        "in_transit_m1_qty": round(in_transit_m1_qty, 2),
        "wip_m1_qty": round(wip_m1_qty, 2),
        "added_events": len(snapshot.active_events),
    }
    return rolling_bundle, next_pkg, meta
