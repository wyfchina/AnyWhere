"""进阶行业契约扩展 3：厂内物理搬运（AGV/叉车/立库拥堵）有效产能与节拍折减引擎（零案例硬编码）。"""

from __future__ import annotations

from typing import Any

import pandas as pd
from pydantic import BaseModel, Field

from engine.adapters._calendar import resolve_tz, to_aware_dt
from engine.contracts import ShopfloorCapacityFeedbackRecord
from engine.scenario_loader import CaseBundle


class IntralogisticsMetricRecord(BaseModel):
    """厂内搬运与拥堵时段指标契约。"""

    factory_id: str = Field(min_length=1)
    period_id: str = Field(min_length=1)
    line_or_family_id: str = Field(min_length=1)
    transporter_utilization: float = Field(default=0.0, ge=0.0, le=1.0)
    avg_handling_wait_minutes: float = Field(default=0.0, ge=0.0)
    congestion_loss_hours: float = Field(default=0.0, ge=0.0)
    loading_delay_minutes: float = Field(default=0.0, ge=0.0)


def _first_present(row: dict[str, Any], candidates: tuple[str, ...]) -> Any:
    for col in candidates:
        if col in row and pd.notna(row[col]) and str(row[col]).strip() != "":
            return row[col]
    return None


def extract_intralogistics_from_simio_logs(
    transporter_log_df: pd.DataFrame,
    bundle: CaseBundle,
    resource_state_df: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """从 Simio ``TransporterUsage``（及可选 ``ResourceState``）提取各产线周期厂内搬运拥堵折减指标。"""
    cols = [
        "factory_id",
        "period_id",
        "line_or_family_id",
        "transporter_utilization",
        "avg_handling_wait_minutes",
        "congestion_loss_hours",
        "loading_delay_minutes",
    ]
    if (transporter_log_df is None or transporter_log_df.empty) and (
        resource_state_df is None or resource_state_df.empty
    ):
        return pd.DataFrame(columns=cols)

    tz = resolve_tz(bundle.manifest.timezone)
    horizon_start = to_aware_dt(bundle.manifest.horizon_start, tz)
    horizon_weeks = int(bundle.manifest.horizon_weeks)
    line_to_factory = {
        str(r["line_id"]): str(r["factory_id"]) for _, r in bundle.production_lines.iterrows()
    }
    first_line_by_fac: dict[str, str] = {}
    for _, r in bundle.production_lines.iterrows():
        first_line_by_fac.setdefault(str(r["factory_id"]), str(r["line_id"]))

    agg: dict[tuple[str, str, str], dict[str, Any]] = {}

    def _accumulate(df: pd.DataFrame, is_transporter: bool) -> None:
        if df is None or df.empty:
            return
        for row in df.to_dict("records"):
            line_raw = _first_present(row, ("LineId", "ResourceName", "DestinationResource", "LineOrFamilyId"))
            fac_raw = _first_present(row, ("FactoryId",))
            lid = str(line_raw).strip() if line_raw is not None else ""
            fid = str(fac_raw).strip() if fac_raw is not None else line_to_factory.get(lid, "")
            if not lid and fid in first_line_by_fac:
                lid = first_line_by_fac[fid]
            if not fid or not lid:
                continue

            pid_raw = _first_present(row, ("PeriodId", "Period"))
            if pid_raw is not None:
                pid = str(pid_raw).strip()
            else:
                s_raw = _first_present(row, ("StartTime", "OccurredAt", "Timestamp"))
                if s_raw is not None:
                    wk = int((to_aware_dt(s_raw, tz) - horizon_start).total_seconds() // (7 * 86400)) + 1
                    pid = f"W{min(max(1, wk), horizon_weeks):02d}"
                else:
                    pid = "W01"

            wait_m = float(_first_present(row, ("WaitMinutes", "BlockedMinutes", "CongestionMinutes")) or 0.0)
            load_m = float(_first_present(row, ("LoadingDelayMinutes", "DockWaitMinutes", "DelayMinutes")) or 0.0)
            if not is_transporter:
                state_str = str(_first_present(row, ("StateName", "UsageType", "Reason")) or "").lower()
                if not any(k in state_str for k in ("block", "congest", "agv", "forklift", "handle", "wait")):
                    continue
                if wait_m <= 0.0:
                    wait_m = float(_first_present(row, ("DurationMinutes",)) or 0.0)
            util = float(_first_present(row, ("Utilization", "TransporterUtilization")) or 0.0)

            bucket = agg.setdefault(
                (fid, pid, lid),
                {"wait_mins": 0.0, "load_mins": 0.0, "utils": [], "count": 0},
            )
            bucket["wait_mins"] += max(0.0, wait_m)
            bucket["load_mins"] += max(0.0, load_m)
            if util > 0.0:
                bucket["utils"].append(min(1.0, max(0.0, util)))
            bucket["count"] += 1

    if transporter_log_df is not None:
        _accumulate(transporter_log_df, is_transporter=True)
    if resource_state_df is not None:
        _accumulate(resource_state_df, is_transporter=False)

    records: list[dict[str, Any]] = []
    for (fid, pid, lid), vals in sorted(agg.items()):
        cnt = max(1, int(vals["count"]))
        avg_wait = vals["wait_mins"] / cnt
        avg_load = vals["load_mins"] / cnt
        cong_h = vals["wait_mins"] / 60.0
        util_mean = sum(vals["utils"]) / len(vals["utils"]) if vals["utils"] else min(1.0, cong_h / 40.0)
        rec = IntralogisticsMetricRecord.model_validate(
            {
                "factory_id": fid,
                "period_id": pid,
                "line_or_family_id": lid,
                "transporter_utilization": round(util_mean, 4),
                "avg_handling_wait_minutes": round(avg_wait, 2),
                "congestion_loss_hours": round(cong_h, 4),
                "loading_delay_minutes": round(avg_load, 2),
            }
        )
        records.append(rec.model_dump())
    return pd.DataFrame(records, columns=cols)


def apply_intralogistics_to_capacity(
    capacity_feedback_df: pd.DataFrame,
    intralogistics_df: pd.DataFrame,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """将厂内搬运拥堵工时叠加至标准 ``shopfloor_capacity_feedback``，并保证契约守恒。"""
    if capacity_feedback_df is None or capacity_feedback_df.empty:
        return pd.DataFrame(), {
            "affected_line_periods": 0,
            "total_congestion_loss_hours": 0.0,
            "avg_effective_cap_ratio_before": 1.0,
            "avg_effective_cap_ratio_after": 1.0,
            "avg_loading_delay_minutes": 0.0,
        }

    cong_map: dict[tuple[str, str, str], float] = {}
    load_delays: list[float] = []
    if intralogistics_df is not None and not intralogistics_df.empty:
        for _, r in intralogistics_df.iterrows():
            key = (str(r["factory_id"]), str(r["period_id"]), str(r["line_or_family_id"]))
            cong_map[key] = cong_map.get(key, 0.0) + max(0.0, float(r["congestion_loss_hours"]))
            load_delays.append(max(0.0, float(r.get("loading_delay_minutes", 0.0) or 0.0)))

    before_mean = round(float(capacity_feedback_df["effective_cap_ratio"].mean()), 4)
    updated_rows: list[dict[str, Any]] = []
    affected = 0
    total_added_h = 0.0

    for _, r in capacity_feedback_df.iterrows():
        key = (str(r["factory_id"]), str(r["period_id"]), str(r["line_or_family_id"]))
        extra_h = cong_map.get(key, 0.0)
        nominal = float(r["nominal_cap_hours"])
        co_h = float(r["changeover_loss_hours"])
        dt_h = float(r["downtime_loss_hours"]) + extra_h
        if extra_h > 0.0:
            affected += 1
            total_added_h += extra_h

        max_loss = max(0.01, nominal * 0.94)
        if co_h + dt_h > max_loss:
            scale = max_loss / (co_h + dt_h)
            co_h *= scale
            dt_h *= scale
        eff = round(max(0.05, min(1.0, (nominal - co_h - dt_h) / nominal)), 4)

        payload = {
            "run_id": str(r["run_id"]),
            "factory_id": str(r["factory_id"]),
            "period_id": str(r["period_id"]),
            "line_or_family_id": str(r["line_or_family_id"]),
            "nominal_cap_hours": round(nominal, 4),
            "changeover_loss_hours": round(co_h, 4),
            "downtime_loss_hours": round(dt_h, 4),
            "effective_cap_ratio": eff,
        }
        ShopfloorCapacityFeedbackRecord.model_validate(payload)
        updated_rows.append(payload)

    out_df = pd.DataFrame(updated_rows, columns=list(capacity_feedback_df.columns))
    after_mean = round(float(out_df["effective_cap_ratio"].mean()), 4)
    summary = {
        "affected_line_periods": int(affected),
        "total_congestion_loss_hours": round(total_added_h, 4),
        "avg_effective_cap_ratio_before": before_mean,
        "avg_effective_cap_ratio_after": after_mean,
        "avg_loading_delay_minutes": round(sum(load_delays) / len(load_delays), 2) if load_delays else 0.0,
    }
    return out_df, summary
