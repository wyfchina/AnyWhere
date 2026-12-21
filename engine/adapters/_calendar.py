"""班次日历、时区归一化与不可用窗口推进工具（供 L1 车间与快循环共用）。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

# ---------------------------------------------------------------------------
# 工作制口径：L1 车间仿真 / L2 Simio 映射 / 厂际网络求解共用同一份，
# 保证"每周工作天数"在各层一致（要么都 7 天，要么都 5 天），避免有效产能系数错位。
# ---------------------------------------------------------------------------
DEFAULT_WORKDAYS_PER_WEEK = 5.0


def resolve_workdays_per_week(value: Any = None) -> float:
    """归一化"每周工作天数"，缺省或非法值回退全局默认（当前 5 天工作制）。"""
    try:
        n = float(DEFAULT_WORKDAYS_PER_WEEK if value is None else value)
    except (TypeError, ValueError):
        return DEFAULT_WORKDAYS_PER_WEEK
    if not math.isfinite(n) or n <= 0.0:
        return DEFAULT_WORKDAYS_PER_WEEK
    return min(7.0, max(1.0, n))


def workdays_weekday_set(workdays_per_week: Any = None) -> frozenset[int] | None:
    """把"每周工作天数"折算为星期集合（自周一起连续 N 天）；7 天返回 ``None`` 表示全周无休。"""
    n = resolve_workdays_per_week(workdays_per_week)
    if n >= 7.0 - 1e-9:
        return None
    return frozenset(range(max(1, min(6, int(round(n))))))


def weekly_nominal_hours(daily_shift_hours: Any, workdays_per_week: Any = None) -> float:
    """周名义产能工时 = 日班次工时 × 每周工作天数（L1 / L2 / 网络层统一口径）。"""
    try:
        daily = float(daily_shift_hours)
    except (TypeError, ValueError):
        daily = 0.0
    if not math.isfinite(daily) or daily < 0.0:
        daily = 0.0
    return round(daily * resolve_workdays_per_week(workdays_per_week), 4)


def resolve_tz(tz_name: str) -> ZoneInfo:
    """按 IANA 名称解析时区，异常时回退 Asia/Shanghai。"""
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("Asia/Shanghai")


def to_aware_dt(val: Any, tz: ZoneInfo) -> datetime:
    """将输入值规范为带指定时区的 ``datetime``。"""
    if isinstance(val, pd.Timestamp):
        dt = val.to_pydatetime()
    elif isinstance(val, datetime):
        dt = val
    else:
        raw = str(val).strip()
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            dt = None  # type: ignore[assignment]
            for fmt in (
                "%Y/%m/%d %H:%M:%S",
                "%Y-%m-%d %H:%M:%S",
                "%Y/%m/%d %H:%M:%S.%f",
                "%m/%d/%Y %I:%M:%S %p",
                "%Y/%m/%d %I:%M:%S %p",
            ):
                try:
                    dt = datetime.strptime(raw, fmt)
                    break
                except ValueError:
                    continue
            if dt is None:
                dt = pd.to_datetime(raw).to_pydatetime()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def parse_hours_span(
    open_hours_json: Any,
    preferred_keys: tuple[str, ...],
    default_start_min: int = 360,
    default_duration_min: int = 960,
) -> tuple[int, int]:
    """解析站点 JSON 营业/班次时段，返回日内起止分钟 ``[start_min, end_min)``。"""
    if open_hours_json is not None and not (isinstance(open_hours_json, float) and math.isnan(open_hours_json)):
        text = str(open_hours_json).strip()
        if text:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = {}
            if isinstance(data, dict):
                for key in preferred_keys:
                    if key in data and "-" in str(data[key]):
                        s_raw, e_raw = str(data[key]).strip().split("-", 1)
                        try:
                            sh, sm = [int(x) for x in s_raw.split(":")[:2]]
                            eh, em = [int(x) for x in e_raw.split(":")[:2]]
                            s_m = max(0, min(1439, sh * 60 + sm))
                            e_m = max(s_m + 30, min(1440, eh * 60 + em))
                            return s_m, e_m
                        except ValueError:
                            pass
    end_m = min(1440, default_start_min + max(60, default_duration_min))
    return default_start_min, end_m


def merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """合并重叠的不可用时间区间。"""
    valid = sorted((s, e) for s, e in intervals if e > s)
    if not valid:
        return []
    merged: list[tuple[datetime, datetime]] = [valid[0]]
    for s, e in valid[1:]:
        ls, le = merged[-1]
        if s <= le:
            merged[-1] = (ls, max(le, e))
        else:
            merged.append((s, e))
    return merged


def extract_closed_intervals_by_object(
    events_df: pd.DataFrame,
    horizon_start: datetime,
    tz: ZoneInfo,
) -> dict[str, list[tuple[datetime, datetime]]]:
    """从 ``CaseBundle.events`` 解析 ``FacilityStateChange``（关闭→恢复）不可用时间窗口。"""
    if events_df.empty:
        return {}
    by_name: dict[str, dict[str, Any]] = {}
    records = events_df.to_dict("records")
    for rec in records:
        by_name[str(rec.get("name", ""))] = rec

    open_triggers: dict[str, datetime] = {}
    close_starts: dict[str, tuple[str, datetime]] = {}
    for rec in records:
        if str(rec.get("event_type")) != "FacilityStateChange":
            continue
        state = str(rec.get("new_state") or "")
        obj = str(rec.get("target_object") or "")
        name = str(rec.get("name") or "")
        otype = str(rec.get("occurrence_type") or "Date")
        if otype == "Date":
            dt = to_aware_dt(rec.get("occurrence_at") or horizon_start, tz)
        elif otype == "Delay":
            trig = str(rec.get("trigger") or "")
            base_dt = close_starts.get(trig, (obj, horizon_start))[1]
            dt = base_dt + timedelta(days=float(rec.get("delay_days") or 1.0))
        else:
            dt = horizon_start

        if "closed" in state.lower():
            close_starts[name] = (obj, dt)
        elif "open" in state.lower():
            trig = str(rec.get("trigger") or "")
            open_triggers[trig or name] = dt

    out: dict[str, list[tuple[datetime, datetime]]] = {}
    for cname, (obj, c_dt) in close_starts.items():
        end_dt = open_triggers.get(cname, c_dt + timedelta(days=2))
        if end_dt > c_dt:
            out.setdefault(obj, []).append((c_dt, end_dt))
    return {k: merge_intervals(v) for k, v in out.items()}


def _next_shift_start_or_window(
    t: datetime,
    shift_start_min: int,
    shift_end_min: int,
    workdays: frozenset[int] | None = None,
) -> tuple[bool, datetime, datetime]:
    """返回 ``(当前是否在班次内, 当前/下一班次开始, 当前/下一班次结束)``。

    ``workdays`` 为工作日星期集合（0=周一 … 6=周日），``None`` 表示全周无休；
    非工作日整日跳过（周末不排产），与 L2 Simio 的 WorkSchedule 口径保持一致。
    """
    day_0 = t.replace(hour=0, minute=0, second=0, microsecond=0)
    for _ in range(21):
        if workdays is not None and day_0.weekday() not in workdays:
            day_0 = day_0 + timedelta(days=1)
            continue
        s_dt = day_0 + timedelta(minutes=shift_start_min)
        e_dt = day_0 + timedelta(minutes=shift_end_min)
        if t < s_dt:
            return False, s_dt, e_dt
        if t >= e_dt:
            day_0 = day_0 + timedelta(days=1)
            continue
        return True, s_dt, e_dt
    raise RuntimeError(
        f"找不到可用班次窗口（t={t.isoformat()}, workdays={sorted(workdays) if workdays else 'ALL'}）"
    )


def advance_on_calendar(
    cursor: datetime,
    duration_minutes: float,
    shift_start_min: int,
    shift_end_min: int,
    blocked: list[tuple[datetime, datetime]],
    workdays: frozenset[int] | None = None,
) -> tuple[datetime, datetime, bool]:
    """在班次日历与停机窗口约束下推进 ``duration_minutes`` 分钟作业。

    ``workdays`` 为工作日星期集合（0=周一 … 6=周日），``None`` 表示全周无休；
    非工作日不排产，作业顺延至下一个工作日班次。

    返回 ``(实际有效开始时刻, 实际有效完工时刻, 期间是否遭遇停机阻塞)``。
    """
    t = cursor
    remaining = max(0.0, float(duration_minutes))
    actual_start: datetime | None = None
    hit_block = False

    for _ in range(30000):
        in_shift, s_dt, e_dt = _next_shift_start_or_window(
            t, shift_start_min, shift_end_min, workdays
        )
        if not in_shift:
            t = s_dt
            continue

        # 检查是否落入某个不可用停机区间内
        blocking_end: datetime | None = None
        next_block_start: datetime | None = None
        for b_s, b_e in blocked:
            if b_s <= t < b_e:
                blocking_end = b_e
                break
            if b_s > t and b_s < e_dt:
                next_block_start = b_s
                break

        if blocking_end is not None:
            hit_block = True
            t = blocking_end
            continue

        if actual_start is None:
            actual_start = t

        if remaining <= 1e-9:
            return actual_start, t, hit_block

        seg_end = e_dt if next_block_start is None else min(e_dt, next_block_start)
        avail_mins = (seg_end - t).total_seconds() / 60.0
        if avail_mins >= remaining - 1e-9:
            finish_dt = t + timedelta(minutes=remaining)
            return actual_start, finish_dt, hit_block

        remaining -= avail_mins
        t = seg_end
        if next_block_start is not None and seg_end == next_block_start:
            hit_block = True

    raise RuntimeError(f"班次推进超出最大步数上限（cursor={cursor}, remaining={remaining}）")
