"""L1 Python 车间离散事件仿真适配器（实现 ``ShopfloorAdapter`` 协议，零案例硬编码）。

建模要素：
- 工厂班次日历（来自 ``sites.open_hours_json`` 与 ``production_lines.daily_shift_hours``）
- 顺序相关换型矩阵（SDS，``changeover_matrix``）
- 多产线路由（按 ``supported_families`` 选择最早预计完工产线）
- 有限 WIP 缓冲队列阻塞（``WIP_BLOCK``，基于每条产线 ``heapq`` 在制完成堆）
- 确定性风险停机（``Events`` 工厂关闭窗口）+ MTBF/MTTR 随机故障（``BREAKDOWN``）
- 原料供料断供拦截（``MATERIAL_SHORT``，结合 BOM、供应商清单与断供事件）
"""

from __future__ import annotations

import heapq
import random
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

from engine.adapters._calendar import (
    advance_on_calendar,
    extract_closed_intervals_by_object,
    merge_intervals,
    parse_hours_span,
    resolve_tz,
    resolve_workdays_per_week,
    to_aware_dt,
    weekly_nominal_hours,
    workdays_weekday_set,
)
from engine.scenario_loader import CaseBundle


class PythonShopfloorAdapter:
    """L1 纯 Python 离散事件车间排程与反馈引擎。"""

    level = "L1_PYTHON"

    def run_schedule(
        self,
        orders: pd.DataFrame,
        shopfloor_params: dict[str, Any],
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """调度生产工单并返回 ``(wo_feedback_df, capacity_feedback_df)``。"""
        bundle: CaseBundle | None = shopfloor_params.get("bundle")
        if bundle is None:
            raise ValueError("shopfloor_params 必须包含 'bundle' (CaseBundle)")

        run_id = str(shopfloor_params.get("run_id") or (orders["run_id"].iloc[0] if not orders.empty else "RUN_L1"))
        seed = int(shopfloor_params.get("seed", 42))
        wip_cap_orders = max(1, int(shopfloor_params.get("wip_cap_orders", 4)))
        mtbf_hours = max(12.0, float(shopfloor_params.get("mtbf_hours", 240.0)))
        mttr_hours = max(0.25, float(shopfloor_params.get("mttr_hours", 2.0)))
        material_delay_hours = max(0.5, float(shopfloor_params.get("material_delay_hours", 4.0)))
        wip_hold_minutes = max(1.0, float(shopfloor_params.get("wip_hold_minutes", 30.0)))
        # 工作制口径与 L2 Simio WorkSchedule、厂际网络层保持一致（默认 5 天工作制）
        workdays_per_week = resolve_workdays_per_week(shopfloor_params.get("workdays_per_week"))
        workdays = workdays_weekday_set(workdays_per_week)

        tz = resolve_tz(bundle.manifest.timezone)
        horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
        horizon_weeks = int(bundle.manifest.horizon_weeks)
        horizon_end = horizon_start + timedelta(days=horizon_weeks * 7)
        rng = random.Random(seed)

        # 1. 索引主数据与事件不可用区间
        sku_family = {str(r["sku_id"]): str(r["product_family"]) for _, r in bundle.products.iterrows()}
        bom_components: dict[str, list[str]] = {}
        if not bundle.bom.empty:
            for fg, grp in bundle.bom.groupby("finished_sku_id"):
                bom_components[str(fg)] = [str(x) for x in grp["component_sku_id"].tolist()]

        # 自产半成品组件（本身被制造）与各厂初始库存：用于禁止下游在上游完工前凭空开工
        manufactured_skus: set[str] = set()
        if not bundle.bom.empty:
            manufactured_skus |= {str(x) for x in bundle.bom["finished_sku_id"].tolist()}
        if not bundle.manufacturing_edges.empty:
            manufactured_skus |= {str(x) for x in bundle.manufacturing_edges["sku_id"].tolist()}
        if not orders.empty and "sku_id" in orders.columns:
            manufactured_skus |= {str(x) for x in orders["sku_id"].tolist()}
        inv_by_fac_sku: dict[tuple[str, str], float] = {}
        if not bundle.inventory_policies.empty:
            for _, ir in bundle.inventory_policies.iterrows():
                inv_by_fac_sku[(str(ir["facility_id"]), str(ir["sku_id"]))] = float(ir["initial_on_hand"])

        fac_rm_suppliers: dict[tuple[str, str], list[str]] = {}
        if not bundle.supply_edges.empty:
            for (fid, rm), grp in bundle.supply_edges.sort_values("priority_rank").groupby(["factory_id", "raw_sku_id"]):
                fac_rm_suppliers[(str(fid), str(rm))] = [str(x) for x in grp["supplier_id"].tolist()]
        rm_suppliers: dict[str, list[str]] = {}
        if not bundle.supplier_catalog.empty:
            for rm, grp in bundle.supplier_catalog.groupby("raw_sku_id"):
                rm_suppliers[str(rm)] = [str(x) for x in grp["supplier_id"].tolist()]

        mfg_line_sku_rates: dict[tuple[str, str], float] = {}
        line_compat_skus: dict[str, set[str]] = {}
        if not bundle.manufacturing_edges.empty:
            for _, mr in bundle.manufacturing_edges.iterrows():
                lid = str(mr["line_id"])
                sku = str(mr["sku_id"])
                mfg_line_sku_rates[(lid, sku)] = max(1.0, float(mr["rate_units_per_hour"]))
                line_compat_skus.setdefault(lid, set()).add(sku)

        co_minutes_map: dict[tuple[str, str], float] = {}
        if not bundle.changeover_matrix.empty:
            for _, r in bundle.changeover_matrix.iterrows():
                co_minutes_map[(str(r["from_sku_id"]), str(r["to_sku_id"]))] = float(r["changeover_minutes"])

        fac_shifts: dict[str, tuple[int, int]] = {}
        for _, s in bundle.sites[bundle.sites["site_type"] == "FACTORY"].iterrows():
            sid = str(s["site_id"])
            fac_lines = bundle.production_lines[bundle.production_lines["factory_id"].astype(str) == sid]
            def_dur = (
                int(round(float(fac_lines["daily_shift_hours"].mean()) * 60.0))
                if not fac_lines.empty
                else 960
            )
            fac_shifts[sid] = parse_hours_span(s.get("open_hours_json"), ("production",), 360, def_dur)

        closed_by_obj = extract_closed_intervals_by_object(bundle.events, horizon_start, tz)

        # 2. 为每条产线构建确定性停机 + MTBF/MTTR 随机故障日历，并统计每周停机损耗
        lines_by_fac: dict[str, list[dict[str, Any]]] = {}
        line_state: dict[str, dict[str, Any]] = {}
        line_weekly_co_h: dict[tuple[str, str, str], float] = {}
        line_weekly_dt_h: dict[tuple[str, str, str], float] = {}

        for _, lr in bundle.production_lines.iterrows():
            lid = str(lr["line_id"])
            fid = str(lr["factory_id"])
            fams = {x.strip() for x in str(lr.get("supported_families", "")).split(";") if x.strip()}
            rate = max(1.0, float(lr["rate_units_per_hour"]))
            shift_h = max(1.0, float(lr["daily_shift_hours"]))
            shift_s, shift_e = fac_shifts.get(fid, (360, min(1440, 360 + int(shift_h * 60))))

            blocks: list[tuple[datetime, datetime]] = list(closed_by_obj.get(fid, []))
            blocks.extend(closed_by_obj.get(lid, []))

            # 生成可控 MTBF/MTTR 随机故障窗口
            t_cur = horizon_start + timedelta(hours=rng.expovariate(1.0 / mtbf_hours))
            while t_cur < horizon_end:
                dur_h = max(0.5, rng.expovariate(1.0 / mttr_hours))
                b_end = min(horizon_end, t_cur + timedelta(hours=dur_h))
                blocks.append((t_cur, b_end))
                t_cur = b_end + timedelta(hours=max(4.0, rng.expovariate(1.0 / mtbf_hours)))

            merged_blocks = merge_intervals(blocks)
            for b_s, b_e in merged_blocks:
                # 将落入仿真视界内的停机折算至对应周（严格低于 nominal）
                clamped_s = max(horizon_start, b_s)
                clamped_e = min(horizon_end, b_e)
                if clamped_e > clamped_s:
                    wk_idx = min(horizon_weeks, max(1, int((clamped_s - horizon_start).days // 7) + 1))
                    pid = f"W{wk_idx:02d}"
                    overlap_ratio = min(1.0, shift_h / 24.0)
                    dt_h = ((clamped_e - clamped_s).total_seconds() / 3600.0) * overlap_ratio
                    line_weekly_dt_h[(fid, pid, lid)] = line_weekly_dt_h.get((fid, pid, lid), 0.0) + dt_h

            info = {
                "line_id": lid,
                "factory_id": fid,
                "supported_families": fams,
                "rate_per_hour": rate,
                "daily_shift_hours": shift_h,
                "shift_s": shift_s,
                "shift_e": shift_e,
                "blocks": merged_blocks,
                "cursor": horizon_start,
                "last_sku": None,
                "wip_heap": [],  # 存完工时间戳 float (epoch seconds)
            }
            lines_by_fac.setdefault(fid, []).append(info)
            line_state[lid] = info

        # 3. 按最早释放时间、优先级与交期调度工单
        wo_rows: list[dict[str, Any]] = []
        if not orders.empty:
            ord_df = orders.copy()
            ord_df["_est_dt"] = ord_df["earliest_start_at"].apply(lambda v: to_aware_dt(v, tz))
            ord_df["_due_dt"] = ord_df["shopfloor_due_at"].apply(lambda v: to_aware_dt(v, tz))
            ord_df = ord_df.sort_values(["_est_dt", "priority", "_due_dt", "wo_id"]).reset_index(drop=True)

            for _, o in ord_df.iterrows():
                wo_id = str(o["wo_id"])
                trace_id = str(o["trace_id"])
                fid = str(o["factory_id"])
                sku = str(o["sku_id"])
                qty = float(o["planned_qty"])
                est_dt: datetime = o["_est_dt"]
                due_dt: datetime = o["_due_dt"]
                fam = sku_family.get(sku, "")

                if line_compat_skus:
                    candidates = [
                        ln
                        for ln in lines_by_fac.get(fid, [])
                        if sku in line_compat_skus.get(ln["line_id"], set())
                    ]
                else:
                    candidates = [
                        ln
                        for ln in lines_by_fac.get(fid, [])
                        if not ln["supported_families"] or fam in ln["supported_families"]
                    ]
                if not candidates:
                    raise ValueError(f"工厂 {fid} 无具备生产物料 {sku} 资质的可用产线 (Deny by Default)")

                # 选预计最早释放/可用产线
                best_line = min(candidates, key=lambda ln: (ln["cursor"], ln["line_id"]))
                start_req = max(est_dt, best_line["cursor"])

                # 检查 BOM 所需原材料是否全部可在该厂合格供应商拿到（否则触发缺料等待）
                mat_short = False
                for rm in bom_components.get(sku, []):
                    if rm in manufactured_skus:
                        # 自产半成品：该厂无初始库存即视为缺料，禁止在上游完工前凭空开工
                        if inv_by_fac_sku.get((fid, rm), 0.0) <= 0.0:
                            mat_short = True
                            break
                        continue
                    sups = fac_rm_suppliers.get((fid, rm)) or rm_suppliers.get(rm, [])
                    if not sups:
                        continue
                    all_blocked = True
                    for sup_id in sups:
                        sup_blocks = closed_by_obj.get(sup_id, [])
                        if not any(b_s <= est_dt < b_e for b_s, b_e in sup_blocks):
                            all_blocked = False
                            break
                    if all_blocked:
                        mat_short = True
                        break
                if mat_short:
                    start_req = max(start_req, est_dt + timedelta(hours=material_delay_hours))

                # 有限 WIP 缓冲阻塞检查
                wip_heap: list[float] = best_line["wip_heap"]
                req_ts = start_req.timestamp()
                while wip_heap and wip_heap[0] <= req_ts:
                    heapq.heappop(wip_heap)
                wip_blocked = False
                if len(wip_heap) >= wip_cap_orders:
                    wip_blocked = True
                    earliest_slot_ts = heapq.heappop(wip_heap)
                    slot_dt = datetime.fromtimestamp(earliest_slot_ts, tz=tz) + timedelta(minutes=wip_hold_minutes)
                    if slot_dt > start_req:
                        start_req = slot_dt

                # 顺序相关换型（SDS）
                last_sku = best_line["last_sku"]
                co_mins = 0.0
                if last_sku is not None and last_sku != sku:
                    co_mins = co_minutes_map.get((last_sku, sku), 20.0)

                eff_rate = mfg_line_sku_rates.get((best_line["line_id"], sku), best_line["rate_per_hour"])
                proc_mins = (qty / eff_rate) * 60.0
                actual_start_dt, co_end_dt, hit_blk_co = advance_on_calendar(
                    start_req,
                    co_mins,
                    best_line["shift_s"],
                    best_line["shift_e"],
                    best_line["blocks"],
                    workdays,
                )
                _, actual_finish_dt, hit_blk_pr = advance_on_calendar(
                    co_end_dt,
                    proc_mins,
                    best_line["shift_s"],
                    best_line["shift_e"],
                    best_line["blocks"],
                    workdays,
                )
                hit_breakdown = hit_blk_co or hit_blk_pr

                if co_mins > 0:
                    wk_idx = min(
                        horizon_weeks,
                        max(1, int((actual_start_dt - horizon_start).days // 7) + 1),
                    )
                    pid = f"W{wk_idx:02d}"
                    line_weekly_co_h[(fid, pid, best_line["line_id"])] = (
                        line_weekly_co_h.get((fid, pid, best_line["line_id"]), 0.0) + co_mins / 60.0
                    )

                best_line["cursor"] = actual_finish_dt
                best_line["last_sku"] = sku
                heapq.heappush(wip_heap, actual_finish_dt.timestamp())

                queue_wait_mins = max(0.0, (actual_start_dt - est_dt).total_seconds() / 60.0)
                delay_mins = round((actual_finish_dt - due_dt).total_seconds() / 60.0, 2)

                if hit_breakdown:
                    reason = "BREAKDOWN"
                elif mat_short:
                    reason = "MATERIAL_SHORT"
                elif wip_blocked:
                    reason = "WIP_BLOCK"
                elif co_mins > 0:
                    reason = "CHANGEOVER"
                else:
                    reason = "NONE"

                wo_rows.append(
                    {
                        "run_id": run_id,
                        "wo_id": wo_id,
                        "trace_id": trace_id,
                        "adapter_level": self.level,
                        "actual_start_at": actual_start_dt.isoformat(),
                        "actual_finish_at": actual_finish_dt.isoformat(),
                        "completed_qty": round(qty, 4),
                        "changeover_minutes": round(co_mins, 2),
                        "queue_wait_minutes": round(queue_wait_mins, 2),
                        "delay_minutes": delay_mins,
                        "delay_reason_code": reason,
                    }
                )

        # 4. 生成契约表 2B：时段级有效产能折减反馈
        cap_rows: list[dict[str, Any]] = []
        for lid, info in line_state.items():
            fid = info["factory_id"]
            nominal_week = weekly_nominal_hours(info["daily_shift_hours"], workdays_per_week)
            for wk in range(1, horizon_weeks + 1):
                pid = f"W{wk:02d}"
                co_h = float(line_weekly_co_h.get((fid, pid, lid), 0.0))
                dt_h = float(line_weekly_dt_h.get((fid, pid, lid), 0.0))
                # 严格保证 changeover + downtime < nominal_cap_hours 且 effective_cap_ratio >= 0.05
                max_total_loss = max(0.01, nominal_week * 0.94)
                if co_h + dt_h > max_total_loss:
                    scale = max_total_loss / (co_h + dt_h)
                    co_h *= scale
                    dt_h *= scale
                eff = round(max(0.05, min(1.0, (nominal_week - co_h - dt_h) / nominal_week)), 4)
                cap_rows.append(
                    {
                        "run_id": run_id,
                        "factory_id": fid,
                        "period_id": pid,
                        "line_or_family_id": lid,
                        "nominal_cap_hours": nominal_week,
                        "changeover_loss_hours": round(co_h, 4),
                        "downtime_loss_hours": round(dt_h, 4),
                        "effective_cap_ratio": eff,
                    }
                )

        wo_cols = [
            "run_id",
            "wo_id",
            "trace_id",
            "adapter_level",
            "actual_start_at",
            "actual_finish_at",
            "completed_qty",
            "changeover_minutes",
            "queue_wait_minutes",
            "delay_minutes",
            "delay_reason_code",
        ]
        cap_cols = [
            "run_id",
            "factory_id",
            "period_id",
            "line_or_family_id",
            "nominal_cap_hours",
            "changeover_loss_hours",
            "downtime_loss_hours",
            "effective_cap_ratio",
        ]
        return pd.DataFrame(wo_rows, columns=wo_cols), pd.DataFrame(cap_rows, columns=cap_cols)
