"""anyLogistix 导出结果通用解析器（基于元数据自动识别，不依赖固定文件名或案例编码）。"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import openpyxl
import pandas as pd

from engine.adapters._calendar import weekly_nominal_hours

_HEADER_FIRST_CELLS = {
    "Statistics",
    "Statistics name",
    "ID",
    "Date",
    "Product",
    "Factory",
    "Object",
    "Current product",
    "Replication",
    "Time",
    "Name",
    "Source",
    "源头",
}


@dataclass
class AlxScenarioMetrics:
    """单个 anyLogistix 仿真场景的标准化结果指标。"""

    scenario_id: str
    source_dir: str
    pnl: dict[str, float] = field(default_factory=dict)
    total_cost: float = 0.0
    pnl_balanced: bool = False
    production_orders_total: int = 0
    production_orders_completed: int = 0
    production_orders_pending: int = 0
    total_produced_qty: float = 0.0
    total_processing_hours: float = 0.0
    backlog_orders_count: int = 0
    total_backlog_hours: float = 0.0
    max_backlog_hours: float = 0.0
    monotonic_violations: int = 0
    line_stats: dict[str, dict[str, Any]] = field(default_factory=dict)
    changeover_total_hours: float = 0.0
    changeover_total_cost: float = 0.0
    service_level_summary: dict[str, float] | None = None
    inventory_summary: dict[str, float] | None = None
    bullwhip_summary: dict[str, float] | None = None
    events_triggered_count: int = 0
    recovery_summary: dict[str, float] | None = None
    co2_total: float | None = None
    parsed_files: list[str] = field(default_factory=list)
    timeseries: list[dict[str, Any]] = field(default_factory=list)
    lead_time_summary: dict[str, float] | None = None
    fulfillment_summary: dict[str, float] | None = None
    shipments_summary: dict[str, Any] | None = None
    orders_summary: dict[str, float] | None = None
    safety_stock_summary: dict[str, float] | None = None
    changeover_matrix_stats: list[dict[str, Any]] = field(default_factory=list)
    replication_bands: dict[str, list[dict[str, float]]] = field(default_factory=dict)
    risk_summary: dict[str, Any] | None = None
    capabilities: list[str] = field(default_factory=list)


def _is_alx_scenario_input(xlsx_path: Path) -> bool:
    """跳过 ``export-file-type = SCENARIO`` 的场景输入定义文件。"""
    try:
        with zipfile.ZipFile(xlsx_path, "r") as zf:
            if "docProps/custom.xml" in zf.namelist():
                txt = zf.read("docProps/custom.xml").decode("utf-8", errors="ignore")
                if "export-file-type" in txt and "SCENARIO" in txt:
                    return True
    except zipfile.BadZipFile:
        return True
    return False


def _dedup_headers(headers: list[Any]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for idx, h in enumerate(headers):
        name = str(h).strip() if h is not None and str(h).strip() else f"col_{idx}"
        seen[name] = seen.get(name, 0) + 1
        out.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    return out


def _extract_sheet_meta_and_df(ws: openpyxl.worksheet.worksheet.Worksheet) -> tuple[dict[str, str], pd.DataFrame]:
    rows = list(ws.iter_rows(values_only=True))
    meta: dict[str, str] = {}
    header_idx: int | None = None
    for idx, row in enumerate(rows[:15]):
        if not row:
            continue
        k = str(row[0]).strip() if row[0] is not None else ""
        if k in {"Chart type", "Statistics list", "Chart name", "Display type", "Data type", "Detailed by", "Filters"}:
            meta[k] = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ""
        elif k in _HEADER_FIRST_CELLS:
            header_idx = idx
            break

    if header_idx is None or header_idx + 1 >= len(rows):
        return meta, pd.DataFrame()

    cols = _dedup_headers(list(rows[header_idx]))
    data = [list(r[: len(cols)]) for r in rows[header_idx + 1 :] if r and any(v is not None for v in r)]
    if not data:
        return meta, pd.DataFrame(columns=cols)
    return meta, pd.DataFrame(data, columns=cols)


def _ensure_line_entry(metrics: AlxScenarioMetrics, lid: str, factory: str = "") -> dict[str, Any]:
    if lid not in metrics.line_stats:
        metrics.line_stats[lid] = {
            "factory": factory,
            "orders": 0,
            "completed_qty": 0.0,
            "backlog_hours": 0.0,
            "processing_hours": 0.0,
            "changeover_hours": 0.0,
            "changeover_cost": 0.0,
        }
    elif factory and not metrics.line_stats[lid].get("factory"):
        metrics.line_stats[lid]["factory"] = factory
    return metrics.line_stats[lid]


def _parse_schedule_fallback(metrics: AlxScenarioMetrics, sched_df: pd.DataFrame) -> None:
    """当未单独导出 Production orders 表时，从 Production orders schedule 回填工单与时间序统计。"""
    if sched_df.empty or "ID" not in sched_df.columns or "Status" not in sched_df.columns:
        return
    df = sched_df.copy()
    df["Date_dt"] = pd.to_datetime(df["Date"], errors="coerce")
    df["Amount_num"] = pd.to_numeric(df["Amount"], errors="coerce").fillna(0.0)

    order_ids = df["ID"].dropna().astype(str).unique().tolist()
    completed_ids = set(df.loc[df["Status"].astype(str) == "Production completed", "ID"].astype(str).tolist())
    metrics.production_orders_total = len(order_ids)
    metrics.production_orders_completed = len(completed_ids)
    metrics.production_orders_pending = max(0, len(order_ids) - len(completed_ids))

    backlog_cnt = 0
    backlog_sum_h = 0.0
    backlog_max_h = 0.0
    proc_sum_h = 0.0
    mono_bad = 0

    for _, grp in df.groupby("ID", sort=False):
        by_status = {str(r["Status"]): r["Date_dt"] for _, r in grp.iterrows() if pd.notna(r["Date_dt"])}
        t_c = by_status.get("Created")
        t_b = by_status.get("Added to backlog")
        t_s = by_status.get("Production started")
        t_f = by_status.get("Production completed")
        if t_c is not None and t_s is not None and t_s < t_c:
            mono_bad += 1
        if t_s is not None and t_f is not None and t_f < t_s:
            mono_bad += 1

        wait_ref = t_b or t_c
        if wait_ref is not None and t_s is not None:
            wait_h = max(0.0, (t_s - wait_ref).total_seconds() / 3600.0)
            if wait_h > 1e-4:
                backlog_cnt += 1
                backlog_sum_h += wait_h
                backlog_max_h = max(backlog_max_h, wait_h)

        proc_h = max(0.0, (t_f - t_s).total_seconds() / 3600.0) if (t_s is not None and t_f is not None) else 0.0
        proc_sum_h += proc_h

        comp_rows = grp[grp["Status"].astype(str) == "Production completed"]
        if not comp_rows.empty:
            r0 = comp_rows.iloc[-1]
            lid = str(r0.get("Production Lines", "-"))
            if lid and lid != "-":
                entry = _ensure_line_entry(metrics, lid, str(r0.get("Factory", "")))
                entry["orders"] += 1
                entry["completed_qty"] = round(entry["completed_qty"] + float(r0["Amount_num"]), 4)
                entry["processing_hours"] = round(entry["processing_hours"] + proc_h, 4)
                if wait_ref is not None and t_s is not None:
                    entry["backlog_hours"] = round(
                        entry["backlog_hours"] + max(0.0, (t_s - wait_ref).total_seconds() / 3600.0), 4
                    )

    metrics.backlog_orders_count = backlog_cnt
    metrics.total_backlog_hours = round(backlog_sum_h, 4)
    metrics.max_backlog_hours = round(backlog_max_h, 4)
    metrics.total_processing_hours = round(proc_sum_h, 4)
    metrics.monotonic_violations = mono_bad


def _extract_bmw_band(df: pd.DataFrame) -> list[dict[str, float]]:
    if df.empty or not {"Time", "Best", "Mean", "Worst"}.issubset(df.columns):
        return []
    sub = df[["Time", "Best", "Mean", "Worst"]].copy()
    for c in ("Time", "Best", "Mean", "Worst"):
        sub[c] = pd.to_numeric(sub[c], errors="coerce")
    sub = sub.dropna(subset=["Time", "Mean"]).sort_values("Time")
    out: list[dict[str, float]] = []
    for _, r in sub.iterrows():
        out.append(
            {
                "day_no": round(float(r["Time"]), 4),
                "best": round(float(r["Best"]) if pd.notna(r["Best"]) else float(r["Mean"]), 6),
                "mean": round(float(r["Mean"]), 6),
                "worst": round(float(r["Worst"]) if pd.notna(r["Worst"]) else float(r["Mean"]), 6),
            }
        )
    return out


_REPLICATION_STAT_KEYS: tuple[tuple[str, str], ...] = (
    ("[Mean Lead Time]", "mean_lead_time"),
    ("[Max Lead Time]", "max_lead_time"),
    ("[Bullwhip Effect by Product]", "bullwhip"),
    ("[Fulfillment Received (Products On-time)]", "fulfillment_on_time"),
    ("[Fulfillment (Late Products)]", "fulfillment_late"),
    ("[Demand Received (Dropped Products)]", "demand_dropped"),
    ("[Profit]", "profit"),
    ("[Revenue]", "revenue"),
    ("[Total Cost]", "total_cost"),
    ("[Service Level by Products]", "target_service_level"),
)


def parse_alx_results_dir(results_dir: Path, scenario_id: str) -> AlxScenarioMetrics:
    """扫描目录中所有 ALX 导出的结果工作簿，按元数据与别名注册表自动归并核心指标与能力矩阵。"""
    if not results_dir.is_dir():
        raise FileNotFoundError(f"结果目录不存在: {results_dir}")

    metrics = AlxScenarioMetrics(scenario_id=scenario_id, source_dir=str(results_dir))
    co_by_line_hours: dict[str, float] = {}
    co_by_line_cost: dict[str, float] = {}
    co_fallback_from_lines: dict[str, float] = {}
    co_matrix_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    line_extra_stats: dict[str, dict[str, float]] = {}

    elt_end_values: list[float] = []
    elt_all_values: list[float] = []
    order_sl_end_values: list[float] = []
    inv_values: list[float] = []
    inv_pair_tw_map: dict[tuple[str, str], float] = {}
    inv_min_phys: float | None = None
    inv_daily_acc: dict[int, float] = {}
    bullwhip_values: list[float] = []
    co2_values: list[float] = []
    recovery_days: list[float] = []
    schedule_fallback_df: pd.DataFrame | None = None
    amounts_produced_qty: float | None = None

    milk_run_dedup: dict[tuple[str, str, str, float, float], dict[str, Any]] = {}
    shipment_dedup: dict[tuple[str, str, str], dict[str, Any]] = {}
    gate_events_count = 0
    safety_stock_vals: list[float] = []
    safety_stock_sites: set[str] = set()
    orders_rows_seen = False
    fulfillment_received_customer: float | None = None
    seen_ts_keys: set[tuple[str, str, float]] = set()
    risk_all_reps: set[str] = set()
    risk_triggered_reps: set[str] = set()
    risk_ttr_censored_reps: set[str] = set()
    risk_ttr_by_rep_prod: dict[str, dict[str, float]] = {}
    risk_recovery_dur_by_rep_prod: dict[str, dict[str, float]] = {}
    risk_rep_final: dict[str, dict[str, float]] = {}

    for xlsx_path in sorted(results_dir.glob("*.xlsx")):
        if xlsx_path.name.startswith("~$") or _is_alx_scenario_input(xlsx_path):
            continue

        wb = openpyxl.load_workbook(xlsx_path, data_only=True)
        file_used = False
        for sname in wb.sheetnames:
            meta, df = _extract_sheet_meta_and_df(wb[sname])
            if df.empty:
                continue
            stat_tag = meta.get("Statistics list", "")
            chart_name = meta.get("Chart name", "")

            if "Profit and Loss Statement" in stat_tag or chart_name == "Profit and loss":
                file_used = True
                for _, r in df.iterrows():
                    metrics.pnl[str(r["Statistics"])] = float(r["Value"])
                rev = metrics.pnl.get("Revenue", 0.0)
                prof = metrics.pnl.get("Profit", 0.0)
                total_cost = sum(v for k, v in metrics.pnl.items() if k not in {"Revenue", "Profit"})
                metrics.total_cost = round(total_cost, 4)
                metrics.pnl_balanced = abs((rev - total_cost) - prof) < 0.05

            elif "Production Orders Table" in stat_tag:
                file_used = True
                metrics.production_orders_total = len(df)
                comp_mask = (
                    df["Production Completed"].notna()
                    & (df["Production Completed"].astype(str).str.strip() != "")
                    & (df["Production Completed"].astype(str).str.strip() != "-")
                )
                comp_df = df[comp_mask].copy()
                metrics.production_orders_completed = len(comp_df)
                metrics.production_orders_pending = len(df) - len(comp_df)

                for col in ("Amount", "Backlog Time", "Changeover Time", "Production Time", "Changeover Cost"):
                    if col in comp_df.columns:
                        comp_df[col] = pd.to_numeric(comp_df[col], errors="coerce").fillna(0.0)

                metrics.total_produced_qty = round(float(comp_df["Amount"].sum()), 4)
                if "Production Time" in comp_df.columns:
                    metrics.total_processing_hours = round(float(comp_df["Production Time"].sum()) * 24.0, 4)
                if "Backlog Time" in comp_df.columns:
                    metrics.backlog_orders_count = int((comp_df["Backlog Time"] > 0).sum())
                    metrics.total_backlog_hours = round(float(comp_df["Backlog Time"].sum()) * 24.0, 4)
                    metrics.max_backlog_hours = round(
                        float(comp_df["Backlog Time"].max()) * 24.0 if len(comp_df) else 0.0, 4
                    )

                t_c = pd.to_datetime(comp_df["Order Created"], errors="coerce")
                t_s = pd.to_datetime(comp_df["Production Started"], errors="coerce")
                t_f = pd.to_datetime(comp_df["Production Completed"], errors="coerce")
                metrics.monotonic_violations = int(((t_s < t_c) | (t_f < t_s)).sum())

                for lid, grp in comp_df.groupby("Production Lines"):
                    lid_str = str(lid)
                    if lid_str == "-":
                        continue
                    entry = _ensure_line_entry(metrics, lid_str, str(grp["Factory"].iloc[0]))
                    entry.update(
                        {
                            "orders": int(len(grp)),
                            "completed_qty": round(float(grp["Amount"].sum()), 4),
                            "backlog_hours": round(float(grp["Backlog Time"].sum()) * 24.0, 4)
                            if "Backlog Time" in grp
                            else 0.0,
                            "processing_hours": round(float(grp["Production Time"].sum()) * 24.0, 4)
                            if "Production Time" in grp
                            else 0.0,
                            "changeover_hours": round(float(grp["Changeover Time"].sum()) * 24.0, 4)
                            if "Changeover Time" in grp
                            else 0.0,
                            "changeover_cost": round(float(grp["Changeover Cost"].sum()), 4)
                            if "Changeover Cost" in grp
                            else 0.0,
                        }
                    )

            elif "Production Orders Schedule Table" in stat_tag:
                file_used = True
                schedule_fallback_df = df

            elif "Products Produced" in stat_tag and "Statistics" in df.columns:
                file_used = True
                sub_prod = df[df["Statistics"].astype(str) == "Products Produced"]
                if not sub_prod.empty and "Value" in sub_prod.columns:
                    vals = pd.to_numeric(sub_prod["Value"], errors="coerce").dropna()
                    if not vals.empty:
                        amounts_produced_qty = round(float(vals.sum()), 4)

            elif stat_tag == "[Changeover Time]" and "Production line" in df.columns:
                file_used = True
                df["Value"] = pd.to_numeric(df["Value"], errors="coerce").fillna(0.0)
                metrics.changeover_total_hours = round(float(df["Value"].sum()) * 24.0, 4)
                for lid, val in df.groupby("Production line")["Value"].sum().items():
                    co_by_line_hours[str(lid)] = round(float(val) * 24.0, 4)
                if {"Current product", "New product"}.issubset(df.columns):
                    for _, r in df.iterrows():
                        ckey = (str(r["Current product"]), str(r["New product"]), str(r["Production line"]))
                        entry = co_matrix_map.setdefault(
                            ckey,
                            {
                                "from_sku": ckey[0],
                                "to_sku": ckey[1],
                                "line_id": ckey[2],
                                "hours": 0.0,
                                "cost": 0.0,
                            },
                        )
                        entry["hours"] = round(entry["hours"] + float(r["Value"]) * 24.0, 4)

            elif stat_tag == "[Changeover Cost]" and "Production line" in df.columns:
                file_used = True
                df["Value"] = pd.to_numeric(df["Value"], errors="coerce").fillna(0.0)
                metrics.changeover_total_cost = round(float(df["Value"].sum()), 4)
                for lid, val in df.groupby("Production line")["Value"].sum().items():
                    co_by_line_cost[str(lid)] = round(float(val), 4)
                if {"Current product", "New product"}.issubset(df.columns):
                    for _, r in df.iterrows():
                        ckey = (str(r["Current product"]), str(r["New product"]), str(r["Production line"]))
                        entry = co_matrix_map.setdefault(
                            ckey,
                            {
                                "from_sku": ckey[0],
                                "to_sku": ckey[1],
                                "line_id": ckey[2],
                                "hours": 0.0,
                                "cost": 0.0,
                            },
                        )
                        entry["cost"] = round(entry["cost"] + float(r["Value"]), 4)

            elif "Production Line Busy Time" in stat_tag and "Statistics" in df.columns and "Production line" in df.columns:
                file_used = True
                df["Value"] = pd.to_numeric(df["Value"], errors="coerce").fillna(0.0)
                for _, r in df.iterrows():
                    lid = str(r["Production line"])
                    stat_name = str(r["Statistics"])
                    val = float(r["Value"])
                    ext = line_extra_stats.setdefault(lid, {})
                    if stat_name == "Changeover Time":
                        co_fallback_from_lines[lid] = round(val * 24.0, 4)
                    elif stat_name == "Production Line Busy Time":
                        ext["busy_hours"] = round(val * 24.0, 4)
                    elif stat_name == "Production Line Idle Time":
                        ext["idle_hours"] = round(val * 24.0, 4)
                    elif stat_name == "Production Line Utilization":
                        ext["utilization"] = round(val, 4)

            elif "ELT Service Level" in stat_tag and "Value" in df.columns:
                file_used = True
                df["Value"] = pd.to_numeric(df["Value"], errors="coerce")
                if "Time" in df.columns:
                    df["Time"] = pd.to_numeric(df["Time"], errors="coerce")
                valid = df.dropna(subset=["Value"])
                if not valid.empty:
                    elt_all_values.extend(valid["Value"].tolist())
                    if "Time" in valid.columns and valid["Time"].notna().any():
                        max_t = float(valid["Time"].max())
                        end_slice = valid[valid["Time"] == max_t]["Value"]
                        elt_end_values.extend(end_slice.tolist())
                        obj_col = "Product" if "Product" in valid.columns else None
                        for _, r in valid.iterrows():
                            metrics.timeseries.append(
                                {
                                    "metric_name": "elt_service_level",
                                    "object_id": str(r[obj_col]) if obj_col else "ALL",
                                    "day_no": float(r["Time"]),
                                    "value": float(r["Value"]),
                                }
                            )

            elif "Service Level by Orders" in stat_tag and "Value" in df.columns:
                file_used = True
                df["Value"] = pd.to_numeric(df["Value"], errors="coerce")
                if "Time" in df.columns:
                    df["Time"] = pd.to_numeric(df["Time"], errors="coerce")
                valid = df.dropna(subset=["Value"])
                if not valid.empty and "Time" in valid.columns and valid["Time"].notna().any():
                    max_t = float(valid["Time"].max())
                    order_sl_end_values.extend(valid[valid["Time"] == max_t]["Value"].tolist())

            elif (
                "Available Inventory" in stat_tag
                and "backlog" not in stat_tag.lower()
                and "backlog" not in chart_name.lower()
                and "Value" in df.columns
            ):
                file_used = True
                df["Value"] = pd.to_numeric(df["Value"], errors="coerce")
                if {"Object", "Product", "Time"}.issubset(df.columns):
                    df["Time_num"] = pd.to_numeric(df["Time"], errors="coerce")
                    valid_inv = df.dropna(subset=["Object", "Product", "Time_num", "Value"]).copy()
                    if not valid_inv.empty:
                        valid_inv["phys_val"] = valid_inv["Value"].clip(lower=0.0)
                        cur_min = float(valid_inv["phys_val"].min())
                        inv_min_phys = cur_min if inv_min_phys is None else min(inv_min_phys, cur_min)

                        horizon_t = max(float(valid_inv["Time_num"].max()), 1.0)
                        max_day = int(round(horizon_t))
                        sample_days = np.arange(0, max_day + 1, dtype=float)
                        daily_sum_vec = np.zeros(len(sample_days), dtype=float)
                        added_new = False

                        for (obj_k, prod_k), grp in valid_inv.groupby(["Object", "Product"], sort=False):
                            pair_key = (str(obj_k), str(prod_k))
                            if pair_key in inv_pair_tw_map:
                                continue
                            added_new = True
                            grp_s = grp.sort_values("Time_num").drop_duplicates(subset=["Time_num"], keep="last")
                            t_arr = grp_s["Time_num"].to_numpy(dtype=float)
                            v_arr = grp_s["phys_val"].to_numpy(dtype=float)
                            if len(t_arr) > 1:
                                dt_arr = np.diff(t_arr)
                                area = float(np.sum(v_arr[:-1] * dt_arr)) + float(v_arr[-1]) * max(
                                    0.0, horizon_t - float(t_arr[-1])
                                )
                                tw = area / horizon_t
                            else:
                                tw = float(v_arr[0])
                            inv_pair_tw_map[pair_key] = tw

                            pos = np.clip(np.searchsorted(t_arr, sample_days, side="right") - 1, 0, len(v_arr) - 1)
                            daily_sum_vec += v_arr[pos]

                        if added_new:
                            for d_i, d_val in zip(sample_days, daily_sum_vec, strict=True):
                                if int(d_i) not in inv_daily_acc:
                                    inv_daily_acc[int(d_i)] = float(d_val)
                else:
                    vals = df["Value"].dropna()
                    if not vals.empty:
                        inv_values.extend(vals.tolist())
                    if "Time" in df.columns:
                        df["Time_num"] = pd.to_numeric(df["Time"], errors="coerce")
                        valid_inv = df.dropna(subset=["Time_num", "Value"]).copy()
                        if not valid_inv.empty:
                            valid_inv["day_bucket"] = valid_inv["Time_num"].round(0).astype(int)
                            for d_bkt, grp_sum in valid_inv.groupby("day_bucket")["Value"].sum().items():
                                # 避免多工作表重复累加，仅在尚未采样该天或单文件聚合时赋值
                                if int(d_bkt) not in inv_daily_acc:
                                    inv_daily_acc[int(d_bkt)] = float(grp_sum)

            elif "Bullwhip Effect" in stat_tag:
                file_used = True
                band = _extract_bmw_band(df)
                if band:
                    metrics.replication_bands["bullwhip"] = band
                    bullwhip_values.extend(pt["mean"] for pt in band)
                    for pt in band:
                        tkey = ("bullwhip_mean", "ALL", pt["day_no"])
                        if tkey not in seen_ts_keys:
                            seen_ts_keys.add(tkey)
                            metrics.timeseries.append(
                                {
                                    "metric_name": "bullwhip_mean",
                                    "object_id": "ALL",
                                    "day_no": pt["day_no"],
                                    "value": pt["mean"],
                                }
                            )
                elif "Mean" in df.columns:
                    vals = pd.to_numeric(df["Mean"], errors="coerce").dropna()
                    bullwhip_values.extend(vals.tolist())
                    if "Time" in df.columns:
                        df["Time"] = pd.to_numeric(df["Time"], errors="coerce")
                        for _, r in df.dropna(subset=["Time", "Mean"]).iterrows():
                            d_no = float(r["Time"])
                            tkey = ("bullwhip_mean", "ALL", d_no)
                            if tkey not in seen_ts_keys:
                                seen_ts_keys.add(tkey)
                                metrics.timeseries.append(
                                    {
                                        "metric_name": "bullwhip_mean",
                                        "object_id": "ALL",
                                        "day_no": d_no,
                                        "value": float(r["Mean"]),
                                    }
                                )
                elif "Value" in df.columns:
                    vals = pd.to_numeric(df["Value"], errors="coerce").dropna()
                    bullwhip_values.extend(vals.tolist())

            elif "Safety Stock in Product Units" in stat_tag and "Value" in df.columns:
                file_used = True
                vals = pd.to_numeric(df["Value"], errors="coerce").dropna()
                safety_stock_vals.extend(vals.tolist())
                if "Object" in df.columns:
                    safety_stock_sites.update(df["Object"].dropna().astype(str).tolist())

            elif stat_tag == "[Orders]" and {"ID", "Customer", "Product"}.issubset(df.columns):
                file_used = True
                orders_rows_seen = True
                qty_col = "Amount, pcs" if "Amount, pcs" in df.columns else ("Amount" if "Amount" in df.columns else None)
                tot_qty = float(pd.to_numeric(df[qty_col], errors="coerce").fillna(0.0).sum()) if qty_col else 0.0
                sat_cnt = int((df.get("Status", pd.Series(dtype=str)).astype(str) == "Satisfied").sum())
                exp_col = "Expected Lead Time, day" if "Expected Lead Time, day" in df.columns else None
                exp_mean = (
                    float(pd.to_numeric(df[exp_col], errors="coerce").dropna().mean())
                    if exp_col and pd.to_numeric(df[exp_col], errors="coerce").notna().any()
                    else 0.0
                )
                act_lt_vals: list[float] = []
                if {"Created", "Delivered"}.issubset(df.columns):
                    c_dt = pd.to_datetime(df["Created"], errors="coerce")
                    d_dt = pd.to_datetime(df["Delivered"], errors="coerce")
                    diffs = (d_dt - c_dt).dt.total_seconds() / 86400.0
                    act_lt_vals = [float(x) for x in diffs.dropna().tolist() if x >= 0.0]
                metrics.orders_summary = {
                    "total_orders": int(len(df)),
                    "satisfied_orders": sat_cnt,
                    "unsatisfied_orders": max(0, int(len(df)) - sat_cnt),
                    "satisfied_ratio": round(sat_cnt / max(1, len(df)), 4),
                    "total_order_qty": round(tot_qty, 4),
                    "avg_expected_lead_time_days": round(exp_mean, 4),
                    "avg_actual_lead_time_days": round(sum(act_lt_vals) / len(act_lt_vals), 4) if act_lt_vals else 0.0,
                }

            elif "Shipment Schedule Table" in stat_tag and "Status" in df.columns:
                file_used = True
                gate_events_count += int(df["Status"].astype(str).str.contains("Loading started", na=False).sum())

            elif (
                "Milk Runs" in stat_tag
                or {"源头", "目的地", "车辆类型"}.issubset(df.columns)
            ) and ("Total Distance Traveled, km" in df.columns or "总行驶距离, 公里" in df.columns):
                file_used = True
                src_c = "Source" if "Source" in df.columns else "源头"
                dst_c = "Destinations" if "Destinations" in df.columns else "目的地"
                veh_c = "Vehicle Type" if "Vehicle Type" in df.columns else "车辆类型"
                dur_c = "Shipment Duration, day" if "Shipment Duration, day" in df.columns else "装运期限, 日"
                dist_c = "Total Distance Traveled, km" if "Total Distance Traveled, km" in df.columns else "总行驶距离, 公里"
                for _, r in df.iterrows():
                    dur = float(pd.to_numeric(r.get(dur_c), errors="coerce") or 0.0)
                    dist = float(pd.to_numeric(r.get(dist_c), errors="coerce") or 0.0)
                    dkey = (str(r.get(src_c, "")), str(r.get(dst_c, "")), str(r.get(veh_c, "")), round(dur, 6), round(dist, 4))
                    milk_run_dedup[dkey] = {
                        "source": dkey[0],
                        "destinations": dkey[1],
                        "vehicle_type": dkey[2],
                        "duration_hours": round(dur * 24.0, 4),
                        "distance_km": round(dist, 4),
                    }

            elif (
                "Shipments Table" in stat_tag
                or {"ID", "源头", "目的地", "车辆类型"}.issubset(df.columns)
            ) and ("Amount, pcs" in df.columns or "总额, 件" in df.columns):
                file_used = True
                src_c = "Source" if "Source" in df.columns else "源头"
                dst_c = "Destinations" if "Destinations" in df.columns else "目的地"
                veh_c = "Vehicle Type" if "Vehicle Type" in df.columns else "车辆类型"
                sdate_c = "Start Date" if "Start Date" in df.columns else "开始日期"
                edate_c = "End Date" if "End Date" in df.columns else "结束日期"
                amt_c = "Amount, pcs" if "Amount, pcs" in df.columns else "总额, 件"
                for _, r in df.iterrows():
                    skey = (str(r.get("ID", "")), str(r.get(src_c, "")), str(r.get(sdate_c, "")))
                    shipment_dedup[skey] = {
                        "shipment_id": skey[0],
                        "source": skey[1],
                        "destinations": str(r.get(dst_c, "")),
                        "vehicle_type": str(r.get(veh_c, "")),
                        "start_date": skey[2],
                        "end_date": str(r.get(edate_c, "")),
                        "amount_pcs": float(pd.to_numeric(r.get(amt_c), errors="coerce") or 0.0),
                    }

            elif "Fulfillment Received (Products) by Customer" in stat_tag and "Best" in df.columns:
                file_used = True
                band = _extract_bmw_band(df)
                if band:
                    metrics.replication_bands["fulfillment_by_customer"] = band
                    fulfillment_received_customer = round(band[-1]["mean"], 4)

            elif any(tag in stat_tag for tag, _ in _REPLICATION_STAT_KEYS):
                for tag, rkey in _REPLICATION_STAT_KEYS:
                    if tag in stat_tag:
                        band = _extract_bmw_band(df)
                        if band:
                            file_used = True
                            metrics.replication_bands[rkey] = band
                            for pt in band:
                                tkey = (rkey, "ALL", pt["day_no"])
                                if tkey not in seen_ts_keys:
                                    seen_ts_keys.add(tkey)
                                    metrics.timeseries.append(
                                        {
                                            "metric_name": rkey,
                                            "object_id": "ALL",
                                            "day_no": pt["day_no"],
                                            "value": pt["mean"],
                                        }
                                    )
                        elif {"Replication", "Time", "Value"}.issubset(df.columns) and rkey in {
                            "total_cost",
                            "profit",
                            "revenue",
                            "target_service_level",
                        }:
                            file_used = True
                            sub_rep = df[["Replication", "Time", "Value"]].copy()
                            sub_rep["Time"] = pd.to_numeric(sub_rep["Time"], errors="coerce")
                            sub_rep["Value"] = pd.to_numeric(sub_rep["Value"], errors="coerce")
                            sub_rep = sub_rep.dropna(subset=["Replication", "Time", "Value"])
                            for rep_name, grp_r in sub_rep.groupby("Replication"):
                                rep_s = str(rep_name).strip()
                                if not rep_s:
                                    continue
                                risk_all_reps.add(rep_s)
                                entry = risk_rep_final.setdefault(rep_s, {})
                                if rkey == "target_service_level":
                                    entry["daily_sl_mean"] = float(grp_r["Value"].mean())
                                    entry["daily_sl_min"] = float(grp_r["Value"].min())
                                else:
                                    last_idx = grp_r["Time"].idxmax()
                                    entry[rkey] = float(grp_r.loc[last_idx, "Value"])
                        break

            elif "Events Table" in stat_tag and "Event" in df.columns:
                file_used = True
                metrics.events_triggered_count = len(df)
                if "Replication" in df.columns:
                    for rep_v in df["Replication"].dropna().astype(str).tolist():
                        rep_s = rep_v.strip()
                        if rep_s:
                            risk_triggered_reps.add(rep_s)

            elif "Total Time to Recover" in stat_tag and {"Product", "Replication", "Time", "Value"}.issubset(df.columns):
                file_used = True
                sub_ttr = df[["Product", "Replication", "Time", "Value"]].copy()
                sub_ttr["Time"] = pd.to_numeric(sub_ttr["Time"], errors="coerce")
                sub_ttr["Value"] = pd.to_numeric(sub_ttr["Value"], errors="coerce")
                sub_ttr = sub_ttr.dropna(subset=["Product", "Replication", "Time", "Value"])
                if not sub_ttr.empty:
                    idx_last = sub_ttr.groupby(["Replication", "Product"])["Time"].idxmax()
                    for _, r_ttr in sub_ttr.loc[idx_last].iterrows():
                        rep_s = str(r_ttr["Replication"]).strip()
                        prod_s = str(r_ttr["Product"]).strip()
                        if rep_s and prod_s:
                            risk_all_reps.add(rep_s)
                            risk_ttr_by_rep_prod.setdefault(rep_s, {})[prod_s] = float(r_ttr["Value"])

            elif "Recovery Time" in stat_tag and "Duration, days" in df.columns:
                file_used = True
                dvals = pd.to_numeric(df["Duration, days"], errors="coerce").dropna()
                recovery_days.extend(dvals.tolist())
                if {"Replication", "Product"}.issubset(df.columns):
                    if {"Start day", "End day"}.issubset(df.columns):
                        starts = pd.to_numeric(df["Start day"], errors="coerce")
                        ends = pd.to_numeric(df["End day"], errors="coerce")
                        censored_rows = df.loc[starts.notna() & ends.isna(), ["Replication", "Product"]]
                        risk_ttr_censored_reps.update(
                            str(rep).strip()
                            for rep in censored_rows["Replication"].dropna().tolist()
                            if str(rep).strip()
                        )
                    sub_rec = df[["Replication", "Product", "Duration, days"]].copy()
                    sub_rec["dur"] = pd.to_numeric(sub_rec["Duration, days"], errors="coerce").fillna(0.0)
                    for (rep_v, prod_v), grp_rec in sub_rec.groupby(["Replication", "Product"]):
                        rep_s = str(rep_v).strip()
                        prod_s = str(prod_v).strip()
                        if rep_s and prod_s:
                            risk_all_reps.add(rep_s)
                            risk_recovery_dur_by_rep_prod.setdefault(rep_s, {})[prod_s] = float(grp_rec["dur"].sum())

            elif "Total CO2" in stat_tag and "Value" in df.columns:
                file_used = True
                vals = pd.to_numeric(df["Value"], errors="coerce").dropna()
                if not vals.empty:
                    co2_values.extend(vals.tolist())

        if file_used:
            metrics.parsed_files.append(xlsx_path.name)

    # 若未导出 Production orders 明细表，则从 schedule 与 amounts 自动补全
    if metrics.production_orders_total == 0 and schedule_fallback_df is not None:
        _parse_schedule_fallback(metrics, schedule_fallback_df)
    if metrics.total_produced_qty == 0.0 and amounts_produced_qty is not None:
        metrics.total_produced_qty = amounts_produced_qty

    # 合并产线换型精算与利用率（优先取专用 Changeover Time/Cost 表，绝不被 IdleTime 覆写）
    for lid, h in (co_by_line_hours or co_fallback_from_lines).items():
        entry = _ensure_line_entry(metrics, lid)
        entry["changeover_hours"] = h
    for lid, c in co_by_line_cost.items():
        entry = _ensure_line_entry(metrics, lid)
        entry["changeover_cost"] = c
    for lid, ext in line_extra_stats.items():
        entry = _ensure_line_entry(metrics, lid)
        entry.update(ext)

    if metrics.changeover_total_hours == 0.0 and metrics.line_stats:
        metrics.changeover_total_hours = round(
            sum(float(v.get("changeover_hours", 0.0)) for v in metrics.line_stats.values()), 4
        )
    if metrics.changeover_total_cost == 0.0 and "Changeover Cost" in metrics.pnl:
        metrics.changeover_total_cost = round(metrics.pnl["Changeover Cost"], 4)

    if elt_end_values or elt_all_values:
        primary_vals = elt_end_values if elt_end_values else elt_all_values
        sl_dict = {
            "mean": round(sum(primary_vals) / len(primary_vals), 4),
            "min": round(min(primary_vals), 4),
            "period_avg": round(sum(elt_all_values) / len(elt_all_values), 4) if elt_all_values else 0.0,
        }
        if order_sl_end_values:
            sl_dict["orders_end_mean"] = round(sum(order_sl_end_values) / len(order_sl_end_values), 4)
        metrics.service_level_summary = sl_dict

    if inv_pair_tw_map:
        tw_vals = list(inv_pair_tw_map.values())
        tot_net = sum(tw_vals)
        metrics.inventory_summary = {
            "mean": round(tot_net / len(tw_vals), 2),
            "total_network_mean": round(tot_net, 2),
            "active_pairs": float(len(tw_vals)),
            "min": round(float(inv_min_phys if inv_min_phys is not None else 0.0), 2),
        }
    elif inv_values:
        metrics.inventory_summary = {
            "mean": round(sum(inv_values) / len(inv_values), 2),
            "min": round(min(inv_values), 2),
        }
    for d_bkt, d_val in sorted(inv_daily_acc.items()):
        tkey = ("available_inventory", "ALL", float(d_bkt))
        if tkey not in seen_ts_keys:
            seen_ts_keys.add(tkey)
            metrics.timeseries.append(
                {
                    "metric_name": "available_inventory",
                    "object_id": "ALL",
                    "day_no": float(d_bkt),
                    "value": round(d_val, 4),
                }
            )

    if co_matrix_map:
        metrics.changeover_matrix_stats = sorted(
            co_matrix_map.values(),
            key=lambda x: (x["line_id"], -x["hours"], x["from_sku"], x["to_sku"]),
        )

    if "mean_lead_time" in metrics.replication_bands or "max_lead_time" in metrics.replication_bands:
        lt_sum: dict[str, float] = {}
        mlt = metrics.replication_bands.get("mean_lead_time", [])
        if mlt:
            pos_mean = [pt["mean"] for pt in mlt if pt["mean"] > 0]
            lt_sum["mean_days"] = round(sum(pos_mean) / len(pos_mean), 4) if pos_mean else round(mlt[-1]["mean"], 4)
            lt_sum["end_best_days"] = round(mlt[-1]["best"], 4)
            lt_sum["end_worst_days"] = round(mlt[-1]["worst"], 4)
        xlt = metrics.replication_bands.get("max_lead_time", [])
        if xlt:
            lt_sum["max_days"] = round(max(pt["worst"] for pt in xlt), 4)
            lt_sum["max_mean_days"] = round(xlt[-1]["mean"], 4)
        metrics.lead_time_summary = lt_sum

    if (
        "fulfillment_on_time" in metrics.replication_bands
        or "fulfillment_late" in metrics.replication_bands
        or "demand_dropped" in metrics.replication_bands
    ):
        on_t = metrics.replication_bands.get("fulfillment_on_time", [])
        late_t = metrics.replication_bands.get("fulfillment_late", [])
        drop_t = metrics.replication_bands.get("demand_dropped", [])
        on_qty = round(on_t[-1]["mean"], 4) if on_t else 0.0
        late_qty = round(late_t[-1]["mean"], 4) if late_t else 0.0
        drop_qty = round(drop_t[-1]["mean"], 4) if drop_t else 0.0
        f_sum: dict[str, float] = {
            "on_time_qty": on_qty,
            "late_qty": late_qty,
            "dropped_qty": drop_qty,
        }
        if fulfillment_received_customer is not None:
            f_sum["received_by_customer_qty"] = fulfillment_received_customer
        metrics.fulfillment_summary = f_sum

    if shipment_dedup or milk_run_dedup or gate_events_count > 0:
        ships = list(shipment_dedup.values())
        mruns = list(milk_run_dedup.values())
        metrics.shipments_summary = {
            "shipments_count": len(ships),
            "shipped_total_pcs": round(sum(s["amount_pcs"] for s in ships), 4),
            "milk_runs_count": len(mruns),
            "total_distance_km": round(sum(m["distance_km"] for m in mruns), 4),
            "avg_milk_run_hours": round(sum(m["duration_hours"] for m in mruns) / len(mruns), 4) if mruns else 0.0,
            "gate_loading_events": gate_events_count,
            "milk_runs": mruns,
            "shipments": ships,
        }

    if safety_stock_vals:
        metrics.safety_stock_summary = {
            "mean_units": round(sum(safety_stock_vals) / len(safety_stock_vals), 4),
            "max_units": round(max(safety_stock_vals), 4),
            "records_count": float(len(safety_stock_vals)),
            "sites_count": float(len(safety_stock_sites)),
        }

    if bullwhip_values:
        metrics.bullwhip_summary = {
            "mean": round(sum(bullwhip_values) / len(bullwhip_values), 4),
            "max": round(max(bullwhip_values), 4),
        }
    if recovery_days:
        metrics.recovery_summary = {
            "count": float(len(recovery_days)),
            "mean_days": round(sum(recovery_days) / len(recovery_days), 2),
            "max_days": round(max(recovery_days), 2),
        }
    if co2_values:
        metrics.co2_total = round(sum(co2_values), 2)

    if risk_all_reps or risk_ttr_by_rep_prod or risk_triggered_reps:
        all_rep_names = sorted(risk_all_reps | risk_triggered_reps)
        n_risk_reps = len(all_rep_names)

        # 自动从同复制 Revenue - Total Cost 补全 profit 分布（当未单独导出 Profit 工作簿时）
        for rep_s in all_rep_names:
            entry = risk_rep_final.get(rep_s, {})
            if "profit" not in entry and "revenue" in entry and "total_cost" in entry:
                entry["profit"] = entry["revenue"] - entry["total_cost"]

        def _dist_summary(vals: list[float], higher_is_better: bool, band_key: str) -> dict[str, float]:
            if vals:
                arr = np.array(vals, dtype=float)
                return {
                    "mean": round(float(np.mean(arr)), 4),
                    "best": round(float(np.max(arr) if higher_is_better else np.min(arr)), 4),
                    "worst": round(float(np.min(arr) if higher_is_better else np.max(arr)), 4),
                    "p10": round(float(np.percentile(arr, 10)), 4),
                    "p50": round(float(np.percentile(arr, 50)), 4),
                    "p90": round(float(np.percentile(arr, 90)), 4),
                }
            band = metrics.replication_bands.get(band_key, [])
            if band:
                last_pt = band[-1]
                return {
                    "mean": round(float(last_pt["mean"]), 4),
                    "best": round(float(last_pt["best"]), 4),
                    "worst": round(float(last_pt["worst"]), 4),
                }
            return {}

        ttr_src = risk_ttr_by_rep_prod if risk_ttr_by_rep_prod else risk_recovery_dur_by_rep_prod
        rep_ttr_vals: list[float] = []
        trig_ttr_vals: list[float] = []
        missing_ttr_reps: list[str] = []
        prod_ttr_buckets: dict[str, list[float]] = {}
        for rep_s in all_rep_names:
            pmap = ttr_src.get(rep_s, {})
            if pmap:
                rep_ttr = max(pmap.values())
                rep_ttr_vals.append(rep_ttr)
                if rep_s in risk_triggered_reps:
                    trig_ttr_vals.append(rep_ttr)
            elif rep_s in risk_triggered_reps:
                missing_ttr_reps.append(rep_s)
            else:
                rep_ttr_vals.append(0.0)
            for p_name, pv in pmap.items():
                prod_ttr_buckets.setdefault(p_name, []).append(pv)

        ttr_arr = np.array(rep_ttr_vals, dtype=float) if rep_ttr_vals else np.array([], dtype=float)
        sl_means = [risk_rep_final[r]["daily_sl_mean"] for r in all_rep_names if "daily_sl_mean" in risk_rep_final.get(r, {})]
        sl_mins = [risk_rep_final[r]["daily_sl_min"] for r in all_rep_names if "daily_sl_min" in risk_rep_final.get(r, {})]
        sl_band = metrics.replication_bands.get("target_service_level", [])

        metrics.risk_summary = {
            "n_replications": n_risk_reps,
            "ttr_missing_replications": len(missing_ttr_reps),
            "ttr_censored_replications": len(risk_ttr_censored_reps),
            "ttr_censored": bool(risk_ttr_censored_reps),
            "ttr_complete": not missing_ttr_reps and not risk_ttr_censored_reps,
            "triggered_replications_count": len(risk_triggered_reps),
            "trigger_rate": round(len(risk_triggered_reps) / max(1, n_risk_reps), 4),
            "ttr_by_product_mean": {
                k: round(sum(v) / max(1, len(v)), 3) for k, v in sorted(prod_ttr_buckets.items())
            },
            "ttr_mean_days": round(float(np.mean(ttr_arr)), 3) if len(ttr_arr) else 0.0,
            "ttr_triggered_mean_days": round(float(np.mean(trig_ttr_vals)), 3) if trig_ttr_vals else 0.0,
            "ttr_p50_days": round(float(np.percentile(ttr_arr, 50)), 3) if len(ttr_arr) else 0.0,
            "ttr_p90_days": round(float(np.percentile(ttr_arr, 90)), 3) if len(ttr_arr) else 0.0,
            "ttr_max_days": round(float(np.max(ttr_arr)), 3) if len(ttr_arr) else 0.0,
            "total_cost": _dist_summary(
                [risk_rep_final[r]["total_cost"] for r in all_rep_names if "total_cost" in risk_rep_final.get(r, {})],
                False,
                "total_cost",
            ),
            "profit": _dist_summary(
                [risk_rep_final[r]["profit"] for r in all_rep_names if "profit" in risk_rep_final.get(r, {})],
                True,
                "profit",
            ),
            "revenue": _dist_summary(
                [risk_rep_final[r]["revenue"] for r in all_rep_names if "revenue" in risk_rep_final.get(r, {})],
                True,
                "revenue",
            ),
            "daily_sl_mean": (
                round(float(np.mean(sl_means)), 4)
                if sl_means
                else (round(sum(pt["mean"] for pt in sl_band) / len(sl_band), 4) if sl_band else 1.0)
            ),
            "daily_sl_worst": (
                round(float(np.min(sl_mins)), 4)
                if sl_mins
                else (round(min(pt["worst"] for pt in sl_band), 4) if sl_band else 1.0)
            ),
        }

    caps: set[str] = set()
    if metrics.pnl:
        caps.add("pnl")
    if metrics.inventory_summary:
        caps.add("inventory")
    if metrics.safety_stock_summary:
        caps.add("safety_stock")
    if metrics.service_level_summary:
        caps.add("service_level")
    if metrics.lead_time_summary:
        caps.add("lead_time")
    if metrics.fulfillment_summary:
        caps.add("fulfillment")
    if orders_rows_seen and metrics.orders_summary:
        caps.add("orders")
    if metrics.shipments_summary:
        caps.add("shipments")
    if metrics.bullwhip_summary:
        caps.add("bullwhip")
    if metrics.events_triggered_count > 0 or metrics.recovery_summary:
        caps.add("events_recovery")
    if any(k in metrics.replication_bands for k in ("profit", "revenue", "total_cost")):
        caps.add("replication_financials")
    if metrics.line_stats or metrics.total_produced_qty > 0:
        caps.add("shopfloor_lines")
    if metrics.changeover_total_hours > 0 or metrics.changeover_matrix_stats:
        caps.add("shopfloor_changeovers")
    if metrics.production_orders_total > 0:
        caps.add("shopfloor_schedule")
    if metrics.co2_total is not None:
        caps.add("carbon")
    metrics.capabilities = sorted(caps)

    return metrics


def build_capacity_feedback_from_alx(
    metrics: AlxScenarioMetrics,
    production_lines_df: pd.DataFrame,
    run_id: str,
    horizon_weeks: int,
    workdays_per_week: float | None = None,
) -> pd.DataFrame:
    """将 ALX 实跑产线换型损耗转化为标准 ``shopfloor_capacity_feedback`` 契约表。

    周名义产能按 ``日班次工时 × 每周工作天数`` 计算，缺省取全局工作制（与 L1 车间、
    L2 Simio WorkSchedule 及厂际网络层一致），避免 7 天/5 天口径错位导致系数失真。
    """
    rows: list[dict[str, Any]] = []
    for _, lrow in production_lines_df.iterrows():
        lid = str(lrow["line_id"])
        fid = str(lrow["factory_id"])
        nominal_week = weekly_nominal_hours(lrow["daily_shift_hours"], workdays_per_week)
        total_co_h = float(metrics.line_stats.get(lid, {}).get("changeover_hours", 0.0))
        weekly_co_h = round(min(total_co_h / max(1, horizon_weeks), nominal_week * 0.85), 4)
        eff = round(max(0.05, min(1.0, (nominal_week - weekly_co_h) / nominal_week)), 4)
        for wk in range(1, horizon_weeks + 1):
            rows.append(
                {
                    "run_id": run_id,
                    "factory_id": fid,
                    "period_id": f"W{wk:02d}",
                    "line_or_family_id": lid,
                    "nominal_cap_hours": nominal_week,
                    "changeover_loss_hours": weekly_co_h,
                    "downtime_loss_hours": 0.0,
                    "effective_cap_ratio": eff,
                }
            )
    return pd.DataFrame(rows)
