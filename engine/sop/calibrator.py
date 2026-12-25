"""阶段 S2 微观代表周物理标定闭环（Simio L2 / L1 车间产能折损 + LMO/VRP 末端装载与月台吞吐，零案例硬编码）。"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pandas as pd

from engine.adapters._calendar import resolve_tz, to_aware_dt
from engine.adapters.protocols import ShopfloorAdapter
from engine.adapters.python_shopfloor import PythonShopfloorAdapter
from engine.exporters._alx_common import select_line_for_product
from engine.scenario_loader import CaseBundle
from engine.solvers.lastmile_vrp import solve_lastmile_vrp_and_gates
from engine.sop.contracts import SopDataPackage, SopRunConfig, build_sop_data_package

# 2.5c-S3：solve_sop_plan_via_no 改为函数内延迟导入，避免 engine.sop ↔ engine.no 循环导入
# （engine.no.modules.* 依赖 engine.sop.solver_backend）。


@dataclass
class ShopfloorCalibrationReport:
    """代表周车间物理标定前后有效产能系数对比报告。"""

    target_month_id: str
    adapter_level: str
    orders_count: int
    total_changeover_hours: float
    line_ratios: list[dict[str, Any]] = field(default_factory=list)
    measured_line_ratios: dict[str, float] = field(default_factory=dict)
    representative_months: list[str] = field(default_factory=list)
    per_month: list[dict[str, Any]] = field(default_factory=list)
    blend_method: str = "single_month"


@dataclass
class LastmileCalibrationReport:
    """代表周末端路径与月台排队标定报告。"""

    target_month_id: str
    total_routes: int
    avg_load_factor: float
    avg_gate_wait_minutes: float
    dc_metrics: list[dict[str, Any]] = field(default_factory=list)


def _pick_peak_month(pkg: SopDataPackage) -> str:
    if pkg.monthly_demand_plan.empty:
        return pkg.periods_monthly[0].month_id
    by_m = pkg.monthly_demand_plan.groupby("period_id")["forecast_qty"].sum()
    return str(by_m.idxmax())


def _calibrate_shopfloor_month(
    bundle: CaseBundle,
    sop_package: SopDataPackage | None = None,
    shopfloor_adapter: ShopfloorAdapter | None = None,
    target_month_id: str | None = None,
    seed: int = 42,
) -> tuple[SopDataPackage, ShopfloorCalibrationReport]:
    """抽取 S&OP 单个月份的 1 个代表周交由 ``ShopfloorAdapter`` 排程，回写有效产能系数。"""
    pkg = sop_package or build_sop_data_package(bundle)
    peak_mid = target_month_id or _pick_peak_month(pkg)

    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)

    # 代表周必须落在目标月份自身的日历周内；否则各月工单都会排到预测期第一周，
    # 多代表月标定会退化为同一次排程（各月系数完全相同）。
    week_anchor = horizon_start
    for b in pkg.periods_monthly:
        if str(b.month_id) == str(peak_mid) or str(b.period_id) == str(peak_mid):
            b_start = b.start_at
            week_anchor = (
                b_start.replace(tzinfo=tz) if b_start.tzinfo is None else b_start.astimezone(tz)
            )
            break

    sku_fam = {str(r["sku_id"]): str(r["product_family"]) for _, r in bundle.products.iterrows()}
    fac_ids = [
        str(x) for x in bundle.sites.loc[bundle.sites["site_type"] == "FACTORY", "site_id"].tolist()
    ]

    # 从目标月份聚合各 SKU 周均需生产量，均摊分配至兼容工厂生成多日混产代表周工单
    dem = pkg.monthly_demand_plan
    sub_dem = dem[dem["period_id"].astype(str) == peak_mid] if not dem.empty else dem
    sku_week_qty: dict[str, float] = {}
    if not sub_dem.empty:
        for sku_k, grp in sub_dem.groupby("sku_id"):
            sku_week_qty[str(sku_k)] = float(grp["forecast_qty"].sum()) / 4.33

    wo_rows: list[dict[str, Any]] = []
    wo_idx = 1
    for sku, wk_qty in sorted(sku_week_qty.items()):
        fam = sku_fam.get(sku, "")
        if not bundle.manufacturing_edges.empty:
            compat_facs = sorted(
                {
                    str(fid)
                    for fid in bundle.manufacturing_edges.loc[
                        bundle.manufacturing_edges["sku_id"].astype(str) == sku, "factory_id"
                    ].tolist()
                    if str(fid) in fac_ids
                }
            )
        else:
            compat_facs = [
                fid for fid in fac_ids if select_line_for_product(fid, fam, bundle.production_lines) is not None
            ]
        if not compat_facs or wk_qty <= 0:
            continue
        per_fac_qty = wk_qty / len(compat_facs)
        # 拆分为一周内 3 个波次，强制触发不同 SKU 之间的顺序相关换型矩阵
        lot_cnt = 3 if per_fac_qty >= 30.0 else 1
        lot_q = round(per_fac_qty / lot_cnt, 2)
        for fid in compat_facs:
            for lot_i in range(lot_cnt):
                rel_dt = week_anchor + timedelta(days=lot_i * 2, hours=8 + (wo_idx % 4))
                due_dt = rel_dt + timedelta(hours=36)
                wo_rows.append(
                    {
                        "run_id": f"SOP_CAL_SF_{peak_mid}",
                        "wo_id": f"CAL_WO_{wo_idx:04d}",
                        "trace_id": f"CAL_TR_{wo_idx:04d}",
                        "factory_id": fid,
                        "sku_id": sku,
                        "planned_qty": max(1.0, lot_q),
                        "earliest_start_at": rel_dt.isoformat(),
                        "shopfloor_due_at": due_dt.isoformat(),
                        "priority": 1,
                        "iteration_round": 0,
                    }
                )
                wo_idx += 1

    orders_df = pd.DataFrame(wo_rows)
    adapter = shopfloor_adapter or PythonShopfloorAdapter()
    if orders_df.empty:
        return copy.deepcopy(pkg), ShopfloorCalibrationReport(
            target_month_id=peak_mid,
            adapter_level=getattr(adapter, "level", "L1_PYTHON"),
            orders_count=0,
            total_changeover_hours=0.0,
        )

    wo_df, cap_df = adapter.run_schedule(
        orders_df,
        {"bundle": bundle, "run_id": f"SOP_CAL_SF_{peak_mid}", "seed": seed},
    )
    co_total_h = (
        round(float(wo_df["changeover_minutes"].sum()) / 60.0, 2)
        if not wo_df.empty and "changeover_minutes" in wo_df.columns
        else 0.0
    )

    # 提取目标月份代表周各产线有效产能比，写回新 SopDataPackage 副本
    horizon_weeks = int(bundle.manifest.horizon_weeks)
    rep_idx = min(
        max(1, int((week_anchor - horizon_start).days // 7) + 1),
        max(1, horizon_weeks),
    )
    rep_pid = f"W{rep_idx:02d}"
    month_pids = {f"W{i:02d}" for i in range(rep_idx, min(horizon_weeks, rep_idx + 4) + 1)}
    rep_cap = cap_df
    if not cap_df.empty:
        rep_cap = cap_df[cap_df["period_id"].astype(str) == rep_pid]
        if rep_cap.empty:
            rep_cap = cap_df[cap_df["period_id"].astype(str).isin(month_pids)]
        if rep_cap.empty:
            rep_cap = cap_df
    line_eff_map: dict[str, float] = {}
    if not rep_cap.empty:
        for lid, grp in rep_cap.groupby("line_or_family_id"):
            val = float(grp["effective_cap_ratio"].mean())
            line_eff_map[str(lid)] = round(max(0.35, min(1.0, val)), 4)

    next_pkg = copy.deepcopy(pkg)
    sh_df = next_pkg.production_shift_tiers.copy()
    line_reports: list[dict[str, Any]] = []
    for idx_r, row in sh_df.iterrows():
        lid = str(row["line_id"])
        before_r = float(row["calibrated_effective_cap_ratio"])
        after_r = line_eff_map.get(lid, before_r)
        sh_df.at[idx_r, "calibrated_effective_cap_ratio"] = after_r
        line_reports.append(
            {
                "line_id": lid,
                "before_ratio": round(before_r, 4),
                "after_ratio": round(after_r, 4),
                "delta": round(after_r - before_r, 4),
            }
        )
    next_pkg.production_shift_tiers = sh_df

    return next_pkg, ShopfloorCalibrationReport(
        target_month_id=peak_mid,
        adapter_level=getattr(adapter, "level", "L1_PYTHON"),
        orders_count=int(len(orders_df)),
        total_changeover_hours=co_total_h,
        line_ratios=line_reports,
        measured_line_ratios=dict(line_eff_map),
    )


def calibrate_lastmile_for_sop(
    bundle: CaseBundle,
    sop_package: SopDataPackage | None = None,
    target_month_id: str | None = None,
    max_vrp_seconds_per_wave: int = 1,
) -> tuple[SopDataPackage, LastmileCalibrationReport]:
    """抽取关键月份 1 个代表周客户需求运行 VRP + 月台排队，校准区域装载率与出库吞吐。"""
    pkg = sop_package or build_sop_data_package(bundle)
    peak_mid = target_month_id or _pick_peak_month(pkg)

    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    dc_ids = [
        str(x)
        for x in bundle.sites.loc[
            bundle.sites["site_type"].isin(["DC", "CROSS_DOCK"]), "site_id"
        ].tolist()
    ]
    cust_ids = {
        str(x)
        for x in bundle.sites.loc[bundle.sites["site_type"] == "CUSTOMER", "site_id"].tolist()
    }
    first_cust = next(iter(sorted(cust_ids)), "")

    dem = pkg.monthly_demand_plan
    sub_dem = dem[dem["period_id"].astype(str) == peak_mid] if not dem.empty else dem
    if sub_dem.empty or not dc_ids or not first_cust:
        return copy.deepcopy(pkg), LastmileCalibrationReport(
            target_month_id=peak_mid,
            total_routes=0,
            avg_load_factor=0.85,
            avg_gate_wait_minutes=0.0,
        )

    trace_rows: list[dict[str, Any]] = []
    flow_rows: list[dict[str, Any]] = []
    t_idx = 1
    for _, dr in sub_dem.iterrows():
        cid = str(dr["customer_or_region_id"])
        if cid not in cust_ids:
            cid = first_cust
        did = str(dr.get("dc_id") or dc_ids[0])
        if did not in dc_ids:
            did = dc_ids[0]
        sku = str(dr["sku_id"])
        wk_q = float(dr["forecast_qty"]) / 4.33
        # 代表周拆分为周内 2 次配发波次
        for w_i in range(2):
            tid = f"SOP_CAL_LM_{t_idx:04d}"
            created_dt = horizon_start + timedelta(days=w_i * 3, hours=9)
            due_dt = created_dt + timedelta(days=1, hours=8)
            trace_rows.append(
                {
                    "trace_id": tid,
                    "customer_id": cid,
                    "sku_id": sku,
                    "order_qty": round(max(1.0, wk_q / 2.0), 2),
                    "order_created_at": created_dt.isoformat(),
                    "customer_due_at": due_dt.isoformat(),
                }
            )
            flow_rows.append(
                {
                    "trace_id": tid,
                    "dest_site_id": did,
                    "dc_ready_at": (created_dt + timedelta(hours=1)).isoformat(),
                }
            )
            t_idx += 1

    lm_res = solve_lastmile_vrp_and_gates(
        bundle=bundle,
        run_id=f"SOP_CAL_LM_{peak_mid}",
        orders_trace_df=pd.DataFrame(trace_rows),
        interplant_flows_df=pd.DataFrame(flow_rows),
        max_solve_seconds_per_wave=max_vrp_seconds_per_wave,
    )

    dc_load: dict[str, float] = {}
    if not lm_res.routes_df.empty and "load_factor" in lm_res.routes_df.columns:
        dc_col = "dc_site_id" if "dc_site_id" in lm_res.routes_df.columns else "dc_id"
        if dc_col in lm_res.routes_df.columns:
            for did, grp in lm_res.routes_df.groupby(dc_col):
                dc_load[str(did)] = round(max(0.45, min(0.98, float(grp["load_factor"].mean()))), 4)

    dc_wait: dict[str, float] = {}
    sched_df = lm_res.lastmile_schedule_df
    sched_dc_col = "dc_site_id" if "dc_site_id" in sched_df.columns else "dc_id"
    if not sched_df.empty and "gate_wait_minutes" in sched_df.columns and sched_dc_col in sched_df.columns:
        for did, grp in sched_df.groupby(sched_dc_col):
            dc_wait[str(did)] = round(float(grp["gate_wait_minutes"].mean()), 2)

    next_pkg = copy.deepcopy(pkg)
    tr_df = next_pkg.transport_capacity_pools.copy()
    for idx_t, r in tr_df.iterrows():
        if str(r["scope"]) == "LASTMILE_REGION":
            did = str(r["origin_site_id"])
            if did in dc_load:
                tr_df.at[idx_t, "avg_pallet_utilization"] = dc_load[did]
    next_pkg.transport_capacity_pools = tr_df

    wh_df = next_pkg.warehouse_capacities.copy()
    dc_metrics: list[dict[str, Any]] = []
    for idx_w, r in wh_df.iterrows():
        sid = str(r["site_id"])
        if sid in dc_wait or sid in dc_load:
            wait_min = dc_wait.get(sid, 0.0)
            gate_factor = max(0.7, min(1.0, 1.0 - wait_min / 360.0))
            before_out = float(r["max_monthly_outbound_pallets"])
            after_out = round(before_out * gate_factor, 1)
            wh_df.at[idx_w, "max_monthly_outbound_pallets"] = after_out
            dc_metrics.append(
                {
                    "dc_id": sid,
                    "calibrated_load_factor": dc_load.get(sid, 0.85),
                    "avg_gate_wait_minutes": wait_min,
                    "outbound_gate_factor": round(gate_factor, 4),
                    "outbound_cap_before": round(before_out, 1),
                    "outbound_cap_after": after_out,
                }
            )
    next_pkg.warehouse_capacities = wh_df

    avg_lf = round(float(lm_res.routes_df["load_factor"].mean()), 4) if not lm_res.routes_df.empty else 0.85
    avg_wait = float(lm_res.summary.get("avg_gate_wait_minutes", 0.0))
    return next_pkg, LastmileCalibrationReport(
        target_month_id=peak_mid,
        total_routes=int(lm_res.summary.get("total_routes", 0)),
        avg_load_factor=avg_lf,
        avg_gate_wait_minutes=round(avg_wait, 2),
        dc_metrics=dc_metrics,
    )


def _pick_representative_months(
    pkg: SopDataPackage,
    bundle: CaseBundle,
    max_months: int = 4,
) -> list[str]:
    """按季节分层抽取代表月：先保证各季节档都有代表，再按品种结构差异补足。

    抽样口径（避免"只抽峰值月"带来的偏差）：
    1. 必含全期需求峰值月（同时作为 ``PEAK`` 档代表，也是末端标定的目标月）；
    2. 依次补齐 ``NEW_PRODUCT`` / ``LOW`` / ``NORMAL`` 档的代表月——新品季取品种数最多、
       淡季取总量最低、平季取最接近全期中位；
    3. 名额仍有富余时，按品种结构与已选月份的差异最大化补足。

    峰值月通常大批量少品种、换型少，只抽峰值月会高估淡季与新品季的真实有效产能；
    淡季与新品季往往小批量多品种，换型吃掉的产能比例更大，必须有代表月覆盖。
    """
    dem = pkg.monthly_demand_plan
    if dem.empty:
        return [pkg.periods_monthly[0].month_id]

    sku_fam = {str(r["sku_id"]): str(r["product_family"]) for _, r in bundle.products.iterrows()}
    tmp = dem.copy()
    tmp["_family"] = tmp["sku_id"].astype(str).map(lambda s: sku_fam.get(s, "UNKNOWN"))
    vol = tmp.groupby("period_id")["forecast_qty"].sum().sort_values(ascending=False)
    months = [str(m) for m in vol.index.tolist()]
    limit = max(1, int(max_months))
    if len(months) <= limit:
        return sorted(months)

    vol_by_month = {str(k): float(v) for k, v in vol.items()}
    sku_count_by_month = (
        {str(k): float(v) for k, v in tmp.groupby("period_id")["sku_id"].nunique().items()}
        if "sku_id" in tmp.columns
        else {}
    )
    seasons = _classify_seasons(vol_by_month, sku_count_by_month, months)

    mix = tmp.pivot_table(
        index="period_id", columns="_family", values="forecast_qty", aggfunc="sum"
    ).fillna(0.0)
    shares = mix.div(mix.sum(axis=1).replace(0.0, 1.0), axis=0)

    chosen: list[str] = []

    def _take(pick: str) -> None:
        if pick not in chosen and len(chosen) < limit:
            chosen.append(pick)

    # 1) 全期峰值月（PEAK 档代表 + 末端标定目标月）
    _take(months[0])

    # 2) 季节分层补齐：新品季 → 淡季 → 平季
    vols_sorted = sorted(vol_by_month.values())
    median_vol = vols_sorted[len(vols_sorted) // 2]
    for code in ("NEW_PRODUCT", "LOW", "NORMAL"):
        if len(chosen) >= limit:
            break
        bucket = [m for m in months if seasons.get(m) == code and m not in chosen]
        if not bucket:
            continue
        if code == "NEW_PRODUCT":
            pick = max(
                bucket,
                key=lambda m: (sku_count_by_month.get(m, 0.0), -vol_by_month.get(m, 0.0)),
            )
        elif code == "LOW":
            pick = min(bucket, key=lambda m: vol_by_month.get(m, 0.0))
        else:
            pick = min(bucket, key=lambda m: abs(vol_by_month.get(m, 0.0) - median_vol))
        _take(pick)

    # 3) 仍有名额：按品种结构差异补足
    while len(chosen) < limit:
        rest = [m for m in months if m not in chosen]
        if not rest:
            break
        base = shares.loc[chosen].mean(axis=0)
        pick = max(rest, key=lambda m: float((shares.loc[m] - base).abs().sum()))
        chosen.append(pick)

    return sorted(chosen[:limit])


def _classify_seasons(
    vol_by_month: dict[str, float],
    sku_count_by_month: dict[str, float],
    months: list[str],
) -> dict[str, str]:
    """按需求规模与品种结构判定季节代码。

    判定口径（相对全期分布）：
    - 品种数明显高于中位且总量不高于中位 → ``NEW_PRODUCT``（小批量多品种，换型吃产能最多）
    - 总量处于前 25% → ``PEAK``；处于后 25% → ``LOW``；其余 → ``NORMAL``
    """
    if not vol_by_month:
        return {m: "NORMAL" for m in months}
    vols = sorted(vol_by_month.values())
    n = len(vols)
    p75 = vols[min(n - 1, int(round(0.75 * (n - 1))))]
    p25 = vols[max(0, int(round(0.25 * (n - 1))))]
    med = vols[n // 2]
    cnts = sorted(sku_count_by_month.values()) or [0.0]
    med_cnt = cnts[len(cnts) // 2]
    out: dict[str, str] = {}
    for m in months:
        v = float(vol_by_month.get(m, 0.0))
        c = float(sku_count_by_month.get(m, 0.0))
        if c >= max(3.0, med_cnt * 1.25) and v <= med:
            out[m] = "NEW_PRODUCT"
        elif v >= p75:
            out[m] = "PEAK"
        elif v <= p25:
            out[m] = "LOW"
        else:
            out[m] = "NORMAL"
    return out


def calibrate_shopfloor_for_sop(
    bundle: CaseBundle,
    sop_package: SopDataPackage | None = None,
    shopfloor_adapter: ShopfloorAdapter | None = None,
    target_month_id: str | None = None,
    seed: int = 42,
    max_representative_months: int = 4,
) -> tuple[SopDataPackage, ShopfloorCalibrationReport]:
    """按季节/品种结构抽取多个代表月分别标定代表周，再按需求加权融合各产线有效产能系数。

    显式指定 ``target_month_id`` 时退化为单代表月标定（保持既有行为）。
    """
    pkg = sop_package or build_sop_data_package(bundle)
    months = (
        [target_month_id]
        if target_month_id
        else _pick_representative_months(pkg, bundle, max_representative_months)
    )
    adapter = shopfloor_adapter or PythonShopfloorAdapter()

    vol_by_month: dict[str, float] = {}
    if not pkg.monthly_demand_plan.empty:
        vol_by_month = {
            str(k): float(v)
            for k, v in pkg.monthly_demand_plan.groupby("period_id")["forecast_qty"].sum().items()
        }
    peak_mid = max(months, key=lambda m: vol_by_month.get(m, 0.0)) if months else ""

    sku_count_by_month: dict[str, float] = {}
    if not pkg.monthly_demand_plan.empty and "sku_id" in pkg.monthly_demand_plan.columns:
        sku_count_by_month = {
            str(k): float(v)
            for k, v in pkg.monthly_demand_plan.groupby("period_id")["sku_id"].nunique().items()
        }
    season_by_month = _classify_seasons(
        vol_by_month, sku_count_by_month, [str(m) for m in months]
    )

    per_month: list[dict[str, Any]] = []
    line_vals: dict[str, list[tuple[float, float]]] = {}
    orders_total = 0
    co_total = 0.0
    for mid in months:
        _mpkg, rep = _calibrate_shopfloor_month(
            bundle,
            sop_package=copy.deepcopy(pkg),
            shopfloor_adapter=adapter,
            target_month_id=mid,
            seed=seed,
        )
        orders_total += int(rep.orders_count)
        co_total += float(rep.total_changeover_hours)
        w = max(1e-9, vol_by_month.get(mid, 1.0))
        measured = {str(k): float(v) for k, v in (rep.measured_line_ratios or {}).items()}
        for lid, val in measured.items():
            line_vals.setdefault(lid, []).append((w, val))
        per_month.append(
            {
                "month_id": mid,
                "orders_count": int(rep.orders_count),
                "changeover_hours": round(float(rep.total_changeover_hours), 2),
                "line_ratios": {k: round(v, 4) for k, v in sorted(measured.items())},
            }
        )

    blended: dict[str, float] = {}
    for lid, pairs in line_vals.items():
        wsum = sum(w for w, _ in pairs)
        val = sum(w * v for w, v in pairs) / wsum if wsum > 0 else 1.0
        blended[lid] = round(max(0.35, min(1.0, val)), 4)

    next_pkg = copy.deepcopy(pkg)
    sh_df = next_pkg.production_shift_tiers.copy()
    for col, default in (
        ("period_id", "DEFAULT"),
        ("season_code", None),
        ("calibration_source", None),
        ("representative_weeks", None),
    ):
        if col not in sh_df.columns:
            sh_df[col] = default
    n_months = len(months)
    src_label = "BLENDED" if n_months > 1 else "MEASURED"
    line_reports: list[dict[str, Any]] = []
    default_rows: dict[str, dict[str, Any]] = {}
    for idx_r, row in sh_df.iterrows():
        lid = str(row["line_id"])
        pid = str(row.get("period_id", "") or "").strip() or "DEFAULT"
        if pid != "DEFAULT":
            continue  # 期间专属行在下方按月重写
        before_r = float(row["calibrated_effective_cap_ratio"])
        after_r = blended.get(lid, before_r)
        sh_df.at[idx_r, "calibrated_effective_cap_ratio"] = after_r
        sh_df.at[idx_r, "calibration_source"] = src_label
        sh_df.at[idx_r, "representative_weeks"] = n_months
        default_rows[lid] = {c: row.get(c) for c in sh_df.columns}
        vals = [v for _, v in line_vals.get(lid, [])]
        line_reports.append(
            {
                "line_id": lid,
                "before_ratio": round(before_r, 4),
                "after_ratio": round(after_r, 4),
                "delta": round(after_r - before_r, 4),
                "month_values": [round(v, 4) for v in vals],
                "spread": round(max(vals) - min(vals), 4) if len(vals) > 1 else 0.0,
            }
        )

    # 按期间落多行：每个代表月各产线一条实测行，计划器优先按期间取值
    new_rows: list[dict[str, Any]] = []
    for pm in per_month:
        mid = str(pm["month_id"])
        season = season_by_month.get(mid, "NORMAL")
        for lid, val in dict(pm["line_ratios"]).items():
            base = default_rows.get(str(lid))
            if base is None:
                continue
            rec = dict(base)
            rec["period_id"] = mid
            rec["season_code"] = season
            rec["calibrated_effective_cap_ratio"] = float(val)
            rec["calibration_source"] = "MEASURED"
            rec["representative_weeks"] = 1
            new_rows.append(rec)
    if new_rows:
        month_ids = {str(pm["month_id"]) for pm in per_month}
        keep_mask = ~sh_df["period_id"].astype(str).str.strip().isin(month_ids)
        sh_df = pd.concat([sh_df[keep_mask], pd.DataFrame(new_rows)], ignore_index=True)
    next_pkg.production_shift_tiers = sh_df

    return next_pkg, ShopfloorCalibrationReport(
        target_month_id=peak_mid,
        adapter_level=getattr(adapter, "level", "L1_PYTHON"),
        orders_count=orders_total,
        total_changeover_hours=round(co_total, 2),
        line_ratios=line_reports,
        measured_line_ratios=dict(blended),
        representative_months=list(months),
        per_month=per_month,
        blend_method="demand_weighted_mean" if len(months) > 1 else "single_month",
    )


def run_representative_week_calibration(
    bundle: CaseBundle,
    sop_package: SopDataPackage | None = None,
    shopfloor_adapter: ShopfloorAdapter | None = None,
    target_month_id: str | None = None,
    demand_version: str = "CONSENSUS",
    horizon_months: int = 18,
    seed: int = 42,
    max_representative_months: int = 4,
) -> dict[str, Any]:
    """一键执行“车间 + 末端”代表周物理标定，并量化标定前后对 18 个月优化的传导影响。"""
    from engine.sop.no_adapter import solve_sop_plan_via_no  # 延迟导入，打断循环依赖

    base_pkg = sop_package or build_sop_data_package(
        bundle,
        horizon_months=horizon_months,
        demand_version=demand_version,
    )
    before_res = solve_sop_plan_via_no(
        bundle,
        config=SopRunConfig(
            horizon_months=base_pkg.horizon_months,
            demand_version=base_pkg.demand_version,
            strategy="mip_optimal",
        ),
        sop_package=base_pkg,
    )

    sf_pkg, sf_rep = calibrate_shopfloor_for_sop(
        bundle,
        sop_package=base_pkg,
        shopfloor_adapter=shopfloor_adapter,
        target_month_id=target_month_id,
        seed=seed,
        max_representative_months=max_representative_months,
    )
    cal_pkg, lm_rep = calibrate_lastmile_for_sop(
        bundle,
        sop_package=sf_pkg,
        target_month_id=sf_rep.target_month_id,
    )
    after_res = solve_sop_plan_via_no(
        bundle,
        config=SopRunConfig(
            horizon_months=cal_pkg.horizon_months,
            demand_version=cal_pkg.demand_version,
            strategy="mip_optimal",
        ),
        sop_package=cal_pkg,
    )

    return {
        "target_month_id": sf_rep.target_month_id,
        "representative_months": sf_rep.representative_months,
        "shopfloor_calibration": {
            "adapter_level": sf_rep.adapter_level,
            "orders_count": sf_rep.orders_count,
            "total_changeover_hours": sf_rep.total_changeover_hours,
            "line_ratios": sf_rep.line_ratios,
            "blend_method": sf_rep.blend_method,
            "per_month": sf_rep.per_month,
        },
        "lastmile_calibration": {
            "total_routes": lm_rep.total_routes,
            "avg_load_factor": lm_rep.avg_load_factor,
            "avg_gate_wait_minutes": lm_rep.avg_gate_wait_minutes,
            "dc_metrics": lm_rep.dc_metrics,
        },
        "sop_impact": {
            "before_total_cost_cny": before_res.summary["total_cost_cny"],
            "after_total_cost_cny": after_res.summary["total_cost_cny"],
            "cost_delta_cny": round(
                float(after_res.summary["total_cost_cny"]) - float(before_res.summary["total_cost_cny"]),
                2,
            ),
            "before_fill_rate": before_res.summary["fill_rate"],
            "after_fill_rate": after_res.summary["fill_rate"],
            "before_prod_overflow_months": before_res.summary["prod_overflow_months"],
            "after_prod_overflow_months": after_res.summary["prod_overflow_months"],
            "before_transport_overflow_months": before_res.summary["transport_overflow_months"],
            "after_transport_overflow_months": after_res.summary["transport_overflow_months"],
        },
        "calibrated_line_ratios": {
            x["line_id"]: x["after_ratio"] for x in sf_rep.line_ratios
        },
        "calibrated_package": cal_pkg,
    }
